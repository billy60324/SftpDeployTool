# Windows 本機 SFTP 檔案上傳工具 SPEC (v1.3.0)

## 1. 文件資訊

| 項目 | 內容 |
| :-: | :-: |
| 文件版本 | v1.3.0 |
| 系統名稱 | Windows 本機 SFTP 檔案上傳工具 |
| 適用平台 | Windows 10 x64 |
| 遠端平台 | Linux（SFTP / 單層 SSH Jump Host） / WebLogic Server（Management RESTful API） |
| 操作介面 | 本機瀏覽器 HTML UI |
| 傳輸與控制協定 | SFTP（直連或單層 SSH `direct-tcpip` 跳板通道）、HTTP/HTTPS（WebLogic REST API，維持本機直連） |
| 設定保存格式 | JSON（`schemaVersion: 4`，向下相容 `1`、`2`、`3`） |
| 系統定位 | 測試與內部環境使用的手動觸發檔案上傳與 WebLogic 多 AP 部署重啟工具 |

### 1.1 版本迭代摘要（v1.2.0 → v1.3.0）

本文件以 `v1.2.0` 為基礎進行小步精簡迭代，僅聚焦於**單層 SFTP SSH 跳板機通道**與**設定檔向下相容**：

1. **單層 SSH 跳板機連線通道（Single-Hop SFTP Bastion / Jump Host）**：
   - 解決受列管目標主機（例如 `FA5EDAPB`）本機無法直連 SFTP（Port 22），必須經由跳板機（例如 `FA5EDLDT`）轉發的情境。
   - **引用既有 Server 作為跳板機（單一帳密來源）**：Server 設定新增 `jumpHost` 區塊（`enabled`、`jumpServerId`），直接選取 Server 清單中既有的跳板機，無需重複維護同一台跳板機的 IP 與帳密；更換跳板機密碼時僅需修改一處。
   - **WebLogic REST API 維持直連**：WebLogic Admin URL（如 Port 7001）完全沿用 `v1.2.0` 穩定之本機直連邏輯，不做任何變更。
   - **安全防呆與分段診斷**：嚴格限制為單層跳板（禁止自我引用，且被指定為跳板機的 Server 本身不可再啟用跳板機，杜絕循環與巢狀串接）；被其他 Server 引用為跳板機時禁止刪除（`409 SERVER_IN_USE`）；SFTP 連線測試回傳分段診斷訊息，並於跳板機禁用 `AllowTcpForwarding` 時給予明確提示。
2. **完整向下相容（相容 `v1.0.0`、`v1.1.0`、`v1.2.0` 設定檔與匯入）**：
   - Schema 升級為 `schemaVersion: 4`，啟動載入與 `/api/config/import` 完整支援 `schemaVersion: 1, 2, 3, 4`，舊版 Server 設定自動補齊預設直連 `jumpHost` 結構，Deployment Profiles 與 WebLogic Redeploy 結構完全沿用 `v1.2.0` 不變。

-----

## 2. 設定資料模型與向下相容規範

### 2.1 Schema 版本定義

| 版本號 (`schemaVersion`) | 對應軟體版本 | 支援狀態 |
| :-: | :-: | :-: |
| `1` | v1.0.0 | 讀取與匯入完全相容，保存時自動升級為 `4` |
| `2` | v1.1.0 | 讀取與匯入完全相容，保存時自動升級為 `4` |
| `3` | v1.2.0 | 讀取與匯入完全相容，保存時自動升級為 `4` |
| `4` | v1.3.0（當前最新） | 預設讀寫與匯出版本 |

### 2.2 向下相容自動補齊規則

1. **`servers.json` 向下相容**：
   - 若舊版 Server 紀錄缺少 `jumpHost` 欄位（或為 `null`），自動補齊預設直連設定：
     ```json
     "jumpHost": {
       "enabled": false,
       "jumpServerId": ""
     }
     ```
2. **`deployments.json` 向下相容**：
   - `deployments.json` 結構完全沿用 `v1.2.0`（僅 `schemaVersion` 升級為 `4`）；讀取與匯入仍完整支援 `1`、`2`（自動依 `v1.2.0` 規則轉型）、`3`、`4`。
3. **歷史工作紀錄（`logs/deployments/*.json`）相容**：
   - 本版工作紀錄於 `server` 快照中新增選填之 `jumpHost` 非敏感摘要（`enabled`、`jumpServerId`、`jumpServerName`）；讀取舊版無該欄位之工作紀錄時正常顯示（視為本機直連）。

-----

## 3. Server 設定與單層 SFTP 跳板機規格

### 3.1 `servers.json` 結構（`schemaVersion: 4`）

```json
{
  "schemaVersion": 4,
  "servers": [
    {
      "id": "srv-fa5edldt",
      "name": "FA5EDLDT (跳板機)",
      "host": "fa5edldt",
      "port": 22,
      "username": "deploy",
      "passwordBase64": "dGVzdC1wYXNzd29yZA==",
      "weblogic": {
        "adminUrl": "",
        "username": "",
        "passwordBase64": "",
        "restVersion": "12.2.1.3.0"
      },
      "jumpHost": {
        "enabled": false,
        "jumpServerId": ""
      }
    },
    {
      "id": "srv-fa5edapb",
      "name": "FA5EDAPB (WebLogic AP)",
      "host": "fa5edapb",
      "port": 22,
      "username": "weblogic",
      "passwordBase64": "dGVzdC1wYXNzd29yZA==",
      "weblogic": {
        "adminUrl": "http://fa5edapb:7001",
        "username": "system",
        "passwordBase64": "aWFtdGVzdGluZzEyMw==",
        "restVersion": "12.2.1.3.0"
      },
      "jumpHost": {
        "enabled": true,
        "jumpServerId": "srv-fa5edldt"
      }
    }
  ]
}
```

