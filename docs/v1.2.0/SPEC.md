# Windows 本機 SFTP 檔案上傳工具 SPEC (v1.2.0)

## 1. 文件資訊

| 項目 | 內容 |
| :-: | :-: |
| 文件版本 | v1.2.0 |
| 系統名稱 | Windows 本機 SFTP 檔案上傳工具 |
| 適用平台 | Windows 10 x64 |
| 遠端平台 | Linux（SFTP） / WebLogic Server（Management RESTful API） |
| 操作介面 | 本機瀏覽器 HTML UI |
| 傳輸與控制協定 | SFTP、HTTP/HTTPS（WebLogic REST API） |
| 設定保存格式 | JSON（`schemaVersion: 3`，向下相容 `1`、`2`） |
| 系統定位 | 測試與內部環境使用的手動觸發檔案上傳與 WebLogic 多 AP 部署重啟工具 |

### 1.1 版本迭代摘要（v1.1.0 → v1.2.0）

本文件以 `v1.1.0` 為基礎進行功能擴充與互動優化，主要變更項目如下：

1. **佈署設定雙模式重構（一般檔案上傳 vs. WebLogic 多 AP 佈署）**：
   - 解決「同一份編譯產物（如 `.ear` / `.war`）需佈署至同一台 Server 下多個不同 WebLogic AP（如 `7011`、`7013`、`7015`、`7019`、`7802`），導致必須重複建立多組設定檔」的痛點。
   - 佈署設定（Deployment Profile）新增 `mode` 欄位，區分為：
     - **`standard`（一般檔案上傳模式）**：維持既有 1 至多筆本機與遠端檔案對應（適用於一般 JAR、設定檔、CSV 等純 SFTP 上傳）。
     - **`weblogic`（WebLogic 多 AP 佈署模式）**：共用同一份本機來源佈署檔（`localPath`）、目標 Server 與**共用的單一自動重啟開關（`redeployEnabled`）**，於單一設定檔內維護多筆 **AP 目標清單（`apTargets`）**；每筆 AP 僅需維護 AP 代碼（如 `7011`）、遠端上傳路徑（`remotePath`）、WebLogic AP 名稱（`appName`）與選填之 `targets`。
   - 提供 **`{ap}` 變數範本快速產生器**：可設定遠端路徑範本與 AP 名稱範本（如 `.../PMCForcastSystemEAR_{ap}.ear` 與 `PMCForcastSystemEAR_{ap}`），輸入一組或多組 AP 代碼即可批次產生或更新 AP 項目，並支援產生後逐筆個別微調。
2. **單選目標 AP 觸發佈署流程**：
   - 針對 `weblogic` 模式的佈署設定，每次觸發佈署工作時由使用者**單選其中 1 個 AP** 執行（可從「1. 觸發佈署與進度」快速卡片直接點選特定 AP 按鈕，或於「確認佈署彈窗」內單選切換目標 AP）。
   - 單次工作僅針對所選定的單一 AP 執行 SFTP 檔案上傳，並依該設定檔共用的 `weblogic.redeployEnabled` 開關決定上傳成功後是否自動對該 AP 執行 WebLogic Redeploy。
   - 即時進度面板與歷史工作紀錄完整保存並顯示本次執行的目標 AP 資訊（如 `PMCForcastSystem [AP: 7011]`）。
3. **設定檔複製功能（表單草稿模式）**：
   - **佈署設定複製**：於清單點擊「複製」後，將原設定完整帶入右側表單進入新增草稿狀態（名稱預設附加 ` (複製)`），確認修改並按下保存後才正式建立新設定。
   - **Server 設定複製（安全繼承密碼）**：於清單點擊「複製」後，將原 Server 連線資訊帶入右側表單（名稱預設附加 ` (複製)`）；若使用者未重新輸入 SFTP 密碼或 WebLogic 密碼，保存時由後端自動沿用來源 Server 的 Base64 密碼，全程不在前端或 API 暴露密碼明文與密文。
4. **設定檔前後排序功能（按鈕 + 滑鼠拖曳）**：
   - **佈署設定清單**與 **Server 清單**皆同時支援「`↑` 上移 / `↓` 下移」按鈕與「滑鼠拖曳排序（Drag & Drop）」。
   - 調整順序後立即透過 API 原子寫入 `deployments.json` / `servers.json`，並即時同步至「1. 觸發佈署與進度」快速清單與「目標 Server」下拉選單順序。
   - `weblogic` 模式表單內的 AP 目標清單（`apTargets`）亦支援上移、下移與拖曳排序。
