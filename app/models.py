"""定義設定檔模型、驗證規則、向下相容轉換與 API Request/Response 結構 (SPEC v1.3.0)。"""

from __future__ import annotations

import base64
import json
import re
import uuid
from typing import Any, Optional

from app.errors import AppError, ErrorCode

SUPPORTED_SCHEMA_VERSION = 1
CURRENT_SCHEMA_VERSION = 4
SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3, 4}

DEFAULT_WEBLOGIC_REST_VERSION = "12.2.1.3.0"
DEFAULT_WEBLOGIC_REDEPLOY_PATH = "/management/weblogic/{version}/edit/appDeployments/{app}/redeploy"
DEFAULT_WEBLOGIC_DEPLOY_PATH = "/management/weblogic/{version}/edit/appDeployments"
DEFAULT_WEBLOGIC_START_PATH = "/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start"
DEFAULT_WEBLOGIC_TIMEOUT_SECONDS = 300
MAX_JUMP_HOPS = 5

_DRIVE_ABS_RE = re.compile(r"^[a-zA-Z]:[\\/](?:[^\\/]+[\\/])*[^\\/]+$")
_UNC_ABS_RE = re.compile(r"^\\\\[^\\/?*\"<>|]+\\[^\\/?*\"<>|]+(?:\\[^\\/?*\"<>|]+)+$")
_LEADING_BRACKET_AP_RE = re.compile(r"^(?:\(|\[)\s*([^)\]\s]+)\s*(?:\)|\])")
_TRAILING_DIGIT_SUFFIX_RE = re.compile(r"[_-]([A-Za-z0-9]*\d[A-Za-z0-9]*)$")


class ProfileMode:
    STANDARD = "standard"
    WEBLOGIC = "weblogic"
    ALL = {STANDARD, WEBLOGIC}


class WeblogicUploadMode:
    AUTO = "auto"
    REST_ONLY = "rest_only"
    ALL = {AUTO, REST_ONLY}


class WeblogicDeployAction:
    AUTO = "auto"
    REDEPLOY = "redeploy"
    DEPLOY = "deploy"
    ALL = {AUTO, REDEPLOY, DEPLOY}


def is_strict_int(val: Any) -> bool:
    """檢查是否為純整數（排除 Python 中 isinstance(True, int) 為 True 的情況）。"""
    return isinstance(val, int) and not isinstance(val, bool)


def default_server_weblogic_config() -> dict[str, Any]:
    """回傳預設空白的 Server WebLogic 設定結構（供舊版向下相容與預設初始化使用）。"""
    return {
        "adminUrl": "",
        "username": "",
        "passwordBase64": "",
        "restVersion": DEFAULT_WEBLOGIC_REST_VERSION,
    }


def default_server_jump_host_config() -> dict[str, Any]:
    """回傳預設直連（未啟用跳板機）的 jumpHost 設定結構（供舊版向下相容與預設初始化使用）。"""
    return {
        "enabled": False,
        "jumpServerId": "",
        "tunnelWeblogic": False,
    }


def default_profile_weblogic_redeploy_config() -> dict[str, Any]:
    """回傳預設未啟用的舊版 WebLogic Redeploy 結構（供邊界向下相容使用）。"""
    return {
        "enabled": False,
        "appName": "",
        "targets": "",
        "timeoutSeconds": DEFAULT_WEBLOGIC_TIMEOUT_SECONDS,
        "redeployPath": DEFAULT_WEBLOGIC_REDEPLOY_PATH,
        "requestBodyJson": "",
    }


def is_server_weblogic_configured(wl: Optional[dict[str, Any]]) -> bool:
    """檢查該 Server 的 WebLogic 連線設定是否已完整配置（URL、帳號、密碼皆存在）。"""
    if not isinstance(wl, dict):
        return False
    return bool(
        str(wl.get("adminUrl") or "").strip()
        and str(wl.get("username") or "").strip()
        and str(wl.get("passwordBase64") or "").strip()
    )


def is_profile_using_weblogic_redeploy(profile: dict[str, Any]) -> bool:
    """判斷單筆 Profile 是否啟用了自動 WebLogic Redeploy（涵蓋 weblogic 模式與舊版邊界相容模式）。"""
    mode = profile.get("mode", ProfileMode.STANDARD)
    if mode == ProfileMode.WEBLOGIC:
        wl = profile.get("weblogic")
        return bool(isinstance(wl, dict) and wl.get("redeployEnabled") is True)
    legacy_wl = profile.get("legacyWeblogicRedeploy")
    return bool(isinstance(legacy_wl, dict) and legacy_wl.get("enabled") is True)


def encode_password_base64(password: str) -> str:
    """
    將原始密碼轉為 UTF-8 Base64 字串。
    - 不自動去除前後空白。
    - 不支援空密碼。
    """
    if not isinstance(password, str) or len(password) == 0:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "密碼不得為空字串或未提供。",
            status_code=400,
        )
    raw_bytes = password.encode("utf-8")
    return base64.b64encode(raw_bytes).decode("ascii")


