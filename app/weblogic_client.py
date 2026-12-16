"""
WebLogic Management RESTful API 連線測試、目標查詢、AP 存在性偵測、Redeploy 與新 AP 首次佈署啟動模組
(SPEC v1.1.0 5.3, 6, 7; v1.3.0 第 3.3, 5 章)。
"""

from __future__ import annotations

import base64
import http.client
import io
import json
import os
import posixpath
import re
import socket
import ssl
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from app.errors import AppError, ErrorCode
from app.models import (
    DEFAULT_WEBLOGIC_DEPLOY_PATH,
    DEFAULT_WEBLOGIC_REDEPLOY_PATH,
    DEFAULT_WEBLOGIC_REST_VERSION,
    DEFAULT_WEBLOGIC_START_PATH,
    DEFAULT_WEBLOGIC_TIMEOUT_SECONDS,
)
from app.ssh_tunnel import SshJumpTunnel, parse_jump_hops

TW_TZ = timezone(timedelta(hours=8))
MULTIPART_CHUNK_SIZE = 64 * 1024


def tw_now_str() -> str:
    """回傳台灣時區 (UTC+8) 的 yyyy-mm-dd hh24:mi:ss 時間字串 (SPEC v1.1.0 第 9 章)。"""
    return datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _build_basic_auth_header(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return f"Basic {token}"


def _hint_by_status(status: int) -> Optional[str]:
    if status == 401:
        return "驗證失敗（401）：帳號或密碼被 WebLogic 拒絕。請確認帳密正確且帳號未被鎖定。"
    if status == 403:
        return "帳號權限不足（403）：需具備 Admin 或 Deployer 角色。"
    if status == 404:
        return "找不到 API 路徑（404）：請檢查 REST 版本、AP 名稱或進階設定的路徑。"
    return None


class _ChannelRawIO(io.RawIOBase):
    """將 Paramiko Channel 包裝為標準 RawIOBase，供 http.client.HTTPResponse 的 BufferedReader 讀取。"""

    def __init__(self, wrapper: "_ChannelSocketWrapper") -> None:
        super().__init__()
        self._wrapper = wrapper
        self._closed_self = False

    def readable(self) -> bool:
        return True

    def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
        data = self._wrapper._chan.recv(len(b))
        n = len(data)
        b[:n] = data
        return n

    def close(self) -> None:
        if not self._closed_self:
            self._closed_self = True
            self._wrapper._decref()
        super().close()


class _ChannelSocketWrapper:
    """
    帶參照計數的 Paramiko Channel Socket 介面包裝：
    避免 http.client.HTTPConnection.getresponse() 在 response.will_close 時提前關閉 Channel，
    確保 resp.read() 可完整讀畢主體後才關閉底層 Channel。
    """

    def __init__(self, chan: Any) -> None:
        self._chan = chan
        self._refs = 1
        self._closed_main = False

    def _decref(self) -> None:
        self._refs -= 1
        if self._refs <= 0:
            try:
                self._chan.close()
            except Exception:
                pass

    def sendall(self, data: bytes, flags: int = 0) -> None:
        self._chan.sendall(data)

    def send(self, data: bytes, flags: int = 0) -> int:
        return int(self._chan.send(data))

    def recv(self, bufsize: int, flags: int = 0) -> bytes:
        return self._chan.recv(bufsize)

    def settimeout(self, timeout: Optional[float]) -> None:
        self._chan.settimeout(timeout)

    def gettimeout(self) -> Optional[float]:
        return self._chan.gettimeout()

    def shutdown(self, how: int) -> None:
        self._chan.shutdown(how)

    def close(self) -> None:
        if not self._closed_main:
            self._closed_main = True
            self._decref()

    def makefile(self, mode: str = "r", buffering: int = -1) -> Any:
        if "b" in mode and "r" in mode:
            self._refs += 1
            buf_size = io.DEFAULT_BUFFER_SIZE if (buffering is None or buffering < 0) else buffering
            raw = _ChannelRawIO(self)
            return raw if buf_size == 0 else io.BufferedReader(raw, buffer_size=buf_size)
        return self._chan.makefile(mode, buffering)


class _TunnelHTTPConnection(http.client.HTTPConnection):
    """透過 Paramiko direct-tcpip Channel 轉發的 HTTPConnection。"""

    def __init__(
        self,
        host: str,
        port: int,
        jump_tunnel: SshJumpTunnel,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(host=host, port=port, timeout=timeout)
        self._jump_tunnel = jump_tunnel

    def connect(self) -> None:
        chan = self._jump_tunnel.open_tcp_channel(
            self.host,
            int(self.port),
            timeout=self.timeout if isinstance(self.timeout, (int, float)) else 15.0,
        )
        self.sock = _ChannelSocketWrapper(chan)  # type: ignore[assignment]


class _TunnelHTTPSConnection(http.client.HTTPSConnection):
    """透過 Paramiko direct-tcpip Channel 轉發的 HTTPSConnection（完整保留 TLS SNI）。"""

    def __init__(
        self,
        host: str,
        port: int,
        jump_tunnel: SshJumpTunnel,
        timeout: float = 30.0,
        context: Optional[ssl.SSLContext] = None,
    ) -> None:
        super().__init__(host=host, port=port, timeout=timeout, context=context)
        self._jump_tunnel = jump_tunnel

    def connect(self) -> None:
        raw_chan = self._jump_tunnel.open_tcp_channel(
            self.host,
            int(self.port),
            timeout=self.timeout if isinstance(self.timeout, (int, float)) else 15.0,
        )
        try:
            self.sock = self._context.wrap_socket(raw_chan, server_hostname=self.host)
        except Exception:
            try:
                raw_chan.close()
            except Exception:
                pass
            raise


def _create_http_connection(
    url: str,
    timeout: float,
    jump_tunnel: Optional[SshJumpTunnel] = None,
) -> tuple[http.client.HTTPConnection, str]:
    """解析 URL 並建立直連或跳板機通道之 HTTP(S)Connection 與請求 path。"""
    parsed = urllib.parse.urlsplit(url)
    scheme = (parsed.scheme or "http").lower()
    host = parsed.hostname or ""
    if not host:
        raise ValueError(f"無效的 URL：{url}")
    port = parsed.port or (443 if scheme == "https" else 80)
    req_path = parsed.path or "/"
    if parsed.query:
        req_path = f"{req_path}?{parsed.query}"

    if jump_tunnel is not None:
        if scheme == "https":
            conn: http.client.HTTPConnection = _TunnelHTTPSConnection(
                host=host,
                port=port,
                jump_tunnel=jump_tunnel,
                timeout=timeout,
            )
        else:
            conn = _TunnelHTTPConnection(
                host=host,
                port=port,
                jump_tunnel=jump_tunnel,
                timeout=timeout,
            )
    else:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host=host, port=port, timeout=timeout)
        else:
            conn = http.client.HTTPConnection(host=host, port=port, timeout=timeout)

    return conn, req_path


def _open_jump_tunnel_if_needed(
    jump_hops: Optional[list[dict[str, Any]]],
    timeout: float = 15.0,
) -> Optional[SshJumpTunnel]:
    """若有提供 jump_hops，建立並回傳已連線的 SshJumpTunnel (error_domain='weblogic')。"""
    parsed = parse_jump_hops(jump_hops)
    if not parsed:
        return None
    tunnel = SshJumpTunnel(
        hops=parsed,
        connect_timeout=timeout,
        auth_timeout=max(timeout, 20.0),
        error_domain="weblogic",
    )
    tunnel.connect()
    return tunnel


def _http_call(
    method: str,
    url: str,
    username: str,
    password: str,
    body_text: Optional[str] = None,
    timeout: float = 30.0,
    jump_tunnel: Optional[SshJumpTunnel] = None,
    extra_headers: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """
    發送單次 HTTP/HTTPS 請求至 WebLogic Admin Server（支援直連或 SSH 跳板通道）。
    回傳 {"ok": bool, "status": int, "reason": str, "text": str, "json": Any}。
    若發生連線錯誤或逾時，拋出 OSError / socket.timeout / AppError。
    """
    headers: dict[str, str] = {
        "Authorization": _build_basic_auth_header(username, password),
        "Accept": "application/json",
        "X-Requested-By": "weblogic-redeploy-tool",
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)

    data_bytes: Optional[bytes] = None
    if body_text is not None:
        headers["Content-Type"] = "application/json"
        data_bytes = body_text.encode("utf-8")

    conn, req_path = _create_http_connection(url, timeout=timeout, jump_tunnel=jump_tunnel)
    resp = None
    try:
        conn.request(method=method, url=req_path, body=data_bytes, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        reason = getattr(resp, "reason", "OK") or "OK"
        raw_bytes = resp.read()
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass

    text = raw_bytes.decode("utf-8", errors="replace") if raw_bytes else ""
    parsed_json: Any = None
    if text:
        try:
            parsed_json = json.loads(text)
        except Exception:
            parsed_json = None

    return {
        "ok": 200 <= status < 300,
        "status": status,
        "reason": str(reason),
        "text": text,
        "json": parsed_json,
    }


def _http_call_multipart(
    method: str,
    url: str,
    username: str,
    password: str,
    model_json_str: str,
    file_path: str,
    upload_filename: str,
    timeout: float = 120.0,
    jump_tunnel: Optional[SshJumpTunnel] = None,
    extra_headers: Optional[dict[str, str]] = None,
) -> dict[str, Any]:
    """
    以 RFC 7578 multipart/form-data 串流上傳本機佈署檔案 (model + sourcePath) 至 WebLogic REST API。
    計算精準 Content-Length 並以 64KB 分塊寫入，避免大檔佔用倍增記憶體。
    """
    file_size = os.path.getsize(file_path)
    safe_filename = upload_filename.replace('"', "_").replace("\r", "").replace("\n", "")
    boundary = f"----WebLogicDeployBoundary{uuid.uuid4().hex}"

    part1_bytes = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n'
        f"Content-Type: application/json; charset=UTF-8\r\n"
        f"\r\n"
        f"{model_json_str}\r\n"
    ).encode("utf-8")

    part2_header_bytes = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="sourcePath"; filename="{safe_filename}"\r\n'
        f"Content-Type: application/octet-stream\r\n"
        f"\r\n"
    ).encode("utf-8")

    closing_bytes = f"\r\n--{boundary}--\r\n".encode("utf-8")
    total_length = len(part1_bytes) + len(part2_header_bytes) + file_size + len(closing_bytes)

    headers: dict[str, str] = {
        "Authorization": _build_basic_auth_header(username, password),
        "Accept": "application/json",
        "X-Requested-By": "weblogic-redeploy-tool",
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(total_length),
        "Connection": "close",
    }
    if extra_headers:
        headers.update(extra_headers)

    conn, req_path = _create_http_connection(url, timeout=timeout, jump_tunnel=jump_tunnel)
    resp = None
    try:
        conn.putrequest(method, req_path)
        for hk, hv in headers.items():
            conn.putheader(hk, hv)
        conn.endheaders()

        conn.send(part1_bytes)
        conn.send(part2_header_bytes)
        with open(file_path, "rb") as fp:
            while True:
                chunk = fp.read(MULTIPART_CHUNK_SIZE)
                if not chunk:
                    break
                conn.send(chunk)
        conn.send(closing_bytes)

        resp = conn.getresponse()
        status = int(resp.status)
        reason = getattr(resp, "reason", "OK") or "OK"
        raw_bytes = resp.read()
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        try:
            conn.close()
        except Exception:
            pass

    text = raw_bytes.decode("utf-8", errors="replace") if raw_bytes else ""
    parsed_json: Any = None
    if text:
        try:
            parsed_json = json.loads(text)
        except Exception:
            parsed_json = None

    return {
        "ok": 200 <= status < 300,
        "status": status,
        "reason": str(reason),
        "text": text,
        "json": parsed_json,
    }


def test_weblogic_server_connection(
    admin_url: str,
    username: str,
    password: str,
    rest_version: str = DEFAULT_WEBLOGIC_REST_VERSION,
    timeout: float = 15.0,
    jump_hops: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    測試 WebLogic Admin Server REST API 連線與帳密驗證 (SPEC v1.1.0 5.3, v1.3.0 3.3)。
    GET {adminUrl}/management/weblogic/{version}/domainRuntime?links=none&fields=name
    """
    base = (admin_url or "").strip().rstrip("/")
    if not base:
        raise AppError(
            ErrorCode.WEBLOGIC_NOT_CONFIGURED,
            "此 Server 尚未設定 WebLogic Admin Server URL。",
            status_code=400,
        )
    if not username or not password:
        raise AppError(
            ErrorCode.WEBLOGIC_NOT_CONFIGURED,
            "此 Server 尚未完整設定 WebLogic 帳號與密碼。",
            status_code=400,
        )

    ver = urllib.parse.quote((rest_version or DEFAULT_WEBLOGIC_REST_VERSION).strip(), safe="")
    url = f"{base}/management/weblogic/{ver}/domainRuntime?links=none&fields=name"

    tunnel: Optional[SshJumpTunnel] = None
    try:
        tunnel = _open_jump_tunnel_if_needed(jump_hops, timeout=timeout)
        res = _http_call(
            "GET",
            url,
            username=username,
            password=password,
            timeout=timeout,
            jump_tunnel=tunnel,
        )
    except AppError:
        raise
    except socket.timeout:
        raise AppError(
            ErrorCode.WEBLOGIC_TIMEOUT,
            f"WebLogic 連線測試逾時（超過 {int(timeout)} 秒）：{base}",
            status_code=504,
        ) from None
    except Exception as exc:
        raise AppError(
            ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            f"無法連線至 WebLogic Admin Server ({base})：{exc}",
            status_code=502,
        ) from None
    finally:
        if tunnel is not None:
            tunnel.close()

    if res["ok"]:
        domain_name = None
        if isinstance(res["json"], dict):
            domain_name = res["json"].get("name")
        if tunnel is not None:
            base_msg = (
                f"[1/2] 跳板機 {tunnel.hop_chain_label} 認證成功 → "
                f"[2/2] WebLogic 連線與帳密驗證成功"
                + (f"（Domain：{domain_name}）！" if domain_name else "！")
            )
        else:
            base_msg = "WebLogic 連線與帳密驗證成功！"
            if domain_name:
                base_msg = f"WebLogic 連線與帳密驗證成功（Domain：{domain_name}）！"
        return {
            "status": "OK",
            "message": base_msg,
            "domainName": domain_name,
        }

    status = res["status"]
    hint = _hint_by_status(status)
    if status in (401, 403):
        raise AppError(
            ErrorCode.WEBLOGIC_AUTH_FAILED,
            hint or f"WebLogic 驗證失敗（HTTP {status}）。",
            status_code=502,
        )
    raise AppError(
        ErrorCode.WEBLOGIC_CONNECTION_FAILED,
        hint or f"WebLogic 連線測試失敗（HTTP {status} {res['reason']}）。",
        status_code=502,
    )


def _extract_named_items(json_data: Any) -> list[str]:
    """從 WebLogic REST collection 回應擷取 items[].name 清單。"""
    if not isinstance(json_data, dict):
        return []
    items = json_data.get("items")
    if not isinstance(items, list):
        return []
    names: list[str] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("name"), str) and item["name"].strip():
            names.append(item["name"].strip())
    return names


def list_weblogic_targets(
    admin_url: str,
    username: str,
    password: str,
    rest_version: str = DEFAULT_WEBLOGIC_REST_VERSION,
    timeout: float = 15.0,
    jump_hops: Optional[list[dict[str, Any]]] = None,
    jump_tunnel: Optional[SshJumpTunnel] = None,
) -> dict[str, Any]:
    """
    查詢 WebLogic Domain 可用部署目標（Managed Servers 與 Clusters）(SPEC v1.3.0 第 6 章)。
    回傳 {"servers": [...], "clusters": [...], "targets": [{"name": ..., "type": "server"|"cluster"}, ...]}。
    """
    base = (admin_url or "").strip().rstrip("/")
    if not base or not username or not password:
        raise AppError(
            ErrorCode.WEBLOGIC_NOT_CONFIGURED,
            "此 Server 尚未完整設定 WebLogic Admin 連線資訊。",
            status_code=400,
        )

    ver = urllib.parse.quote((rest_version or DEFAULT_WEBLOGIC_REST_VERSION).strip(), safe="")
    servers_url = f"{base}/management/weblogic/{ver}/domainConfig/servers?links=none&fields=name"
    clusters_url = f"{base}/management/weblogic/{ver}/domainConfig/clusters?links=none&fields=name"

    own_tunnel: Optional[SshJumpTunnel] = None
    active_tunnel = jump_tunnel
    try:
        if active_tunnel is None:
            own_tunnel = _open_jump_tunnel_if_needed(jump_hops, timeout=timeout)
            active_tunnel = own_tunnel

        srv_res = _http_call(
            "GET",
            servers_url,
            username=username,
            password=password,
            timeout=timeout,
            jump_tunnel=active_tunnel,
        )
        if not srv_res["ok"]:
            status = srv_res["status"]
            hint = _hint_by_status(status)
            if status in (401, 403):
                raise AppError(
                    ErrorCode.WEBLOGIC_AUTH_FAILED,
                    hint or f"WebLogic 驗證失敗（HTTP {status}）。",
                    status_code=502,
                )
            raise AppError(
                ErrorCode.WEBLOGIC_CONNECTION_FAILED,
                hint or f"查詢 WebLogic Servers 失敗（HTTP {status} {srv_res['reason']}）。",
                status_code=502,
            )

        servers = _extract_named_items(srv_res["json"])

        clusters: list[str] = []
        try:
            clu_res = _http_call(
                "GET",
                clusters_url,
                username=username,
                password=password,
                timeout=timeout,
                jump_tunnel=active_tunnel,
            )
            if clu_res["ok"]:
                clusters = _extract_named_items(clu_res["json"])
        except Exception:
            clusters = []

        targets = [{"name": s, "type": "server"} for s in servers] + [
            {"name": c, "type": "cluster"} for c in clusters
        ]
        return {
            "servers": servers,
            "clusters": clusters,
            "targets": targets,
        }
    except AppError:
        raise
    except socket.timeout:
        raise AppError(
            ErrorCode.WEBLOGIC_TIMEOUT,
            f"查詢 WebLogic Targets 逾時：{base}",
            status_code=504,
        ) from None
    except Exception as exc:
        raise AppError(
            ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            f"查詢 WebLogic Targets 失敗 ({base})：{exc}",
            status_code=502,
        ) from None
    finally:
        if own_tunnel is not None:
            own_tunnel.close()


def _extract_target_names_from_app_json(json_data: Any) -> list[str]:
    """從 domainConfig/appDeployments/{app} 回應解析目前的 targets 名稱清單。"""
    if not isinstance(json_data, dict):
        return []
    raw_targets = json_data.get("targets")
    if not isinstance(raw_targets, list):
        return []
    names: list[str] = []
    for item in raw_targets:
        if isinstance(item, str) and item.strip():
            names.append(item.strip())
        elif isinstance(item, dict):
            ident = item.get("identity")
            if isinstance(ident, list) and len(ident) >= 2 and isinstance(ident[-1], str):
                names.append(ident[-1].strip())
            elif isinstance(item.get("name"), str) and item["name"].strip():
                names.append(item["name"].strip())
    return names


def inspect_weblogic_app(
    admin_url: str,
    username: str,
    password: str,
    rest_version: str = DEFAULT_WEBLOGIC_REST_VERSION,
    app_name: str = "",
    timeout: float = 15.0,
    jump_hops: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    偵測指定 AP 是否已存在於 WebLogic domainConfig/appDeployments 中 (SPEC v1.3.0 5.1)：
    - HTTP 200 -> exists=True, recommendedAction="redeploy"
    - HTTP 404 -> exists=False, recommendedAction="deploy"
    - HTTP 401/403 或連線異常 -> 拋出對應 AppError（絕不誤判為 AP 不存在）
    """
    base = (admin_url or "").strip().rstrip("/")
    if not base or not username or not password:
        raise AppError(
            ErrorCode.WEBLOGIC_NOT_CONFIGURED,
            "此 Server 尚未完整設定 WebLogic Admin 連線資訊。",
            status_code=400,
        )
    clean_app = (app_name or "").strip()
    if not clean_app:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "請先設定或輸入 WebLogic AP 名稱 (appName)。",
            status_code=400,
        )

    ver = urllib.parse.quote((rest_version or DEFAULT_WEBLOGIC_REST_VERSION).strip(), safe="")
    app_enc = urllib.parse.quote(clean_app, safe="")
    cfg_url = (
        f"{base}/management/weblogic/{ver}/domainConfig/appDeployments/{app_enc}"
        "?links=none&fields=name,targets,sourcePath"
    )
    runtime_url = (
        f"{base}/management/weblogic/{ver}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app_enc}"
        "?links=none&fields=name,state"
    )

    tunnel: Optional[SshJumpTunnel] = None
    try:
        tunnel = _open_jump_tunnel_if_needed(jump_hops, timeout=timeout)
        cfg_res = _http_call(
            "GET",
            cfg_url,
            username=username,
            password=password,
            timeout=timeout,
            jump_tunnel=tunnel,
        )

        if cfg_res["ok"]:
            current_targets = _extract_target_names_from_app_json(cfg_res["json"])
            app_state: Optional[str] = None
            try:
                rt_res = _http_call(
                    "GET",
                    runtime_url,
                    username=username,
                    password=password,
                    timeout=timeout,
                    jump_tunnel=tunnel,
                )
                if rt_res["ok"] and isinstance(rt_res["json"], dict):
                    st_val = rt_res["json"].get("state")
                    if isinstance(st_val, str) and st_val.strip():
                        app_state = st_val.strip()
            except Exception:
                app_state = None

            return {
                "exists": True,
                "appName": clean_app,
                "state": app_state,
                "currentTargets": current_targets,
                "recommendedAction": "redeploy",
            }

        status = cfg_res["status"]
        if status == 404:
            return {
                "exists": False,
                "appName": clean_app,
                "state": None,
                "currentTargets": [],
                "recommendedAction": "deploy",
            }

        hint = _hint_by_status(status)
        if status in (401, 403):
            raise AppError(
                ErrorCode.WEBLOGIC_AUTH_FAILED,
                hint or f"WebLogic 驗證失敗（HTTP {status}）。",
                status_code=502,
            )
        raise AppError(
            ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            hint or f"偵測 WebLogic AP 狀態失敗（HTTP {status} {cfg_res['reason']}）。",
            status_code=502,
        )
    except AppError:
        raise
    except socket.timeout:
        raise AppError(
            ErrorCode.WEBLOGIC_TIMEOUT,
            f"偵測 WebLogic AP 狀態逾時：{base}",
            status_code=504,
        ) from None
    except Exception as exc:
        raise AppError(
            ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            f"無法連線至 WebLogic 偵測 AP 狀態 ({base})：{exc}",
            status_code=502,
        ) from None
    finally:
        if tunnel is not None:
            tunnel.close()


def _find_job_link(json_data: Any, base_url: str) -> Optional[str]:
    """從回應 JSON 的 links 陣列中找出可輪詢的 job / progress 連結 (對標 findJobLink)。"""
    if not isinstance(json_data, dict):
        return None
    links = json_data.get("links")
    if not isinstance(links, list):
        return None

    for item in links:
        if not isinstance(item, dict):
            continue
        rel = str(item.get("rel") or "")
        href = str(item.get("href") or "")
        if not href:
            continue
        if re.search(r"job|progress", rel, re.IGNORECASE) or re.search(
            r"deploymentProgressObjects|/jobs?/", href, re.IGNORECASE
        ):
            if href.startswith("http://") or href.startswith("https://"):
                return href
            return base_url.rstrip("/") + "/" + href.lstrip("/")
    return None


def _check_job_state(json_data: Any) -> dict[str, Any]:
    """判定回應 JSON 中的 WebLogic 部署狀態 (對標 jobState)。"""
    if not isinstance(json_data, dict):
        return {"done": False}
    state = str(json_data.get("state") or "").upper()
    progress = str(json_data.get("progress") or "").lower()
    if "FAILED" in state or progress == "failed":
        return {"done": True, "ok": False, "json": json_data}
    if "COMPLETED" in state or "SUCCESS" in state or progress == "success":
        return {"done": True, "ok": True, "json": json_data}
    return {"done": False, "json": json_data}


def _resolve_template_path(
    admin_url: str,
    rest_version: str,
    path_template: str,
    app_name: str = "",
) -> str:
    base = admin_url.strip().rstrip("/")
    ver_enc = urllib.parse.quote((rest_version or DEFAULT_WEBLOGIC_REST_VERSION).strip(), safe="")
    app_enc = urllib.parse.quote(app_name.strip(), safe="")
    resolved_path = path_template.strip().replace("{version}", ver_enc).replace("{app}", app_enc)
    if not resolved_path.startswith("/"):
        resolved_path = "/" + resolved_path
    return base + resolved_path


def build_redeploy_request_url_and_body(
    admin_url: str,
    rest_version: str,
    app_name: str,
    targets: str = "",
    redeploy_path: str = DEFAULT_WEBLOGIC_REDEPLOY_PATH,
    request_body_json: str = "",
) -> tuple[str, str]:
    """組裝 Redeploy POST 請求之 URL 與 JSON Body (對標 buildRedeployRequest)。"""
    url = _resolve_template_path(
        admin_url=admin_url,
        rest_version=rest_version,
        path_template=redeploy_path or DEFAULT_WEBLOGIC_REDEPLOY_PATH,
        app_name=app_name,
    )

    body_str = (request_body_json or "").strip()
    if not body_str:
        target_list = [s.strip() for s in (targets or "").split(",") if s.strip()]
        body_obj: dict[str, Any] = {"targets": target_list} if target_list else {}
        body_str = json.dumps(body_obj, ensure_ascii=False)
    else:
        # 確認合法 JSON
        json.loads(body_str)

    return url, body_str


@dataclass
class WeblogicRedeployResult:
    succeeded: bool
    status: str  # "SUCCEEDED" | "FAILED"
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    logs: list[dict[str, str]] = field(default_factory=list)


def _poll_weblogic_job_until_done(
    first_res: dict[str, Any],
    admin_url: str,
    username: str,
    password: str,
    timeout_seconds: int,
    http_timeout: float,
    poll_interval_seconds: float,
    jump_tunnel: Optional[SshJumpTunnel],
    append_log: Callable[[str, str], None],
    fail_error_code: str,
    step_label: str,
) -> tuple[bool, Optional[str], Optional[str]]:
    """
    共用 WebLogic 非同步 job 輪詢工具。
    回傳 (succeeded, error_code, error_message)。
    """
    st = _check_job_state(first_res.get("json"))
    job_url = _find_job_link(first_res.get("json"), base_url=admin_url)

    if not st["done"] and job_url:
        deadline = time.time() + max(10, int(timeout_seconds or DEFAULT_WEBLOGIC_TIMEOUT_SECONDS))
        append_log(f"輪詢{step_label}進度：{job_url}", "info")
        while not st["done"] and time.time() < deadline:
            time.sleep(poll_interval_seconds)
            append_log(f"GET {job_url}", "info")
            try:
                poll_res = _http_call(
                    "GET",
                    job_url,
                    username=username,
                    password=password,
                    timeout=http_timeout,
                    jump_tunnel=jump_tunnel,
                )
            except Exception as exc:
                err_msg = f"輪詢 WebLogic {step_label}進度連線失敗：{exc}"
                append_log(err_msg, "err")
                return False, ErrorCode.WEBLOGIC_CONNECTION_FAILED, err_msg

            append_log(
                f"HTTP {poll_res['status']} {poll_res['reason']}",
                "ok" if poll_res["ok"] else "err",
            )
            if poll_res["text"]:
                poll_formatted = (
                    json.dumps(poll_res["json"], ensure_ascii=False, indent=2)
                    if poll_res["json"] is not None
                    else poll_res["text"]
                )
                append_log(poll_formatted, "dim" if poll_res["ok"] else "err")

            if not poll_res["ok"]:
                err_msg = f"查詢{step_label}進度失敗（HTTP {poll_res['status']}），停止輪詢。"
                append_log(err_msg, "err")
                return False, fail_error_code, err_msg

            st = _check_job_state(poll_res["json"])

        if not st["done"]:
            err_msg = f"等待{step_label}逾時，請至 WebLogic Console 確認結果。"
            append_log(err_msg, "err")
            return False, ErrorCode.WEBLOGIC_TIMEOUT, err_msg
    elif not st["done"]:
        append_log(f"回應中未找到可輪詢的 job 連結，視為{step_label}請求已送出。", "info")
        return True, None, None

    if st.get("ok"):
        return True, None, None

    msgs = ""
    if isinstance(st.get("json"), dict) and st["json"].get("messages"):
        msgs = json.dumps(st["json"]["messages"], ensure_ascii=False)
    err_msg = f"WebLogic {step_label}失敗 {msgs}".strip()
    append_log(err_msg, "err")
    return False, fail_error_code, err_msg


def run_weblogic_redeploy(
    admin_url: str,
    username: str,
    password: str,
    rest_version: str,
    app_name: str,
    targets: str = "",
    timeout_seconds: int = DEFAULT_WEBLOGIC_TIMEOUT_SECONDS,
    redeploy_path: str = DEFAULT_WEBLOGIC_REDEPLOY_PATH,
    request_body_json: str = "",
    poll_interval_seconds: float = 2.0,
    on_log_callback: Optional[Callable[[dict[str, str]], None]] = None,
    jump_hops: Optional[list[dict[str, Any]]] = None,
    local_file_path: Optional[str] = None,
    upload_filename: Optional[str] = None,
) -> WeblogicRedeployResult:
    """
    執行 WebLogic AP Redeploy 與進度輪詢 (SPEC v1.1.0 第 7 章, v1.3.0 5.3)。
    - 未提供 local_file_path 時：使用既有 JSON POST Redeploy（搭配 SFTP 上傳）。
    - 提供 local_file_path 時（rest_only 模式）：透過 multipart/form-data 直接隨 Redeploy 上傳本機檔案。
    """
    logs: list[dict[str, str]] = []

    def append_log(message: str, level: str = "info") -> None:
        entry = {
            "time": tw_now_str(),
            "level": level,
            "message": message,
        }
        logs.append(entry)
        if on_log_callback is not None:
            try:
                on_log_callback(entry)
            except Exception:
                pass

    mode_label = "純 REST 上傳 Redeploy" if local_file_path else "WebLogic Redeploy"
    append_log(f"===== 開始 {mode_label}：{app_name} =====", "info")

    if local_file_path:
        if not os.path.exists(local_file_path) or not os.path.isfile(local_file_path):
            err_msg = f"本機來源佈署檔不存在或不是一般檔案：{local_file_path}"
            append_log(err_msg, "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=ErrorCode.LOCAL_FILE_NOT_FOUND,
                error_message=err_msg,
                logs=logs,
            )

    try:
        req_url, req_body = build_redeploy_request_url_and_body(
            admin_url=admin_url,
            rest_version=rest_version,
            app_name=app_name,
            targets=targets,
            redeploy_path=redeploy_path,
            request_body_json=request_body_json,
        )
    except Exception as exc:
        err_msg = f"組裝 WebLogic Redeploy 請求失敗：{exc}"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.CONFIG_INVALID,
            error_message=err_msg,
            logs=logs,
        )

    http_timeout = float(min(max(timeout_seconds, 10), 60))
    tunnel: Optional[SshJumpTunnel] = None

    try:
        tunnel = _open_jump_tunnel_if_needed(jump_hops, timeout=min(http_timeout, 15.0))
        if tunnel is not None:
            append_log(f"已建立 SSH 跳板通道：{tunnel.hop_chain_label}", "info")

        append_log(f"POST {req_url}", "info")
        if local_file_path:
            resolved_filename = (
                upload_filename.strip()
                if isinstance(upload_filename, str) and upload_filename.strip()
                else os.path.basename(local_file_path)
            )
            append_log(f"Multipart model={req_body}, sourcePath={local_file_path} (檔名：{resolved_filename})", "dim")
            res = _http_call_multipart(
                "POST",
                req_url,
                username=username,
                password=password,
                model_json_str=req_body,
                file_path=local_file_path,
                upload_filename=resolved_filename,
                timeout=max(http_timeout, 120.0),
                jump_tunnel=tunnel,
                extra_headers={"Prefer": "respond-async"},
            )
        else:
            append_log(f"Body: {req_body}", "dim")
            res = _http_call(
                "POST",
                req_url,
                username=username,
                password=password,
                body_text=req_body,
                timeout=http_timeout,
                jump_tunnel=tunnel,
            )

        append_log(
            f"HTTP {res['status']} {res['reason']}",
            "ok" if res["ok"] else "err",
        )
        if res["text"]:
            formatted_body = (
                json.dumps(res["json"], ensure_ascii=False, indent=2)
                if res["json"] is not None
                else res["text"]
            )
            append_log(formatted_body, "dim" if res["ok"] else "err")

        if not res["ok"]:
            hint = _hint_by_status(res["status"])
            if hint:
                append_log(hint, "err")
            err_code = (
                ErrorCode.WEBLOGIC_AUTH_FAILED
                if res["status"] in (401, 403)
                else ErrorCode.WEBLOGIC_REDEPLOY_FAILED
            )
            err_msg = hint or f"WebLogic Redeploy 請求失敗（HTTP {res['status']} {res['reason']}）。"
            append_log("===== Redeploy 失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=err_code,
                error_message=err_msg,
                logs=logs,
            )

        ok, fail_code, fail_msg = _poll_weblogic_job_until_done(
            first_res=res,
            admin_url=admin_url,
            username=username,
            password=password,
            timeout_seconds=timeout_seconds,
            http_timeout=http_timeout,
            poll_interval_seconds=poll_interval_seconds,
            jump_tunnel=tunnel,
            append_log=append_log,
            fail_error_code=ErrorCode.WEBLOGIC_REDEPLOY_FAILED,
            step_label="Redeploy ",
        )
        if not ok:
            append_log("===== Redeploy 失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=fail_code or ErrorCode.WEBLOGIC_REDEPLOY_FAILED,
                error_message=fail_msg or "WebLogic Redeploy 失敗。",
                logs=logs,
            )

        append_log("===== Redeploy 完成 =====", "ok")
        return WeblogicRedeployResult(
            succeeded=True,
            status="SUCCEEDED",
            logs=logs,
        )
    except AppError as app_err:
        append_log(app_err.message, "err")
        append_log("===== Redeploy 失敗 =====", "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=app_err.code,
            error_message=app_err.message,
            logs=logs,
        )
    except socket.timeout:
        err_msg = "連線至 WebLogic Admin Server 逾時。"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.WEBLOGIC_TIMEOUT,
            error_message=err_msg,
            logs=logs,
        )
    except Exception as exc:
        err_msg = f"連線至 WebLogic Admin Server 失敗：{exc}"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            error_message=err_msg,
            logs=logs,
        )
    finally:
        if tunnel is not None:
            tunnel.close()