5. **完整向下相容（相容 v1.0.0 與 v1.1.0 設定檔及匯入功能）**：
   - 啟動載入與「匯入設定（`/api/config/import`）」完整支援 `schemaVersion: 1`（`v1.0.0`）、`schemaVersion: 2`（`v1.1.0`）與 `schemaVersion: 3`（`v1.2.0`）。
   - 匯入或載入 `v1.1.0` 設定檔時，自動將啟用 WebLogic 的單檔 Profile 無損轉換為 `v1.2.0` 的 `weblogic` 模式（自動推導 AP 代碼與 `{ap}` 範本），未啟用 WebLogic 的 Profile 則轉為 `standard` 模式，無須人工改檔即可正常編輯與觸發佈署。

-----

## 2. 目標與功能範圍

### 2.1 v1.2.0 功能範圍總覽

- **Server 設定管理**：
  - SFTP 連線資訊與選填之 WebLogic Admin REST 連線資訊管理。
  - SFTP 連線測試、WebLogic REST API 連線測試。
  - **新增**：從既有 Server 複製至表單草稿（支援未改密碼時後端安全沿用原密碼）。
  - **新增**：Server 清單拖曳排序與上/下移按鈕即時保存，同步影響佈署設定之 Server 下拉選單順序。
- **佈署設定管理（雙模式）**：
  - `standard` 模式：多筆檔案對應（本機路徑 → 遠端路徑）純 SFTP 上傳。
  - `weblogic` 模式：單一本機佈署檔 + 共用單一 Redeploy 開關 + 多筆 AP 目標設定（含 `{ap}` 範本批次產生器、AP 順序調整）。
  - **新增**：從既有佈署設定複製至表單草稿。
  - **新增**：佈署設定清單拖曳排序與上/下移按鈕即時保存，同步影響觸發佈署頁卡片順序。
- **觸發佈署與工作執行**：
  - `standard` 模式：確認檔案清單後逐檔上傳。
  - `weblogic` 模式：單選本次欲佈署之 1 個 AP，確認目標路徑與 Redeploy 設定後執行上傳與（選配）AP 重啟。
  - 單一背景工作鎖定（禁止並行佈署）、即時進度與終端機風格 WebLogic 日誌顯示。
- **設定備份與歷史紀錄**：
  - 整合匯出（`schemaVersion: 3`）與匯入（支援 `overwrite` 覆蓋、`merge` 合併，向下相容 `schemaVersion: 1, 2, 3`）。
  - 歷史佈署紀錄分頁查詢與明細檢視（台灣時區 `UTC+8`，格式 `yyyy-mm-dd hh24:mi:ss`）。

-----

## 3. 設定資料模型與向下相容規範

### 3.1 Schema 版本定義

| 版本號 (`schemaVersion`) | 對應軟體版本 | 支援狀態 |
| :-: | :-: | :-: |
| `1` | v1.0.0 | 讀取與匯入完全相容，保存時自動升級為 `3` |
| `2` | v1.1.0 | 讀取與匯入完全相容，保存時自動升級為 `3` |
| `3` | v1.2.0（當前最新） | 預設讀寫與匯出版本 |

- 若 `schemaVersion` 非純整數或不在支援集合 `{1, 2, 3}` 內，依既有安全規範回傳 `CONFIG_INVALID`，且絕不覆蓋原損毀檔案。

### 3.2 `v1.0.0` / `v1.1.0` 佈署設定自動轉型規則（Backward Compatibility）

當系統於**啟動讀取 `deployments.json`** 或透過 **`POST /api/config/import` 匯入舊版設定檔**（`schemaVersion: 1` 或 `2`，或單筆 Profile 未包含 `mode` 欄位）時，依下列規則自動正規化為 `v1.2.0` 結構：

