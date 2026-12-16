# Windows 本機 SFTP 檔案上傳工具 SPEC (v1.3.0)

## 1. 文件資訊

| 項目 | 內容 |
| :-: | :-: |
| 文件版本 | v1.3.0 |
| 系統名稱 | Windows 本機 SFTP 檔案上傳工具 |
| 適用平台 | Windows 10 x64 |
| 遠端平台 | Linux（SFTP / SSH Jump Host） / WebLogic Server（Management RESTful API） |
| 操作介面 | 本機瀏覽器 HTML UI |
| 傳輸與控制協定 | SFTP（直連或 SSH `direct-tcpip` 跳板通道）、HTTP/HTTPS（WebLogic REST API，可選走跳板通道） |
| 設定保存格式 | JSON（`schemaVersion: 4`，向下相容 `1`、`2`、`3`） |
| 系統定位 | 測試與內部環境使用的手動觸發檔案上傳與 WebLogic 多 AP 智慧佈署（更新／首次佈署並啟動）工具 |

### 1.1 版本迭代摘要（v1.2.0 → v1.3.0）

本文件以 `v1.2.0` 為基礎進行重大企業內網適配與 WebLogic 生命週期擴充，主要變更項目如下：

1. **SSH 跳板機連線通道（SSH Bastion / Jump Host Tunneling）**：
   - 解決目標主機（例如 `FA5EDAPB`）受資安列管、Windows 本機無法直接連入，必須經由跳板機（例如 `FA5EDLDT`）轉發連線的情境。
   - **引用既有 Server 作為跳板機（單一帳密來源）**：Server 設定新增 `jumpHost` 區塊，可直接選取 Server 清單中既有的跳板機（`jumpServerId`），無需重複維護同一台跳板機的 IP 與帳密；更換跳板機密碼時僅需修改一處。
   - **獨立控制轉發範圍（`tunnelWeblogic`）**：SFTP（Port 22）於啟用跳板機時透過純 Python Paramiko `direct-tcpip` 建立雙層 SSH 通道；WebLogic REST API（如 Port 7001）預設本機直連（`tunnelWeblogic: false`），若有需要亦可勾選同步經由 SSH 跳板通道轉發 HTTP/HTTPS 請求。
   - **安全防呆與分段診斷**：禁止自我引用、禁止循環引用（如 `A → B → A`）、限制最大跳板鏈長度（5 層）；被其他 Server 引用為跳板機時禁止刪除（`409 SERVER_IN_USE`）；連線測試回傳分段診斷訊息，並於跳板機禁用 `AllowTcpForwarding` 時給予明確提示。
2. **WebLogic AP 智慧佈署（既有更新 / 新 AP 首次佈署並啟動）**：
   - 解決 WebLogic Server 上閒置過久的 AP 被自動清除（`appDeployments` 紀錄與 `AdminServer/upload/...` 目錄同時不存在）時，原本僅能針對現有 AP 執行 Redeploy 而失敗的痛點。
   - **開啟確認佈署彈窗自動預檢（Smart Inspection）**：當選擇 WebLogic 模式（且啟用自動化操作）開啟確認彈窗或切換 AP 時，自動查詢 WebLogic 確認該 AP 是否仍存在：
     - **存在**：預設選中「**更新現有 AP (Redeploy)**」。
     - **不存在**：自動切換為「**新 AP 首次佈署並啟動 (Deploy & Start)**」。
     - 同時保留使用者於彈窗內手動檢視、覆寫動作與指定部署目標（Target）之彈性。
   - **新 AP 首次佈署並自動啟動完整生命週期**：
     - 透過 `POST /management/weblogic/{version}/edit/changeManager/startEdit` → `POST /edit/appDeployments`（`multipart/form-data` 上傳本機 `.ear`/`.war` + `model` 指定 `name` 與 `targets` `identity` + `Prefer: respond-async`）→ 輪詢進度 → `POST /edit/changeManager/activate`；任一步驟失敗或逾時立即 best-effort 呼叫 `cancelEdit` 釋放 Console Lock。
     - 完成 Activate 後（當 `autoStartOnDeploy == true`），檢查執行期狀態並呼叫 `POST /domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start` 確保新佈署的 AP 成功啟動（`STATE_ACTIVE`）。
   - **支援「純 REST 上傳佈署 (`rest_only`)」與「自動混合 (`auto`)」兩種上傳策略 (`uploadMode`)**：
     - `auto`（預設）：既有 AP 走 SFTP 上傳覆蓋 + REST Redeploy；新 AP 走 REST Multipart 直接上傳佈署並啟動。
     - `rest_only`：不論既有更新或新 AP 首次佈署，皆直接透過 WebLogic REST `multipart/form-data` 上傳與佈署，**免走 SFTP**（此模式下 `apTargets[].remotePath` 可留空，若有填寫仍用其 basename 作為上傳檔名）。
   - **即時讀取 WebLogic 可用 Targets & 彈窗快速回存**：
     - 提供 `GET /api/servers/{serverId}/weblogic/targets` 即時查詢 WebLogic Domain 的 Servers 與 Clusters 清單，供 Tab 2 設定頁面快速挑選（支援 `test1`~`test5`、`PC01` 等）並分辨 `servers` / `clusters` identity。
     - 確認佈署彈窗若為首次佈署，允許挑選或輸入 Target 並勾選「將此 Target 回存至此佈署設定」。