def decode_password_base64(password_b64: Any) -> str:
    """
    驗證並解碼 passwordBase64 為 UTF-8 原始密碼。
    - Base64 無法解碼或解碼後非有效 UTF-8 或為空字串時，視為設定錯誤。
    """
    if not isinstance(password_b64, str) or not password_b64.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "passwordBase64 必須為非空白的有效 Base64 字串。",
            status_code=400,
        )
    try:
        padded = password_b64.strip()
        if len(padded) % 4 != 0:
            raise ValueError("Invalid base64 length")
        decoded_bytes = base64.b64decode(padded, validate=True)
        if base64.b64encode(decoded_bytes).decode("ascii") != padded:
            raise ValueError("Non-canonical base64")
        password = decoded_bytes.decode("utf-8")
    except Exception:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "passwordBase64 無法解碼或不是有效的 UTF-8 編碼內容。",
            status_code=400,
        ) from None

    if len(password) == 0:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "不支援空密碼登入。",
            status_code=400,
        )
    return password


def validate_host(host: Any) -> str:
    """驗證 Server Hostname 或 IP，不含協定、Port、路徑。"""
    if not isinstance(host, str) or not host.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "Server host 為必填且不得為空白。",
            status_code=400,
        )
    h = host.strip()
    if "://" in h or "/" in h or "\\" in h or ":" in h or any(c.isspace() for c in h):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "Server host 僅可填寫 Hostname 或 IPv4 位址，不得包含協定、Port、斜線或空白。",
            status_code=400,
        )
    return h


def validate_port(port: Any, field_name: str = "port") -> int:
    """驗證 Port 範圍 1–65535。"""
    if not is_strict_int(port) or port < 1 or port > 65535:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"{field_name} 必須為 1 到 65535 之間的整數。",
            status_code=400,
        )
    return port


def validate_admin_url(url: Any) -> str:
    """驗證 WebLogic Admin Server URL，須以 http:// 或 https:// 開頭並移除結尾斜線。"""
    if url is None:
        return ""
    if not isinstance(url, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "WebLogic Admin Server URL 必須為字串。",
            status_code=400,
        )
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        return ""
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"WebLogic Admin Server URL 必須以 http:// 或 https:// 開頭：{url}",
            status_code=400,
        )
    if any(c.isspace() for c in cleaned):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "WebLogic Admin Server URL 不得包含空白字元。",
            status_code=400,
        )
    return cleaned


def validate_server_weblogic_record(raw_wl: Any, srv_id: str = "") -> dict[str, Any]:
    """
    驗證並正規化單筆 Server 的 weblogic 設定區塊。
    若為 None 或未提供，自動補齊預設空結構（向下相容 v1.0.0）。
    """
    if raw_wl is None:
        return default_server_weblogic_config()
    if not isinstance(raw_wl, dict):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 weblogic 欄位必須為 JSON 物件。",
            status_code=400,
        )

    admin_url = validate_admin_url(raw_wl.get("adminUrl", ""))
    username_raw = raw_wl.get("username", "")
    if not isinstance(username_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 weblogic.username 必須為字串。",
            status_code=400,
        )
    username = username_raw.strip()

    rest_ver_raw = raw_wl.get("restVersion", DEFAULT_WEBLOGIC_REST_VERSION)
    if not isinstance(rest_ver_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 weblogic.restVersion 必須為字串。",
            status_code=400,
        )
    rest_version = rest_ver_raw.strip() or DEFAULT_WEBLOGIC_REST_VERSION

    pw_b64_raw = raw_wl.get("passwordBase64", "")
    if not isinstance(pw_b64_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 weblogic.passwordBase64 必須為字串。",
            status_code=400,
        )
    pw_b64 = pw_b64_raw.strip()

    if admin_url:
        if not username:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"Server ({srv_id}) 已填寫 WebLogic Admin Server URL 時，WebLogic 帳號為必填。",
                status_code=400,
            )
        if not pw_b64:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"Server ({srv_id}) 已填寫 WebLogic Admin Server URL 時，WebLogic 密碼為必填。",
                status_code=400,
            )
        decode_password_base64(pw_b64)
    else:
        if pw_b64:
            decode_password_base64(pw_b64)

    return {
        "adminUrl": admin_url,
        "username": username,
        "passwordBase64": pw_b64,
        "restVersion": rest_version,
    }


def validate_server_jump_host_record(raw_jh: Any, srv_id: str = "") -> dict[str, Any]:
    """
    驗證並正規化單筆 Server 的 jumpHost 設定區塊 (SPEC v1.3.0 3.2)。
    若為 None 或未提供，自動補齊預設直連結構（向下相容 v1.0.0 ~ v1.2.0）。
    """
    if raw_jh is None:
        return default_server_jump_host_config()
    if not isinstance(raw_jh, dict):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 jumpHost 欄位必須為 JSON 物件。",
            status_code=400,
        )

    enabled = raw_jh.get("enabled", False)
    if not isinstance(enabled, bool):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 jumpHost.enabled 必須為布林值。",
            status_code=400,
        )

    jump_srv_raw = raw_jh.get("jumpServerId", "")
    if jump_srv_raw is None:
        jump_srv_raw = ""
    if not isinstance(jump_srv_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 jumpHost.jumpServerId 必須為字串。",
            status_code=400,
        )
    jump_server_id = jump_srv_raw.strip()

    tunnel_wl = raw_jh.get("tunnelWeblogic", False)
    if not isinstance(tunnel_wl, bool):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"Server ({srv_id}) 的 jumpHost.tunnelWeblogic 必須為布林值。",
            status_code=400,
        )

    if enabled:
        if not jump_server_id:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"Server ({srv_id}) 已啟用跳板機連線，請指定跳板機 Server (jumpServerId)。",
                status_code=400,
            )
        if jump_server_id == srv_id:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"Server ({srv_id}) 不可將自己設定為跳板機。",
                status_code=400,
            )
    else:
        jump_server_id = ""
        tunnel_wl = False

    return {
        "enabled": enabled,
        "jumpServerId": jump_server_id,
        "tunnelWeblogic": tunnel_wl,
    }


