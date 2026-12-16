"""Paramiko SSH 跳板機（Bastion / Jump Host）多段通道連線管理模組 (SPEC v1.3.0 3.3)。"""

from __future__ import annotations

import socket
from dataclasses import dataclass
from typing import Any, Literal, Optional

import paramiko

from app.errors import AppError, ErrorCode

DEFAULT_JUMP_CONNECT_TIMEOUT_SEC = 15.0
DEFAULT_JUMP_AUTH_TIMEOUT_SEC = 30.0


@dataclass(frozen=True)
class JumpHop:
    """單一跳板機節點連線資訊。"""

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


def parse_jump_hops(raw_hops: Optional[list[dict[str, Any]]]) -> list[JumpHop]:
    """將 dict 清單轉為 JumpHop 清單。"""
    if not raw_hops:
        return []
    hops: list[JumpHop] = []
    for item in raw_hops:
        if isinstance(item, JumpHop):
            hops.append(item)
        elif isinstance(item, dict):
            hops.append(
                JumpHop(
                    id=str(item.get("id") or ""),
                    name=str(item.get("name") or item.get("host") or "JumpHost"),
                    host=str(item.get("host") or ""),
                    port=int(item.get("port") or 22),
                    username=str(item.get("username") or ""),
                    password=str(item.get("password") or ""),
                )
            )
    return hops