def _parse_targets_with_identities(
    targets_str: str,
    known_servers: set[str],
    known_clusters: set[str],
) -> tuple[list[str], list[dict[str, Any]]]:
    """
    將逗號分隔的 targets（支援 test1 / server:test1 / cluster:Cluster1）
    轉換為 WebLogic Edit API 所需的 [{"identity": ["servers"|"clusters", name]}] 格式。
    """
    raw_items = [s.strip() for s in (targets_str or "").split(",") if s.strip()]
    target_names: list[str] = []
    target_models: list[dict[str, Any]] = []

    for item in raw_items:
        lower_item = item.lower()
        if lower_item.startswith("cluster:"):
            t_name = item.split(":", 1)[1].strip()
            t_type = "clusters"
        elif lower_item.startswith("server:"):
            t_name = item.split(":", 1)[1].strip()
            t_type = "servers"
        else:
            t_name = item
            if t_name in known_clusters and t_name not in known_servers:
                t_type = "clusters"
            else:
                t_type = "servers"
        if t_name:
            target_names.append(t_name)
            target_models.append({"identity": [t_type, t_name]})

    return target_names, target_models


def run_weblogic_deploy_and_start(
    admin_url: str,
    username: str,
    password: str,
    rest_version: str,
    app_name: str,
    local_file_path: str,
    targets: str,
    remote_path_hint: str = "",
    auto_start: bool = True,
    timeout_seconds: int = DEFAULT_WEBLOGIC_TIMEOUT_SECONDS,
    deploy_path: str = DEFAULT_WEBLOGIC_DEPLOY_PATH,
    start_path: str = DEFAULT_WEBLOGIC_START_PATH,
    request_body_json: str = "",
    poll_interval_seconds: float = 2.0,
    on_log_callback: Optional[Callable[[dict[str, str]], None]] = None,
    jump_hops: Optional[list[dict[str, Any]]] = None,
) -> WeblogicRedeployResult:
    """
    執行新 AP 首次佈署並啟動完整流程 (SPEC v1.3.0 5.3)：
    1. startEdit
    2. POST /edit/appDeployments (multipart/form-data: model + sourcePath + Prefer: respond-async) -> 輪詢
    3. activate -> 輪詢（若步驟 2 或 3 失敗，best-effort 呼叫 cancelEdit 釋放鎖定）
    4. 若 auto_start == True：檢查運行狀態並呼叫 /domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start
    """
    logs: list[dict[str, str]] = []

    def append_log(message: str, level: str = "info") -> None:
        entry = {
            "time": tw_now_str(),
            "level": level,
            "message": message,
        }
        logs.append(entry)
        if on_log_callback is not None:
            try:
                on_log_callback(entry)
            except Exception:
                pass

    append_log(f"===== 開始新 AP 首次佈署：{app_name} =====", "info")

    clean_app = (app_name or "").strip()
    if not clean_app:
        err_msg = "新 AP 首次佈署必須提供 AP 名稱 (appName)。"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.CONFIG_INVALID,
            error_message=err_msg,
            logs=logs,
        )

    if not os.path.exists(local_file_path) or not os.path.isfile(local_file_path):
        err_msg = f"本機來源佈署檔不存在或不是一般檔案：{local_file_path}"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.LOCAL_FILE_NOT_FOUND,
            error_message=err_msg,
            logs=logs,
        )

    raw_targets = (targets or "").strip()
    if not raw_targets:
        err_msg = f"新 AP ({clean_app}) 首次佈署必須指定部署目標 (targets)，例如 test1 或 PC01。"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.CONFIG_INVALID,
            error_message=err_msg,
            logs=logs,
        )

    http_timeout = float(min(max(timeout_seconds, 10), 60))
    tunnel: Optional[SshJumpTunnel] = None
    edit_started = False

    start_edit_url = _resolve_template_path(
        admin_url, rest_version, "/management/weblogic/{version}/edit/changeManager/startEdit"
    )
    activate_url = _resolve_template_path(
        admin_url, rest_version, "/management/weblogic/{version}/edit/changeManager/activate"
    )
    cancel_edit_url = _resolve_template_path(
        admin_url, rest_version, "/management/weblogic/{version}/edit/changeManager/cancelEdit"
    )
    deploy_url = _resolve_template_path(
        admin_url, rest_version, deploy_path or DEFAULT_WEBLOGIC_DEPLOY_PATH, app_name=clean_app
    )
    start_url = _resolve_template_path(
        admin_url, rest_version, start_path or DEFAULT_WEBLOGIC_START_PATH, app_name=clean_app
    )
    runtime_url = _resolve_template_path(
        admin_url,
        rest_version,
        "/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}?links=none&fields=name,state",
        app_name=clean_app,
    )

    def _best_effort_cancel_edit() -> None:
        if not edit_started:
            return
        append_log(f"執行異常清理：POST {cancel_edit_url}", "info")
        try:
            c_res = _http_call(
                "POST",
                cancel_edit_url,
                username=username,
                password=password,
                body_text="{}",
                timeout=15.0,
                jump_tunnel=tunnel,
            )
            append_log(
                f"cancelEdit 回應：HTTP {c_res['status']} {c_res['reason']}",
                "ok" if c_res["ok"] else "err",
            )
        except Exception as c_exc:
            append_log(f"cancelEdit 釋放鎖定失敗（請視需要至 Console 確認）：{c_exc}", "err")

    try:
        tunnel = _open_jump_tunnel_if_needed(jump_hops, timeout=min(http_timeout, 15.0))
        if tunnel is not None:
            append_log(f"已建立 SSH 跳板通道：{tunnel.hop_chain_label}", "info")

        # 查詢 Servers / Clusters 以組裝正確的 targets identity
        known_servers: set[str] = set()
        known_clusters: set[str] = set()
        try:
            t_info = list_weblogic_targets(
                admin_url=admin_url,
                username=username,
                password=password,
                rest_version=rest_version,
                timeout=min(http_timeout, 15.0),
                jump_tunnel=tunnel,
            )
            known_servers = set(t_info.get("servers") or [])
            known_clusters = set(t_info.get("clusters") or [])
        except Exception:
            pass

        target_names, target_identities = _parse_targets_with_identities(
            raw_targets, known_servers, known_clusters
        )
        if not target_names:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"無法解析有效的部署目標 Target：{raw_targets}",
                status_code=400,
            )

        # 決定上傳檔名：優先取 remotePath 的 basename，確保與日後 SFTP 路徑檔名一致
        if isinstance(remote_path_hint, str) and remote_path_hint.strip():
            upload_filename = posixpath.basename(remote_path_hint.strip())
        else:
            ext = os.path.splitext(local_file_path)[1] or ".ear"
            upload_filename = f"{clean_app}{ext}"

        model_obj: dict[str, Any] = {
            "name": clean_app,
            "targets": target_identities,
        }
        if (request_body_json or "").strip():
            custom_obj = json.loads(request_body_json.strip())
            if isinstance(custom_obj, dict):
                # 允許自訂額外欄位（如 deploymentOptions），但保留 name 與解析後 targets
                merged_model = dict(custom_obj)
                merged_model["name"] = clean_app
                if "targets" not in merged_model or not merged_model["targets"]:
                    merged_model["targets"] = target_identities
                model_obj = merged_model

        model_json_str = json.dumps(model_obj, ensure_ascii=False)

        # Step 1: startEdit
        append_log(f"[1/4] 開啟 WebLogic Edit Session：POST {start_edit_url}", "info")
        se_res = _http_call(
            "POST",
            start_edit_url,
            username=username,
            password=password,
            body_text="{}",
            timeout=http_timeout,
            jump_tunnel=tunnel,
        )
        append_log(f"HTTP {se_res['status']} {se_res['reason']}", "ok" if se_res["ok"] else "err")
        if not se_res["ok"]:
            hint = _hint_by_status(se_res["status"])
            err_code = (
                ErrorCode.WEBLOGIC_AUTH_FAILED
                if se_res["status"] in (401, 403)
                else ErrorCode.WEBLOGIC_DEPLOY_FAILED
            )
            err_msg = hint or f"無法開啟 WebLogic Edit Session（HTTP {se_res['status']} {se_res['reason']}）。"
            append_log(err_msg, "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=err_code,
                error_message=err_msg,
                logs=logs,
            )
        edit_started = True

        # Step 2: POST /edit/appDeployments (multipart)
        append_log(f"[2/4] 上傳並部署新 AP：POST {deploy_url}", "info")
        append_log(f"Model: {model_json_str} | File: {local_file_path} (檔名：{upload_filename})", "dim")
        dep_res = _http_call_multipart(
            "POST",
            deploy_url,
            username=username,
            password=password,
            model_json_str=model_json_str,
            file_path=local_file_path,
            upload_filename=upload_filename,
            timeout=max(http_timeout, 120.0),
            jump_tunnel=tunnel,
            extra_headers={"Prefer": "respond-async"},
        )
        append_log(f"HTTP {dep_res['status']} {dep_res['reason']}", "ok" if dep_res["ok"] else "err")
        if dep_res["text"]:
            append_log(
                json.dumps(dep_res["json"], ensure_ascii=False, indent=2)
                if dep_res["json"] is not None
                else dep_res["text"],
                "dim" if dep_res["ok"] else "err",
            )

        if not dep_res["ok"]:
            hint = _hint_by_status(dep_res["status"])
            if hint:
                append_log(hint, "err")
            _best_effort_cancel_edit()
            err_code = (
                ErrorCode.WEBLOGIC_AUTH_FAILED
                if dep_res["status"] in (401, 403)
                else ErrorCode.WEBLOGIC_DEPLOY_FAILED
            )
            err_msg = hint or f"WebLogic 新 AP 部署請求失敗（HTTP {dep_res['status']} {dep_res['reason']}）。"
            append_log("===== 新 AP 佈署失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=err_code,
                error_message=err_msg,
                logs=logs,
            )

        ok_dep, fail_code, fail_msg = _poll_weblogic_job_until_done(
            first_res=dep_res,
            admin_url=admin_url,
            username=username,
            password=password,
            timeout_seconds=timeout_seconds,
            http_timeout=http_timeout,
            poll_interval_seconds=poll_interval_seconds,
            jump_tunnel=tunnel,
            append_log=append_log,
            fail_error_code=ErrorCode.WEBLOGIC_DEPLOY_FAILED,
            step_label="新 AP 部署",
        )
        if not ok_dep:
            _best_effort_cancel_edit()
            append_log("===== 新 AP 佈署失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=fail_code or ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                error_message=fail_msg or "WebLogic 新 AP 部署失敗。",
                logs=logs,
            )

        # Step 3: activate
        append_log(f"[3/4] 啟用變更 (Activate)：POST {activate_url}", "info")
        act_res = _http_call(
            "POST",
            activate_url,
            username=username,
            password=password,
            body_text="{}",
            timeout=http_timeout,
            jump_tunnel=tunnel,
            extra_headers={"Prefer": "respond-async"},
        )
        append_log(f"HTTP {act_res['status']} {act_res['reason']}", "ok" if act_res["ok"] else "err")
        if act_res["text"]:
            append_log(
                json.dumps(act_res["json"], ensure_ascii=False, indent=2)
                if act_res["json"] is not None
                else act_res["text"],
                "dim" if act_res["ok"] else "err",
            )
        if not act_res["ok"]:
            _best_effort_cancel_edit()
            err_msg = f"WebLogic Activate 變更失敗（HTTP {act_res['status']} {act_res['reason']}）。"
            append_log(err_msg, "err")
            append_log("===== 新 AP 佈署失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                error_message=err_msg,
                logs=logs,
            )

        ok_act, fail_code_act, fail_msg_act = _poll_weblogic_job_until_done(
            first_res=act_res,
            admin_url=admin_url,
            username=username,
            password=password,
            timeout_seconds=timeout_seconds,
            http_timeout=http_timeout,
            poll_interval_seconds=poll_interval_seconds,
            jump_tunnel=tunnel,
            append_log=append_log,
            fail_error_code=ErrorCode.WEBLOGIC_DEPLOY_FAILED,
            step_label="Activate",
        )
        if not ok_act:
            _best_effort_cancel_edit()
            append_log("===== 新 AP 佈署失敗 =====", "err")
            return WeblogicRedeployResult(
                succeeded=False,
                status="FAILED",
                error_code=fail_code_act or ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                error_message=fail_msg_act or "WebLogic Activate 變更失敗。",
                logs=logs,
            )
        edit_started = False

        # Step 4: 檢查狀態並啟動新 AP
        if auto_start:
            already_active = False
            try:
                rt_res = _http_call(
                    "GET",
                    runtime_url,
                    username=username,
                    password=password,
                    timeout=min(http_timeout, 15.0),
                    jump_tunnel=tunnel,
                )
                if rt_res["ok"] and isinstance(rt_res["json"], dict):
                    cur_state = str(rt_res["json"].get("state") or "")
                    if "ACTIVE" in cur_state.upper():
                        already_active = True
                        append_log(f"[4/4] AP 目前已處於 {cur_state} 狀態，無需重複啟動。", "ok")
            except Exception:
                already_active = False

            if not already_active:
                start_body = json.dumps({"targets": target_names}, ensure_ascii=False)
                append_log(f"[4/4] 啟動新 AP：POST {start_url}", "info")
                append_log(f"Body: {start_body}", "dim")
                st_res = _http_call(
                    "POST",
                    start_url,
                    username=username,
                    password=password,
                    body_text=start_body,
                    timeout=http_timeout,
                    jump_tunnel=tunnel,
                    extra_headers={"Prefer": "respond-async"},
                )
                append_log(f"HTTP {st_res['status']} {st_res['reason']}", "ok" if st_res["ok"] else "err")
                if st_res["text"]:
                    append_log(
                        json.dumps(st_res["json"], ensure_ascii=False, indent=2)
                        if st_res["json"] is not None
                        else st_res["text"],
                        "dim" if st_res["ok"] else "err",
                    )

                if not st_res["ok"]:
                    err_msg = f"新 AP 已部署並啟用，但啟動 AP 失敗（HTTP {st_res['status']} {st_res['reason']}）。"
                    append_log(err_msg, "err")
                    append_log("===== 新 AP 啟動失敗 =====", "err")
                    return WeblogicRedeployResult(
                        succeeded=False,
                        status="FAILED",
                        error_code=ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                        error_message=err_msg,
                        logs=logs,
                    )

                ok_st, fail_code_st, fail_msg_st = _poll_weblogic_job_until_done(
                    first_res=st_res,
                    admin_url=admin_url,
                    username=username,
                    password=password,
                    timeout_seconds=timeout_seconds,
                    http_timeout=http_timeout,
                    poll_interval_seconds=poll_interval_seconds,
                    jump_tunnel=tunnel,
                    append_log=append_log,
                    fail_error_code=ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                    step_label="啟動 AP",
                )
                if not ok_st:
                    append_log("===== 新 AP 啟動失敗 =====", "err")
                    return WeblogicRedeployResult(
                        succeeded=False,
                        status="FAILED",
                        error_code=fail_code_st or ErrorCode.WEBLOGIC_DEPLOY_FAILED,
                        error_message=fail_msg_st or "啟動新 AP 失敗。",
                        logs=logs,
                    )
        else:
            append_log("[4/4] 已略過自動啟動 AP（autoStartOnDeploy = false）。", "info")

        append_log("===== 新 AP 首次佈署並啟動完成 =====", "ok")
        return WeblogicRedeployResult(
            succeeded=True,
            status="SUCCEEDED",
            logs=logs,
        )
    except AppError as app_err:
        _best_effort_cancel_edit()
        append_log(app_err.message, "err")
        append_log("===== 新 AP 佈署失敗 =====", "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=app_err.code,
            error_message=app_err.message,
            logs=logs,
        )
    except socket.timeout:
        _best_effort_cancel_edit()
        err_msg = "連線至 WebLogic Admin Server 逾時。"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.WEBLOGIC_TIMEOUT,
            error_message=err_msg,
            logs=logs,
        )
    except Exception as exc:
        _best_effort_cancel_edit()
        err_msg = f"WebLogic 新 AP 佈署過程發生錯誤：{exc}"
        append_log(err_msg, "err")
        return WeblogicRedeployResult(
            succeeded=False,
            status="FAILED",
            error_code=ErrorCode.WEBLOGIC_CONNECTION_FAILED,
            error_message=err_msg,
            logs=logs,
        )
    finally:
        if tunnel is not None:
            tunnel.close()
