# Windows 本機 SFTP 檔案上傳工具 (SftpDeployTool) v1.2.0 實作計畫

## 1. 目標說明

依據 [docs/v1.2.0/SPEC.md](./SPEC.md)，在保留 `v1.0.0` 與 `v1.1.0` 所有穩定機制的基礎上，完成 `v1.2.0` 核心功能升級：

1. **佈署設定雙模式重構（`schemaVersion: 3`）**：
   - `standard`（一般檔案上傳模式）：維持多筆檔案對應純 SFTP 上傳。
   - `weblogic`（WebLogic 多 AP 佈署模式）：共用單一本機 `localPath` 與單一 `redeployEnabled` 開關，內建 `{ap}` 變數範本快速產生器與多筆 `apTargets` 清單管理。
2. **單選目標 AP 觸發佈署與歷史追蹤**：
   - 觸發 `weblogic` 模式佈署時單選 1 個 AP（`apTargetId`），支援從首頁卡片快捷點選 AP 或於確認彈窗切換，並於即時進度與歷史紀錄標示目標 AP（`selectedAp`）。
3. **完整向下相容（`v1.0.0` / `v1.1.0`）**：
   - 啟動載入與 `/api/config/import` 支援 `schemaVersion: 1, 2, 3`，自動將 `v1.1.0` 單檔 WebLogic 設定無損轉型為 `weblogic` 模式並自動推導 `apCode` 與 `{ap}` 範本。
4. **複製現有設定（表單草稿模式）**：
   - 支援複製佈署設定與 Server 設定至表單草稿（名稱預設加 ` (複製)`）；Server 複製支援 `copyFromServerId` 於後端安全沿用原 Base64 密碼。
5. **前後排序功能（按鈕 + 滑鼠拖曳）**：
   - 佈署設定清單與 Server 清單同時支援 `↑` / `↓` 按鈕與 HTML5 Drag & Drop 拖曳排序，調整後立即原子寫入設定檔並連動更新觸發頁與下拉選單。

---

## 2. 模組變更設計

### 2.1 資料模型與向下相容轉型 (`app/models.py`)
- 將 `CURRENT_SCHEMA_VERSION = 3`、`SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3}`。
- 新增 `ProfileMode` 常數（`STANDARD = "standard"`, `WEBLOGIC = "weblogic"`）。
- 實作舊版轉型函式 `normalize_legacy_profile_dict(raw)`：
  - 當輸入無 `mode` 欄位時，若 `len(files) == 1` 且舊版 `weblogicRedeploy.enabled == True`（或 `appName` 非空），自動轉為 `mode: "weblogic"`，並依標題前綴 `(7011)` 或 `appName` 後綴 `_7011` 推導 `apCode`、`remotePathTemplate` 與 `appNameTemplate`。
  - 若未啟用 WebLogic，轉為 `mode: "standard"`。
  - 若舊版罕見情況 `len(files) > 1` 且 `weblogicRedeploy.enabled == True`，轉為 `mode: "standard"` 並保留選填 `weblogicRedeploy` 相容欄位，確保既有測試與極端舊檔 100% 不報錯。
- 實作 `validate_profile_weblogic_mode_record()`：
  - 驗證 `localPath`、`redeployEnabled`（布林值）、`remotePathTemplate`、`appNameTemplate`、`timeoutSeconds`、`redeployPath`、`requestBodyJson` 與 `apTargets`（至少 1 筆、`apCode` 不重複、`remotePath` 合法、當 `redeployEnabled == True` 時每筆 `appName` 必填且目標 Server 已設定 WebLogic）。
- 實作 `is_profile_using_weblogic_redeploy(profile)` 輔助函式，供檢查 Server WebLogic 設定是否正被引用。

### 2.2 設定儲存、複製與排序 (`app/storage.py`)
- **`create_server()`**：
  - 支援選填 `copyFromServerId`：查找來源 Server（不存在則拋出 `404 SERVER_NOT_FOUND`）；當 `password` 未提供或為空字串時沿用來源 `passwordBase64`；當 `weblogic.adminUrl` 非空且未提供新 `weblogic.password` 時沿用來源 `weblogic.passwordBase64`。
- **`reorder_servers(server_ids)`**：
  - 驗證 `server_ids` 為無重複字串陣列且與現有 Server ID 集合完全一致，依序重排並原子寫入 `servers.json`。
- **`create_profile()` / `update_profile()`**：
  - 支援 `mode: "standard"` 與 `mode: "weblogic"`，同時相容未帶 `mode` 的舊式 API 請求自動正規化。