class SshJumpTunnel:
    """
    建立並管理一條或多條串接的 SSH 跳板通道（Local -> Hop1 [-> HopN] -> direct-tcpip -> Target）。
    僅使用純 Python Paramiko，不依賴外部 ssh 執行檔。
    """

    def __init__(
        self,
        hops: list[JumpHop],
        connect_timeout: float = DEFAULT_JUMP_CONNECT_TIMEOUT_SEC,
        auth_timeout: float = DEFAULT_JUMP_AUTH_TIMEOUT_SEC,
        error_domain: Literal["sftp", "weblogic"] = "sftp",
    ) -> None:
        if not hops:
            raise ValueError("SshJumpTunnel 至少需要一個跳板機節點 (hops)。")
        self.hops = hops
        self.connect_timeout = connect_timeout
        self.auth_timeout = auth_timeout
        self.error_domain = error_domain

        self._root_sock: Optional[socket.socket] = None
        self._transports: list[paramiko.Transport] = []
        self._intermediate_channels: list[paramiko.Channel] = []

    def _err_codes(self) -> tuple[str, str, str]:
        """依 error_domain 回傳 (conn_failed, auth_failed, timeout)。"""
        if self.error_domain == "weblogic":
            return (
                ErrorCode.WEBLOGIC_CONNECTION_FAILED,
                ErrorCode.WEBLOGIC_AUTH_FAILED,
                ErrorCode.WEBLOGIC_TIMEOUT,
            )
        return (
            ErrorCode.SFTP_CONNECTION_FAILED,
            ErrorCode.SFTP_AUTH_FAILED,
            ErrorCode.SFTP_TIMEOUT,
        )

    @property
    def hop_chain_label(self) -> str:
        """回傳可讀的跳板鏈顯示字串（例如 FA5EDLDT (fa5edldt:22)）。"""
        return " → ".join(f"{h.name} ({h.host}:{h.port})" for h in self.hops)

    def connect(self) -> None:
        """依序建立所有跳板機 SSH 連線與認證；若任何一段失敗會自動清理資源並拋出含段別標示的 AppError。"""
        conn_code, auth_code, timeout_code = self._err_codes()

        for idx, hop in enumerate(self.hops):
            hop_label = f"跳板機 {hop.name} ({hop.host}:{hop.port})"
            try:
                if idx == 0:
                    sock_or_chan: Any = socket.create_connection(
                        (hop.host, hop.port),
                        timeout=self.connect_timeout,
                    )
                    self._root_sock = sock_or_chan
                else:
                    prev_transport = self._transports[-1]
                    chan = prev_transport.open_channel(
                        "direct-tcpip",
                        (hop.host, hop.port),
                        ("127.0.0.1", 0),
                        timeout=self.connect_timeout,
                    )
                    if chan is None:
                        raise RuntimeError("跳板機未回傳有效的轉發通道。")
                    self._intermediate_channels.append(chan)
                    sock_or_chan = chan
            except paramiko.ChannelException as ch_exc:
                self.close()
                if ch_exc.code == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED:
                    raise AppError(
                        conn_code,
                        f"[{hop_label}] 拒絕開啟轉發通道（可能已禁用 SSH Port Forwarding / AllowTcpForwarding）。",
                        status_code=502,
                    ) from None
                raise AppError(
                    conn_code,
                    f"[{hop_label}] 跳板機無法連線至下一層主機：{ch_exc}",
                    status_code=502,
                ) from None
            except Exception as exc:
                self.close()
                if _is_timeout_exception(exc):
                    raise AppError(
                        timeout_code,
                        f"[{hop_label}] 建立 TCP 連線逾時。",
                        status_code=504,
                    ) from None
                raise AppError(
                    conn_code,
                    f"[{hop_label}] 無法建立連線：{exc}",
                    status_code=502,
                ) from None

            try:
                transport = paramiko.Transport(sock_or_chan)
                transport.banner_timeout = self.auth_timeout
                transport.auth_timeout = self.auth_timeout
                transport.start_client(timeout=self.auth_timeout)
                self._transports.append(transport)
            except Exception as exc:
                self.close()
                if _is_timeout_exception(exc):
                    raise AppError(
                        timeout_code,
                        f"[{hop_label}] SSH 交握逾時。",
                        status_code=504,
                    ) from None
                raise AppError(
                    conn_code,
                    f"[{hop_label}] SSH 協定交握失敗：{exc}",
                    status_code=502,
                ) from None

            try:
                transport.auth_password(
                    username=hop.username,
                    password=hop.password,
                    fallback=True,
                )
            except paramiko.AuthenticationException:
                self.close()
                raise AppError(
                    auth_code,
                    f"[{hop_label}] 帳號或密碼認證失敗（使用者：{hop.username}）。",
                    status_code=502,
                ) from None
            except Exception as exc:
                self.close()
                if _is_timeout_exception(exc):
                    raise AppError(
                        timeout_code,
                        f"[{hop_label}] SSH 認證逾時。",
                        status_code=504,
                    ) from None
                raise AppError(
                    conn_code,
                    f"[{hop_label}] SSH 認證過程發生連線錯誤：{exc}",
                    status_code=502,
                ) from None

    def open_tcp_channel(
        self,
        dest_host: str,
        dest_port: int,
        timeout: Optional[float] = None,
    ) -> paramiko.Channel:
        """透過最末層跳板機開啟一條 direct-tcpip 通道連往目標主機與 Port。"""
        conn_code, _auth_code, timeout_code = self._err_codes()
        if not self.is_active() or not self._transports:
            raise AppError(
                conn_code,
                f"跳板機通道 ({self.hop_chain_label}) 尚未建立或已中斷。",
                status_code=502,
            )

        last_transport = self._transports[-1]
        last_hop = self.hops[-1]
        wait_timeout = self.connect_timeout if timeout is None else timeout

        try:
            channel = last_transport.open_channel(
                "direct-tcpip",
                (dest_host, int(dest_port)),
                ("127.0.0.1", 0),
                timeout=wait_timeout,
            )
        except paramiko.ChannelException as ch_exc:
            if ch_exc.code == paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED:
                raise AppError(
                    conn_code,
                    f"[跳板機 {last_hop.name}] 拒絕轉發至目標 {dest_host}:{dest_port}（可能已禁用 SSH AllowTcpForwarding / Port Forwarding）。",
                    status_code=502,
                ) from None
            if ch_exc.code == paramiko.OPEN_FAILED_CONNECT_FAILED:
                raise AppError(
                    conn_code,
                    f"[跳板機 {last_hop.name}] 無法從跳板機連線至目標 {dest_host}:{dest_port}（目標主機無回應或 Port 未開啟）。",
                    status_code=502,
                ) from None
            raise AppError(
                conn_code,
                f"[跳板機 {last_hop.name}] 開啟至 {dest_host}:{dest_port} 的轉發通道失敗：{ch_exc}",
                status_code=502,
            ) from None
        except Exception as exc:
            if _is_timeout_exception(exc):
                raise AppError(
                    timeout_code,
                    f"[跳板機 {last_hop.name}] 連線至目標 {dest_host}:{dest_port} 逾時。",
                    status_code=504,
                ) from None
            raise AppError(
                conn_code,
                f"[跳板機 {last_hop.name}] 無法建立至 {dest_host}:{dest_port} 的轉發通道：{exc}",
                status_code=502,
            ) from None

        if channel is None:
            raise AppError(
                conn_code,
                f"[跳板機 {last_hop.name}] 無法開啟至 {dest_host}:{dest_port} 的轉發通道。",
                status_code=502,
            )
        return channel

    def is_active(self) -> bool:
        """確認整條跳板鏈上的所有 SSH Transport 皆保持連線中。"""
        if not self._transports or len(self._transports) != len(self.hops):
            return False
        return all(tr.is_active() for tr in self._transports)

    def close(self) -> None:
        """反向依序關閉所有 SSH Transport、中繼 Channel 與底層 Socket。"""
        for tr in reversed(self._transports):
            try:
                tr.close()
            except Exception:
                pass
        self._transports.clear()

        for ch in reversed(self._intermediate_channels):
            try:
                ch.close()
            except Exception:
                pass
        self._intermediate_channels.clear()

        if self._root_sock is not None:
            try:
                self._root_sock.close()
            except Exception:
                pass
            self._root_sock = None

    def __enter__(self) -> "SshJumpTunnel":
        self.connect()
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()