1. **判定為 `weblogic` 模式之條件**：
   - 舊版 Profile 的 `files` 陣列長度為 `1`，且舊版 `weblogicRedeploy.enabled == true`（或 `weblogicRedeploy.appName` 非空白）。
   - **轉換對應方式**：
     - `mode` 設為 `"weblogic"`。
     - `weblogic.localPath` 取自 `files[0].localPath`。
     - `weblogic.redeployEnabled` 取自 `bool(weblogicRedeploy.enabled)`。
     - **自動推導 `apCode`**：
       1. 若 Profile `name` 開頭符合 `^(?:\(|\[)([^)\]]+)(?:\)|\])`（例如 `"(7011) PMCForcastSystem"`），擷取括號內字串 `"7011"` 作為 `apCode`。
       2. 否則若 `appName` 結尾符合 `[_-]([A-Za-z0-9]+)$`（例如 `"PMCForcastSystemEAR_7011"`），擷取 `"7011"` 作為 `apCode`。
       3. 否則以 `appName` 本身（若非空）或 `"AP1"` 作為 `apCode`。
     - **自動推導範本字串（方便後續直接擴充其他 AP）**：
       - 若推導出之 `apCode` 出現在 `files[0].remotePath` 中，自動將該字串替換為 `{ap}` 填入 `weblogic.remotePathTemplate`（例如 `"/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_{ap}.ear/app/PMCForcastSystemEAR_{ap}.ear"`）；否則預設填入 `files[0].remotePath`。
       - 若 `apCode` 出現在 `appName` 中，自動替換為 `{ap}` 填入 `weblogic.appNameTemplate`（例如 `"PMCForcastSystemEAR_{ap}"`）；否則預設填入 `appName`。
     - 建立 1 筆 `weblogic.apTargets[0]`：
       - `id`: 自動產生 `"ap-xxxxxxxx"`
       - `apCode`: 推導出之 AP 代碼
       - `remotePath`: `files[0].remotePath`
       - `appName`: `weblogicRedeploy.appName`
       - `targets`: `weblogicRedeploy.targets`
     - `weblogic.timeoutSeconds`、`weblogic.redeployPath`、`weblogic.requestBodyJson` 完整繼承原 `weblogicRedeploy` 對應欄位。
2. **判定為 `standard` 模式之條件**：
   - 舊版 Profile 未啟用 `weblogicRedeploy`（`enabled == false` 且 `appName == ""`），例如 `Loader_PMC_RL_jar`、`Loader_PMC_MQ_jar (Mapping File)`，或尚未開啟 Redeploy 的單檔設定（使用者匯入後可隨時在編輯介面一鍵切換為 `weblogic` 模式並保留原路徑）。
   - `mode` 設為 `"standard"`，完整保留原 `files` 陣列。
   - **邊界相容保護**：若舊版設定檔中存在罕見的「多筆檔案（`files.length > 1`）同時 `weblogicRedeploy.enabled == true`」紀錄，為確保 100% 無損載入不報錯，保留其 `mode: "standard"` 與附掛之 `legacyWeblogicRedeploy` 執行能力；在 UI 編輯並另存為新版模式時再轉為標準結構。
3. **舊版歷史工作紀錄（`logs/deployments/*.json`）相容**：
   - 若舊版工作紀錄無 `mode` 或 `selectedAp` 欄位，查詢 API 自動補齊預設值（`selectedAp: null`），前端正常顯示不報錯。

-----

## 4. Server 設定、複製與排序規格

### 4.1 檔案：`servers.json`（`schemaVersion: 3`）

`servers` 陣列在檔案中的**物理排列順序**即為系統全域的顯示與選單順序：

```json
{
  "schemaVersion": 3,
  "servers": [
    {
      "id": "srv-b559eb74",
      "name": "PMC WebLogic AP Server",
      "host": "192.168.10.50",
      "port": 22,
      "username": "weblogic",
      "passwordBase64": "dGVzdC1wYXNzd29yZA==",
      "weblogic": {
        "adminUrl": "http://fa5edapb:7001",
        "username": "system",
        "passwordBase64": "aWFtdGVzdGluZzEyMw==",
        "restVersion": "12.2.1.3.0"
      }
    }
  ]
}
```

### 4.2 Server 複製（表單草稿與安全密碼繼承）

