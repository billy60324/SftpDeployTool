"""測試共用 Fixture：提供真實 TCP + Paramiko SSH/SFTP 本地測試伺服器、SSH 跳板機測試伺服器與 WebLogic REST 模擬伺服器。"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import socket
import stat
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import paramiko
import pytest


class _LocalSFTPHandle(paramiko.SFTPHandle):
    def __init__(
        self,
        flags: int,
        real_path: Path,
        virtual_path: str,
        on_write_hook: Optional[Callable[[str, bytes], Optional[int]]] = None,
    ) -> None:
        super().__init__(flags)
        self.real_path = real_path
        self.virtual_path = virtual_path
        self._on_write_hook = on_write_hook
        self._fp = open(real_path, "wb")

    def write(self, offset: int, data: bytes) -> int:
        if self._on_write_hook is not None:
            hook_res = self._on_write_hook(self.virtual_path, data)
            if hook_res is not None:
                return hook_res
        try:
            self._fp.seek(offset)
            self._fp.write(data)
            self._fp.flush()
            return paramiko.SFTP_OK
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno or errno.EIO)

    def close(self) -> int:
        try:
            self._fp.close()
        except Exception:
            pass
        return super().close()

    def stat(self) -> paramiko.SFTPAttributes:
        return paramiko.SFTPAttributes.from_stat(os.stat(self.real_path))


class _LocalSFTPServerInterface(paramiko.SFTPServerInterface):
    def __init__(self, server: "_TestSSHServer", *args, **kwargs) -> None:
        super().__init__(server, *args, **kwargs)
        self.ssh_server = server

    def _map_path(self, sftp_path: str) -> Path:
        norm = sftp_path.lstrip("/")
        if not norm:
            return self.ssh_server.root_dir
        return self.ssh_server.root_dir / Path(*norm.split("/"))

    def stat(self, path: str) -> paramiko.SFTPAttributes | int:
        if path in self.ssh_server.permission_denied_paths:
            return paramiko.SFTP_PERMISSION_DENIED
        real = self._map_path(path)
        if not real.exists():
            return paramiko.SFTP_NO_SUCH_FILE
        st = os.stat(real)
        return paramiko.SFTPAttributes.from_stat(st)

    def lstat(self, path: str) -> paramiko.SFTPAttributes | int:
        return self.stat(path)

    def open(self, path: str, flags: int, attr: paramiko.SFTPAttributes) -> paramiko.SFTPHandle | int:
        if path in self.ssh_server.permission_denied_paths:
            return paramiko.SFTP_PERMISSION_DENIED
        if path in self.ssh_server.fail_open_paths:
            return paramiko.SFTP_FAILURE

        real = self._map_path(path)
        if not real.parent.exists():
            return paramiko.SFTP_NO_SUCH_FILE
        if real.exists() and real.is_dir():
            return paramiko.SFTP_FAILURE

        try:
            return _LocalSFTPHandle(
                flags=flags,
                real_path=real,
                virtual_path=path,
                on_write_hook=self.ssh_server.on_write_hook,
            )
        except PermissionError:
            return paramiko.SFTP_PERMISSION_DENIED
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno or errno.EIO)


class _TestSSHServer(paramiko.ServerInterface):
    def __init__(
        self,
        root_dir: Path,
        valid_user: str,
        valid_password: str,
        permission_denied_paths: set[str],
        fail_open_paths: set[str],
        on_write_hook: Optional[Callable[[str, bytes], Optional[int]]],
    ) -> None:
        self.root_dir = root_dir
        self.valid_user = valid_user
        self.valid_password = valid_password
        self.permission_denied_paths = permission_denied_paths
        self.fail_open_paths = fail_open_paths
        self.on_write_hook = on_write_hook

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def get_allowed_auths(self, username: str) -> str:
        return "password"

    def check_auth_password(self, username: str, password: str) -> int:
        if username == self.valid_user and password == self.valid_password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED


class EmbeddedSftpTestServer:
    """本機 TCP 真實 SSH/SFTP 測試伺服器，供 AC-01 ~ AC-28 自動化測試使用。"""

    def __init__(self, root_dir: Path, username: str = "deploy", password: str = "test-pass-123") -> None:
        self.root_dir = root_dir
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.username = username
        self.password = password
        self.host = "127.0.0.1"
        self.host_key = paramiko.RSAKey.generate(2048)

        self.permission_denied_paths: set[str] = set()
        self.fail_open_paths: set[str] = set()
        self.on_write_hook: Optional[Callable[[str, bytes], Optional[int]]] = None
        self.Executed_commands: list[str] = []

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, 0))
        self._sock.listen(16)
        self.port: int = self._sock.getsockname()[1]

        self._running = True
        self._active_transports: list[paramiko.Transport] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while self._running:
            try:
                client_sock, _ = self._sock.accept()
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(client_sock,), daemon=True)
            t.start()

    def _handle_client(self, client_sock: socket.socket) -> None:
        transport = paramiko.Transport(client_sock)
        transport.add_server_key(self.host_key)
        transport.set_subsystem_handler("sftp", paramiko.SFTPServer, _LocalSFTPServerInterface)
        server_iface = _TestSSHServer(
            root_dir=self.root_dir,
            valid_user=self.username,
            valid_password=self.password,
            permission_denied_paths=self.permission_denied_paths,
            fail_open_paths=self.fail_open_paths,
            on_write_hook=self.on_write_hook,
        )
        self._active_transports.append(transport)
        try:
            transport.start_server(server=server_iface)
            while transport.is_active() and self._running:
                import time

                time.sleep(0.05)
        except Exception:
            pass
        finally:
            try:
                transport.close()
            except Exception:
                pass

    def drop_all_active_connections(self) -> None:
        for tr in list(self._active_transports):
            try:
                tr.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except Exception:
            pass
        self.drop_all_active_connections()

    def remote_file_path(self, remote_path: str) -> Path:
        norm = remote_path.lstrip("/")
        return self.root_dir / Path(*norm.split("/"))


@pytest.fixture
def sftp_server(tmp_path: Path):
    remote_root = tmp_path / "remote_linux_root"
    srv = EmbeddedSftpTestServer(remote_root)
    yield srv
    srv.stop()


class _JumpSSHServer(paramiko.ServerInterface):
    def __init__(
        self,
        valid_user: str,
        valid_password: str,
        allow_tcp_forwarding: bool = True,
        on_forward: Optional[Callable[[tuple[str, int]], None]] = None,
    ) -> None:
        self.valid_user = valid_user
        self.valid_password = valid_password
        self.allow_tcp_forwarding = allow_tcp_forwarding
        self.on_forward = on_forward
        self.pending_forwards: dict[int, socket.socket] = {}

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind in ("session", "direct-tcpip"):
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def get_allowed_auths(self, username: str) -> str:
        return "password"

    def check_auth_password(self, username: str, password: str) -> int:
        if username == self.valid_user and password == self.valid_password:
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_direct_tcpip_request(
        self,
        chanid: int,
        origin: tuple[str, int],
        destination: tuple[str, int],
    ) -> int:
        if not self.allow_tcp_forwarding:
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        try:
            upstream = socket.create_connection((destination[0], int(destination[1])), timeout=5.0)
        except OSError:
            return paramiko.OPEN_FAILED_CONNECT_FAILED
        self.pending_forwards[chanid] = upstream
        if self.on_forward is not None:
            self.on_forward((destination[0], int(destination[1])))
        return paramiko.OPEN_SUCCEEDED


class EmbeddedJumpHostTestServer:
    """本機真實 Paramiko SSH Jump Host (Bastion) 測試伺服器，支援 direct-tcpip TCP 轉發。"""

    def __init__(
        self,
        username: str = "jumpuser",
        password: str = "jumppass123",
        allow_tcp_forwarding: bool = True,
    ) -> None:
        self.username = username
        self.password = password
        self.allow_tcp_forwarding = allow_tcp_forwarding
        self.host = "127.0.0.1"
        self.host_key = paramiko.RSAKey.generate(2048)
        self.forwarded_destinations: list[tuple[str, int]] = []

        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, 0))
        self._sock.listen(16)
        self.port: int = self._sock.getsockname()[1]

        self._running = True
        self._active_transports: list[paramiko.Transport] = []
        self._open_sockets: list[socket.socket] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while self._running:
            try:
                client_sock, _ = self._sock.accept()
            except OSError:
                break
            t = threading.Thread(target=self._handle_client, args=(client_sock,), daemon=True)
            t.start()

    @staticmethod
    def _relay(src: Any, dst: Any) -> None:
        try:
            while True:
                data = src.recv(32768)
                if not data:
                    break
                dst.sendall(data)
        except Exception:
            pass
        finally:
            try:
                dst.shutdown(socket.SHUT_WR)
            except Exception:
                pass

    def _handle_client(self, client_sock: socket.socket) -> None:
        transport = paramiko.Transport(client_sock)
        transport.add_server_key(self.host_key)
        server_iface = _JumpSSHServer(
            valid_user=self.username,
            valid_password=self.password,
            allow_tcp_forwarding=self.allow_tcp_forwarding,
            on_forward=lambda dest: self.forwarded_destinations.append(dest),
        )
        self._active_transports.append(transport)
        try:
            transport.start_server(server=server_iface)
            while transport.is_active() and self._running:
                chan = transport.accept(timeout=0.1)
                if chan is None:
                    continue
                upstream = server_iface.pending_forwards.pop(chan.chanid, None)
                if upstream is None:
                    chan.close()
                    continue
                self._open_sockets.append(upstream)
                t1 = threading.Thread(target=self._relay, args=(chan, upstream), daemon=True)
                t2 = threading.Thread(target=self._relay, args=(upstream, chan), daemon=True)
                t1.start()
                t2.start()
        except Exception:
            pass
        finally:
            for s in server_iface.pending_forwards.values():
                try:
                    s.close()
                except Exception:
                    pass
            try:
                transport.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._running = False
        try:
            self._sock.close()
        except Exception:
            pass
        for s in list(self._open_sockets):
            try:
                s.close()
            except Exception:
                pass
        for tr in list(self._active_transports):
            try:
                tr.close()
            except Exception:
                pass


@pytest.fixture
def jump_server():
    srv = EmbeddedJumpHostTestServer()
    yield srv
    srv.stop()


class MockWeblogicHttpServer:
    """
    本地 WebLogic Management RESTful API (12.2.1.3.0) 模擬伺服器，
    支援 domainRuntime、domainConfig/servers|clusters|appDeployments、startEdit/activate/cancelEdit、
    multipart 部署/重啟、start 與 job 進度輪詢。
    """

    def __init__(
        self,
        username: str = "system",
        password: str = "iamtesting123",
        servers: Optional[list[str]] = None,
        clusters: Optional[list[str]] = None,
    ) -> None:
        self.username = username
        self.password = password
        self.expected_auth = "Basic " + base64.b64encode(
            f"{username}:{password}".encode("utf-8")
        ).decode("ascii")

        self.servers: list[str] = servers or ["AdminServer", "test1", "test2", "test3", "test4", "test5", "PC01"]
        self.clusters: list[str] = clusters or ["Cluster_Prod"]
        self.deployed_apps: dict[str, dict[str, Any]] = {}
        self.pending_app: Optional[dict[str, Any]] = None
        self.edit_locked = False
        self.force_deploy_fail = False
        self.force_activate_fail = False
        self.force_redeploy_fail = False
        self.force_start_fail = False

        self.start_edit_calls = 0
        self.activate_calls = 0
        self.cancel_edit_calls = 0
        self.deploy_calls: list[dict[str, Any]] = []
        self.redeploy_calls: list[dict[str, Any]] = []
        self.start_calls: list[dict[str, Any]] = []
        self._job_poll_counts: dict[str, int] = {}

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def _send_json(self, status: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _check_auth(self) -> bool:
                if self.headers.get("Authorization") != parent.expected_auth:
                    self._send_json(401, {"error": "Unauthorized"})
                    return False
                return True

            def _parse_multipart(self, raw_bytes: bytes, content_type: str) -> dict[str, Any]:
                m = re.search(r"boundary=([^\s;]+)", content_type)
                if not m:
                    return {}
                boundary = m.group(1).strip('"').encode("ascii")
                delimiter = b"--" + boundary
                parts = raw_bytes.split(delimiter)
                parsed: dict[str, Any] = {}
                for part in parts[1:]:
                    if part.startswith(b"--"):
                        continue
                    part = part.lstrip(b"\r\n")
                    if b"\r\n\r\n" not in part:
                        continue
                    hdr_bytes, body_bytes = part.split(b"\r\n\r\n", 1)
                    if body_bytes.endswith(b"\r\n"):
                        body_bytes = body_bytes[:-2]
                    hdr_text = hdr_bytes.decode("utf-8", errors="replace")
                    name_m = re.search(r'name="([^"]+)"', hdr_text)
                    fn_m = re.search(r'filename="([^"]+)"', hdr_text)
                    field_name = name_m.group(1) if name_m else ""
                    if field_name == "model":
                        parsed["model"] = json.loads(body_bytes.decode("utf-8"))
                    elif field_name == "sourcePath":
                        parsed["filename"] = fn_m.group(1) if fn_m else ""
                        parsed["fileBytes"] = body_bytes
                return parsed

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                path = urlsplit(self.path).path

                if path.endswith("/domainRuntime"):
                    self._send_json(200, {"name": "TestDomain"})
                    return
                if path.endswith("/domainConfig/servers"):
                    self._send_json(200, {"items": [{"name": s} for s in parent.servers]})
                    return
                if path.endswith("/domainConfig/clusters"):
                    self._send_json(200, {"items": [{"name": c} for c in parent.clusters]})
                    return
                if "/domainConfig/appDeployments/" in path:
                    app_name = unquote(path.rsplit("/", 1)[-1])
                    app_info = parent.deployed_apps.get(app_name)
                    if not app_info:
                        self._send_json(404, {"detail": f"App {app_name} not found"})
                        return
                    self._send_json(
                        200,
                        {
                            "name": app_name,
                            "targets": app_info.get("targets", []),
                            "sourcePath": app_info.get("sourcePath", ""),
                        },
                    )
                    return
                if "/domainRuntime/deploymentManager/appDeploymentRuntimes/" in path:
                    app_name = unquote(path.rsplit("/", 1)[-1])
                    app_info = parent.deployed_apps.get(app_name)
                    if not app_info:
                        self._send_json(404, {"detail": f"Runtime {app_name} not found"})
                        return
                    self._send_json(200, {"name": app_name, "state": app_info.get("state", "STATE_PREPARED")})
                    return
                if "/deploymentProgressObjects/" in path:
                    job_key = path.rsplit("/", 1)[-1]
                    cnt = parent._job_poll_counts.get(job_key, 0) + 1
                    parent._job_poll_counts[job_key] = cnt
                    if cnt < 2:
                        self._send_json(200, {"state": "STATE_RUNNING", "progress": "processing"})
                    else:
                        self._send_json(200, {"state": "STATE_COMPLETED", "progress": "success"})
                    return

                self._send_json(404, {"error": f"Unknown GET path {path}"})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                path = urlsplit(self.path).path
                length = int(self.headers.get("Content-Length", "0"))
                raw_bytes = self.rfile.read(length) if length > 0 else b""
                content_type = self.headers.get("Content-Type", "")

                if path.endswith("/edit/changeManager/startEdit"):
                    parent.start_edit_calls += 1
                    parent.edit_locked = True
                    self._send_json(200, {})
                    return

                if path.endswith("/edit/changeManager/cancelEdit"):
                    parent.cancel_edit_calls += 1
                    parent.edit_locked = False
                    parent.pending_app = None
                    self._send_json(200, {})
                    return

                if path.endswith("/edit/changeManager/activate"):
                    parent.activate_calls += 1
                    if parent.force_activate_fail:
                        self._send_json(500, {"detail": "Forced activate failure"})
                        return
                    if parent.pending_app is not None:
                        app_name = parent.pending_app["name"]
                        parent.deployed_apps[app_name] = {
                            "targets": parent.pending_app.get("targets", []),
                            "sourcePath": parent.pending_app.get("filename", ""),
                            "state": "STATE_PREPARED",
                        }
                        parent.pending_app = None
                    parent.edit_locked = False
                    self._send_json(200, {"state": "STATE_COMPLETED", "progress": "success"})
                    return

                if path.endswith("/edit/appDeployments"):
                    mp = self._parse_multipart(raw_bytes, content_type)
                    parent.deploy_calls.append(mp)
                    if parent.force_deploy_fail:
                        self._send_json(500, {"detail": "Forced deploy failure"})
                        return
                    model = mp.get("model") or {}
                    parent.pending_app = {
                        "name": model.get("name", ""),
                        "targets": model.get("targets", []),
                        "filename": mp.get("filename", ""),
                    }
                    self._send_json(
                        202,
                        {
                            "state": "STATE_INITIALIZED",
                            "links": [
                                {
                                    "rel": "job",
                                    "href": "/management/weblogic/12.2.1.3.0/deploymentProgressObjects/job-deploy-1",
                                }
                            ],
                        },
                    )
                    return

                if path.endswith("/redeploy"):
                    app_name = unquote(path.split("/")[-2])
                    if "multipart/form-data" in content_type.lower():
                        mp = self._parse_multipart(raw_bytes, content_type)
                        parent.redeploy_calls.append({"path": path, "appName": app_name, "multipart": mp})
                    else:
                        body_obj = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
                        parent.redeploy_calls.append({"path": path, "appName": app_name, "body": body_obj})
                    if parent.force_redeploy_fail:
                        self._send_json(500, {"detail": "Forced redeploy failure"})
                        return
                    self._send_json(
                        202,
                        {
                            "state": "STATE_INITIALIZED",
                            "links": [
                                {
                                    "rel": "job",
                                    "href": "/management/weblogic/12.2.1.3.0/deploymentProgressObjects/job-redeploy-1",
                                }
                            ],
                        },
                    )
                    return

                if path.endswith("/start") and "/appDeploymentRuntimes/" in path:
                    app_name = unquote(path.split("/")[-2])
                    body_obj = json.loads(raw_bytes.decode("utf-8")) if raw_bytes else {}
                    parent.start_calls.append({"path": path, "appName": app_name, "body": body_obj})
                    if parent.force_start_fail:
                        self._send_json(500, {"detail": "Forced start failure"})
                        return
                    if app_name in parent.deployed_apps:
                        parent.deployed_apps[app_name]["state"] = "STATE_ACTIVE"
                    self._send_json(
                        202,
                        {
                            "state": "STATE_INITIALIZED",
                            "links": [
                                {
                                    "rel": "job",
                                    "href": "/management/weblogic/12.2.1.3.0/deploymentProgressObjects/job-start-1",
                                }
                            ],
                        },
                    )
                    return

                self._send_json(404, {"error": f"Unknown POST path {path}"})

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = "127.0.0.1"
        self.port: int = self._httpd.server_port
        self.admin_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        try:
            self._httpd.shutdown()
            self._httpd.server_close()
        except Exception:
            pass


@pytest.fixture
def mock_weblogic_server():
    srv = MockWeblogicHttpServer()
    yield srv
    srv.stop()
