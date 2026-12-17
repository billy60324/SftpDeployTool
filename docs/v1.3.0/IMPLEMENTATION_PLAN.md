# Windows 本機 SFTP 檔案上傳工具 (SftpDeployTool) v1.3.0 實作計畫

## 1. 目標說明

依據 [docs/v1.3.0/SPEC.md](./SPEC.md)，以 `v1.2.0` 為基準進行最小範圍、低風險的功能擴充，僅包含：

1. **單層 SSH 跳板機連線通道（Single-Hop SFTP Jump Host）**：
   - 支援 Server 引用既有 Server 作為單層跳板機（`jumpHost: {enabled, jumpServerId}`），透過純 Python Paramiko `direct-tcpip` 建立通道連線至目標 SFTP 主機。
   - WebLogic Admin REST API 維持原本直連邏輯不變（`app/weblogic_client.py` 與 `app/errors.py` 完全不改）。
   - 提供分段診斷測試、禁止自我／巢狀／循環引用、以及跳板機被引用時刪除保護。
2. **設定檔升級與向下相容（`schemaVersion: 4`）**：
   - 啟動載入與匯入完整相容 `schemaVersion: 1, 2, 3, 4`，自動補齊 `jumpHost` 預設直連欄位。

---

## 2. 模組變更設計

### 2.1 單層 SSH 跳板機通道模組 (`app/ssh_tunnel.py`)
- 新增 `JumpHop` dataclass 與 `SshJumpTunnel` 類別：
  - 建立單一跳板機 SSH 連線與認證，透過 `open_channel("direct-tcpip", ...)` 開啟目標 SFTP TCP 通道。
  - 針對 `OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED` 與 `OPEN_FAILED_CONNECT_FAILED` 提供明確中文診斷訊息。
  - 提供安全資源釋放（`close()` 與 Context Manager）。

### 2.2 SFTP 客戶端擴充 (`app/sftp_client.py`)
- `SftpSession` 與 `test_sftp_server_connection` 新增選填 `jump_host` 參數：
  - 啟用時先建立 `SshJumpTunnel`，透過 `direct-tcpip` channel 建立第二層 `paramiko.Transport` 與 `SFTPClient`。
  - 連線測試成功時回傳分段診斷訊息。

### 2.3 資料模型與儲存管理 (`app/models.py`, `app/storage.py`)
- `app/models.py`：
  - `CURRENT_SCHEMA_VERSION = 4`、`SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3, 4}`。
  - 新增 `jumpHost` 預設結構（`enabled`, `jumpServerId`）、型別驗證與單層無循環引用驗證 `validate_servers_jump_host_references`。
  - 完全不動 Deployment Profiles 資料模型。
- `app/storage.py`：
  - `list_servers_public()` 補齊 `jumpHost`（含 `jumpServerName`）與 `referencedAsJumpBy`。
  - `get_server_with_credentials()` 自動組裝單筆解密後跳板機資訊 `jumpServer`（僅供後端建立通道）。
  - `delete_server()` 檢查 `referencedAsJumpBy` 並回傳 `409 SERVER_IN_USE`。

### 2.4 工作執行與 API 路由 (`app/job_manager.py`, `app/api.py`)
- `app/job_manager.py`：於工作 `server` 快照寫入非敏感 `jumpHost` 摘要，背景 worker 將 `jump_host` 傳遞給 `SftpSession`；WebLogic Redeploy 流程 100% 不動。
- `app/api.py`：更新 `version="1.3.0"`，並於 `POST /api/servers/{server_id}/test-connection` 傳入 `jump_host`（若啟用）。

### 2.5 前端介面 (`app/static/index.html`, `app/static/styles.css`, `app/static/app.js`)
- **Tab 3 (Server 管理)**：新增「SSH 跳板機連線通道 (單層 SFTP Jump Host)」設定面板（啟用勾選與跳板機下拉選單）與清單跳板拓樸標籤。
- **唯讀拓樸標示**：於 Tab 2 選定 Server 預覽、確認佈署彈窗摘要、即時進度面板與 Tab 4 歷史明細中顯示跳板機來源資訊。

---

## 3. 驗證與打包計畫

1. **自動化驗收測試 (`tests/conftest.py`, `tests/test_acceptance.py`)**：
   - 新增支援 `direct-tcpip` 的本地跳板測試伺服器 `EmbeddedJumpHostTestServer`。
   - 保留 `AC-01` ~ `AC-46` 全部通過，新增 `AC-47` ~ `AC-49` 驗收測試。
2. **文件與打包更新 (`README.md`, `main.py`, `build_release.py`)**：
   - 更新版本號 `v1.3.0` 與 `schemaVersion: 4` 範例設定檔。
   - 執行 `python -m pytest -v` 與 `python build_release.py` 驗證最終獨立 EXE 交付包。