def validate_servers_jump_host_references(servers: list[dict[str, Any]]) -> None:
    """
    驗證整個 Server 清單中所有 jumpHost 引用關係 (SPEC v1.3.0 3.2)：
    - 引用的 jumpServerId 必須存在於清單中。
    - 不可自我引用或形成循環引用（例如 A -> B -> A）。
    - 跳板鏈最大深度不得超過 MAX_JUMP_HOPS。
    """
    srv_map: dict[str, dict[str, Any]] = {s["id"]: s for s in servers}

    for srv in servers:
        jh = srv.get("jumpHost") or default_server_jump_host_config()
        if not jh.get("enabled"):
            continue

        cur_id = srv["id"]
        next_id = jh.get("jumpServerId", "")
        if next_id not in srv_map:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"Server ({srv['name']}) 引用的跳板機 Server 不存在：{next_id}",
                status_code=400,
            )

        visited: list[str] = [cur_id]
        hop_count = 0
        walk_id: Optional[str] = next_id
        while walk_id:
            if walk_id in visited:
                chain_str = " → ".join(
                    f"{srv_map[sid]['name']} ({sid})" if sid in srv_map else sid
                    for sid in visited + [walk_id]
                )
                raise AppError(
                    ErrorCode.CONFIG_INVALID,
                    f"跳板機設定不可形成自我或循環引用：{chain_str}",
                    status_code=400,
                )
            visited.append(walk_id)
            hop_count += 1
            if hop_count > MAX_JUMP_HOPS:
                raise AppError(
                    ErrorCode.CONFIG_INVALID,
                    f"Server ({srv['name']}) 的跳板機串接層數超過上限（最多 {MAX_JUMP_HOPS} 層）。",
                    status_code=400,
                )
            hop_srv = srv_map.get(walk_id)
            if hop_srv is None:
                raise AppError(
                    ErrorCode.CONFIG_INVALID,
                    f"跳板機鏈中的 Server 不存在：{walk_id}",
                    status_code=400,
                )
            hop_jh = hop_srv.get("jumpHost") or default_server_jump_host_config()
            if hop_jh.get("enabled"):
                walk_id = hop_jh.get("jumpServerId") or ""
            else:
                walk_id = None


def validate_profile_weblogic_redeploy_record(
    raw_wl: Any,
    prof_id: str = "",
    server_weblogic_configured: bool = True,
) -> dict[str, Any]:
    """驗證舊版單一 weblogicRedeploy 區塊（供 v1.1.0 相容轉換與多檔邊界情況使用）。"""
    if raw_wl is None:
        return default_profile_weblogic_redeploy_config()
    if not isinstance(raw_wl, dict):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy 欄位必須為 JSON 物件。",
            status_code=400,
        )

    enabled = raw_wl.get("enabled", False)
    if not isinstance(enabled, bool):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy.enabled 必須為布林值。",
            status_code=400,
        )

    app_name_raw = raw_wl.get("appName", "")
    if not isinstance(app_name_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy.appName 必須為字串。",
            status_code=400,
        )
    app_name = app_name_raw.strip()

    targets_raw = raw_wl.get("targets", "")
    if not isinstance(targets_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy.targets 必須為字串。",
            status_code=400,
        )
    targets = targets_raw.strip()

    timeout_raw = raw_wl.get("timeoutSeconds", DEFAULT_WEBLOGIC_TIMEOUT_SECONDS)
    if timeout_raw is None:
        timeout_raw = DEFAULT_WEBLOGIC_TIMEOUT_SECONDS
    if not is_strict_int(timeout_raw) or timeout_raw < 10 or timeout_raw > 3600:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 WebLogic 等待逾時秒數 (timeoutSeconds) 必須為 10 到 3600 之間的整數。",
            status_code=400,
        )

    redeploy_path_raw = raw_wl.get("redeployPath", DEFAULT_WEBLOGIC_REDEPLOY_PATH)
    if not isinstance(redeploy_path_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy.redeployPath 必須為字串。",
            status_code=400,
        )
    redeploy_path = redeploy_path_raw.strip() or DEFAULT_WEBLOGIC_REDEPLOY_PATH

    body_raw = raw_wl.get("requestBodyJson", "")
    if not isinstance(body_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogicRedeploy.requestBodyJson 必須為字串。",
            status_code=400,
        )
    request_body_json = body_raw.strip()

    if request_body_json:
        try:
            json.loads(request_body_json)
        except Exception as exc:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 的 WebLogic Request Body 不是合法的 JSON 格式：{exc}",
                status_code=400,
            ) from None

    if enabled:
        if not app_name:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 啟用 WebLogic Redeploy 時，AP 名稱 (appName) 為必填。",
                status_code=400,
            )
        if not server_weblogic_configured:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 啟用了 WebLogic Redeploy，但所選的目標 Server 尚未設定 WebLogic Admin 連線資訊（URL、帳號、密碼）。",
                status_code=400,
            )

    return {
        "enabled": enabled,
        "appName": app_name,
        "targets": targets,
        "timeoutSeconds": timeout_raw,
        "redeployPath": redeploy_path,
        "requestBodyJson": request_body_json,
    }


