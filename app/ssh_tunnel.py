"""Paramiko 單層 SSH 跳板機（Bastion / Jump Host）SFTP 通道模組 (SPEC v1.3.0 3.3)。"""

from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Any, Optional

import paramiko

from app.errors import AppError, ErrorCode

DEFAULT_JUMP_CONNECT_TIMEOUT_SEC = 15.0
DEFAULT_JUMP_AUTH_TIMEOUT_SEC = 30.0


@dataclass(frozen=True)
class JumpHop:
    """單一跳板機連線資訊。"""

    id: str
    name: str
    host: str
    port: int
    username: str
    password: str


def _is_timeout_exception(exc: BaseException) -> bool:
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return True
    msg = str(exc).lower()
    return "timed out" in msg or "timeout" in msg


def parse_jump_hop(raw_hop: Optional[Any]) -> Optional[JumpHop]:
    """將 dict 或 JumpHop 轉為 JumpHop 物件。"""
    if not raw_hop:
        return None
    if isinstance(raw_hop, JumpHop):
        return raw_hop
    if isinstance(raw_hop, dict):
        return JumpHop(
            id=str(raw_hop.get("id") or ""),
            name=str(raw_hop.get("name") or raw_hop.get("host") or "JumpHost"),
            host=str(raw_hop.get("host") or ""),
            port=int(raw_hop.get("port") or 22),
            username=str(raw_hop.get("username") or ""),
            password=str(raw_hop.get("password") or ""),
        )
    return None


class SshJumpTunnel:
    """
    建立並管理單層 SSH 跳板通道（Local -> JumpHost -> direct-tcpip -> Target SFTP）。
    僅使用純 Python Paramiko，不依賴外部 ssh 執行檔。
    """

    def __init__(
        self,
        hop: JumpHop,
        connect_timeout: float = DEFAULT_JUMP_CONNECT_TIMEOUT_SEC,
        auth_timeout: float = DEFAULT_JUMP_AUTH_TIMEOUT_SEC,
    ) -> None:
        self.hop = hop
        self.connect_timeout = connect_timeout
        self.auth_timeout = auth_timeout

        self._sock: Optional[socket.socket] = None
        self._transport: Optional[paramiko.Transport] = None

    @property
    def hop_label(self) -> str:
        return f"{self.hop.name} ({self.hop.host}:{self.hop.port})"

    def connect(self) -> None:
        """連線並認證至跳板機；失敗時釋放資源並拋出含跳板機標示的 AppError。"""
        label = f"跳板機 {self.hop_label}"
        try:
            self._sock = socket.create_connection(
                (self.hop.host, self.hop.port),
                timeout=self.connect_timeout,
            )
        except Exception as exc:
            self.close()
            if _is_timeout_exception(exc):
                raise AppError(
                    ErrorCode.SFTP_TIMEOUT,
                    f"[{label}] 建立 TCP 連線逾時。",
                    status_code=504,
                ) from None
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[{label}] 無法建立連線：{exc}",
                status_code=502,
            ) from None

        try:
            transport = paramiko.Transport(self._sock)
            transport.banner_timeout = self.auth_timeout
            transport.auth_timeout = self.auth_timeout
            transport.start_client(timeout=self.auth_timeout)
            self._transport = transport
        except Exception as exc:
            self.close()
            if _is_timeout_exception(exc):
                raise AppError(
                    ErrorCode.SFTP_TIMEOUT,
                    f"[{label}] SSH 交握逾時。",
                    status_code=504,
                ) from None
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[{label}] SSH 協定交握失敗：{exc}",
                status_code=502,
            ) from None

        try:
            self._transport.auth_password(
                username=self.hop.username,
                password=self.hop.password,
                fallback=True,
            )
        except paramiko.AuthenticationException:
            self.close()
            raise AppError(
                ErrorCode.SFTP_AUTH_FAILED,
                f"[{label}] 帳號或密碼認證失敗（使用者：{self.hop.username}）。",
                status_code=502,
            ) from None
        except Exception as exc:
            self.close()
            if _is_timeout_exception(exc):
                raise AppError(
                    ErrorCode.SFTP_TIMEOUT,
                    f"[{label}] SSH 認證逾時。",
                    status_code=504,
                ) from None
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[{label}] SSH 認證過程發生連線錯誤：{exc}",
                status_code=502,
            ) from None

    def open_tcp_channel(
        self,
        dest_host: str,
        dest_port: int,
        timeout: Optional[float] = None,
    ) -> paramiko.Channel:
        """透過跳板機開啟一條 direct-tcpip 通道連往目標 SFTP 主機與 Port。"""
        if not self.is_active() or self._transport is None:
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"跳板機通道 ({self.hop_label}) 尚未建立或已中斷。",
                status_code=502,
            )

        wait_timeout = self.connect_timeout if timeout is None else timeout
        try:
            channel = self._transport.open_channel(
                "direct-tcpip",
                (dest_host, int(dest_port)),
                ("127.0.0.1", 0),
                timeout=wait_timeout,
            )
        except paramiko.ChannelException as ch_exc:
            if ch_exc.code == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED:
                raise AppError(
                    ErrorCode.SFTP_CONNECTION_FAILED,
                    f"[跳板機 {self.hop.name}] 拒絕轉發至目標 {dest_host}:{dest_port}（可能已禁用 SSH AllowTcpForwarding / Port Forwarding）。",
                    status_code=502,
                ) from None
            if ch_exc.code == paramiko.OPEN_FAILED_CONNECT_FAILED:
                raise AppError(
                    ErrorCode.SFTP_CONNECTION_FAILED,
                    f"[跳板機 {self.hop.name}] 無法從跳板機連線至目標 {dest_host}:{dest_port}（目標主機無回應或 Port 未開啟）。",
                    status_code=502,
                ) from None
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[跳板機 {self.hop.name}] 開啟至 {dest_host}:{dest_port} 的轉發通道失敗：{ch_exc}",
                status_code=502,
            ) from None
        except Exception as exc:
            if _is_timeout_exception(exc):
                raise AppError(
                    ErrorCode.SFTP_TIMEOUT,
                    f"[跳板機 {self.hop.name}] 連線至目標 {dest_host}:{dest_port} 逾時。",
                    status_code=504,
                ) from None
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[跳板機 {self.hop.name}] 無法建立至 {dest_host}:{dest_port} 的轉發通道：{exc}",
                status_code=502,
            ) from None

        if channel is None:
            raise AppError(
                ErrorCode.SFTP_CONNECTION_FAILED,
                f"[跳板機 {self.hop.name}] 無法開啟至 {dest_host}:{dest_port} 的轉發通道。",
                status_code=502,
            )
        return channel

    def is_active(self) -> bool:
        return self._transport is not None and self._transport.is_active()

    def close(self) -> None:
        if self._transport is not None:
            try:
                self._transport.close()
            except Exception:
                pass
            self._transport = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def __enter__(self) -> "SshJumpTunnel":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