- **`reorder_profiles(profile_ids)`**：
  - 驗證 `profile_ids` 為無重複字串陣列且與現有 Profile ID 集合完全一致，依序重排並原子寫入 `deployments.json`。
- **`export_config()` / `import_config()`**：
  - 匯出 `schemaVersion: 3`；匯入相容 `schemaVersion: 1, 2, 3`，套用轉型與驗證後原子寫入。

### 2.3 工作執行與歷史紀錄 (`app/job_manager.py`)
- **`start_deployment(profile_id, ap_target_id=None)`**：
  - 若 `profile["mode"] == "weblogic"`：
    - 驗證並取得目標 AP（`len(apTargets) == 1` 且未傳 `ap_target_id` 時預設選第 1 筆；多筆時必傳有效 `ap_target_id`）。
    - 建立單筆 `files_snapshot`（`localPath = wl["localPath"]`, `remotePath = ap["remotePath"]`）。
    - 建立 `weblogic_snapshot`（`enabled = wl["redeployEnabled"]`, `appName = ap["appName"]`, `targets = ap["targets"]` 等）。
    - 於 `job_record` 寫入 `"mode": "weblogic"` 與 `"selectedAp": {"id", "apCode", "appName", "redeployEnabled"}`。
  - 若 `profile["mode"] == "standard"`：
    - 依 `files` 建立快照，寫入 `"mode": "standard"` 與 `"selectedAp": None`。
- **`get_job()` 與 `list_jobs_paginated()`**：
  - 回傳 `mode` 與 `selectedAp`（舊版紀錄自動補齊預設值）。

### 2.4 API 路由 (`app/api.py`)
- 註冊 `PUT /api/servers/reorder`（置於 `PUT /api/servers/{server_id}` 之前，避免路由參數攔截）。
- 註冊 `PUT /api/profiles/reorder`（置於 `PUT /api/profiles/{profile_id}` 之前）。
- 擴充 `POST /api/deployments` 讀取 `apTargetId` 傳入 `jobs.start_deployment()`。

### 2.5 前端介面 (`app/static/index.html`, `styles.css`, `app.js`)
- **Tab 1（觸發佈署與進度）**：
  - `weblogic` 模式卡片展示 Redeploy 狀態與所有 AP 快捷按鈕，點擊特定 AP 直接開啟預選該 AP 的確認佈署彈窗。
  - 確認佈署彈窗新增單選 AP 切換列，動態連動下方檔案對應與 WebLogic 重啟提示。
  - 進度面板顯示 `[AP: xxxx]` 標籤。
- **Tab 2（佈署設定管理）**：
  - 左側表格新增拖曳手把（支援 Drag & Drop）、`↑` / `↓` 排序按鈕與「複製」按鈕。
  - 右側表單新增模式切換器（`standard` / `weblogic`）、共用 `localPath`、共用 `redeployEnabled` 開關、`{ap}` 變數範本快速產生器、支援排序與微調的 `apTargets` 編輯列、以及進階設定。
- **Tab 3（Server 設定管理）**：
  - 左側表格新增拖曳手把、`↑` / `↓` 排序按鈕與「複製」按鈕。
  - 右側表單支援複製草稿狀態提示（顯示來源 Server 名稱與留空自動沿用密碼說明）。
- **Tab 4（歷史佈署紀錄）**：
  - 列表與明細顯示 `[AP: xxxx]` 標籤。

---

## 3. 驗證、文件與打包計畫

1. **自動化驗收測試 (`tests/test_acceptance.py`)**：
   - 確保 `AC-01` ～ `AC-37` 既有測試通過。
   - 新增 `AC-38` ～ `AC-46` 完整測試案例（涵蓋雙模式 CRUD、`{ap}` 結構、單選 AP 佈署與 Redeploy 開關控制、歷史紀錄 `selectedAp`、`v1.1.0` 實際多 Profile 匯入轉型、Profile/Server 複製與密碼安全繼承、Profile/Server 排序保存）。
2. **文件與範例更新 (`README.md`, `build_release.py`)**：
   - 更新 `README.md` 操作說明與 `build_release.py` 的預設／範例設定檔為 `schemaVersion: 3`。
3. **獨立執行檔打包驗證**：
   - 執行 `python build_release.py` 重新產出 `release/SftpDeployTool/SftpDeployTool.exe` 與 `release/SftpDeployTool-win64.zip`，並再次執行完整 `pytest -v` 確認獨立 EXE 測試通過。