def infer_ap_code_and_templates(
    profile_name: str,
    remote_path: str,
    app_name: str,
) -> tuple[str, str, str]:
    """
    依 SPEC v1.2.0 3.2 節自動從舊版單檔 WebLogic 設定推導 apCode 與 {ap} 範本：
    1. 若 Profile 名稱開頭為 (7011) 或 [7011]，擷取 7011。
    2. 否則若 appName 結尾為 _7011 或 -7011（含數字），擷取 7011。
    3. 否則使用 appName（若非空）或 'AP1'。
    """
    clean_prof_name = (profile_name or "").strip()
    clean_app_name = (app_name or "").strip()
    clean_remote_path = (remote_path or "").strip()

    m_lead = _LEADING_BRACKET_AP_RE.match(clean_prof_name)
    if m_lead:
        ap_code = m_lead.group(1).strip()
    else:
        m_tail = _TRAILING_DIGIT_SUFFIX_RE.search(clean_app_name)
        if m_tail:
            ap_code = m_tail.group(1).strip()
        elif clean_app_name:
            ap_code = clean_app_name
        else:
            ap_code = "AP1"

    remote_tpl = (
        clean_remote_path.replace(ap_code, "{ap}")
        if ap_code and ap_code in clean_remote_path
        else clean_remote_path
    )
    app_tpl = (
        clean_app_name.replace(ap_code, "{ap}")
        if ap_code and ap_code in clean_app_name
        else clean_app_name
    )
    return ap_code, remote_tpl, app_tpl


def normalize_legacy_profile_dict(raw: dict[str, Any]) -> dict[str, Any]:
    """
    將缺少 mode 欄位的舊版 (v1.0.0 / v1.1.0) Profile 物件轉型為 v1.2.0 結構 (SPEC v1.2.0 3.2)。
    若已包含 mode 欄位則原樣回傳交由後續驗證。
    """
    if "mode" in raw and raw.get("mode") is not None:
        return raw

    files_raw = raw.get("files")
    wl_legacy = raw.get("weblogicRedeploy")

    has_wl_intent = False
    if isinstance(wl_legacy, dict):
        if wl_legacy.get("enabled") is True:
            has_wl_intent = True
        elif isinstance(wl_legacy.get("appName"), str) and wl_legacy.get("appName", "").strip():
            has_wl_intent = True

    # 符合單檔 WebLogic 設定 -> 自動轉型為 mode: "weblogic"
    if (
        has_wl_intent
        and isinstance(files_raw, list)
        and len(files_raw) == 1
        and isinstance(files_raw[0], dict)
    ):
        f0 = files_raw[0]
        local_path = f0.get("localPath", "")
        remote_path = f0.get("remotePath", "")
        prof_name = str(raw.get("name") or "")
        app_name = str(wl_legacy.get("appName") or "") if isinstance(wl_legacy, dict) else ""
        ap_code, remote_tpl, app_tpl = infer_ap_code_and_templates(
            profile_name=prof_name,
            remote_path=str(remote_path or ""),
            app_name=app_name,
        )
        raw_f0_id = f0.get("id")
        if isinstance(raw_f0_id, str) and raw_f0_id.strip():
            clean_suffix = raw_f0_id.strip()
            if clean_suffix.startswith("file-"):
                clean_suffix = clean_suffix[5:]
            ap_id = f"ap-{clean_suffix}"
        else:
            ap_id = f"ap-{uuid.uuid4().hex[:8]}"

        converted = {
            "id": raw.get("id"),
            "name": raw.get("name"),
            "mode": ProfileMode.WEBLOGIC,
            "serverId": raw.get("serverId"),
            "weblogic": {
                "localPath": local_path,
                "redeployEnabled": wl_legacy.get("enabled", False),
                "uploadMode": WeblogicUploadMode.AUTO,
                "autoStartOnDeploy": True,
                "remotePathTemplate": remote_tpl,
                "appNameTemplate": app_tpl,
                "timeoutSeconds": wl_legacy.get("timeoutSeconds", DEFAULT_WEBLOGIC_TIMEOUT_SECONDS),
                "redeployPath": wl_legacy.get("redeployPath", DEFAULT_WEBLOGIC_REDEPLOY_PATH),
                "deployPath": DEFAULT_WEBLOGIC_DEPLOY_PATH,
                "startPath": DEFAULT_WEBLOGIC_START_PATH,
                "requestBodyJson": wl_legacy.get("requestBodyJson", ""),
                "apTargets": [
                    {
                        "id": ap_id,
                        "apCode": ap_code,
                        "remotePath": remote_path,
                        "appName": wl_legacy.get("appName", ""),
                        "targets": wl_legacy.get("targets", ""),
                    }
                ],
            },
        }
        return converted

    # 其餘轉為 mode: "standard"
    converted_std: dict[str, Any] = {
        "id": raw.get("id"),
        "name": raw.get("name"),
        "mode": ProfileMode.STANDARD,
        "serverId": raw.get("serverId"),
        "files": files_raw,
    }
    # 邊界相容保護：若舊版有多筆檔案同時設定了 weblogicRedeploy，保留驗證與相容執行能力
    if wl_legacy is not None:
        converted_std["_rawLegacyWeblogic"] = wl_legacy
    return converted_std