### 3.2 `jumpHost` 驗證與安全規則

| 欄位 | 型態 | 必填 | 說明 |
| :-: | :-: | :-: | :-: |
| `enabled` | Boolean | 是 | 是否透過跳板機連線 SFTP，預設 `false` |
| `jumpServerId` | String | 條件必填 | 當 `enabled == true` 時必填，須為 `servers.json` 中已存在之 Server ID |

**關聯完整性與防呆規則**：
1. 不可指定自身作為跳板機（`jumpServerId != server.id`）。
2. 嚴格單層限制：被指定作為跳板機的 Server 本身不得啟用 `jumpHost`（`jumpServer.jumpHost.enabled == false`），同步防止多層巢狀與循環引用；違反時回傳 `400 CONFIG_INVALID`。
3. 當某台 Server 正在被其他 Server 引用為跳板機時，禁止刪除該跳板機，回傳 `409 SERVER_IN_USE`，並於 `details.referencedAsJumpBy` 列出引用清單。
4. 複製 Server（`copyFromServerId`）時完整帶入 `jumpHost` 設定（未傳入 `jumpHost` 欄位時繼承來源 Server 設定）。
5. 密碼隔離：跳板機解碼後密碼僅存在記憶體中供建立 SFTP 通道使用，絕不寫入工作紀錄檔或回傳於任何公開 API。

### 3.3 SSH 跳板通道連線與診斷行為

- 採純 Python `paramiko` `direct-tcpip` Channel（`Local → JumpHost → Target`）：
  1. 先以 TCP 連線並完成跳板機的 SSH Password 認證。
  2. 由跳板機呼叫 `open_channel("direct-tcpip", (dest_host, dest_port), ("127.0.0.1", 0))` 開啟通道至目標 SFTP 主機。
  3. 在該 `direct-tcpip` Channel 上建立目標機的 `paramiko.Transport` 與 `SFTPClient`。
- 明確錯誤分類與診斷：
  - 跳板機帳密錯誤 → `[跳板機 {name} ({host}:{port})] 帳號或密碼認證失敗`。
  - 跳板機禁用 TCP Forwarding（`OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED`）→ 明確提示跳板機可能未開放 `AllowTcpForwarding`。
  - 跳板機無法連通目標（`OPEN_FAILED_CONNECT_FAILED`）→ 明確提示跳板機無法連線至目標位址與 Port。
  - SFTP 連線測試成功時回傳分段訊息：`[1/2] 跳板機 {name} ({host}:{port}) 認證成功 → [2/2] 目標機 {host}:{port} SFTP 認證成功。`。

-----

## 4. API 變更總覽

| Method | Path | 狀態 | 說明 |
| :-: | :-: | :-: | :-: |
| `GET` | `/api/servers` | 擴充 | 公開清單新增 `jumpHost`（含 `jumpServerName`）與 `referencedAsJumpBy` |
| `POST` / `PUT` | `/api/servers` | 擴充 | 支援保存與驗證 `jumpHost`（含自我／巢狀／循環引用檢查） |
| `DELETE` | `/api/servers/{id}` | 擴充 | 若正被其他 Server 作為跳板機引用，回傳 `409 SERVER_IN_USE` |
| `POST` | `/api/servers/{id}/test-connection` | 擴充 | 若啟用跳板機，改經跳板機通道測試並回傳分段診斷訊息 |
| `GET` | `/api/config/export` | 更新 | 匯出 `schemaVersion: 4` 整合設定檔 |
| `POST` | `/api/config/import` | 擴充 | 支援 `schemaVersion: 1, 2, 3, 4` 匯入並檢查跳板機引用完整性 |

-----

## 5. v1.3.0 驗收條件

除保留既有 `AC-01` ~ `AC-46` 驗收條件外，新增以下驗收條件：

| 編號 | 驗收條件 |
| :-: | :-: |
| AC-47 | Server 設定支援設定單層 `jumpHost`（引用既有 Server 作為跳板機）；驗證能正確阻擋自我引用與巢狀／循環引用，被作為跳板機引用的 Server 禁止刪除（`409 SERVER_IN_USE`），且複製 Server 時保留 `jumpHost`。 |
| AC-48 | 啟用 SSH 跳板機後，SFTP 連線測試與佈署上傳能經由真實跳板機 `direct-tcpip` 通道成功連線並傳送檔案至目標機（回傳分段診斷訊息）；若跳板機禁止 Port Forwarding，明確提示 `AllowTcpForwarding`；磁碟工作紀錄絕不外洩跳板機密碼。 |
| AC-49 | 設定載入、匯出與匯入完整支援 `schemaVersion: 4`，並完全向下相容 `v1.0.0` (`1`)、`v1.1.0` (`2`)、`v1.2.0` (`3`) 設定檔，自動補齊 `jumpHost` 預設結構，不影響既有佈署與 WebLogic Redeploy 功能。 |