1. **前端操作流程**：
   - 於「3. Server 設定管理」清單點擊某筆 Server 的「**複製**」按鈕。
   - 右側表單切換為「**複製新增 Server（來源：`<原名稱>`）**」草稿狀態：
     - `id` 清空（視為新增請求），但前端狀態記錄 `copyFromServerId = "<原 Server ID>"`。
     - `Server 顯示名稱` 預填為 `"<原名稱> (複製)"`。
     - `SFTP Host`、`SFTP Port`、`SFTP 登入帳號`、`WebLogic Admin URL`、`REST 版本`、`WebLogic 帳號` 皆帶入來源 Server 的值。
     - `SFTP 登入密碼` 與 `WebLogic 密碼` 輸入框保持空白，Placeholder 與提示文字顯示：「*留空將自動沿用來源 Server 密碼；輸入新值則使用新密碼*」。
   - 若使用者點擊「+ 新增 Server」或「清空重置」，則清除 `copyFromServerId` 狀態，恢復一般新增模式（密碼為必填）。
2. **後端 `POST /api/servers` 密碼繼承邏輯**：
   - 新增選填請求欄位 `copyFromServerId`（字串）。
   - 當 `copyFromServerId` 有提供時：
     - 後端驗證該來源 Server 是否存在（若不存在回傳 `404 SERVER_NOT_FOUND`）。
     - 若請求未提供 `password`（或為空字串），自動沿用來源 Server 的 `passwordBase64`；若有提供非空 `password`，則以新密碼編碼保存。
     - 若請求的 `weblogic.adminUrl` 非空，且未提供 `weblogic.password`（或為空字串）：若來源 Server 已有 `weblogic.passwordBase64` 則自動沿用之，否則回傳 `400 CONFIG_INVALID` 要求輸入 WebLogic 密碼。

### 4.3 Server 排序（`PUT /api/servers/reorder`）

- **請求格式**：
  ```json
  {
    "serverIds": ["srv-b559eb74", "srv-17b8a50c", "srv-510db146"]
  }
  ```
- **驗證規則**：
  1. `serverIds` 必須為字串陣列，不含重複 ID。
  2. `serverIds` 的集合必須與目前系統中所有 Server ID 集合**完全一致**（筆數相同、無未知 ID、無遺漏 ID），否則回傳 `400 CONFIG_INVALID`。
- **保存與連動**：
  - 依 `serverIds` 指定順序重排記憶體與 `servers.json`（透過原子寫入保存）。
  - 前端重新渲染「3. Server 設定管理」清單，並同步更新「2. 佈署設定管理」表單內的「目標 Server」下拉選單順序。

-----

## 5. 佈署設定（雙模式、複製與排序）規格

### 5.1 檔案：`deployments.json`（`schemaVersion: 3`）

`deploymentProfiles` 陣列在檔案中的**物理排列順序**即為「1. 觸發佈署與進度」與「2. 佈署設定管理」的顯示順序。以下展示兩種模式的完整 JSON 結構：

```json
{
  "schemaVersion": 3,
  "deploymentProfiles": [
    {
      "id": "prof-5ef874bc",
      "name": "PMCForcastSystem",
      "mode": "weblogic",
      "serverId": "srv-b559eb74",
      "weblogic": {
        "localPath": "D:\\GitProject\\Common\\Intellij\\out\\artifacts\\PMCForcastSystemEAR\\PMCForcastSystemEAR.ear",
        "redeployEnabled": true,
        "remotePathTemplate": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_{ap}.ear/app/PMCForcastSystemEAR_{ap}.ear",
        "appNameTemplate": "PMCForcastSystemEAR_{ap}",
        "timeoutSeconds": 300,
        "redeployPath": "/management/weblogic/{version}/edit/appDeployments/{app}/redeploy",
        "requestBodyJson": "",
        "apTargets": [
          {
            "id": "ap-7011a1b2",
            "apCode": "7011",
            "remotePath": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7011.ear/app/PMCForcastSystemEAR_7011.ear",
            "appName": "PMCForcastSystemEAR_7011",
            "targets": ""
          },
          {
            "id": "ap-7013c3d4",
            "apCode": "7013",
            "remotePath": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7013.ear/app/PMCForcastSystemEAR_7013.ear",
            "appName": "PMCForcastSystemEAR_7013",
            "targets": ""
          },
          {
            "id": "ap-7015e5f6",
            "apCode": "7015",
            "remotePath": "/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7015.ear/app/PMCForcastSystemEAR_7015.ear",
            "appName": "PMCForcastSystemEAR_7015",
            "targets": ""
          }
        ]
      }
    },
    {
      "id": "prof-4244556c",
      "name": "Loader_PMC_MQ_jar (Mapping File)",
      "mode": "standard",
      "serverId": "srv-510db146",
      "files": [
        {
          "id": "file-94842d05",
          "localPath": "D:\\GitProject\\Data\\Intellij_year\\Project\\2022\\out\\artifacts\\Loader_PMC_jar\\Loader_PMC.jar",
          "remotePath": "/data/loader/mntfs/pmc/Loader_PMC/Loader_PMC_MQ.jar"
        },
        {
          "id": "file-4588657a",
          "localPath": "D:\\GitProject\\Data\\PPA\\2022\\Loader_PMC\\src\\MappingFile\\BPA_ASSY_PURCHASE_PRICE.csv",
          "remotePath": "/data/loader/mntfs/pmc/Loader_PMC/inbox/AY/MappingFile/SAP-BPA_ASSY_PURCHASE_PRICE/BPA_ASSY_PURCHASE_PRICE.csv"
        }
      ]
    }
  ]
}
```