def validate_local_path(local_path: Any) -> str:
    """
    驗證 Windows 本機絕對檔案路徑：
    - 不支援相對路徑。
    - 不得以 \\ 或 / 結尾。
    - 必須為磁碟機絕對路徑 (如 C:\\dir\\file.txt) 或 UNC 路徑 (\\\\server\\share\\file.txt)。
    """
    if not isinstance(local_path, str) or not local_path.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "localPath 為必填且不得為空白。",
            status_code=400,
        )
    if local_path.endswith("\\") or local_path.endswith("/"):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"localPath 不得以斜線結尾（必須包含目標檔案名稱）：{local_path}",
            status_code=400,
        )
    if "\x00" in local_path:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "localPath 包含無效字元。",
            status_code=400,
        )
    if not (_DRIVE_ABS_RE.match(local_path) or _UNC_ABS_RE.match(local_path)):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"localPath 必須為 Windows 本機絕對檔案路徑（不支援相對路徑）：{local_path}",
            status_code=400,
        )
    normalized_sep = local_path.replace("/", "\\")
    parts = [p for p in normalized_sep.split("\\") if p]
    if any(p in (".", "..") for p in parts):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"localPath 不支援相對路徑區段 (. 或 ..)：{local_path}",
            status_code=400,
        )
    return local_path


def validate_remote_path(remote_path: Any) -> str:
    """
    驗證 Linux 絕對檔案路徑：
    - 必須以 / 開頭，且不得以 / 結尾。
    - 禁止包含 /../、/./、反斜線 \\ 或空路徑區段 (//)。
    """
    if not isinstance(remote_path, str) or not remote_path.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "remotePath 為必填且不得為空白。",
            status_code=400,
        )
    if not remote_path.startswith("/"):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"remotePath 必須以 / 開頭：{remote_path}",
            status_code=400,
        )
    if remote_path.endswith("/"):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"remotePath 不得以 / 結尾（必須包含目標檔名）：{remote_path}",
            status_code=400,
        )
    if "\\" in remote_path or "//" in remote_path or "\x00" in remote_path:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"remotePath 不得包含反斜線 \\ 或連續斜線 //：{remote_path}",
            status_code=400,
        )
    segments = remote_path.split("/")[1:]
    if not segments or any(seg in ("", ".", "..") for seg in segments):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"remotePath 不得包含相對路徑區段 (. 或 ..)：{remote_path}",
            status_code=400,
        )
    return remote_path


