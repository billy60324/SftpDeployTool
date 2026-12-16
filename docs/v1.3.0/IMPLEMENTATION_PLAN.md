# Windows 本機 SFTP 檔案上傳工具 (SftpDeployTool) v1.3.0 實作計畫

## 1. 目標說明

依據 [docs/v1.3.0/SPEC.md](./SPEC.md)，在保留 `v1.0.0` ～ `v1.2.0` 所有穩定機制的基礎上，完成 `v1.3.0` 兩大核心能力升級與向下相容：

1. **SSH 跳板機連線通道（SSH Bastion / Jump Host Tunneling）**：
   - 支援 Server 引用既有 Server 作為跳板機（`jumpServerId`），透過純 Python Paramiko `direct-tcpip` 建立雙層／多層 SSH/SFTP 通道，並支援獨立 `tunnelWeblogic` 開關可選轉發 WebLogic HTTP/HTTPS 請求。
   - 提供分段診斷測試、禁止自我與循環引用、以及跳板機被引用時刪除保護。
2. **WebLogic AP 智慧佈署（既有更新 / 新 AP 首次佈署並啟動）**：
   - 確認佈署彈窗自動偵測目標 AP 是否存在於 WebLogic（`GET /domainConfig/appDeployments/{app}`），不存在時自動切換「新 AP 首次佈署並啟動 (Deploy & Start)」，存在時維持「更新現有 AP (Redeploy)」。
   - 實作完整首次佈署生命週期：`startEdit → POST /edit/appDeployments (multipart/form-data + identity targets) → activate → 檢查並啟動 AP (start)`，失敗自動 `cancelEdit` 釋放鎖定。
   - 新增即時讀取 WebLogic 可用 Servers / Clusters 清單 API、彈窗 Target 挑選與回存，並支援 `uploadMode: "auto" | "rest_only"`。
3. **設定檔升級與向下相容（`schemaVersion: 4`）**：
   - 啟動載入與匯入完整相容 `schemaVersion: 1, 2, 3, 4`，自動補齊新增欄位預設值。

---

## 2. 模組變更設計

### 2.1 SSH 跳板機通道模組 (`app/ssh_tunnel.py`)
- 新增 `JumpHop` dataclass 與 `SshJumpTunnel` 類別：
  - 依序連線多層跳板機，並在最末層透過 `open_channel("direct-tcpip", ...)` 開啟目標 TCP 通道。
  - 針對 `OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED` 與 `OPEN_FAILED_CONNECT_FAILED` 提供明確中文診斷訊息，依 `error_domain` (`"sftp"` / `"weblogic"`) 回報對應錯誤碼。
  - 提供安全資源釋放（`close()` 與 Context Manager）。

### 2.2 SFTP 客戶端擴充 (`app/sftp_client.py`)
- `SftpSession` 與 `test_sftp_server_connection` 新增選填 `jump_hops` 參數：
  - 啟用時先建立 `SshJumpTunnel`，透過 `direct-tcpip` channel 建立第二層 `paramiko.Transport` 與 `SFTPClient`。
  - 連線測試成功時回傳分段診斷訊息。

### 2.3 資料模型與儲存管理 (`app/errors.py`, `app/models.py`, `app/storage.py`)
- `app/errors.py`：新增 `WEBLOGIC_DEPLOY_FAILED`。
- `app/models.py`：
  - `CURRENT_SCHEMA_VERSION = 4`、`SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3, 4}`。
  - 新增 `jumpHost` 預設結構、型別驗證與全清單無循環引用驗證 `validate_servers_jump_host_references`。
  - 擴充 `weblogic` 模式欄位：`uploadMode`（`"auto"` / `"rest_only"`）、`autoStartOnDeploy`、`deployPath`、`startPath`，並於 `rest_only` 模式允許 `apTargets[].remotePath` 留空。
- `app/storage.py`：
  - `list_servers_public()` 補齊 `jumpHost`（含 `jumpServerName`）與 `referencedAsJumpBy`。
  - `get_server_with_credentials()` 自動組裝有序 `jumpChain`（僅供後端建立通道）。
  - `delete_server()` 檢查 `referencedAsJumpBy` 並回傳 `409 SERVER_IN_USE`。
  - 新增 `update_profile_ap_target_targets()` 支援從確認佈署彈窗回存 Target。

### 2.4 WebLogic REST 客戶端擴充 (`app/weblogic_client.py`)
- 新增 `_TunnelHTTPConnection` / `_TunnelHTTPSConnection`，支援在 `jump_tunnel` 啟用時透由 SSH Tunnel 傳送 HTTP / HTTPS 請求。
- 新增 RFC 7578 串流 `_http_call_multipart`（64KB 分塊傳輸 `model` + `sourcePath` 檔案，避免大檔佔用倍增記憶體）。
- 新增函式：
  - `list_weblogic_targets(...)`：查詢 Domain `servers` 與 `clusters`。
  - `inspect_weblogic_app(...)`：偵測 AP 是否已部署與運行狀態。
  - `run_weblogic_deploy_and_start(...)`：執行 `startEdit → deploy (multipart) → activate → start` 並具備 `cancelEdit` 異常清理保護。
- 擴充 `run_weblogic_redeploy(...)` 支援 `jump_hops` 與 `rest_only` multipart 上傳。

### 2.5 工作執行與 API 路由 (`app/job_manager.py`, `app/api.py`)
- `JobManager` 支援 `deployAction`（`auto` / `redeploy` / `deploy`）、`targetsOverride`、`saveTargetToProfile`、以及傳遞 `jump_hops` 給 SFTP 與 WebLogic 客戶端（不寫入磁碟紀錄）。
- 保留與舊版注入 `weblogic_redeploy_runner` 測試的 100% 相容性。
- `app/api.py` 新增 `GET /api/servers/{server_id}/weblogic/targets` 與 `GET /api/profiles/{profile_id}/weblogic-status`，擴充 `POST /api/deployments` 與測試端點。

### 2.6 前端介面 (`app/static/index.html`, `app/static/styles.css`, `app/static/app.js`)
- **Tab 3 (Server 管理)**：新增「SSH 跳板機連線通道」設定面板與清單跳板拓樸標籤。
- **Tab 2 (佈署設定管理)**：新增 `uploadMode`、`autoStartOnDeploy`、進階 Deploy/Start 路徑設定、以及「讀取 WebLogic 可用 Targets」與 `<datalist>` 快速挑選。
- **Tab 1 (觸發佈署與彈窗)**：開啟彈窗與切換 AP 時自動呼叫預檢 API 顯示 AP 狀態並自動選用 Redeploy 或 Deploy & Start；新增目標 Target 快捷挑選與回存選項；進度與 Tab 4 歷史明細顯示跳板通道與實際執行動作。

---

## 3. 驗證、文件與打包計畫

1. **自動化驗收測試 (`tests/conftest.py`, `tests/test_acceptance.py`)**：
   - 新增支援 `direct-tcpip` 的本地跳板測試伺服器 `EmbeddedJumpHostTestServer` 與本地 `MockWeblogicHttpServer`。
   - 保留 `AC-01` ~ `AC-46` 全部通過，新增 `AC-47` ~ `AC-55` 驗收測試。
2. **文件與打包更新 (`README.md`, `main.py`, `build_release.py`)**：
   - 更新版本號 `v1.3.0` 與 `schemaVersion: 4` 範例設定檔。
   - 執行 `python -m pytest -v` 與 `python build_release.py` 驗證最終打包產物。