### 5.2 佈署設定欄位與驗證規則

#### 共用頂層欄位

| 欄位 | 型態 | 必填 | 規則 |
| :-: | :-: | :-: | :-: |
| `id` | String | 是 | 唯一識別碼（新增時由後端自動產生 `prof-xxxxxxxx`） |
| `name` | String | 是 | 非空白顯示名稱 |
| `mode` | String | 是 | `"standard"`（一般檔案上傳）或 `"weblogic"`（WebLogic 多 AP 佈署） |
| `serverId` | String | 是 | 必須對應 `servers.json` 中已存在的 Server ID |

#### 當 `mode == "standard"` 時

| 欄位 | 型態 | 必填 | 規則 |
| :-: | :-: | :-: | :-: |
| `files` | Array | 是 | 至少包含 1 筆檔案對應；每筆含 `id`、`localPath`（Windows 絕對檔案路徑）、`remotePath`（Linux 絕對檔案路徑，同一 Profile 內不得重複） |

#### 當 `mode == "weblogic"` 時（`weblogic` 物件）

| 欄位 | 型態 | 必填 | 規則與預設值 |
| :-: | :-: | :-: | :-: |
| `localPath` | String | 是 | 共用的本機來源佈署檔絕對路徑（如 `D:\...\PMCForcastSystemEAR.ear`），驗證規則同一般 `localPath` |
| `redeployEnabled` | Boolean | 是 | 同一顆佈署檔共用的單一開關：SFTP 上傳成功後是否自動對所選 AP 觸發 WebLogic Redeploy，預設 `true` |
| `remotePathTemplate` | String | 選填 | UI 批次產生 AP 用的遠端路徑範本（支援 `{ap}` 變數），預設 `""`，隨設定檔保存以便日後擴充 AP |
| `appNameTemplate` | String | 選填 | UI 批次產生 AP 用的 WebLogic AP 名稱範本（支援 `{ap}` 變數），預設 `""` |
| `timeoutSeconds` | Integer | 是 | Redeploy 輪詢等待逾時秒數，預設 `300`，範圍 `10`–`3600` |
| `redeployPath` | String | 是 | Redeploy API 路徑，預設 `"/management/weblogic/{version}/edit/appDeployments/{app}/redeploy"` |
| `requestBodyJson` | String | 選填 | 自訂 Request Body JSON 字串；若有填寫必須為合法 JSON 格式，預設 `""` |
| `apTargets` | Array | 是 | 至少包含 1 筆 AP 目標設定（陣列順序即顯示順序） |

#### `weblogic.apTargets[]` 單筆欄位定義

| 欄位 | 型態 | 必填 | 規則 |
| :-: | :-: | :-: | :-: |
| `id` | String | 是 | 單一 Profile 內唯一之 AP 目標識別碼（如 `ap-7011a1b2`，新增時若未提供由後端自動產生） |
| `apCode` | String | 是 | 非空白之 AP 代碼／顯示標籤（例如 `"7011"`、`"7013"`、`"7802"`）；**同一組 Profile 內 `apCode` 不得重複** |
| `remotePath` | String | 是 | 該 AP 對應之遠端 Linux 絕對檔案路徑（驗證規則同一般 `remotePath`） |
| `appName` | String | 條件必填 | 該 AP 於 WebLogic `appDeployments` 的名稱（如 `"PMCForcastSystemEAR_7011"`）；當 `weblogic.redeployEnabled == true` 時為必填非空白 |
| `targets` | String | 選填 | 該 AP 之部署目標（逗號分隔，如 `"AdminServer,Cluster1"`）；留空代表送出 `{}` 沿用現有 targets |