3. **完整向下相容（相容 `v1.0.0`、`v1.1.0`、`v1.2.0` 設定檔與匯入）**：
   - Schema 升級為 `schemaVersion: 4`，啟動載入與 `/api/config/import` 完整支援 `schemaVersion: 1, 2, 3, 4`，舊版設定自動無損補齊預設欄位，無需人工改檔即可執行。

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
       "jumpServerId": "",
       "tunnelWeblogic": false
     }
     ```
2. **`deployments.json` 向下相容**：
   - `v1.0.0` (`1`) 與 `v1.1.0` (`2`) 沿用 `v1.2.0` 自動轉型規則，並同步補齊 `v1.3.0` 新增之預設欄位。
   - `v1.2.0` (`3`) 的 `mode: "weblogic"` 設定檔若缺少 `v1.3.0` 新欄位，自動補齊如下預設值：
     - `uploadMode`: `"auto"`
     - `autoStartOnDeploy`: `true`
     - `deployPath`: `"/management/weblogic/{version}/edit/appDeployments"`
     - `startPath`: `"/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start"`
3. **歷史工作紀錄（`logs/deployments/*.json`）相容**：
   - 若舊版紀錄缺少 `server.jumpHost`、`weblogicRedeploy.actionRequested`、`weblogicRedeploy.actionExecuted` 等欄位，查詢 API 自動補齊預設顯示（直連 / `redeploy`），不影響歷史檢視。

-----

## 3. Server 設定與 SSH 跳板機規格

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
        "jumpServerId": "",
        "tunnelWeblogic": false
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
        "jumpServerId": "srv-fa5edldt",
        "tunnelWeblogic": false
      }
    }
  ]
}
```

### 3.2 `jumpHost` 驗證與安全規則

| 欄位 | 型態 | 必填 | 說明 |
| :-: | :-: | :-: | :-: |
| `enabled` | Boolean | 是 | 是否透過跳板機連線，預設 `false` |
| `jumpServerId` | String | 條件必填 | 當 `enabled == true` 時必填，須為 `servers.json` 中已存在之 Server ID |
| `tunnelWeblogic` | Boolean | 否 | WebLogic REST API 是否亦經由跳板機轉發，預設 `false`（本機可直連 7001 時維持關閉） |

**關聯完整性與防呆規則**：
1. 不可指定自身作為跳板機（`jumpServerId != server.id`）。
2. 沿 `jumpServerId` 向上追蹤不得形成循環（如 `A → B → A`），且最大跳板鏈深度不得超過 `5` 層；否則回傳 `400 CONFIG_INVALID`。
3. 當某台 Server 正在被其他 Server 引用為跳板機時，禁止刪除該跳板機，回傳 `409 SERVER_IN_USE`，並於 `details.referencedAsJumpBy` 列出引用清單。
4. 複製 Server（`copyFromServerId`）時完整帶入 `jumpHost` 設定。
5. 密碼隔離：跳板機解碼後密碼僅存在記憶體中供建立通道使用，絕不寫入工作紀錄檔或回傳於公開 API。

### 3.3 SSH 跳板通道連線與診斷行為

- 支援單層或多層串接（`Local → Jump_1 [→ Jump_N] → Target`），全程使用純 Python `paramiko` `direct-tcpip` Channel：
  - 先對跳板機建立 TCP 連線與 SSH Password 認證。
  - 由最後一層跳板機呼叫 `open_channel("direct-tcpip", (dest_host, dest_port), ("127.0.0.1", 0))` 開啟通道至目標主機。
  - 若為 SFTP：在該 `direct-tcpip` Channel 上建立目標機的 `paramiko.Transport` 與 `SFTPClient`。
  - 若為 WebLogic（僅當 `tunnelWeblogic == true` 時）：透過自訂 `_TunnelHTTPConnection` / `_TunnelHTTPSConnection` 將 HTTP/HTTPS Socket 導向 `direct-tcpip` Channel（保留原始 `Host` Header 與 TLS SNI）。
- 明確錯誤分類與診斷：
  - 跳板機帳密錯誤 → `[跳板機 {name} ({host}:{port})] 帳號或密碼認證失敗`。
  - 跳板機禁用 TCP Forwarding（`OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED`）→ 明確提示跳板機可能未開放 `AllowTcpForwarding`。
  - 跳板機無法連通目標（`OPEN_FAILED_CONNECT_FAILED`）→ 明確提示跳板機無法連線至目標位址與 Port。

-----

## 4. 佈署設定擴充規格 (`deployments.json`, `schemaVersion: 4`)

### 4.1 `weblogic` 模式新增欄位

| 欄位 | 型態 | 必填 | 預設值與說明 |
| :-: | :-: | :-: | :-: |
| `uploadMode` | String | 否 | `"auto"`（預設：既有走 SFTP + Redeploy；新 AP 走 REST Multipart 部署）或 `"rest_only"`（一律透過 WebLogic REST Multipart 上傳佈署，免走 SFTP） |
| `autoStartOnDeploy` | Boolean | 否 | 新 AP 首次佈署完成並 Activate 後，是否自動呼叫 Start API 啟動 AP，預設 `true` |
| `deployPath` | String | 否 | 首次佈署 API 路徑，預設 `"/management/weblogic/{version}/edit/appDeployments"` |
| `startPath` | String | 否 | 啟動 AP API 路徑，預設 `"/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start"` |

**欄位條件驗證規則**：
- `uploadMode` 必須為 `"auto"` 或 `"rest_only"`。
- 當 `uploadMode == "rest_only"` 時，`redeployEnabled` 必須為 `true`（若為 `false` 回傳 `400 CONFIG_INVALID`）。
- **`apTargets[].remotePath` 條件必填**：
  - 當 `uploadMode == "auto"` 或 `redeployEnabled == false` 時：`remotePath` 必填且須符合 Linux 絕對路徑格式。
  - 當 `uploadMode == "rest_only"` 且 `redeployEnabled == true` 時：`remotePath` 可留空 `""`；若有填寫則須為合法 Linux 絕對路徑（僅用於推導上傳時的檔案名稱）。

-----

## 5. WebLogic AP 智慧佈署、首次佈署與啟動流程

### 5.1 佈署前存在性偵測（`GET /api/profiles/{profileId}/weblogic-status`）

- 查詢參數：`apTargetId`（單 AP 設定可省略）。
- 流程：
  1. 呼叫 `GET /management/weblogic/{version}/domainConfig/appDeployments/{app}?links=none&fields=name,targets,sourcePath`。
  2. 若回傳 HTTP `200`：`exists = true`、`recommendedAction = "redeploy"`，並 best-effort 查詢 `appDeploymentRuntimes/{app}` 取得執行狀態（如 `STATE_ACTIVE`）與既有 `targets`。
  3. 若回傳 HTTP `404`：`exists = false`、`recommendedAction = "deploy"`（代表該 AP 尚未部署或已因閒置被清除）。
  4. 若回傳 HTTP `401`/`403` 或發生網路逾時／連線異常：回傳錯誤狀態與明確訊息（絕不誤判為「AP 不存在」）。
  5. 同時 best-effort 查詢可用 Targets 清單（`servers` + `clusters`）一併回傳給前端彈窗。

### 5.2 啟動佈署 API 擴充（`POST /api/deployments`）

```json
{
  "profileId": "prof-5ef874bc",
  "apTargetId": "ap-7011a1b2",
  "deployAction": "auto",
  "targetsOverride": "test1",
  "saveTargetToProfile": true
}
```

| 欄位 | 型態 | 預設值 | 說明 |
| :-: | :-: | :-: | :-: |
| `profileId` | String | 必填 | 佈署設定 ID |
| `apTargetId` | String | 條件必填 | `weblogic` 多 AP 模式下欲執行之單一 AP ID |
| `deployAction` | String | `"redeploy"` | `"redeploy"`（預設，向下相容 v1.2.0 呼叫端：更新既有 AP）、`"auto"`（執行時自動依存在性判定）、`"deploy"`（強制新 AP 首次佈署）；前端彈窗會預檢後明確傳入選定動作或 `"auto"` |
| `targetsOverride` | String | `""` | 此次執行覆寫的部署目標（逗號分隔，如 `"test1"`、`"PC01"`）；留空則沿用設定檔中該 AP 的 `targets` |
| `saveTargetToProfile` | Boolean | `false` | 若為 `true` 且 `targetsOverride` 非空，啟動前將新 Target 原子回存至該 AP 的設定檔欄位 |

### 5.3 執行分支與行為

1. **`effective_action == "redeploy"` 且 `uploadMode == "auto"`**：
   - SFTP 上傳（若 Server 啟用跳板機則走 SSH Tunnel）→ 成功後依 `redeployEnabled` 呼叫 JSON Redeploy。
   - `actionExecuted` 記錄為 `"redeploy"`。
2. **`effective_action == "redeploy"` 且 `uploadMode == "rest_only"`**：
   - 跳過 SFTP，直接使用 `POST /edit/appDeployments/{app}/redeploy`（`multipart/form-data`，包含 `model` 與 `sourcePath` 檔案串流 + `Prefer: respond-async`）→ 輪詢完成。
   - `files[0]` 標記為透過 WebLogic REST 上傳完成並記錄實際檔案大小；`actionExecuted` 記錄為 `"redeploy_rest"`。
3. **`effective_action == "deploy"`（新 AP 首次佈署）**：
   - **前置檢查**：有效 `targets` 必填非空（如 `test1`、`PC01`），若為空直接回傳錯誤；本機來源檔案必須存在。
   - **Target Identity 解析**：查詢 `domainConfig/servers` 與 `domainConfig/clusters`，自動將 `"test1"` 轉為 `{"identity": ["servers", "test1"]}` 或將 `"Cluster1"` 轉為 `{"identity": ["clusters", "Cluster1"]}`（亦支援手動前綴 `server:xxx` / `cluster:xxx`）。
   - **上傳檔名對齊**：若該 AP 有填寫 `remotePath`，取其檔名（例如 `PMCForcastSystemEAR_7011.ear`）；否則使用 `{appName}{副檔名}`，確保 WebLogic 自動建立標準上傳目錄並方便未來切回 SFTP + Redeploy。
   - **WebLogic REST 執行步驟**：
     1. `POST /management/weblogic/{version}/edit/changeManager/startEdit`
     2. `POST {deployPath}`（`multipart/form-data`: `model` + `sourcePath` + `Prefer: respond-async`）並輪詢 job 至完成
     3. `POST /management/weblogic/{version}/edit/changeManager/activate` 並輪詢至完成
     4. *失敗安全保護*：若步驟 2 或 3 失敗或逾時，立即 best-effort 呼叫 `POST /management/weblogic/{version}/edit/changeManager/cancelEdit` 釋放 edit lock。
     5. 若 `autoStartOnDeploy == true`：檢查 `appDeploymentRuntimes/{app}` 狀態，若非 `STATE_ACTIVE` 則呼叫 `POST {startPath}`（`{"targets": [...]}` + `Prefer: respond-async`）並輪詢至完成。
   - `actionExecuted` 記錄為 `"deploy_and_start"`（或未自動啟動時為 `"deploy"`）。

-----

## 6. API 變更與新增總覽

| Method | Path | 狀態 | 說明 |
| :-: | :-: | :-: | :-: |
| `GET` | `/api/servers` | 擴充 | 公開清單新增 `jumpHost`（含 `jumpServerName`）與 `referencedAsJumpBy` |
| `POST` / `PUT` | `/api/servers` | 擴充 | 支援保存與驗證 `jumpHost`（含自我／循環引用檢查） |
| `DELETE` | `/api/servers/{id}` | 擴充 | 若正被其他 Server 作為跳板機引用，回傳 `409 SERVER_IN_USE` |
| `POST` | `/api/servers/{id}/test-connection` | 擴充 | 若啟用跳板機，改經跳板機通道測試並回傳分段診斷訊息 |
| `POST` | `/api/servers/{id}/test-weblogic` | 擴充 | 若啟用 `tunnelWeblogic`，改經跳板機通道測試並回傳分段診斷訊息 |
| `GET` | `/api/servers/{id}/weblogic/targets` | **新增** | 即時查詢 WebLogic Domain 可用 `servers` 與 `clusters` 清單 |
| `GET` | `/api/profiles/{id}/weblogic-status` | **新增** | 偵測指定 AP (`apTargetId`) 於 WebLogic 是否存在、目前狀態、建議動作與可用 Targets |
| `POST` / `PUT` | `/api/profiles` | 擴充 | 支援 `uploadMode`、`autoStartOnDeploy`、`deployPath`、`startPath` 及 `rest_only` 模式空 `remotePath` |
| `POST` | `/api/deployments` | 擴充 | 支援 `deployAction`、`targetsOverride`、`saveTargetToProfile` |
| `GET` | `/api/config/export` | 更新 | 匯出 `schemaVersion: 4` 整合設定檔 |
| `POST` | `/api/config/import` | 擴充 | 支援 `schemaVersion: 1, 2, 3, 4` 匯入並檢查跳板機引用完整性 |

-----

## 7. v1.3.0 驗收條件

除保留既有 `AC-01` ~ `AC-46` 驗收條件外，新增以下驗收條件：

| 編號 | 驗收條件 |
| :-: | :-: |
| AC-47 | Server 設定支援設定 `jumpHost`（引用既有 Server 作為跳板機與獨立 `tunnelWeblogic` 開關）；驗證能正確阻擋自我引用與循環引用，且被作為跳板機引用的 Server 禁止刪除（`409 SERVER_IN_USE`）。 |
| AC-48 | 啟用 SSH 跳板機後，SFTP 連線測試與佈署上傳能經由真實跳板機 `direct-tcpip` 通道成功連線並傳送檔案至目標機；若跳板機禁止 Port Forwarding，回傳明確提示訊息。 |
| AC-49 | 當 `jumpHost.tunnelWeblogic == true` 時，WebLogic 連線測試與 REST API 呼叫能經由 SSH 跳板機通道轉發至內網 WebLogic Admin Server；當 `tunnelWeblogic == false` 時維持本機直連。 |
| AC-50 | 新增 `GET /api/servers/{id}/weblogic/targets` 可即時取得 WebLogic Domain 的 Servers 與 Clusters 清單。 |
| AC-51 | 新增 `GET /api/profiles/{id}/weblogic-status` 可偵測目標 AP 存在與否（HTTP 200 回傳 `redeploy` 建議；HTTP 404 回傳 `deploy` 建議；401/連線失敗明確報錯不誤判）。 |
| AC-52 | 當執行新 AP 首次佈署（`deploy`）時，完整執行 `startEdit → POST /edit/appDeployments (multipart + identity targets) → activate → 自動啟動 AP (start)`；若失敗則自動呼叫 `cancelEdit` 釋放鎖定，且工作紀錄不外洩任何密碼。 |
| AC-53 | 支援 `deployAction="auto"` 智慧判定（依 AP 是否存在自動選用 Redeploy 或 Deploy & Start），並支援確認佈署時 `targetsOverride` 覆寫與 `saveTargetToProfile` 回存至設定檔。 |
| AC-54 | 支援 `uploadMode="rest_only"`（純 WebLogic REST 上傳並 Redeploy / Deploy，不建立 SFTP 連線，且允許 `apTargets[].remotePath` 留空）。 |
| AC-55 | 設定載入、匯出與匯入完整支援 `schemaVersion: 4`，並完全向下相容 `v1.0.0` (`1`)、`v1.1.0` (`2`)、`v1.2.0` (`3`) 設定檔，自動補齊 `jumpHost` 與 `weblogic` 預設欄位。 |