def validate_profile_weblogic_mode_block(
    raw_wl: Any,
    prof_id: str = "",
    server_weblogic_configured: bool = True,
    allow_auto_ap_id: bool = False,
    existing_ap_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """驗證並正規化 mode == 'weblogic' 的 weblogic 多 AP 設定區塊 (SPEC v1.2.0 5.2, v1.3.0 4.1)。"""
    if not isinstance(raw_wl, dict):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 在 weblogic 模式下必須提供有效的 weblogic 設定物件。",
            status_code=400,
        )

    local_path = validate_local_path(raw_wl.get("localPath"))

    redeploy_enabled = raw_wl.get("redeployEnabled", True)
    if not isinstance(redeploy_enabled, bool):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.redeployEnabled 必須為布林值。",
            status_code=400,
        )

    upload_mode_raw = raw_wl.get("uploadMode", WeblogicUploadMode.AUTO)
    if upload_mode_raw is None or upload_mode_raw == "":
        upload_mode_raw = WeblogicUploadMode.AUTO
    if not isinstance(upload_mode_raw, str) or upload_mode_raw.strip() not in WeblogicUploadMode.ALL:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.uploadMode 必須為 'auto' 或 'rest_only'。",
            status_code=400,
        )
    upload_mode = upload_mode_raw.strip()

    if upload_mode == WeblogicUploadMode.REST_ONLY and not redeploy_enabled:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 選擇「純 WebLogic REST 上傳佈署」時，必須啟用 WebLogic 自動重啟 / 佈署開關。",
            status_code=400,
        )

    auto_start_on_deploy = raw_wl.get("autoStartOnDeploy", True)
    if not isinstance(auto_start_on_deploy, bool):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.autoStartOnDeploy 必須為布林值。",
            status_code=400,
        )

    remote_tpl_raw = raw_wl.get("remotePathTemplate", "")
    if remote_tpl_raw is None:
        remote_tpl_raw = ""
    if not isinstance(remote_tpl_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.remotePathTemplate 必須為字串。",
            status_code=400,
        )
    remote_path_template = remote_tpl_raw.strip()

    app_tpl_raw = raw_wl.get("appNameTemplate", "")
    if app_tpl_raw is None:
        app_tpl_raw = ""
    if not isinstance(app_tpl_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.appNameTemplate 必須為字串。",
            status_code=400,
        )
    app_name_template = app_tpl_raw.strip()

    timeout_raw = raw_wl.get("timeoutSeconds", DEFAULT_WEBLOGIC_TIMEOUT_SECONDS)
    if timeout_raw is None:
        timeout_raw = DEFAULT_WEBLOGIC_TIMEOUT_SECONDS
    if not is_strict_int(timeout_raw) or timeout_raw < 10 or timeout_raw > 3600:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 WebLogic 等待逾時秒數 (timeoutSeconds) 必須為 10 到 3600 之間的整數。",
            status_code=400,
        )

    redeploy_path_raw = raw_wl.get("redeployPath", DEFAULT_WEBLOGIC_REDEPLOY_PATH)
    if redeploy_path_raw is None:
        redeploy_path_raw = DEFAULT_WEBLOGIC_REDEPLOY_PATH
    if not isinstance(redeploy_path_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.redeployPath 必須為字串。",
            status_code=400,
        )
    redeploy_path = redeploy_path_raw.strip() or DEFAULT_WEBLOGIC_REDEPLOY_PATH

    deploy_path_raw = raw_wl.get("deployPath", DEFAULT_WEBLOGIC_DEPLOY_PATH)
    if deploy_path_raw is None:
        deploy_path_raw = DEFAULT_WEBLOGIC_DEPLOY_PATH
    if not isinstance(deploy_path_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.deployPath 必須為字串。",
            status_code=400,
        )
    deploy_path = deploy_path_raw.strip() or DEFAULT_WEBLOGIC_DEPLOY_PATH

    start_path_raw = raw_wl.get("startPath", DEFAULT_WEBLOGIC_START_PATH)
    if start_path_raw is None:
        start_path_raw = DEFAULT_WEBLOGIC_START_PATH
    if not isinstance(start_path_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.startPath 必須為字串。",
            status_code=400,
        )
    start_path = start_path_raw.strip() or DEFAULT_WEBLOGIC_START_PATH

    body_raw = raw_wl.get("requestBodyJson", "")
    if body_raw is None:
        body_raw = ""
    if not isinstance(body_raw, str):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.requestBodyJson 必須為字串。",
            status_code=400,
        )
    request_body_json = body_raw.strip()
    if request_body_json:
        try:
            json.loads(request_body_json)
        except Exception as exc:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 的 WebLogic Request Body 不是合法的 JSON 格式：{exc}",
                status_code=400,
            ) from None

    ap_targets_raw = raw_wl.get("apTargets")
    if not isinstance(ap_targets_raw, list) or len(ap_targets_raw) == 0:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 的 weblogic.apTargets 必須包含至少一筆 AP 目標設定。",
            status_code=400,
        )

    seen_ap_ids: set[str] = set()
    seen_ap_codes: set[str] = set()
    validated_ap_targets: list[dict[str, Any]] = []

    for ap_item in ap_targets_raw:
        if not isinstance(ap_item, dict):
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中的 AP 目標項目必須為 JSON 物件。",
                status_code=400,
            )

        raw_ap_id = ap_item.get("id")
        if isinstance(raw_ap_id, str) and raw_ap_id.strip():
            ap_id = raw_ap_id.strip()
            if allow_auto_ap_id and existing_ap_ids is not None and ap_id not in existing_ap_ids:
                ap_id = f"ap-{uuid.uuid4().hex[:8]}"
        elif allow_auto_ap_id:
            ap_id = f"ap-{uuid.uuid4().hex[:8]}"
        else:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中的 AP 目標缺少有效 id。",
                status_code=400,
            )

        if allow_auto_ap_id:
            while ap_id in seen_ap_ids:
                ap_id = f"ap-{uuid.uuid4().hex[:8]}"
        elif ap_id in seen_ap_ids:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中存在重複的 AP 目標 ID：{ap_id}",
                status_code=400,
            )
        seen_ap_ids.add(ap_id)

        ap_code_raw = ap_item.get("apCode")
        if not isinstance(ap_code_raw, str) or not ap_code_raw.strip():
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中的 AP 代碼 (apCode) 為必填且不得為空白。",
                status_code=400,
            )
        ap_code = ap_code_raw.strip()
        if ap_code in seen_ap_codes:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中存在重複的 AP 代碼 (apCode)：{ap_code}",
                status_code=400,
            )
        seen_ap_codes.add(ap_code)

        raw_remote_path = ap_item.get("remotePath", "")
        if upload_mode == WeblogicUploadMode.REST_ONLY and redeploy_enabled:
            if raw_remote_path is None:
                raw_remote_path = ""
            if not isinstance(raw_remote_path, str):
                raise AppError(
                    ErrorCode.CONFIG_INVALID,
                    f"佈署設定 ({prof_id}) 中 AP ({ap_code}) 的 remotePath 必須為字串。",
                    status_code=400,
                )
            remote_path = validate_remote_path(raw_remote_path) if raw_remote_path.strip() else ""
        else:
            remote_path = validate_remote_path(raw_remote_path)

        app_name_raw = ap_item.get("appName", "")
        if app_name_raw is None:
            app_name_raw = ""
        if not isinstance(app_name_raw, str):
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中 AP ({ap_code}) 的 appName 必須為字串。",
                status_code=400,
            )
        app_name = app_name_raw.strip()

        targets_raw = ap_item.get("targets", "")
        if targets_raw is None:
            targets_raw = ""
        if not isinstance(targets_raw, str):
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 中 AP ({ap_code}) 的 targets 必須為字串。",
                status_code=400,
            )
        targets = targets_raw.strip()

        if redeploy_enabled and not app_name:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({prof_id}) 已啟用 WebLogic Redeploy，AP ({ap_code}) 的 AP 名稱 (appName) 為必填。",
                status_code=400,
            )

        validated_ap_targets.append(
            {
                "id": ap_id,
                "apCode": ap_code,
                "remotePath": remote_path,
                "appName": app_name,
                "targets": targets,
            }
        )

    if redeploy_enabled and not server_weblogic_configured:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({prof_id}) 啟用了 WebLogic Redeploy，但所選的目標 Server 尚未設定 WebLogic Admin 連線資訊（URL、帳號、密碼）。",
            status_code=400,
        )

    return {
        "localPath": local_path,
        "redeployEnabled": redeploy_enabled,
        "uploadMode": upload_mode,
        "autoStartOnDeploy": auto_start_on_deploy,
        "remotePathTemplate": remote_path_template,
        "appNameTemplate": app_name_template,
        "timeoutSeconds": timeout_raw,
        "redeployPath": redeploy_path,
        "deployPath": deploy_path,
        "startPath": start_path,
        "requestBodyJson": request_body_json,
        "apTargets": validated_ap_targets,
    }