**跨欄位保存驗證規則**：
- 當 `mode == "weblogic"` 且 `weblogic.redeployEnabled == true` 時：
  1. `apTargets` 中每一筆的 `appName` 皆為必填非空白。
  2. 所選定的 `serverId` 必須已在 Server 設定中完整配置 WebLogic Admin 連線資訊（`adminUrl`、`username`、密碼）；否則拒絕保存並提示先完成 Server 的 WebLogic 設定。
- 反之，若某台 Server 正被 `weblogic.redeployEnabled == true` 的 Profile 引用，禁止在修改該 Server 時清空其 WebLogic Admin 連線設定。

### 5.3 `{ap}` 變數範本快速產生器（UI 輔助設計）

為讓使用者在建立或維護多 AP 設定時極速完成設定，於右側表單選擇 `WebLogic 多 AP 佈署` 模式時提供「**`{ap}` 範本快速帶入工具**」區塊：

1. 使用者填寫（或由系統在載入/切換時預填）：
   - **遠端路徑範本 (`remotePathTemplate`)**：例如 `/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_{ap}.ear/app/PMCForcastSystemEAR_{ap}.ear`
   - **AP 名稱範本 (`appNameTemplate`)**：例如 `PMCForcastSystemEAR_{ap}`
   - **批次輸入 AP 代碼**：例如輸入 `7011, 7013, 7015, 7019, 7802`（支援逗號或空白分隔）。
2. 點擊「**依範本產生 / 更新 AP**」按鈕後：
   - 依序解析每個 AP 代碼（去除空白與重複值）：
     - 若下方 `apTargets` 清單尚無該 `apCode`，自動新增一筆 AP 項目，將範本中的 `{ap}` 取代為該代碼填入 `remotePath` 與 `appName`。
     - 若下方 `apTargets` 清單已存在相同 `apCode`，則更新其 `remotePath` 與 `appName`（保留原有的 `id` 與 `targets`）。
3. 產生後，下方 `apTargets` 清單中的每一筆欄位（`apCode`、`remotePath`、`appName`、`targets`）**皆可獨立手動微調**（應付少數特例路徑不規則的情況），亦可單筆新增、刪除、上移、下移或拖曳排序。
4. **模式切換友善保留**：當使用者在表單內將既有 `standard` 設定切換為 `weblogic` 模式時，若 `weblogic.localPath` 為空，自動將原 `files[0].localPath` 與 `files[0].remotePath` 帶入，免重新剪貼路徑。

### 5.4 佈署設定複製與排序

1. **複製佈署設定（表單草稿模式）**：
   - 於「2. 佈署設定管理」清單點擊某筆設定的「**複製**」按鈕。
   - 右側表單載入該筆設定的所有內容（包含 `mode`、`serverId`、檔案清單或 `weblogic` 範本、`redeployEnabled` 與所有 `apTargets`），清空隱藏的 `profile-id-input` 與內部項目 `id`，將名稱預填為 `"<原名稱> (複製)"`，表單標題顯示「**複製新增佈署設定（來源：`<原名稱>`）**」。
   - 使用者可修改名稱、Server 或增刪 AP 後點擊「保存佈署設定」，透過 `POST /api/profiles` 正式新增。
2. **佈署設定排序（`PUT /api/profiles/reorder`）**：
   - 請求格式：`{ "profileIds": ["prof-1", "prof-2", ...] }`。
   - 驗證 `profileIds` 無重複且與現有所有 Profile ID 集合完全一致後，依新順序原子寫入 `deployments.json`。
   - 同步更新「2. 佈署設定管理」表格與「1. 觸發佈署與進度」左側快速卡片順序。

-----

## 6. 觸發佈署（單選 AP）與執行紀錄規格

### 6.1 觸發佈署 UI 流程（單次佈署單選 1 個 AP）

1. **Tab 1「選擇佈署設定執行上傳」快速清單**：
   - 若為 `standard` 模式：顯示目標 Server 與檔案筆數，點擊「準備佈署」開啟確認彈窗。
   - 若為 `weblogic` 模式：
     - 顯示該 Profile 是否啟用自動 Redeploy 標籤，並在卡片上直接呈現所有 AP 代碼的快捷按鈕（例如：`[7011]` `[7013]` `[7015]` `[7019]` `[7802]`）。
     - 點擊任一 AP 按鈕（如 `[7013]`）可直接開啟確認佈署彈窗並**預選 `7013`**；若直接點擊右側「準備佈署」按鈕，則開啟確認佈署彈窗並預設選中第 1 個 AP。
2. **確認佈署彈窗（Confirm Deploy Modal）**：
   - 當目標設定為 `weblogic` 模式時，彈窗上方顯示「**選擇本次佈署目標 AP（單選）**」區塊，列出該 Profile 下所有 `apTargets` 供單選切換。
   - 切換單選的 AP 時，彈窗即時連動更新：
     - 即將上傳之單筆檔案對應（`weblogic.localPath` → 該 AP 的 `remotePath`）。
     - WebLogic Redeploy 狀態提示：若 `weblogic.redeployEnabled == true`，顯示醒目警告（將對 `<adminUrl>` 的 `<appName>` 執行 Redeploy）；若 `weblogic.redeployEnabled == false`，明確標示「本次僅執行 SFTP 檔案上傳，不自動重啟 WebLogic AP」。

### 6.2 啟動佈署 API（`POST /api/deployments`）

- **請求格式**：
  ```json
  {
    "profileId": "prof-5ef874bc",
    "apTargetId": "ap-7011a1b2"
  }
  ```
- **驗證與執行規則**：
  1. 當目標 Profile 為 `mode == "standard"` 時：`apTargetId` 不需傳入（忽略或為 `null`），依 `files` 清單逐檔執行上傳。
  2. 當目標 Profile 為 `mode == "weblogic"` 時：
     - 若 `apTargets` 數量大於 1，`apTargetId` 為必填，且必須存在於該 Profile 的 `apTargets` 中（若未傳或不存在回傳 `400 CONFIG_INVALID`）。
     - 若 `apTargets` 數量恰好為 1 且未傳入 `apTargetId`，後端自動選用唯一的 `apTargets[0]`（兼顧舊版單 AP 呼叫相容性）。
  3. **建立工作快照（Job Record Snapshot）**：
     - 將選定的單一 AP 展開為 `files` 快照（共 1 筆：`localPath = weblogic.localPath`、`remotePath = selectedAp.remotePath`）。
     - 將共用的 `weblogic.redeployEnabled`、該 AP 的 `appName`、`targets` 與共用進階參數寫入 `weblogicRedeploy` 快照。
     - 於工作紀錄頂層新增 `mode` 與 `selectedAp` 欄位：
       ```json
       "mode": "weblogic",
       "selectedAp": {
         "id": "ap-7011a1b2",
         "apCode": "7011",
         "appName": "PMCForcastSystemEAR_7011",
         "redeployEnabled": true
       }
       ```
  4. **執行與狀態判定**：完全沿用 `v1.1.0` 成熟可靠的單一工作狀態機（SFTP 成功且 `redeployEnabled == true` 才觸發 Redeploy；SFTP 失敗則自動 `SKIPPED` Redeploy；SFTP 成功但 Redeploy 失敗則整體標記為 `PARTIALLY_SUCCEEDED`）。

### 6.3 進度面板與歷史紀錄顯示

- 當工作包含 `selectedAp` 時，於「目前／最新工作執行進度」與「歷史佈署紀錄（列表與明細）」中，在佈署設定名稱旁醒目標示本次執行的 AP 標籤（例如：**`PMCForcastSystem`** `[AP: 7011]`），方便在歷史紀錄中一眼辨識每次佈署是針對哪一個 Port / AP。

-----

## 7. 設定檔匯出與匯入規格更新

### 7.1 匯出（`GET /api/config/export`）

- 匯出格式升級為 `schemaVersion: 3`，完整保留 `servers` 與 `deploymentProfiles` 的當前排列順序、所有 `weblogic` 多 AP 設定、範本欄位與 Base64 密碼。

### 7.2 匯入（`POST /api/config/import`）

- 支援 `schemaVersion` 為 `1`（`v1.0.0`）、`2`（`v1.1.0`）或 `3`（`v1.2.0`）的整合備份檔，以及單獨相容檢查。
- 支援兩種匯入策略：
  1. **`overwrite`（整批覆蓋）**：完整替換現有 `servers` 與 `deploymentProfiles`，並完全依照匯入檔內的陣列順序保存。
  2. **`merge`（合併模式）**：同 ID 就地更新（保留原排序位置），新 ID 依序附加於陣列末端。