def validate_appsettings_data(data: Any) -> dict[str, Any]:
    """驗證 appsettings.json 結構，向下相容 schemaVersion 1、2 與 3。"""
    if not isinstance(data, dict):
        raise AppError(ErrorCode.CONFIG_INVALID, "appsettings.json 必須為 JSON 物件。")
    schema_version = data.get("schemaVersion")
    if not is_strict_int(schema_version) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"appsettings.json 的 schemaVersion 不支援或無效（支援版本：{sorted(SUPPORTED_SCHEMA_VERSIONS)}）。",
        )
    http_port = validate_port(data.get("httpPort"), "httpPort")
    return {
        "schemaVersion": schema_version,
        "httpPort": http_port,
    }


def validate_server_record(raw: Any) -> dict[str, Any]:
    """驗證單筆 Server 設定紀錄，並自動向下相容補齊 weblogic 欄位。"""
    if not isinstance(raw, dict):
        raise AppError(ErrorCode.CONFIG_INVALID, "Server 項目必須為 JSON 物件。")

    srv_id = raw.get("id")
    if not isinstance(srv_id, str) or not srv_id.strip():
        raise AppError(ErrorCode.CONFIG_INVALID, "Server id 為必填字串。")

    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise AppError(ErrorCode.CONFIG_INVALID, f"Server ({srv_id}) 的 name 為必填非空白字串。")

    host = validate_host(raw.get("host"))
    port = validate_port(raw.get("port"), "port")

    username = raw.get("username")
    if not isinstance(username, str) or not username.strip():
        raise AppError(ErrorCode.CONFIG_INVALID, f"Server ({srv_id}) 的 username 為必填非空白字串。")

    password_b64 = raw.get("passwordBase64")
    decode_password_base64(password_b64)

    weblogic_cfg = validate_server_weblogic_record(raw.get("weblogic"), srv_id=srv_id.strip())
    jump_host_cfg = validate_server_jump_host_record(raw.get("jumpHost"), srv_id=srv_id.strip())

    return {
        "id": srv_id.strip(),
        "name": name.strip(),
        "host": host,
        "port": port,
        "username": username.strip(),
        "passwordBase64": password_b64.strip(),
        "weblogic": weblogic_cfg,
        "jumpHost": jump_host_cfg,
    }


def validate_servers_file_data(data: Any) -> dict[str, Any]:
    """驗證 servers.json 結構、ID 唯一性與跳板機引用完整性，支援 schemaVersion 1、2、3 與 4。"""
    if not isinstance(data, dict):
        raise AppError(ErrorCode.CONFIG_INVALID, "servers.json 必須為 JSON 物件。")
    schema_version = data.get("schemaVersion")
    if not is_strict_int(schema_version) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"servers.json 的 schemaVersion 不支援或無效（支援版本：{sorted(SUPPORTED_SCHEMA_VERSIONS)}）。",
        )
    servers_raw = data.get("servers")
    if not isinstance(servers_raw, list):
        raise AppError(ErrorCode.CONFIG_INVALID, "servers.json 的 servers 欄位必須為陣列。")

    seen_ids: set[str] = set()
    validated_servers: list[dict[str, Any]] = []
    for item in servers_raw:
        srv = validate_server_record(item)
        if srv["id"] in seen_ids:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"servers.json 中存在重複的 Server ID：{srv['id']}",
            )
        seen_ids.add(srv["id"])
        validated_servers.append(srv)

    validate_servers_jump_host_references(validated_servers)

    return {
        "schemaVersion": CURRENT_SCHEMA_VERSION,
        "servers": validated_servers,
    }


def validate_profile_record(
    raw: Any,
    valid_server_ids: set[str],
    weblogic_configured_server_ids: Optional[set[str]] = None,
    allow_auto_sub_ids: bool = False,
) -> dict[str, Any]:
    """
    驗證單筆 Deployment Profile 設定紀錄 (SPEC v1.2.0 3.2, 5.2)。
    自動將缺少 mode 的 v1.0.0 / v1.1.0 紀錄無損轉型為 v1.2.0 的 standard 或 weblogic 模式。
    """
    if not isinstance(raw, dict):
        raise AppError(ErrorCode.CONFIG_INVALID, "佈署設定項目必須為 JSON 物件。")

    normalized_raw = normalize_legacy_profile_dict(raw)

    prof_id = normalized_raw.get("id")
    if not isinstance(prof_id, str) or not prof_id.strip():
        raise AppError(ErrorCode.CONFIG_INVALID, "佈署設定 id 為必填字串。")
    clean_prof_id = prof_id.strip()

    name = normalized_raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({clean_prof_id}) 的 name 為必填非空白字串。",
        )

    mode = normalized_raw.get("mode")
    if not isinstance(mode, str) or mode not in ProfileMode.ALL:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({clean_prof_id}) 的 mode 必須為 'standard' 或 'weblogic'。",
            status_code=400,
        )

    server_id = normalized_raw.get("serverId")
    if not isinstance(server_id, str) or not server_id.strip():
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({clean_prof_id}) 的 serverId 為必填字串。",
        )
    if server_id not in valid_server_ids:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({clean_prof_id}) 引用了不存在的 Server ID：{server_id}",
        )

    srv_wl_ok = (
        True
        if weblogic_configured_server_ids is None
        else (server_id in weblogic_configured_server_ids)
    )

    if mode == ProfileMode.WEBLOGIC:
        weblogic_block = validate_profile_weblogic_mode_block(
            normalized_raw.get("weblogic"),
            prof_id=clean_prof_id,
            server_weblogic_configured=srv_wl_ok,
            allow_auto_ap_id=allow_auto_sub_ids,
        )
        return {
            "id": clean_prof_id,
            "name": name.strip(),
            "mode": ProfileMode.WEBLOGIC,
            "serverId": server_id,
            "weblogic": weblogic_block,
        }

    # mode == ProfileMode.STANDARD
    files_raw = normalized_raw.get("files")
    if not isinstance(files_raw, list) or len(files_raw) == 0:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"佈署設定 ({clean_prof_id}) 的 files 必須為包含至少一筆檔案對應的陣列。",
        )

    seen_file_ids: set[str] = set()
    seen_remote_paths: set[str] = set()
    validated_files: list[dict[str, Any]] = []

    for f_item in files_raw:
        if not isinstance(f_item, dict):
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({clean_prof_id}) 中的檔案對應必須為物件。",
            )
        raw_fid = f_item.get("id")
        if isinstance(raw_fid, str) and raw_fid.strip():
            f_id = raw_fid.strip()
        elif allow_auto_sub_ids:
            f_id = f"file-{uuid.uuid4().hex[:8]}"
        else:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({clean_prof_id}) 中的檔案對應缺少有效 id。",
            )

        if f_id in seen_file_ids:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({clean_prof_id}) 中存在重複的檔案對應 ID：{f_id}",
            )
        seen_file_ids.add(f_id)

        local_path = validate_local_path(f_item.get("localPath"))
        remote_path = validate_remote_path(f_item.get("remotePath"))

        if remote_path in seen_remote_paths:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"佈署設定 ({clean_prof_id}) 中包含重複的遠端目標路徑 remotePath：{remote_path}",
            )
        seen_remote_paths.add(remote_path)

        validated_files.append(
            {
                "id": f_id,
                "localPath": local_path,
                "remotePath": remote_path,
            }
        )

    result_std: dict[str, Any] = {
        "id": clean_prof_id,
        "name": name.strip(),
        "mode": ProfileMode.STANDARD,
        "serverId": server_id,
        "files": validated_files,
    }

    # 驗證並視需要保留極端舊版「多檔 + 啟用 WebLogic Redeploy」相容屬性
    raw_legacy_wl = normalized_raw.get("_rawLegacyWeblogic") or normalized_raw.get("legacyWeblogicRedeploy")
    if raw_legacy_wl is not None:
        validated_legacy_wl = validate_profile_weblogic_redeploy_record(
            raw_legacy_wl,
            prof_id=clean_prof_id,
            server_weblogic_configured=srv_wl_ok,
        )
        if validated_legacy_wl.get("enabled") is True:
            result_std["legacyWeblogicRedeploy"] = validated_legacy_wl

    return result_std


def validate_deployments_file_data(
    data: Any,
    valid_server_ids: set[str],
    weblogic_configured_server_ids: Optional[set[str]] = None,
) -> dict[str, Any]:
    """驗證 deployments.json 結構與引用完整性，支援 schemaVersion 1、2 與 3。"""
    if not isinstance(data, dict):
        raise AppError(ErrorCode.CONFIG_INVALID, "deployments.json 必須為 JSON 物件。")
    schema_version = data.get("schemaVersion")
    if not is_strict_int(schema_version) or schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            f"deployments.json 的 schemaVersion 不支援或無效（支援版本：{sorted(SUPPORTED_SCHEMA_VERSIONS)}）。",
        )
    profiles_raw = data.get("deploymentProfiles")
    if not isinstance(profiles_raw, list):
        raise AppError(
            ErrorCode.CONFIG_INVALID,
            "deployments.json 的 deploymentProfiles 欄位必須為陣列。",
        )

    seen_ids: set[str] = set()
    validated_profiles: list[dict[str, Any]] = []
    for item in profiles_raw:
        prof = validate_profile_record(
            item,
            valid_server_ids=valid_server_ids,
            weblogic_configured_server_ids=weblogic_configured_server_ids,
        )
        if prof["id"] in seen_ids:
            raise AppError(
                ErrorCode.CONFIG_INVALID,
                f"deployments.json 中存在重複的佈署設定 ID：{prof['id']}",
            )
        seen_ids.add(prof["id"])
        validated_profiles.append(prof)

    return {
        "schemaVersion": CURRENT_SCHEMA_VERSION,
        "deploymentProfiles": validated_profiles,
    }