- 當匯入 `v1.1.0`（`schemaVersion: 2`）設定檔時，自動套用第 3.2 節轉型規則轉換為 `schemaVersion: 3` 寫入磁碟，匯入完成後立即可於 UI 檢視、複製、排序、擴充多 AP 與觸發佈署。

-----

## 8. API 變更與新增總覽

| Method | Path | 狀態 | 說明 |
| :-: | :-: | :-: | :-: |
| `POST` | `/api/servers` | 擴充 | 支援選填 `copyFromServerId`，在複製新增草稿未填密碼時由後端安全沿用來源 Server 密碼 |
| `PUT` | `/api/servers/reorder` | **新增** | 傳入 `{"serverIds": [...]}` 即時更新並保存 Server 排序 |
| `POST` | `/api/profiles` | 擴充 | 支援 `mode: "standard" \| "weblogic"` 新結構（並向下相容舊版 payload） |
| `PUT` | `/api/profiles/{id}` | 擴充 | 支援更新 `standard` 與 `weblogic` 多 AP 結構 |
| `PUT` | `/api/profiles/reorder` | **新增** | 傳入 `{"profileIds": [...]}` 即時更新並保存佈署設定排序 |
| `POST` | `/api/deployments` | 擴充 | 當 Profile 為 `weblogic` 模式時，支援傳入 `apTargetId` 指定本次單選執行的 AP |
| `GET` | `/api/config/export` | 更新 | 匯出 `schemaVersion: 3` 整合設定檔 |
| `POST` | `/api/config/import` | 擴充 | 支援 `schemaVersion: 1, 2, 3` 匯入並自動轉型為 `v1.2.0` 結構 |

-----

## 9. v1.2.0 驗收條件

除保留 `v1.0.0`（`AC-01` ~ `AC-28`）與 `v1.1.0`（`AC-29` ~ `AC-37`）既有驗收條件外，新增以下驗收條件：

| 編號 | 驗收條件 |
| :-: | :-: |
| AC-38 | 佈署設定支援 `standard`（一般多檔上傳）與 `weblogic`（共用本機檔 + 共用單一 `redeployEnabled` 開關 + 多組 AP 目標）雙模式建立、修改與保存（`schemaVersion: 3`）。 |
| AC-39 | `weblogic` 模式表單提供 `{ap}` 變數範本快速產生器，輸入多個 AP 代碼（如 `7011, 7013, 7015`）即可批次產生對應遠端路徑與 AP 名稱，且各筆 AP 可獨立微調與排序。 |
| AC-40 | 觸發 `weblogic` 模式的佈署設定時，可單選指定其中 1 個 AP 執行；系統僅上傳至該 AP 目標路徑，並依設定檔共用的 `weblogic.redeployEnabled` 開關決定是否對該 AP 執行 WebLogic Redeploy。 |
| AC-41 | 即時進度面板與歷史工作紀錄（列表與明細）皆明確紀錄並顯示該次工作所選定的目標 AP 代碼（如 `7011`）。 |
| AC-42 | 啟動載入與「匯入設定」功能完整向下相容 `v1.1.0`（`schemaVersion: 2`）及 `v1.0.0`（`schemaVersion: 1`）設定檔；舊版單檔 WebLogic 設定匯入後自動轉為 `weblogic` 模式且可正常編輯與佈署。 |
| AC-43 | 佈署設定支援點擊「複製」將完整設定（含多 AP 清單或檔案對應）帶入表單草稿（名稱預設加 `(複製)`），確認修改並保存後產生新設定檔。 |
| AC-44 | Server 設定支援點擊「複製」將設定帶入表單草稿；若密碼欄留空未重填，保存時由後端自動安全沿用來源 Server 的 SFTP 與 WebLogic 密碼，不暴露原始或 Base64 密碼於查詢 API。 |
| AC-45 | 佈署設定清單同時支援「`↑` 上移 / `↓` 下移」按鈕與滑鼠拖曳排序，調整後立即保存於 `deployments.json`，且「觸發佈署與進度」頁面的清單順序同步更新。 |
| AC-46 | Server 清單同時支援「`↑` 上移 / `↓` 下移」按鈕與滑鼠拖曳排序，調整後立即保存於 `servers.json`，且佈署設定表單的「目標 Server」下拉選單順序同步更新。 |
