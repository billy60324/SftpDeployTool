"use strict";

(function () {
  const DEFAULT_WL_PATH = "/management/weblogic/{version}/edit/appDeployments/{app}/redeploy";
  const DEFAULT_WL_DEPLOY_PATH = "/management/weblogic/{version}/edit/appDeployments";
  const DEFAULT_WL_START_PATH = "/management/weblogic/{version}/domainRuntime/deploymentManager/appDeploymentRuntimes/{app}/start";

  // 全域狀態
  const state = {
    servers: [],
    profiles: [],
    activeJobId: null,
    viewingJobId: null,
    pollTimer: null,
    pendingConfirmProfileId: null,
    pendingConfirmApTargetId: null,
    pendingDeployAction: "redeploy",
    pendingInspectResult: null,
    pendingInspectLoading: false,
    pendingInspectError: null,
    pendingInspectReqSeq: 0,
    historyPage: 1,
    historyPageSize: 20,
    historyTotal: 0,
    fileDrafts: [], // standard 模式表單檔案對應 [{ id, localPath, remotePath }]
    apDrafts: [], // weblogic 模式表單 AP 清單 [{ id, apCode, remotePath, appName, targets }]
    copyFromServerId: null, // Server 複製草稿來源 ID
    dragCtx: {
      scope: null, // "servers" | "profiles" | "apDrafts"
      fromIndex: null,
    },
  };

  // -------------------- 工具函式 --------------------

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatBytes(bytes) {
    if (bytes === null || bytes === undefined) return "-";
    const num = Number(bytes);
    if (isNaN(num)) return "-";
    if (num < 1024) return num + " B";
    if (num < 1024 * 1024) return (num / 1024).toFixed(1) + " KB";
    return (num / (1024 * 1024)).toFixed(2) + " MB";
  }

  function basenameOfWindowsPath(p) {
    if (!p) return "-";
    const parts = String(p).split(/[\\/]/);
    return parts[parts.length - 1] || p;
  }

  let toastTimeout = null;
  function showToast(message, isError = false) {
    const el = document.getElementById("global-toast");
    if (!el) return;
    el.textContent = message;
    el.className = "toast " + (isError ? "toast-error" : "toast-success");
    if (toastTimeout) clearTimeout(toastTimeout);
    toastTimeout = setTimeout(() => {
      el.classList.add("hidden");
    }, 4500);
  }

  function getStatusBadgeHtml(status) {
    const map = {
      QUEUED: { cls: "status-running", label: "QUEUED (排隊中)" },
      RUNNING: { cls: "status-running", label: "RUNNING (執行中)" },
      UPLOADING: { cls: "status-running", label: "UPLOADING (上傳中)" },
      PENDING: { cls: "status-neutral", label: "PENDING (待處理)" },
      DISABLED: { cls: "status-neutral", label: "DISABLED (未啟用)" },
      SKIPPED: { cls: "status-partial", label: "SKIPPED (已略過)" },
      SUCCEEDED: { cls: "status-succeeded", label: "SUCCEEDED (成功)" },
      PARTIALLY_SUCCEEDED: { cls: "status-partial", label: "PARTIALLY_SUCCEEDED (部分成功)" },
      FAILED: { cls: "status-failed", label: "FAILED (失敗)" },
      INTERRUPTED: { cls: "status-interrupted", label: "INTERRUPTED (已中斷)" },
    };
    const item = map[status] || { cls: "status-neutral", label: status || "-" };
    return `<span class="status-pill ${item.cls}">${escapeHtml(item.label)}</span>`;
  }

  function formatSelectedApBadgeHtml(selectedAp) {
    if (!selectedAp || !selectedAp.apCode) return "";
    return ` <span class="status-pill status-running">AP: ${escapeHtml(selectedAp.apCode)}</span>`;
  }

  function formatActionExecutedBadgeHtml(wl) {
    if (!wl || !wl.actionExecuted) return "";
    const labels = {
      redeploy: "Redeploy",
      redeploy_rest: "純 REST Redeploy",
      deploy_and_start: "新 AP 佈署並啟動",
      deploy: "新 AP 佈署",
    };
    const label = labels[wl.actionExecuted] || wl.actionExecuted;
    return ` <span class="status-pill status-neutral">${escapeHtml(label)}</span>`;
  }

  function formatJumpSummaryText(jumpHost) {
    if (!jumpHost || !jumpHost.enabled) return "本機直連";
    const via = jumpHost.jumpServerName || jumpHost.jumpServerId || "跳板機";
    const scope = jumpHost.tunnelWeblogic ? "SFTP + WebLogic 皆經跳板" : "僅 SFTP 經跳板 / WebLogic 直連";
    return `經由 ${via}（${scope}）`;
  }

  function renderWeblogicLogsHtml(logs) {
    if (!Array.isArray(logs) || logs.length === 0) {
      return `<div class="dim">尚無執行日誌...</div>`;
    }
    return logs
      .map((entry) => {
        const cls = escapeHtml(entry.level || "info");
        const timeStr = entry.time ? `[${escapeHtml(entry.time)}] ` : "";
        return `<div class="${cls}">${timeStr}${escapeHtml(entry.message || "")}</div>`;
      })
      .join("");
  }

  async function apiRequest(method, url, body = null) {
    const opts = {
      method: method,
      headers: {},
    };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    if (resp.status === 204) {
      return null;
    }
    let data = null;
    try {
      data = await resp.json();
    } catch (_e) {
      data = null;
    }
    if (!resp.ok) {
      const errMsg =
        (data && data.error && data.error.message) ||
        `HTTP ${resp.status} 請求失敗`;
      const errCode = (data && data.error && data.error.code) || "ERROR";
      const err = new Error(`[${errCode}] ${errMsg}`);
      err.code = errCode;
      err.status = resp.status;
      err.details = data && data.error ? data.error.details : null;
      throw err;
    }
    return data;
  }

  // -------------------- 頁籤切換 --------------------

  function switchTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.getAttribute("data-tab") === tabId);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === tabId);
    });
    if (tabId === "tab-history") {
      loadHistoryPage(state.historyPage);
    }
  }

  // -------------------- 載入初始資料與設定 --------------------

  async function loadAllData() {
    try {
      const [settings, srvData, profData] = await Promise.all([
        apiRequest("GET", "/api/settings"),
        apiRequest("GET", "/api/servers"),
        apiRequest("GET", "/api/profiles"),
      ]);

      document.getElementById("header-http-port").textContent = settings.httpPort || "-";
      state.servers = srvData.servers || [];
      state.profiles = profData.deploymentProfiles || [];

      renderServersTable();
      renderJumpServerSelect(
        document.getElementById("server-id-input").value.trim(),
        document.getElementById("server-jump-server-select").value.trim()
      );
      renderProfileServerSelect();
      renderProfilesTable();
      renderDeployQuickList();

      if (settings.activeJobId) {
        startPollingJob(settings.activeJobId);
      } else if (!state.viewingJobId) {
        const hist = await apiRequest("GET", "/api/deployments?page=1&pageSize=1");
        if (hist && hist.items && hist.items.length > 0) {
          await fetchAndRenderJobProgress(hist.items[0].jobId);
        }
      }
    } catch (err) {
      showToast("載入設定資料失敗：" + err.message, true);
    }
  }

  // -------------------- Server 管理 (複製草稿 + 排序) --------------------

  function renderJumpServerSelect(excludeServerId = "", selectedJumpId = "") {
    const sel = document.getElementById("server-jump-server-select");
    if (!sel) return;
    const prevVal = selectedJumpId || sel.value || "";
    const candidates = state.servers.filter((s) => s.id !== excludeServerId);
    sel.innerHTML =
      `<option value="">-- 請選擇跳板機 Server --</option>` +
      candidates
        .map(
          (s) =>
            `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)} (${escapeHtml(s.host)}:${escapeHtml(s.port)} · ${escapeHtml(s.username)})</option>`
        )
        .join("");
    if (prevVal && candidates.some((s) => s.id === prevVal)) {
      sel.value = prevVal;
    } else {
      sel.value = "";
    }
  }

  function updateJumpHostFieldsVisibility() {
    const enabled = document.getElementById("server-jump-enabled").checked;
    document.getElementById("server-jump-fields").classList.toggle("hidden", !enabled);
  }

  function renderServersTable() {
    const tbody = document.getElementById("servers-tbody");
    if (!tbody) return;

    if (state.servers.length === 0) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-muted" style="text-align:center;">目前尚無 Server 設定，請由右側表單新增。</td></tr>`;
      return;
    }

    tbody.innerHTML = state.servers
      .map((srv, idx) => {
        const isFirst = idx === 0;
        const isLast = idx === state.servers.length - 1;
        const refs = srv.referencedBy || [];
        const jumpRefs = srv.referencedAsJumpBy || [];
        const refPills = [];
        refs.forEach((r) => {
          refPills.push(`<span class="status-pill status-neutral">${escapeHtml(r.name)}</span>`);
        });
        jumpRefs.forEach((jr) => {
          refPills.push(`<span class="jump-host-tag" title="作為跳板機服務於此 Server">跳板機 → ${escapeHtml(jr.name)}</span>`);
        });
        const refsHtml = refPills.length > 0 ? refPills.join(" ") : `<span class="text-muted">未被引用</span>`;
        const pwHtml = srv.hasPassword
          ? `<span class="status-pill status-succeeded">SFTP 已設密碼</span>`
          : `<span class="status-pill status-failed">SFTP 未設密碼</span>`;

        const jh = srv.jumpHost || {};
        const jhBadgeHtml = jh.enabled
          ? `<div style="margin-top:4px;"><span class="jump-badge" title="${escapeHtml(formatJumpSummaryText(jh))}">🔀 經由 ${escapeHtml(jh.jumpServerName || jh.jumpServerId)}</span></div>`
          : "";

        const wl = srv.weblogic || {};
        const wlConfigured = Boolean(wl.configured);
        const wlAddrHtml = wlConfigured
          ? `<div style="margin-top:4px; font-size:12px;"><span class="text-muted">WL:</span> <code>${escapeHtml(wl.adminUrl)}</code></div>`
          : `<div style="margin-top:4px; font-size:12px;" class="text-muted">WL: 未設定</div>`;

        const wlUserHtml = wlConfigured
          ? `<div style="margin-top:6px;"><code>${escapeHtml(wl.username)}</code> <span class="status-pill status-succeeded">WL 已設密碼</span></div>`
          : "";

        const testWlBtnHtml = wlConfigured
          ? `<button type="button" class="btn btn-sm btn-secondary" data-action="test-weblogic" data-id="${escapeHtml(srv.id)}">測試 WebLogic</button>`
          : "";

        return `
          <tr class="sortable-row" draggable="true" data-drag-scope="servers" data-index="${idx}">
            <td>
              <div class="order-controls">
                <span class="drag-handle" title="按住滑鼠拖曳排序">⠿</span>
                <button type="button" class="btn btn-xs btn-secondary" data-action="move-server-up" data-index="${idx}" ${isFirst ? "disabled" : ""} title="上移">&uarr;</button>
                <button type="button" class="btn btn-xs btn-secondary" data-action="move-server-down" data-index="${idx}" ${isLast ? "disabled" : ""} title="下移">&darr;</button>
              </div>
            </td>
            <td>
              <strong>${escapeHtml(srv.name)}</strong><br/>
              <code>${escapeHtml(srv.id)}</code>
              ${jhBadgeHtml}
            </td>
            <td>
              <div><span class="text-muted" style="font-size:12px;">SFTP:</span> <code>${escapeHtml(srv.host)}:${escapeHtml(srv.port)}</code></div>
              ${wlAddrHtml}
            </td>
            <td>
              <div><code>${escapeHtml(srv.username)}</code> ${pwHtml}</div>
              ${wlUserHtml}
            </td>
            <td>${refsHtml}</td>
            <td>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                <button type="button" class="btn btn-sm btn-secondary" data-action="test-server" data-id="${escapeHtml(srv.id)}">測試 SFTP</button>
                ${testWlBtnHtml}
                <button type="button" class="btn btn-sm btn-secondary" data-action="edit-server" data-id="${escapeHtml(srv.id)}">編輯</button>
                <button type="button" class="btn btn-sm btn-secondary" data-action="copy-server" data-id="${escapeHtml(srv.id)}">複製</button>
                <button type="button" class="btn btn-sm btn-danger" data-action="delete-server" data-id="${escapeHtml(srv.id)}">刪除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  async function saveReorderedServers(newServerIds) {
    try {
      const res = await apiRequest("PUT", "/api/servers/reorder", {
        serverIds: newServerIds,
      });
      state.servers = res.servers || [];
      renderServersTable();
      renderJumpServerSelect(
        document.getElementById("server-id-input").value.trim(),
        document.getElementById("server-jump-server-select").value.trim()
      );
      renderProfileServerSelect();
      renderProfilesTable();
      renderDeployQuickList();
      showToast("已更新並保存 Server 排序！");
    } catch (err) {
      showToast("更新 Server 排序失敗：" + err.message, true);
      await loadAllData();
    }
  }

  function moveServerByOffset(index, offset) {
    const targetIdx = index + offset;
    if (targetIdx < 0 || targetIdx >= state.servers.length) return;
    const ids = state.servers.map((s) => s.id);
    const tmp = ids[index];
    ids[index] = ids[targetIdx];
    ids[targetIdx] = tmp;
    saveReorderedServers(ids);
  }

  function resetServerForm() {
    state.copyFromServerId = null;
    document.getElementById("server-copy-banner").classList.add("hidden");
    document.getElementById("server-id-input").value = "";
    document.getElementById("server-name-input").value = "";
    document.getElementById("server-host-input").value = "";
    document.getElementById("server-port-input").value = "22";
    document.getElementById("server-username-input").value = "";
    document.getElementById("server-password-input").value = "";
    document.getElementById("server-jump-enabled").checked = false;
    renderJumpServerSelect("", "");
    document.getElementById("server-jump-tunnel-wl").checked = false;
    updateJumpHostFieldsVisibility();
    document.getElementById("server-wl-url-input").value = "";
    document.getElementById("server-wl-ver-input").value = "12.2.1.3.0";
    document.getElementById("server-wl-user-input").value = "";
    document.getElementById("server-wl-password-input").value = "";
    document.getElementById("server-form-title").textContent = "新增 Server";
    document.getElementById("server-password-req").classList.remove("hidden");
    document.getElementById("server-password-input").placeholder = "輸入 SFTP 登入密碼";
    document.getElementById("server-password-hint").textContent =
      "密碼將以 UTF-8 Base64 編碼保存於本機 servers.json（注意：前後空白將完整保留，不會自動去除）。";
    document.getElementById("server-wl-password-input").placeholder = "輸入 WebLogic 密碼（Base64 保存）";
    document.getElementById("server-wl-password-hint").textContent =
      "填寫 Admin Server URL 時，WebLogic 帳號與密碼為必填。";
  }

  function editServerForm(serverId) {
    const srv = state.servers.find((s) => s.id === serverId);
    if (!srv) return;
    state.copyFromServerId = null;
    document.getElementById("server-copy-banner").classList.add("hidden");

    const wl = srv.weblogic || {};
    const jh = srv.jumpHost || {};
    document.getElementById("server-id-input").value = srv.id;
    document.getElementById("server-name-input").value = srv.name;
    document.getElementById("server-host-input").value = srv.host;
    document.getElementById("server-port-input").value = srv.port;
    document.getElementById("server-username-input").value = srv.username;
    document.getElementById("server-password-input").value = "";
    document.getElementById("server-jump-enabled").checked = Boolean(jh.enabled);
    renderJumpServerSelect(srv.id, jh.jumpServerId || "");
    document.getElementById("server-jump-tunnel-wl").checked = Boolean(jh.tunnelWeblogic);
    updateJumpHostFieldsVisibility();
    document.getElementById("server-wl-url-input").value = wl.adminUrl || "";
    document.getElementById("server-wl-ver-input").value = wl.restVersion || "12.2.1.3.0";
    document.getElementById("server-wl-user-input").value = wl.username || "";
    document.getElementById("server-wl-password-input").value = "";

    document.getElementById("server-form-title").textContent = `修改 Server (${srv.id})`;
    document.getElementById("server-password-req").classList.add("hidden");
    document.getElementById("server-password-input").placeholder = "留空表示保留原密碼；輸入新值則替換密碼";
    document.getElementById("server-password-hint").textContent =
      "修改時若不變更 SFTP 密碼，請保持密碼欄空白；若輸入新密碼將替換原密碼。";

    if (wl.hasPassword) {
      document.getElementById("server-wl-password-input").placeholder = "留空表示保留原 WebLogic 密碼；輸入新值則替換";
      document.getElementById("server-wl-password-hint").textContent =
        "此 Server 已設定 WebLogic 密碼；留空將保留原密碼，輸入新值則更新。";
    } else {
      document.getElementById("server-wl-password-input").placeholder = "輸入 WebLogic 密碼（Base64 保存）";
      document.getElementById("server-wl-password-hint").textContent =
        "填寫 Admin Server URL 時，WebLogic 帳號與密碼為必填。";
    }
    document.getElementById("server-form").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function copyServerToDraft(serverId) {
    const srv = state.servers.find((s) => s.id === serverId);
    if (!srv) return;
    state.copyFromServerId = srv.id;

    const wl = srv.weblogic || {};
    const jh = srv.jumpHost || {};
    document.getElementById("server-id-input").value = "";
    document.getElementById("server-name-input").value = `${srv.name} (複製)`;
    document.getElementById("server-host-input").value = srv.host;
    document.getElementById("server-port-input").value = srv.port;
    document.getElementById("server-username-input").value = srv.username;
    document.getElementById("server-password-input").value = "";
    document.getElementById("server-jump-enabled").checked = Boolean(jh.enabled);
    renderJumpServerSelect("", jh.jumpServerId || "");
    document.getElementById("server-jump-tunnel-wl").checked = Boolean(jh.tunnelWeblogic);
    updateJumpHostFieldsVisibility();
    document.getElementById("server-wl-url-input").value = wl.adminUrl || "";
    document.getElementById("server-wl-ver-input").value = wl.restVersion || "12.2.1.3.0";
    document.getElementById("server-wl-user-input").value = wl.username || "";
    document.getElementById("server-wl-password-input").value = "";

    document.getElementById("server-form-title").textContent = `複製新增 Server（來源：${srv.name}）`;
    document.getElementById("server-copy-banner").classList.remove("hidden");
    document.getElementById("server-copy-banner-text").textContent =
      `已帶入「${srv.name}」的連線設定。若不變更密碼，保持密碼欄空白並點擊「保存 Server 設定」，後端將自動安全沿用來源密碼。`;

    document.getElementById("server-password-req").classList.add("hidden");
    document.getElementById("server-password-input").placeholder = "留空自動沿用來源 Server 密碼；輸入新值則使用新密碼";
    document.getElementById("server-password-hint").textContent =
      "複製草稿模式：留空將自動沿用來源 Server 的 SFTP 密碼。";

    if (wl.hasPassword) {
      document.getElementById("server-wl-password-input").placeholder = "留空自動沿用來源 WebLogic 密碼；輸入新值則替換";
      document.getElementById("server-wl-password-hint").textContent =
        "複製草稿模式：留空將自動沿用來源 Server 的 WebLogic 密碼。";
    } else {
      document.getElementById("server-wl-password-input").placeholder = "輸入 WebLogic 密碼（Base64 保存）";
      document.getElementById("server-wl-password-hint").textContent =
        "填寫 Admin Server URL 時，WebLogic 帳號與密碼為必填。";
    }

    document.getElementById("server-name-input").focus();
    showToast(`已將「${srv.name}」帶入右側複製草稿，確認後請按保存！`);
  }

  async function handleServerFormSubmit(e) {
    e.preventDefault();
    const id = document.getElementById("server-id-input").value.trim();
    const name = document.getElementById("server-name-input").value.trim();
    const host = document.getElementById("server-host-input").value.trim();
    const portStr = document.getElementById("server-port-input").value.trim();
    const username = document.getElementById("server-username-input").value.trim();
    const passwordRaw = document.getElementById("server-password-input").value;

    const jumpEnabled = document.getElementById("server-jump-enabled").checked;
    const jumpServerId = document.getElementById("server-jump-server-select").value.trim();
    const jumpTunnelWl = document.getElementById("server-jump-tunnel-wl").checked;

    const wlUrl = document.getElementById("server-wl-url-input").value.trim();
    const wlVer = document.getElementById("server-wl-ver-input").value.trim() || "12.2.1.3.0";
    const wlUser = document.getElementById("server-wl-user-input").value.trim();
    const wlPasswordRaw = document.getElementById("server-wl-password-input").value;

    const port = portStr ? Number(portStr) : 22;
    const weblogicPayload = {
      adminUrl: wlUrl,
      username: wlUser,
      restVersion: wlVer,
    };
    if (wlPasswordRaw.length > 0) {
      weblogicPayload.password = wlPasswordRaw;
    }

    const payload = {
      name,
      host,
      port,
      username,
      jumpHost: {
        enabled: jumpEnabled,
        jumpServerId: jumpEnabled ? jumpServerId : "",
        tunnelWeblogic: jumpEnabled ? jumpTunnelWl : false,
      },
      weblogic: weblogicPayload,
    };

    if (!id) {
      if (state.copyFromServerId) {
        payload.copyFromServerId = state.copyFromServerId;
        if (passwordRaw.length > 0) {
          payload.password = passwordRaw;
        }
      } else {
        payload.password = passwordRaw;
      }
    } else if (passwordRaw.length > 0) {
      payload.password = passwordRaw;
    }

    try {
      if (!id) {
        await apiRequest("POST", "/api/servers", payload);
        showToast(state.copyFromServerId ? "複製新增 Server 成功！" : "新增 Server 成功！");
      } else {
        await apiRequest("PUT", `/api/servers/${encodeURIComponent(id)}`, payload);
        showToast("修改 Server 設定成功！");
      }
      resetServerForm();
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function handleTestServerConnection(serverId, btnEl) {
    const origText = btnEl.textContent;
    btnEl.disabled = true;
    btnEl.textContent = "測試中...";
    try {
      const res = await apiRequest(
        "POST",
        `/api/servers/${encodeURIComponent(serverId)}/test-connection`
      );
      showToast(res.message || "SFTP 連線測試成功！");
    } catch (err) {
      showToast("SFTP 連線測試失敗：" + err.message, true);
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }

  async function handleTestWeblogicConnection(serverId, btnEl) {
    const origText = btnEl.textContent;
    btnEl.disabled = true;
    btnEl.textContent = "測試中...";
    try {
      const res = await apiRequest(
        "POST",
        `/api/servers/${encodeURIComponent(serverId)}/test-weblogic`
      );
      showToast(res.message || "WebLogic 連線測試成功！");
    } catch (err) {
      showToast("WebLogic 連線測試失敗：" + err.message, true);
    } finally {
      btnEl.disabled = false;
      btnEl.textContent = origText;
    }
  }

  async function handleDeleteServer(serverId) {
    const srv = state.servers.find((s) => s.id === serverId);
    if (!srv) return;
    if (!window.confirm(`確定要刪除 Server「${srv.name} (${srv.id})」嗎？`)) {
      return;
    }
    try {
      await apiRequest("DELETE", `/api/servers/${encodeURIComponent(serverId)}`);
      showToast("已刪除 Server。");
      if (
        document.getElementById("server-id-input").value === serverId ||
        state.copyFromServerId === serverId
      ) {
        resetServerForm();
      }
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // -------------------- 佈署設定管理 (雙模式 + {ap} 範本 + 複製 + 排序) --------------------

  function getSelectedProfileMode() {
    const checked = document.querySelector('input[name="profile-mode-radio"]:checked');
    return checked ? checked.value : "standard";
  }

  function setSelectedProfileMode(mode) {
    const targetVal = mode === "weblogic" ? "weblogic" : "standard";
    const radio = document.querySelector(`input[name="profile-mode-radio"][value="${targetVal}"]`);
    if (radio) radio.checked = true;
    updateProfileModeVisibility();
  }

  function updateProfileModeVisibility() {
    const mode = getSelectedProfileMode();
    document
      .getElementById("profile-standard-section")
      .classList.toggle("hidden", mode !== "standard");
    document
      .getElementById("profile-weblogic-section")
      .classList.toggle("hidden", mode !== "weblogic");
  }

  function handleProfileModeChange() {
    const mode = getSelectedProfileMode();
    if (mode === "weblogic") {
      syncFileDraftsFromInputs();
      const wlLocalInput = document.getElementById("profile-wl-local-path");
      if (!wlLocalInput.value.trim() && state.fileDrafts.length > 0 && state.fileDrafts[0].localPath) {
        wlLocalInput.value = state.fileDrafts[0].localPath;
      }
      if (
        state.apDrafts.length === 1 &&
        !state.apDrafts[0].apCode &&
        !state.apDrafts[0].remotePath &&
        state.fileDrafts.length > 0 &&
        state.fileDrafts[0].remotePath
      ) {
        state.apDrafts[0].remotePath = state.fileDrafts[0].remotePath;
        renderApTargetsDrafts();
      }
    } else {
      syncApDraftsFromInputs();
      const wlLocal = document.getElementById("profile-wl-local-path").value.trim();
      if (
        state.fileDrafts.length === 1 &&
        !state.fileDrafts[0].localPath &&
        !state.fileDrafts[0].remotePath &&
        wlLocal
      ) {
        state.fileDrafts[0].localPath = wlLocal;
        if (state.apDrafts.length > 0 && state.apDrafts[0].remotePath) {
          state.fileDrafts[0].remotePath = state.apDrafts[0].remotePath;
        }
        renderFileMappingsDrafts();
      }
    }
    updateProfileModeVisibility();
  }

  function renderProfileServerSelect() {
    const sel = document.getElementById("profile-server-select");
    if (!sel) return;
    const currentVal = sel.value;
    sel.innerHTML =
      `<option value="">-- 請選擇目標 Server --</option>` +
      state.servers
        .map(
          (s) =>
            `<option value="${escapeHtml(s.id)}">${escapeHtml(s.name)} (${escapeHtml(s.host)}:${escapeHtml(s.port)})</option>`
        )
        .join("");
    if (currentVal && state.servers.some((s) => s.id === currentVal)) {
      sel.value = currentVal;
    }
    updateSelectedServerPreview();
  }

  function updateSelectedServerPreview() {
    const sel = document.getElementById("profile-server-select");
    const preview = document.getElementById("selected-server-preview");
    if (!sel || !preview) return;
    const srv = state.servers.find((s) => s.id === sel.value);
    if (!srv) {
      preview.classList.add("hidden");
      preview.innerHTML = "";
      return;
    }
    const wl = srv.weblogic || {};
    const jh = srv.jumpHost || {};
    const jumpLine = jh.enabled
      ? `<div style="margin-top:4px;"><span class="text-muted">跳板連線：</span><span class="jump-badge">🔀 ${escapeHtml(formatJumpSummaryText(jh))}</span></div>`
      : "";
    const wlInfo = wl.configured
      ? `<div style="margin-top:4px;"><span class="text-muted">WebLogic Admin：</span><code>${escapeHtml(wl.adminUrl)}</code> · 帳號: <code>${escapeHtml(wl.username)}</code> · REST: <code>${escapeHtml(wl.restVersion)}</code></div>`
      : `<div style="margin-top:4px;" class="text-muted">WebLogic Admin：此 Server 尚未設定 WebLogic 連線資訊（若需啟用自動 Redeploy 請先至 Server 管理設定）</div>`;

    preview.classList.remove("hidden");
    preview.innerHTML = `
      <div>
        <strong>選定 Server 資訊：</strong>
        SFTP: <code>${escapeHtml(srv.host)}:${escapeHtml(srv.port)}</code> ·
        帳號: <code>${escapeHtml(srv.username)}</code>
      </div>
      ${jumpLine}
      ${wlInfo}
    `;
  }

  // --- Standard 模式：檔案對應草稿 ---

  function syncFileDraftsFromInputs() {
    const container = document.getElementById("file-mappings-container");
    if (!container) return;
    const rows = container.querySelectorAll(".file-mapping-row");
    rows.forEach((row, idx) => {
      if (state.fileDrafts[idx]) {
        state.fileDrafts[idx].localPath = row.querySelector(".input-local-path").value;
        state.fileDrafts[idx].remotePath = row.querySelector(".input-remote-path").value;
      }
    });
  }

  function renderFileMappingsDrafts() {
    const container = document.getElementById("file-mappings-container");
    if (!container) return;

    if (state.fileDrafts.length === 0) {
      state.fileDrafts.push({ id: "", localPath: "", remotePath: "" });
    }

    container.innerHTML = state.fileDrafts
      .map((item, idx) => {
        const isFirst = idx === 0;
        const isLast = idx === state.fileDrafts.length - 1;
        return `
          <div class="file-mapping-row" data-index="${idx}">
            <div class="file-mapping-header">
              <span><strong>#${idx + 1}</strong> ${item.id ? `<code>${escapeHtml(item.id)}</code>` : "(新檔案對應)"}</span>
              <div style="display:flex; gap:4px;">
                <button type="button" class="btn btn-sm btn-secondary" data-file-action="up" data-index="${idx}" ${isFirst ? "disabled" : ""} title="上移順序">&uarr; 上移</button>
                <button type="button" class="btn btn-sm btn-secondary" data-file-action="down" data-index="${idx}" ${isLast ? "disabled" : ""} title="下移順序">&darr; 下移</button>
                <button type="button" class="btn btn-sm btn-danger" data-file-action="remove" data-index="${idx}" ${state.fileDrafts.length <= 1 ? "disabled" : ""} title="刪除此筆">刪除</button>
              </div>
            </div>
            <div class="file-mapping-inputs">
              <div>
                <label style="font-size:12px;">本機檔案絕對路徑 (localPath)</label>
                <input type="text" class="input-local-path" value="${escapeHtml(item.localPath)}" placeholder="例如：C:\\Build\\App.jar" />
              </div>
              <div>
                <label style="font-size:12px;">遠端目標絕對路徑 (remotePath)</label>
                <input type="text" class="input-remote-path" value="${escapeHtml(item.remotePath)}" placeholder="例如：/opt/app/App.jar" />
              </div>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // --- WebLogic 多 AP 模式：apTargets 草稿與 {ap} 產生器 ---

  function syncApDraftsFromInputs() {
    const container = document.getElementById("ap-targets-container");
    if (!container) return;
    const rows = container.querySelectorAll(".ap-target-row");
    rows.forEach((row, idx) => {
      if (state.apDrafts[idx]) {
        state.apDrafts[idx].apCode = row.querySelector(".input-ap-code").value;
        state.apDrafts[idx].appName = row.querySelector(".input-ap-appname").value;
        state.apDrafts[idx].targets = row.querySelector(".input-ap-targets").value;
        state.apDrafts[idx].remotePath = row.querySelector(".input-ap-remotepath").value;
      }
    });
  }

  function renderApTargetsDrafts() {
    const container = document.getElementById("ap-targets-container");
    if (!container) return;

    if (state.apDrafts.length === 0) {
      state.apDrafts.push({ id: "", apCode: "", remotePath: "", appName: "", targets: "" });
    }

    const redeployOn = document.getElementById("profile-wl-redeploy-enabled").checked;
    const uploadMode = document.getElementById("profile-wl-upload-mode").value;
    const isRestOnly = redeployOn && uploadMode === "rest_only";
    const appNameReqMark = redeployOn ? `<span class="req">*</span>` : `<span class="text-muted">（選填）</span>`;
    const remotePathReqMark = isRestOnly
      ? `<span class="text-muted">（純 REST 模式可留空）</span>`
      : `<span class="req">*</span>`;

    container.innerHTML = state.apDrafts
      .map((item, idx) => {
        const isFirst = idx === 0;
        const isLast = idx === state.apDrafts.length - 1;
        return `
          <div class="ap-target-row" data-drag-scope="apDrafts" data-index="${idx}">
            <div class="file-mapping-header">
              <div style="display:flex; align-items:center; gap:6px;">
                <span class="drag-handle ap-drag-handle" title="按住拖曳調整 AP 順序">⠿</span>
                <span><strong>AP #${idx + 1}</strong> ${item.id ? `<code>${escapeHtml(item.id)}</code>` : "(新 AP 目標)"}</span>
              </div>
              <div style="display:flex; gap:4px;">
                <button type="button" class="btn btn-sm btn-secondary" data-ap-action="up" data-index="${idx}" ${isFirst ? "disabled" : ""} title="上移順序">&uarr; 上移</button>
                <button type="button" class="btn btn-sm btn-secondary" data-ap-action="down" data-index="${idx}" ${isLast ? "disabled" : ""} title="下移順序">&darr; 下移</button>
                <button type="button" class="btn btn-sm btn-danger" data-ap-action="remove" data-index="${idx}" ${state.apDrafts.length <= 1 ? "disabled" : ""} title="刪除此 AP">刪除</button>
              </div>
            </div>
            <div class="ap-target-grid-top">
              <div>
                <label style="font-size:12px;">AP 代碼 / Port <span class="req">*</span></label>
                <input type="text" class="input-ap-code" value="${escapeHtml(item.apCode)}" placeholder="如：7011" />
              </div>
              <div>
                <label style="font-size:12px;">WebLogic AP 名稱 (appName) ${appNameReqMark}</label>
                <input type="text" class="input-ap-appname" value="${escapeHtml(item.appName)}" placeholder="如：PMCForcastSystemEAR_7011" />
              </div>
              <div>
                <label style="font-size:12px;">Targets <span class="text-muted">（新 AP 佈署必填）</span></label>
                <input type="text" class="input-ap-targets" list="wl-targets-datalist" value="${escapeHtml(item.targets)}" placeholder="如：test1 或 PC01" />
              </div>
            </div>
            <div>
              <label style="font-size:12px;">該 AP 遠端目標絕對路徑 (remotePath) ${remotePathReqMark}</label>
              <input type="text" class="input-ap-remotepath" value="${escapeHtml(item.remotePath)}" placeholder="如：/product/WLS12214_domain/servers/AdminServer/upload/PMCForcastSystemEAR_7011.ear/app/PMCForcastSystemEAR_7011.ear" />
            </div>
          </div>
        `;
      })
      .join("");
  }

  function updateWeblogicStrategyVisibility() {
    const redeployOn = document.getElementById("profile-wl-redeploy-enabled").checked;
    const fieldsEl = document.getElementById("profile-wl-strategy-fields");
    if (fieldsEl) {
      fieldsEl.classList.toggle("hidden", !redeployOn);
    }
    if (!redeployOn) {
      document.getElementById("profile-wl-upload-mode").value = "auto";
    }
  }

  async function handleFetchWeblogicTargets() {
    const serverId = document.getElementById("profile-server-select").value.trim();
    if (!serverId) {
      showToast("請先選擇目標 Server，再讀取 WebLogic 可用 Targets。", true);
      return;
    }
    const btn = document.getElementById("btn-fetch-wl-targets");
    const origText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "讀取中...";
    try {
      const res = await apiRequest(
        "GET",
        `/api/servers/${encodeURIComponent(serverId)}/weblogic/targets`
      );
      const targets = res.targets || [];
      const datalist = document.getElementById("wl-targets-datalist");
      if (datalist) {
        datalist.innerHTML = targets
          .map(
            (t) =>
              `<option value="${escapeHtml(t.name)}">${escapeHtml(t.type === "cluster" ? "Cluster" : "Server")}: ${escapeHtml(t.name)}</option>`
          )
          .join("");
      }
      if (targets.length === 0) {
        showToast("已連線 WebLogic，但未查詢到任何 Servers 或 Clusters。", true);
      } else {
        showToast(
          `已讀取 ${targets.length} 個可用 Targets（${targets.map((t) => t.name).join("、")}），可直接於下方 Targets 欄選取！`
        );
      }
    } catch (err) {
      showToast("讀取 WebLogic Targets 失敗：" + err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = origText;
    }
  }

  function handleInferApTemplate() {
    syncApDraftsFromInputs();
    if (state.apDrafts.length === 0) return;
    const first = state.apDrafts[0];
    const code = (first.apCode || "").trim();
    if (!code) {
      showToast("請先在第 1 筆 AP 填寫「AP 代碼」（例如 7011），才能自動推導 {ap} 範本。", true);
      return;
    }
    const rPath = (first.remotePath || "").trim();
    const aName = (first.appName || "").trim();

    if (rPath) {
      document.getElementById("profile-wl-remote-tpl").value = rPath.split(code).join("{ap}");
    }
    if (aName) {
      document.getElementById("profile-wl-app-tpl").value = aName.split(code).join("{ap}");
    }
    showToast(`已根據 AP「${code}」自動推導 {ap} 範本！`);
  }

  function handleGenerateApTargets() {
    syncApDraftsFromInputs();
    const remoteTpl = document.getElementById("profile-wl-remote-tpl").value.trim();
    const appTpl = document.getElementById("profile-wl-app-tpl").value.trim();
    const rawBatch = document.getElementById("profile-wl-batch-codes").value.trim();

    if (!rawBatch) {
      showToast("請先輸入要批次產生的 AP 代碼（例如：7011, 7013, 7015）。", true);
      return;
    }
    if (!remoteTpl && !appTpl) {
      showToast("請先填寫「遠端路徑範本」或「AP 名稱範本」（使用 {ap} 代表 AP 代碼）。", true);
      return;
    }

    const codes = [];
    rawBatch.split(/[,;\s]+/).forEach((token) => {
      const c = token.trim();
      if (c && !codes.includes(c)) {
        codes.push(c);
      }
    });

    if (codes.length === 0) {
      showToast("未解析出有效的 AP 代碼。", true);
      return;
    }

    // 移除空白預設佔位列
    state.apDrafts = state.apDrafts.filter(
      (item) =>
        (item.apCode && item.apCode.trim()) ||
        (item.remotePath && item.remotePath.trim()) ||
        (item.appName && item.appName.trim())
    );

    let addedCount = 0;
    let updatedCount = 0;

    codes.forEach((code) => {
      const generatedRemote = remoteTpl ? remoteTpl.split("{ap}").join(code) : "";
      const generatedApp = appTpl ? appTpl.split("{ap}").join(code) : "";

      const existing = state.apDrafts.find((item) => (item.apCode || "").trim() === code);
      if (existing) {
        if (generatedRemote) existing.remotePath = generatedRemote;
        if (generatedApp) existing.appName = generatedApp;
        updatedCount += 1;
      } else {
        state.apDrafts.push({
          id: "",
          apCode: code,
          remotePath: generatedRemote,
          appName: generatedApp,
          targets: "",
        });
        addedCount += 1;
      }
    });

    document.getElementById("profile-wl-batch-codes").value = "";
    renderApTargetsDrafts();
    showToast(`已依範本處理完成（新增 ${addedCount} 筆、更新 ${updatedCount} 筆 AP）！`);
  }

  function resetProfileForm() {
    document.getElementById("profile-copy-banner").classList.add("hidden");
    document.getElementById("profile-id-input").value = "";
    document.getElementById("profile-name-input").value = "";
    document.getElementById("profile-server-select").value = "";
    document.getElementById("profile-form-title").textContent = "新增佈署設定";

    document.getElementById("profile-wl-local-path").value = "";
    document.getElementById("profile-wl-redeploy-enabled").checked = true;
    document.getElementById("profile-wl-upload-mode").value = "auto";
    document.getElementById("profile-wl-autostart").checked = true;
    document.getElementById("profile-wl-remote-tpl").value = "";
    document.getElementById("profile-wl-app-tpl").value = "";
    document.getElementById("profile-wl-batch-codes").value = "";
    document.getElementById("profile-wl-timeout").value = "300";
    document.getElementById("profile-wl-path").value = DEFAULT_WL_PATH;
    document.getElementById("profile-wl-deploy-path").value = DEFAULT_WL_DEPLOY_PATH;
    document.getElementById("profile-wl-start-path").value = DEFAULT_WL_START_PATH;
    document.getElementById("profile-wl-body").value = "";

    state.fileDrafts = [{ id: "", localPath: "", remotePath: "" }];
    state.apDrafts = [{ id: "", apCode: "", remotePath: "", appName: "", targets: "" }];

    setSelectedProfileMode("standard");
    updateWeblogicStrategyVisibility();
    updateSelectedServerPreview();
    renderFileMappingsDrafts();
    renderApTargetsDrafts();
  }

  function populateProfileFormFromObject(prof, isCopyDraft) {
    document.getElementById("profile-id-input").value = isCopyDraft ? "" : prof.id;
    document.getElementById("profile-name-input").value = isCopyDraft
      ? `${prof.name} (複製)`
      : prof.name;
    document.getElementById("profile-server-select").value = prof.serverId;

    if (isCopyDraft) {
      document.getElementById("profile-form-title").textContent = `複製新增佈署設定（來源：${prof.name}）`;
      document.getElementById("profile-copy-banner").classList.remove("hidden");
      document.getElementById("profile-copy-banner-text").textContent =
        `已帶入「${prof.name}」的完整設定內容，確認或修改後點擊「保存佈署設定」即可正式建立新設定。`;
    } else {
      document.getElementById("profile-form-title").textContent = `修改佈署設定 (${prof.id})`;
      document.getElementById("profile-copy-banner").classList.add("hidden");
    }

    const mode = prof.mode === "weblogic" ? "weblogic" : "standard";
    if (mode === "weblogic") {
      const wl = prof.weblogic || {};
      document.getElementById("profile-wl-local-path").value = wl.localPath || "";
      document.getElementById("profile-wl-redeploy-enabled").checked =
        wl.redeployEnabled !== undefined ? Boolean(wl.redeployEnabled) : true;
      document.getElementById("profile-wl-upload-mode").value = wl.uploadMode || "auto";
      document.getElementById("profile-wl-autostart").checked =
        wl.autoStartOnDeploy !== undefined ? Boolean(wl.autoStartOnDeploy) : true;
      document.getElementById("profile-wl-remote-tpl").value = wl.remotePathTemplate || "";
      document.getElementById("profile-wl-app-tpl").value = wl.appNameTemplate || "";
      document.getElementById("profile-wl-batch-codes").value = "";
      document.getElementById("profile-wl-timeout").value = String(wl.timeoutSeconds || 300);
      document.getElementById("profile-wl-path").value = wl.redeployPath || DEFAULT_WL_PATH;
      document.getElementById("profile-wl-deploy-path").value = wl.deployPath || DEFAULT_WL_DEPLOY_PATH;
      document.getElementById("profile-wl-start-path").value = wl.startPath || DEFAULT_WL_START_PATH;
      document.getElementById("profile-wl-body").value = wl.requestBodyJson || "";

      state.apDrafts = (wl.apTargets || []).map((ap) => ({
        id: isCopyDraft ? "" : ap.id || "",
        apCode: ap.apCode || "",
        remotePath: ap.remotePath || "",
        appName: ap.appName || "",
        targets: ap.targets || "",
      }));
      state.fileDrafts = [{ id: "", localPath: wl.localPath || "", remotePath: "" }];
    } else {
      state.fileDrafts = (prof.files || []).map((f) => ({
        id: isCopyDraft ? "" : f.id || "",
        localPath: f.localPath || "",
        remotePath: f.remotePath || "",
      }));
      state.apDrafts = [{ id: "", apCode: "", remotePath: "", appName: "", targets: "" }];
      document.getElementById("profile-wl-local-path").value = "";
      document.getElementById("profile-wl-redeploy-enabled").checked = true;
      document.getElementById("profile-wl-upload-mode").value = "auto";
      document.getElementById("profile-wl-autostart").checked = true;
      document.getElementById("profile-wl-remote-tpl").value = "";
      document.getElementById("profile-wl-app-tpl").value = "";
      document.getElementById("profile-wl-batch-codes").value = "";
      document.getElementById("profile-wl-timeout").value = "300";
      document.getElementById("profile-wl-path").value = DEFAULT_WL_PATH;
      document.getElementById("profile-wl-deploy-path").value = DEFAULT_WL_DEPLOY_PATH;
      document.getElementById("profile-wl-start-path").value = DEFAULT_WL_START_PATH;
      document.getElementById("profile-wl-body").value = "";
    }

    setSelectedProfileMode(mode);
    updateWeblogicStrategyVisibility();
    updateSelectedServerPreview();
    renderFileMappingsDrafts();
    renderApTargetsDrafts();
  }

  function editProfileForm(profileId) {
    const prof = state.profiles.find((p) => p.id === profileId);
    if (!prof) return;
    populateProfileFormFromObject(prof, false);
    document.getElementById("profile-form").scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function copyProfileToDraft(profileId) {
    const prof = state.profiles.find((p) => p.id === profileId);
    if (!prof) return;
    populateProfileFormFromObject(prof, true);
    document.getElementById("profile-name-input").focus();
    showToast(`已將「${prof.name}」帶入右側複製草稿，確認後請按保存！`);
  }

  async function handleProfileFormSubmit(e) {
    e.preventDefault();
    const id = document.getElementById("profile-id-input").value.trim();
    const name = document.getElementById("profile-name-input").value.trim();
    const serverId = document.getElementById("profile-server-select").value.trim();
    const mode = getSelectedProfileMode();

    let payload = null;

    if (mode === "weblogic") {
      syncApDraftsFromInputs();
      const localPath = document.getElementById("profile-wl-local-path").value.trim();
      const redeployEnabled = document.getElementById("profile-wl-redeploy-enabled").checked;
      const uploadMode = document.getElementById("profile-wl-upload-mode").value || "auto";
      const autoStartOnDeploy = document.getElementById("profile-wl-autostart").checked;
      const remotePathTemplate = document.getElementById("profile-wl-remote-tpl").value.trim();
      const appNameTemplate = document.getElementById("profile-wl-app-tpl").value.trim();
      const timeoutStr = document.getElementById("profile-wl-timeout").value.trim();
      const redeployPath = document.getElementById("profile-wl-path").value.trim() || DEFAULT_WL_PATH;
      const deployPath = document.getElementById("profile-wl-deploy-path").value.trim() || DEFAULT_WL_DEPLOY_PATH;
      const startPath = document.getElementById("profile-wl-start-path").value.trim() || DEFAULT_WL_START_PATH;
      const requestBodyJson = document.getElementById("profile-wl-body").value.trim();

      const apTargets = state.apDrafts.map((ap) => {
        const obj = {
          apCode: (ap.apCode || "").trim(),
          remotePath: (ap.remotePath || "").trim(),
          appName: (ap.appName || "").trim(),
          targets: (ap.targets || "").trim(),
        };
        if (ap.id) obj.id = ap.id;
        return obj;
      });

      payload = {
        name,
        mode: "weblogic",
        serverId,
        weblogic: {
          localPath,
          redeployEnabled,
          uploadMode: redeployEnabled ? uploadMode : "auto",
          autoStartOnDeploy,
          remotePathTemplate,
          appNameTemplate,
          timeoutSeconds: timeoutStr ? Number(timeoutStr) : 300,
          redeployPath,
          deployPath,
          startPath,
          requestBodyJson,
          apTargets,
        },
      };
    } else {
      syncFileDraftsFromInputs();
      const files = state.fileDrafts.map((f) => {
        const obj = {
          localPath: (f.localPath || "").trim(),
          remotePath: (f.remotePath || "").trim(),
        };
        if (f.id) obj.id = f.id;
        return obj;
      });

      payload = {
        name,
        mode: "standard",
        serverId,
        files,
      };
    }

    try {
      if (!id) {
        await apiRequest("POST", "/api/profiles", payload);
        showToast("新增佈署設定成功！");
      } else {
        await apiRequest("PUT", `/api/profiles/${encodeURIComponent(id)}`, payload);
        showToast("修改佈署設定成功！");
      }
      resetProfileForm();
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function saveReorderedProfiles(newProfileIds) {
    try {
      const res = await apiRequest("PUT", "/api/profiles/reorder", {
        profileIds: newProfileIds,
      });
      state.profiles = res.deploymentProfiles || [];
      renderProfilesTable();
      renderDeployQuickList();
      showToast("已更新並保存佈署設定排序！");
    } catch (err) {
      showToast("更新佈署設定排序失敗：" + err.message, true);
      await loadAllData();
    }
  }

  function moveProfileByOffset(index, offset) {
    const targetIdx = index + offset;
    if (targetIdx < 0 || targetIdx >= state.profiles.length) return;
    const ids = state.profiles.map((p) => p.id);
    const tmp = ids[index];
    ids[index] = ids[targetIdx];
    ids[targetIdx] = tmp;
    saveReorderedProfiles(ids);
  }

  async function handleDeleteProfile(profileId) {
    const prof = state.profiles.find((p) => p.id === profileId);
    if (!prof) return;
    if (!window.confirm(`確定要刪除佈署設定「${prof.name} (${prof.id})」嗎？`)) {
      return;
    }
    try {
      await apiRequest("DELETE", `/api/profiles/${encodeURIComponent(profileId)}`);
      showToast("已刪除佈署設定。");
      if (document.getElementById("profile-id-input").value === profileId) {
        resetProfileForm();
      }
      await loadAllData();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function renderProfilesTable() {
    const tbody = document.getElementById("profiles-tbody");
    if (!tbody) return;

    if (state.profiles.length === 0) {
      tbody.innerHTML = `<tr><td colspan="4" class="text-muted" style="text-align:center;">目前尚無佈署設定，請先新增 Server 後建立佈署設定。</td></tr>`;
      return;
    }

    tbody.innerHTML = state.profiles
      .map((prof, idx) => {
        const isFirst = idx === 0;
        const isLast = idx === state.profiles.length - 1;
        const srv = state.servers.find((s) => s.id === prof.serverId);
        const srvHtml = srv
          ? `<strong>${escapeHtml(srv.name)}</strong> <code style="font-size:11.5px;">${escapeHtml(srv.host)}:${escapeHtml(srv.port)}</code>`
          : `<span class="text-danger">未知 Server (${escapeHtml(prof.serverId)})</span>`;

        let modeSummaryHtml = "";
        let targetDetailHtml = "";

        if (prof.mode === "weblogic") {
          const wl = prof.weblogic || {};
          const aps = wl.apTargets || [];
          const redeployPill = wl.redeployEnabled
            ? wl.uploadMode === "rest_only"
              ? `<span class="status-pill status-running">純 REST 佈署</span>`
              : `<span class="status-pill status-running">自動 Redeploy / 智慧佈署</span>`
            : `<span class="status-pill status-neutral">僅上傳 SFTP</span>`;
          modeSummaryHtml = `<div style="margin-top:4px;"><span class="status-pill status-succeeded">WebLogic 多 AP (${aps.length})</span> ${redeployPill}</div>`;

          const apTagsHtml = aps
            .map((ap) => `<span class="ap-tag-static">${escapeHtml(ap.apCode)}</span>`)
            .join("");
          targetDetailHtml = `
            <div style="margin-top:4px; font-size:12px;" class="text-muted" title="${escapeHtml(wl.localPath || "")}">
              來源檔：<code>${escapeHtml(basenameOfWindowsPath(wl.localPath))}</code>
            </div>
            <div style="margin-top:3px;">${apTagsHtml}</div>
          `;
        } else {
          const fileCount = (prof.files || []).length;
          modeSummaryHtml = `<div style="margin-top:4px;"><span class="status-pill status-neutral">一般檔案上傳 (${fileCount} 筆)</span></div>`;
          targetDetailHtml = `<div style="margin-top:4px; font-size:12px;" class="text-muted">共 <strong>${fileCount}</strong> 筆檔案對應</div>`;
        }

        return `
          <tr class="sortable-row" draggable="true" data-drag-scope="profiles" data-index="${idx}">
            <td>
              <div class="order-controls">
                <span class="drag-handle" title="按住滑鼠拖曳排序">⠿</span>
                <button type="button" class="btn btn-xs btn-secondary" data-action="move-profile-up" data-index="${idx}" ${isFirst ? "disabled" : ""} title="上移">&uarr;</button>
                <button type="button" class="btn btn-xs btn-secondary" data-action="move-profile-down" data-index="${idx}" ${isLast ? "disabled" : ""} title="下移">&darr;</button>
              </div>
            </td>
            <td>
              <strong>${escapeHtml(prof.name)}</strong><br/>
              <code>${escapeHtml(prof.id)}</code>
              ${modeSummaryHtml}
            </td>
            <td>${srvHtml}${targetDetailHtml}</td>
            <td>
              <div style="display:flex; gap:6px; flex-wrap:wrap;">
                <button type="button" class="btn btn-sm btn-primary" data-action="prepare-deploy" data-id="${escapeHtml(prof.id)}">佈署</button>
                <button type="button" class="btn btn-sm btn-secondary" data-action="edit-profile" data-id="${escapeHtml(prof.id)}">編輯</button>
                <button type="button" class="btn btn-sm btn-secondary" data-action="copy-profile" data-id="${escapeHtml(prof.id)}">複製</button>
                <button type="button" class="btn btn-sm btn-danger" data-action="delete-profile" data-id="${escapeHtml(prof.id)}">刪除</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  function renderDeployQuickList() {
    const container = document.getElementById("deploy-profiles-quicklist");
    if (!container) return;

    if (state.profiles.length === 0) {
      container.innerHTML = `
        <div class="empty-state">
          <p>尚無可用的佈署設定。</p>
          <button type="button" class="btn btn-secondary" onclick="document.querySelector('[data-tab=\\'tab-profiles\\']').click()">前往新增佈署設定</button>
        </div>
      `;
      return;
    }

    const isRunning = Boolean(state.activeJobId);

    container.innerHTML = state.profiles
      .map((prof) => {
        const srv = state.servers.find((s) => s.id === prof.serverId);
        const srvText = srv
          ? `${srv.name} (${srv.host}:${srv.port} · ${srv.username})`
          : `未知 Server (${prof.serverId})`;

        if (prof.mode === "weblogic") {
          const wl = prof.weblogic || {};
          const aps = wl.apTargets || [];
          const wlBadge = wl.redeployEnabled
            ? wl.uploadMode === "rest_only"
              ? `<span class="status-pill status-running">純 REST 上傳佈署</span>`
              : `<span class="status-pill status-running">智慧 Redeploy / 新 AP 佈署</span>`
            : `<span class="status-pill status-neutral">僅上傳 SFTP (不重啟)</span>`;

          const apChipsHtml = aps
            .map(
              (ap) => `
              <button
                type="button"
                class="ap-chip-btn"
                data-action="prepare-deploy-ap"
                data-id="${escapeHtml(prof.id)}"
                data-ap-id="${escapeHtml(ap.id)}"
                ${isRunning ? "disabled title='目前已有佈署工作執行中'" : `title="直接選擇 AP ${escapeHtml(ap.apCode)} 準備佈署"`}
              >
                AP: ${escapeHtml(ap.apCode)}
              </button>
            `
            )
            .join("");

          return `
            <div class="profile-quick-card">
              <div style="flex:1; min-width:0;">
                <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:4px;">
                  <h3 style="margin:0;">${escapeHtml(prof.name)}</h3>
                  ${wlBadge}
                </div>
                <div class="text-muted" style="font-size:12px;">
                  目標 Server：<code>${escapeHtml(srvText)}</code> · 來源檔：<code title="${escapeHtml(wl.localPath || "")}">${escapeHtml(basenameOfWindowsPath(wl.localPath))}</code>
                </div>
                <div class="ap-quick-chips">${apChipsHtml}</div>
              </div>
              <div>
                <button
                  type="button"
                  class="btn btn-primary"
                  data-action="prepare-deploy"
                  data-id="${escapeHtml(prof.id)}"
                  ${isRunning ? "disabled title='目前已有佈署工作執行中'" : ""}
                >
                  準備佈署
                </button>
              </div>
            </div>
          `;
        }

        const fileCount = (prof.files || []).length;
        return `
          <div class="profile-quick-card">
            <div>
              <h3>${escapeHtml(prof.name)}</h3>
              <div class="text-muted" style="font-size:12px;">
                目標 Server：<code>${escapeHtml(srvText)}</code> · 一般檔案上傳（共 <strong>${fileCount}</strong> 筆）
              </div>
            </div>
            <div>
              <button
                type="button"
                class="btn btn-primary"
                data-action="prepare-deploy"
                data-id="${escapeHtml(prof.id)}"
                ${isRunning ? "disabled title='目前已有佈署工作執行中'" : ""}
              >
                準備佈署
              </button>
            </div>
          </div>
        `;
      })
      .join("");
  }

  // -------------------- 確認佈署（單選 AP）與觸發工作 --------------------

  function openConfirmDeployModal(profileId, preselectedApId = null) {
    const prof = state.profiles.find((p) => p.id === profileId);
    if (!prof) return;
    const srv = state.servers.find((s) => s.id === prof.serverId);
    if (!srv) {
      showToast("此佈署設定引用的 Server 不存在！", true);
      return;
    }

    state.pendingConfirmProfileId = prof.id;
    state.pendingDeployAction = "redeploy";
    state.pendingInspectResult = null;
    state.pendingInspectLoading = false;
    state.pendingInspectError = null;

    if (prof.mode === "weblogic") {
      const aps = (prof.weblogic && prof.weblogic.apTargets) || [];
      if (aps.length === 0) {
        showToast("此 WebLogic 設定沒有任何 AP 目標！", true);
        return;
      }
      const matched = preselectedApId ? aps.find((a) => a.id === preselectedApId) : null;
      state.pendingConfirmApTargetId = matched ? matched.id : aps[0].id;
    } else {
      state.pendingConfirmApTargetId = null;
    }

    renderConfirmDeployModalContent();
    document.getElementById("confirm-deploy-modal").classList.remove("hidden");
    if (prof.mode === "weblogic" && prof.weblogic && prof.weblogic.redeployEnabled) {
      inspectConfirmDeployTarget();
    }
  }

  function renderConfirmActionAndTargetsUi() {
    const prof = state.profiles.find((p) => p.id === state.pendingConfirmProfileId);
    if (!prof) return;
    const wl = prof.weblogic || {};
    const aps = wl.apTargets || [];
    const currentAp = aps.find((a) => a.id === state.pendingConfirmApTargetId) || aps[0];
    const isWlActive = prof.mode === "weblogic" && Boolean(wl.redeployEnabled) && Boolean(currentAp);

    const inspectBox = document.getElementById("confirm-wl-inspect-box");
    const actionSection = document.getElementById("confirm-wl-action-section");
    const targetSection = document.getElementById("confirm-wl-target-section");
    const wlNotice = document.getElementById("confirm-weblogic-notice");
    const wlSkipNotice = document.getElementById("confirm-weblogic-skip-notice");
    const wlSummary = document.getElementById("confirm-wl-summary");
    const filesTbody = document.getElementById("confirm-files-tbody");

    if (!isWlActive) {
      inspectBox.classList.add("hidden");
      actionSection.classList.add("hidden");
      targetSection.classList.add("hidden");
      return;
    }

    // 1. 預檢結果卡片
    inspectBox.classList.remove("hidden", "inspect-loading", "inspect-redeploy", "inspect-deploy", "inspect-error");
    if (state.pendingInspectLoading) {
      inspectBox.classList.add("inspect-loading");
      inspectBox.innerHTML = `<strong>⏳ 正在偵測 WebLogic AP 狀態...</strong> 查詢 <code>${escapeHtml(currentAp.appName)}</code> 是否已部署於 WebLogic。`;
    } else if (state.pendingInspectError) {
      inspectBox.classList.add("inspect-error");
      inspectBox.innerHTML = `<strong>⚠ 無法自動偵測 AP 狀態：</strong>${escapeHtml(state.pendingInspectError)}<div class="text-muted" style="font-size:12px; margin-top:4px;">您仍可手動選擇下方佈署動作繼續執行。</div>`;
    } else if (state.pendingInspectResult) {
      const insp = state.pendingInspectResult;
      if (insp.exists) {
        inspectBox.classList.add("inspect-redeploy");
        const stLabel = insp.state ? `（目前狀態：<code>${escapeHtml(insp.state)}</code>）` : "";
        const tgtLabel =
          insp.currentTargets && insp.currentTargets.length > 0
            ? ` · 目前 Targets：<code>${escapeHtml(insp.currentTargets.join(", "))}</code>`
            : "";
        inspectBox.innerHTML = `<strong>✅ 偵測到既有 AP：</strong><code>${escapeHtml(currentAp.appName)}</code>${stLabel}${tgtLabel}，建議執行「更新現有 AP (Redeploy)」。`;
      } else {
        inspectBox.classList.add("inspect-deploy");
        inspectBox.innerHTML = `<strong>🆕 WebLogic 尚未部署此 AP（或已因閒置被清除）：</strong><code>${escapeHtml(currentAp.appName)}</code>，已自動切換為「新 AP 首次佈署並啟動 (Deploy &amp; Start)」。`;
      }
    } else {
      inspectBox.classList.add("hidden");
    }

    // 2. 佈署動作選擇與 Target 設定
    actionSection.classList.remove("hidden");
    const action = state.pendingDeployAction === "deploy" ? "deploy" : "redeploy";
    document.querySelectorAll('input[name="confirm-wl-action-radio"]').forEach((r) => {
      r.checked = r.value === action;
    });
    document.getElementById("confirm-action-pill-redeploy").classList.toggle("selected", action === "redeploy");
    document.getElementById("confirm-action-pill-deploy").classList.toggle("selected", action === "deploy");

    const srv = state.servers.find((s) => s.id === prof.serverId) || {};
    const srvWl = srv.weblogic || {};
    const noticeDetail = document.getElementById("confirm-wl-notice-detail");
    const isRestOnly = wl.uploadMode === "rest_only";

    if (action === "deploy") {
      targetSection.classList.remove("hidden");
      const chipsEl = document.getElementById("confirm-wl-target-chips");
      const targetsInput = document.getElementById("confirm-wl-targets-input");
      const availTargets = (state.pendingInspectResult && state.pendingInspectResult.availableTargets) || [];
      const curVal = targetsInput.value.trim();

      if (availTargets.length > 0) {
        chipsEl.innerHTML =
          `<span class="text-muted" style="font-size:12px; align-self:center;">可用 Targets：</span>` +
          availTargets
            .map((t) => {
              const isAct = curVal
                .split(",")
                .map((x) => x.trim())
                .includes(t.name);
              return `<button type="button" class="target-chip-btn ${isAct ? "active" : ""}" data-pick-target="${escapeHtml(t.name)}">${escapeHtml(t.name)}</button>`;
            })
            .join("");
      } else {
        chipsEl.innerHTML = `<span class="text-muted" style="font-size:12px;">（可手動輸入 Target 名稱，例如 test1 或 PC01）</span>`;
      }

      wlNotice.classList.remove("hidden");
      wlSkipNotice.classList.add("hidden");
      const autoStartText = wl.autoStartOnDeploy !== false ? "並自動啟動 AP" : "（不自動啟動）";
      noticeDetail.innerHTML = `將透過 WebLogic REST Multipart 直接上傳至 <code>${escapeHtml(srvWl.adminUrl || "-")}</code>，首次部署新 AP「<strong>${escapeHtml(currentAp.appName || "-")}</strong>」${autoStartText}。`;
      wlSummary.innerHTML = `<span class="status-pill status-succeeded">新 AP 首次佈署 (${escapeHtml(currentAp.appName)})</span>`;

      filesTbody.innerHTML = `
        <tr>
          <td>#1</td>
          <td><code>${escapeHtml(wl.localPath)}</code></td>
          <td><code>(WebLogic REST Multipart 上傳：${escapeHtml(currentAp.appName)})</code></td>
        </tr>
      `;
    } else {
      targetSection.classList.add("hidden");
      wlNotice.classList.remove("hidden");
      wlSkipNotice.classList.add("hidden");
      if (isRestOnly) {
        noticeDetail.innerHTML = `將跳過 SFTP，直接透過 WebLogic REST Multipart 對 <code>${escapeHtml(srvWl.adminUrl || "-")}</code> 的 AP「<strong>${escapeHtml(currentAp.appName || "-")}</strong>」執行 Redeploy。`;
        wlSummary.innerHTML = `<span class="status-pill status-running">純 REST Redeploy (${escapeHtml(currentAp.appName)})</span>`;
        filesTbody.innerHTML = `
          <tr>
            <td>#1</td>
            <td><code>${escapeHtml(wl.localPath)}</code></td>
            <td><code>(WebLogic REST Multipart 上傳：${escapeHtml(currentAp.appName)})</code></td>
          </tr>
        `;
      } else {
        noticeDetail.innerHTML = `當檔案 SFTP 上傳成功後，將自動對 <code>${escapeHtml(srvWl.adminUrl || "-")}</code> 的 AP「<strong>${escapeHtml(currentAp.appName || "-")}</strong>」執行 Redeploy（此動作會影響線上服務）。`;
        wlSummary.innerHTML = `<span class="status-pill status-running">SFTP + Redeploy (${escapeHtml(currentAp.appName)})</span>`;
        filesTbody.innerHTML = `
          <tr>
            <td>#1</td>
            <td><code>${escapeHtml(wl.localPath)}</code></td>
            <td><code>${escapeHtml(currentAp.remotePath)}</code></td>
          </tr>
        `;
      }
    }
  }

  async function inspectConfirmDeployTarget() {
    const profileId = state.pendingConfirmProfileId;
    const apId = state.pendingConfirmApTargetId;
    const prof = state.profiles.find((p) => p.id === profileId);
    if (!prof || prof.mode !== "weblogic" || !prof.weblogic || !prof.weblogic.redeployEnabled) {
      return;
    }

    const reqSeq = ++state.pendingInspectReqSeq;
    state.pendingInspectLoading = true;
    state.pendingInspectError = null;
    state.pendingInspectResult = null;
    renderConfirmActionAndTargetsUi();

    const aps = prof.weblogic.apTargets || [];
    const currentAp = aps.find((a) => a.id === apId) || aps[0];
    document.getElementById("confirm-wl-targets-input").value = (currentAp && currentAp.targets) || "";

    try {
      const qs = apId ? `?apTargetId=${encodeURIComponent(apId)}` : "";
      const res = await apiRequest(
        "GET",
        `/api/profiles/${encodeURIComponent(profileId)}/weblogic-status${qs}`
      );
      if (reqSeq !== state.pendingInspectReqSeq) return;
      state.pendingInspectLoading = false;
      state.pendingInspectResult = res;
      state.pendingDeployAction = res.recommendedAction === "deploy" ? "deploy" : "redeploy";

      if (!document.getElementById("confirm-wl-targets-input").value.trim()) {
        if (res.configuredTargets) {
          document.getElementById("confirm-wl-targets-input").value = res.configuredTargets;
        } else if (res.currentTargets && res.currentTargets.length > 0) {
          document.getElementById("confirm-wl-targets-input").value = res.currentTargets.join(",");
        }
      }
      renderConfirmActionAndTargetsUi();
    } catch (err) {
      if (reqSeq !== state.pendingInspectReqSeq) return;
      state.pendingInspectLoading = false;
      state.pendingInspectError = err.message;
      state.pendingDeployAction = "redeploy";
      renderConfirmActionAndTargetsUi();
    }
  }

  function renderConfirmDeployModalContent() {
    const prof = state.profiles.find((p) => p.id === state.pendingConfirmProfileId);
    if (!prof) return;
    const srv = state.servers.find((s) => s.id === prof.serverId);
    if (!srv) return;

    document.getElementById("confirm-profile-name").textContent = prof.name;
    document.getElementById("confirm-server-name").textContent = srv.name;
    document.getElementById("confirm-server-hostport").textContent = `${srv.host}:${srv.port}`;
    document.getElementById("confirm-server-user").textContent = srv.username;
    document.getElementById("confirm-server-jump").textContent = formatJumpSummaryText(srv.jumpHost);

    const apSection = document.getElementById("confirm-ap-selector-section");
    const apRadioGroup = document.getElementById("confirm-ap-radio-group");
    const wlNotice = document.getElementById("confirm-weblogic-notice");
    const wlSkipNotice = document.getElementById("confirm-weblogic-skip-notice");
    const wlSummary = document.getElementById("confirm-wl-summary");
    const selectedApSpan = document.getElementById("confirm-selected-ap");
    const filesTbody = document.getElementById("confirm-files-tbody");

    if (prof.mode === "weblogic") {
      const wl = prof.weblogic || {};
      const aps = wl.apTargets || [];
      const currentAp = aps.find((a) => a.id === state.pendingConfirmApTargetId) || aps[0];
      if (currentAp) {
        state.pendingConfirmApTargetId = currentAp.id;
      }

      apSection.classList.remove("hidden");
      apRadioGroup.innerHTML = aps
        .map((ap) => {
          const isSelected = currentAp && ap.id === currentAp.id;
          return `
            <label class="ap-radio-pill ${isSelected ? "selected" : ""}" data-select-ap-id="${escapeHtml(ap.id)}">
              <input type="radio" name="confirm-ap-radio" value="${escapeHtml(ap.id)}" ${isSelected ? "checked" : ""} />
              <span>AP: ${escapeHtml(ap.apCode)}</span>
            </label>
          `;
        })
        .join("");

      selectedApSpan.innerHTML = currentAp
        ? `<span class="status-pill status-running">AP: ${escapeHtml(currentAp.apCode)}</span>`
        : "-";

      document.getElementById("confirm-file-count").textContent = "1";
      if (wl.redeployEnabled && currentAp) {
        renderConfirmActionAndTargetsUi();
      } else {
        document.getElementById("confirm-wl-inspect-box").classList.add("hidden");
        document.getElementById("confirm-wl-action-section").classList.add("hidden");
        wlNotice.classList.add("hidden");
        wlSkipNotice.classList.remove("hidden");
        wlSummary.textContent = "未啟用（僅 SFTP 上傳）";
        filesTbody.innerHTML = currentAp
          ? `
            <tr>
              <td>#1</td>
              <td><code>${escapeHtml(wl.localPath)}</code></td>
              <td><code>${escapeHtml(currentAp.remotePath)}</code></td>
            </tr>
          `
          : "";
      }
    } else {
      apSection.classList.add("hidden");
      document.getElementById("confirm-wl-inspect-box").classList.add("hidden");
      document.getElementById("confirm-wl-action-section").classList.add("hidden");
      wlNotice.classList.add("hidden");
      wlSkipNotice.classList.add("hidden");
      selectedApSpan.textContent = "無（一般檔案上傳）";
      wlSummary.textContent = "未啟用";

      const files = prof.files || [];
      document.getElementById("confirm-file-count").textContent = String(files.length);
      filesTbody.innerHTML = files
        .map(
          (f, i) => `
          <tr>
            <td>#${i + 1}</td>
            <td><code>${escapeHtml(f.localPath)}</code></td>
            <td><code>${escapeHtml(f.remotePath)}</code></td>
          </tr>
        `
        )
        .join("");
    }
  }

  function closeConfirmDeployModal() {
    state.pendingConfirmProfileId = null;
    state.pendingConfirmApTargetId = null;
    state.pendingInspectReqSeq += 1;
    document.getElementById("confirm-deploy-modal").classList.add("hidden");
  }

  async function handleConfirmAndStartDeploy() {
    const profileId = state.pendingConfirmProfileId;
    if (!profileId) return;

    const prof = state.profiles.find((p) => p.id === profileId);
    const reqBody = { profileId };
    if (state.pendingConfirmApTargetId) {
      reqBody.apTargetId = state.pendingConfirmApTargetId;
    }

    let savedTargetToProfile = false;
    if (prof && prof.mode === "weblogic" && prof.weblogic && prof.weblogic.redeployEnabled) {
      const action = state.pendingDeployAction === "deploy" ? "deploy" : "redeploy";
      reqBody.deployAction = action;
      if (action === "deploy") {
        const tgtOverride = document.getElementById("confirm-wl-targets-input").value.trim();
        if (!tgtOverride) {
          showToast("新 AP 首次佈署必須指定部署目標 Target（例如 test1 或 PC01）。", true);
          document.getElementById("confirm-wl-targets-input").focus();
          return;
        }
        reqBody.targetsOverride = tgtOverride;
        const saveFlag = document.getElementById("confirm-wl-save-target").checked;
        reqBody.saveTargetToProfile = saveFlag;
        savedTargetToProfile = saveFlag;
      }
    }

    const btn = document.getElementById("btn-confirm-deploy");
    btn.disabled = true;
    try {
      const res = await apiRequest("POST", "/api/deployments", reqBody);
      closeConfirmDeployModal();
      switchTab("tab-deploy");
      showToast(`已建立佈署工作：${res.jobId}`);
      if (savedTargetToProfile) {
        await loadAllData();
      }
      startPollingJob(res.jobId);
    } catch (err) {
      showToast("無法啟動佈署：" + err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  function startPollingJob(jobId) {
    state.activeJobId = jobId;
    state.viewingJobId = jobId;
    document.getElementById("active-job-indicator").classList.remove("hidden");
    renderDeployQuickList();

    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }

    fetchAndRenderJobProgress(jobId);
    state.pollTimer = setInterval(() => {
      fetchAndRenderJobProgress(jobId);
    }, 1000);
  }

  function stopPollingJob() {
    state.activeJobId = null;
    document.getElementById("active-job-indicator").classList.add("hidden");
    renderDeployQuickList();
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function fetchAndRenderJobProgress(jobId) {
    try {
      const job = await apiRequest("GET", `/api/deployments/${encodeURIComponent(jobId)}`);
      renderJobProgressPanel(job);
      if (job.status !== "QUEUED" && job.status !== "RUNNING") {
        if (state.activeJobId === jobId) {
          stopPollingJob();
        }
      }
    } catch (err) {
      if (state.activeJobId === jobId) {
        stopPollingJob();
      }
      showToast("查詢工作狀態失敗：" + err.message, true);
    }
  }

  function renderJobProgressPanel(job) {
    if (!job) return;
    document.getElementById("job-progress-empty").classList.add("hidden");
    document.getElementById("job-progress-content").classList.remove("hidden");

    const badgeContainer = document.getElementById("job-panel-status-badge");
    badgeContainer.outerHTML = `<span id="job-panel-status-badge">${getStatusBadgeHtml(job.status)}</span>`;

    const warnEl = document.getElementById("job-record-warning");
    const warnTextEl = document.getElementById("job-record-warning-text");
    if (job.recordWriteFailed) {
      warnEl.classList.remove("hidden");
      warnTextEl.textContent =
        job.warningMessage || "工作紀錄保存失敗，目前結果僅存在記憶體中，未永久保存。";
    } else {
      warnEl.classList.add("hidden");
      warnTextEl.textContent = "";
    }

    const srv = job.server || {};
    const files = job.files || [];
    const total = job.totalCount || files.length || 0;
    const doneCount =
      (job.successCount || 0) + (job.failedCount || 0) + (job.interruptedCount || 0);
    const uploadingFile = files.find((f) => f.status === "UPLOADING");
    const wl = job.weblogicRedeploy || {};

    document.getElementById("job-meta-id").textContent = job.jobId || "-";
    document.getElementById("job-meta-profile").innerHTML =
      `<strong>${escapeHtml(job.profileName || "-")}</strong> <code>${escapeHtml(job.profileId || "-")}</code>` +
      formatSelectedApBadgeHtml(job.selectedAp);
    const jumpDesc = srv.jumpHost && srv.jumpHost.enabled ? ` · 🔀 ${formatJumpSummaryText(srv.jumpHost)}` : "";
    document.getElementById("job-meta-server").textContent =
      `${srv.name || "-"} (${srv.host || "-"}:${srv.port || "-"} · ${srv.username || "-"}${jumpDesc})`;
    document.getElementById("job-meta-created").textContent = job.createdAt || "-";
    document.getElementById("job-meta-current-file").textContent = uploadingFile
      ? uploadingFile.localPath
      : wl.enabled && wl.status === "RUNNING"
      ? `正在執行 WebLogic 操作 (${wl.appName})...`
      : job.status === "RUNNING" || job.status === "QUEUED"
      ? "準備中..."
      : "已結束";
    document.getElementById("job-meta-progress-text").textContent = `${doneCount} / ${total}`;
    document.getElementById("job-meta-counts-detail").textContent =
      `（成功 ${job.successCount || 0} · 失敗 ${job.failedCount || 0} · 中斷 ${job.interruptedCount || 0}）`;

    const pct = total > 0 ? Math.min(100, Math.round((doneCount / total) * 100)) : 0;
    document.getElementById("job-progress-bar").style.width = `${pct}%`;

    const tbody = document.getElementById("job-files-tbody");
    tbody.innerHTML = files
      .map((f, idx) => {
        const errHtml = f.error
          ? `<div class="text-danger"><strong>[${escapeHtml(f.error.code)}]</strong> ${escapeHtml(f.error.message)}</div>`
          : "";
        const timeHtml = f.finishedAt
          ? `<div class="text-muted" style="font-size:11px;">完成於 ${escapeHtml(f.finishedAt)}</div>`
          : f.startedAt
          ? `<div class="text-muted" style="font-size:11px;">開始於 ${escapeHtml(f.startedAt)}</div>`
          : "";

        return `
          <tr>
            <td>#${idx + 1}</td>
            <td><code>${escapeHtml(f.localPath)}</code></td>
            <td><code>${escapeHtml(f.remotePath)}</code></td>
            <td>${escapeHtml(formatBytes(f.sizeBytes))}</td>
            <td>${getStatusBadgeHtml(f.status)}</td>
            <td>${errHtml}${timeHtml || "-"}</td>
          </tr>
        `;
      })
      .join("");

    const wlSection = document.getElementById("job-weblogic-section");
    if (wl && wl.enabled) {
      wlSection.classList.remove("hidden");
      document.getElementById("job-weblogic-status-badge").innerHTML = getStatusBadgeHtml(wl.status);
      const errText = wl.error
        ? `<div class="text-danger" style="margin-top:4px;"><strong>[${escapeHtml(wl.error.code)}]</strong> ${escapeHtml(wl.error.message)}</div>`
        : "";
      document.getElementById("job-weblogic-meta").innerHTML = `
        <div>
          <strong>Admin URL：</strong><code>${escapeHtml(wl.adminUrl || "-")}</code> ·
          <strong>AP 名稱：</strong><code>${escapeHtml(wl.appName || "-")}</code> ·
          <strong>Targets：</strong><code>${escapeHtml(wl.targets || "(沿用現有)")}</code>
          ${formatActionExecutedBadgeHtml(wl)}
        </div>
        ${errText}
      `;
      const logBox = document.getElementById("job-weblogic-log");
      logBox.innerHTML = renderWeblogicLogsHtml(wl.logs);
      logBox.scrollTop = logBox.scrollHeight;
    } else {
      wlSection.classList.add("hidden");
    }
  }

  // -------------------- 歷史紀錄查詢 --------------------

  async function loadHistoryPage(page) {
    try {
      const p = Math.max(1, page);
      const data = await apiRequest(
        "GET",
        `/api/deployments?page=${p}&pageSize=${state.historyPageSize}`
      );
      state.historyPage = data.page;
      state.historyTotal = data.total;
      renderHistoryTable(data.items || []);
    } catch (err) {
      showToast("載入歷史紀錄失敗：" + err.message, true);
    }
  }

  function renderHistoryTable(items) {
    const totalPages = Math.max(1, Math.ceil(state.historyTotal / state.historyPageSize));
    document.getElementById("history-page-info").textContent =
      `第 ${state.historyPage} 頁 / 共 ${totalPages} 頁（總計 ${state.historyTotal} 筆）`;
    document.getElementById("btn-history-prev").disabled = state.historyPage <= 1;
    document.getElementById("btn-history-next").disabled = state.historyPage >= totalPages;

    const tbody = document.getElementById("history-tbody");
    if (items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="7" class="text-muted" style="text-align:center;">尚無歷史佈署紀錄。</td></tr>`;
      return;
    }

    tbody.innerHTML = items
      .map((item) => {
        const srv = item.server || {};
        const wl = item.weblogicRedeploy || {};
        const wlHtml = wl.enabled
          ? `<div style="margin-top:4px; font-size:12px;">WL (<code>${escapeHtml(wl.appName)}</code>): ${getStatusBadgeHtml(wl.status)}${formatActionExecutedBadgeHtml(wl)}</div>`
          : "";
        return `
          <tr>
            <td><code>${escapeHtml(item.jobId)}</code></td>
            <td>
              <div>
                <strong>${escapeHtml(item.profileName)}</strong>${formatSelectedApBadgeHtml(item.selectedAp)}
              </div>
              <code>${escapeHtml(item.profileId)}</code>
            </td>
            <td>
              ${escapeHtml(srv.name || "-")}<br/>
              <code>${escapeHtml(srv.host || "-")}:${escapeHtml(srv.port || "-")}</code>
            </td>
            <td>${escapeHtml(item.createdAt || "-")}</td>
            <td>${getStatusBadgeHtml(item.status)}</td>
            <td>
              <div>
                總數 <strong>${item.totalCount}</strong> /
                成功 <strong style="color:var(--success)">${item.successCount}</strong> /
                失敗 <strong style="color:var(--danger)">${item.failedCount}</strong> /
                中斷 <strong>${item.interruptedCount}</strong>
              </div>
              ${wlHtml}
            </td>
            <td>
              <button type="button" class="btn btn-sm btn-secondary" data-action="view-history-job" data-id="${escapeHtml(item.jobId)}">
                查看明細
              </button>
            </td>
          </tr>
        `;
      })
      .join("");
  }

  async function viewHistoryJobDetail(jobId) {
    try {
      const job = await apiRequest("GET", `/api/deployments/${encodeURIComponent(jobId)}`);
      const card = document.getElementById("history-detail-card");
      card.classList.remove("hidden");
      document.getElementById("history-detail-jobid").textContent = job.jobId;

      const srv = job.server || {};
      const jumpDetail = srv.jumpHost && srv.jumpHost.enabled ? ` · 🔀 ${escapeHtml(formatJumpSummaryText(srv.jumpHost))}` : "";
      document.getElementById("history-detail-meta").innerHTML = `
        <div><span class="meta-label">佈署設定快照：</span><strong>${escapeHtml(job.profileName)}</strong> (<code>${escapeHtml(job.profileId)}</code>)${formatSelectedApBadgeHtml(job.selectedAp)}</div>
        <div><span class="meta-label">Server 快照：</span><strong>${escapeHtml(srv.name)}</strong> (<code>${escapeHtml(srv.host)}:${escapeHtml(srv.port)}</code> · 帳號 <code>${escapeHtml(srv.username)}</code>${jumpDetail})</div>
        <div><span class="meta-label">整體狀態：</span>${getStatusBadgeHtml(job.status)}</div>
        <div><span class="meta-label">建立／開始／結束：</span>${escapeHtml(job.createdAt || "-")} / ${escapeHtml(job.startedAt || "-")} / ${escapeHtml(job.finishedAt || "未正常結束")}</div>
      `;

      const tbody = document.getElementById("history-detail-files-tbody");
      tbody.innerHTML = (job.files || [])
        .map((f, idx) => {
          const errHtml = f.error
            ? `<div class="text-danger"><strong>[${escapeHtml(f.error.code)}]</strong> ${escapeHtml(f.error.message)}</div>`
            : "";
          return `
            <tr>
              <td>#${idx + 1}</td>
              <td><code>${escapeHtml(f.id)}</code></td>
              <td><code>${escapeHtml(f.localPath)}</code></td>
              <td><code>${escapeHtml(f.remotePath)}</code></td>
              <td>${escapeHtml(formatBytes(f.sizeBytes))}</td>
              <td>${getStatusBadgeHtml(f.status)}</td>
              <td>
                <div class="text-muted" style="font-size:11px;">
                  ${escapeHtml(f.startedAt || "-")} ~ ${escapeHtml(f.finishedAt || "-")}
                </div>
                ${errHtml}
              </td>
            </tr>
          `;
        })
        .join("");

      const wl = job.weblogicRedeploy || {};
      const wlSection = document.getElementById("history-detail-weblogic-section");
      if (wl && wl.enabled) {
        wlSection.classList.remove("hidden");
        document.getElementById("history-detail-weblogic-badge").innerHTML = getStatusBadgeHtml(wl.status);
        const errText = wl.error
          ? `<div class="text-danger" style="margin-top:4px;"><strong>[${escapeHtml(wl.error.code)}]</strong> ${escapeHtml(wl.error.message)}</div>`
          : "";
        document.getElementById("history-detail-weblogic-meta").innerHTML = `
          <div>
            <strong>Admin URL：</strong><code>${escapeHtml(wl.adminUrl || "-")}</code> ·
            <strong>AP 名稱：</strong><code>${escapeHtml(wl.appName || "-")}</code> ·
            <strong>Targets：</strong><code>${escapeHtml(wl.targets || "(沿用現有)")}</code> ·
            <strong>時間：</strong>${escapeHtml(wl.startedAt || "-")} ~ ${escapeHtml(wl.finishedAt || "-")}
            ${formatActionExecutedBadgeHtml(wl)}
          </div>
          ${errText}
        `;
        document.getElementById("history-detail-weblogic-log").innerHTML = renderWeblogicLogsHtml(wl.logs);
      } else {
        wlSection.classList.add("hidden");
      }

      card.scrollIntoView({ behavior: "smooth" });
    } catch (err) {
      showToast("讀取歷史工作明細失敗：" + err.message, true);
    }
  }

  // -------------------- 設定檔匯出與匯入 --------------------

  async function handleExportConfig() {
    try {
      const data = await apiRequest("GET", "/api/config/export");
      const jsonStr = JSON.stringify(data, null, 2);
      const blob = new Blob([jsonStr], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const ts = (data.exportedAt || "").replace(/[:\s-]/g, "");
      const filename = `sftp-deploy-config-${ts || "export"}.json`;

      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      showToast("已匯出整合設定檔：" + filename);
    } catch (err) {
      showToast("匯出設定失敗：" + err.message, true);
    }
  }

  function openImportConfigModal() {
    document.getElementById("import-file-input").value = "";
    const mergeRadio = document.querySelector('input[name="import-mode-radio"][value="merge"]');
    if (mergeRadio) mergeRadio.checked = true;
    document.getElementById("import-config-modal").classList.remove("hidden");
  }

  function closeImportConfigModal() {
    document.getElementById("import-config-modal").classList.add("hidden");
  }

  async function handleConfirmImportConfig() {
    const fileInput = document.getElementById("import-file-input");
    if (!fileInput.files || fileInput.files.length === 0) {
      showToast("請先選擇要匯入的 JSON 設定檔。", true);
      return;
    }

    const modeEl = document.querySelector('input[name="import-mode-radio"]:checked');
    const mode = modeEl ? modeEl.value : "merge";

    if (mode === "overwrite") {
      if (!window.confirm("確定要以「整批覆蓋」模式匯入設定嗎？\n這將會完整替換目前所有的 Server 與佈署設定。")) {
        return;
      }
    }

    const file = fileInput.files[0];
    let parsedData = null;
    try {
      const rawText = await file.text();
      parsedData = JSON.parse(rawText);
    } catch (err) {
      showToast("讀取或解析 JSON 檔案失敗：" + err.message, true);
      return;
    }

    const btn = document.getElementById("btn-confirm-import");
    btn.disabled = true;
    try {
      const res = await apiRequest("POST", "/api/config/import", {
        mode: mode,
        data: parsedData,
      });
      closeImportConfigModal();
      resetServerForm();
      resetProfileForm();
      await loadAllData();
      showToast(res.message || "設定檔匯入成功！");
    } catch (err) {
      showToast("匯入設定失敗：" + err.message, true);
    } finally {
      btn.disabled = false;
    }
  }

  // -------------------- 安全退出工具 --------------------

  async function handleShutdownApp() {
    if (!window.confirm("確定要關閉本機 SFTP 檔案上傳工具服務嗎？")) {
      return;
    }
    try {
      await apiRequest("POST", "/api/shutdown");
      document.body.innerHTML = `
        <div style="max-width:520px; margin:120px auto; text-align:center; background:#fff; padding:32px; border-radius:10px; border:1px solid #e2e8f0;">
          <h2>SFTP 檔案上傳工具已安全關閉</h2>
          <p class="text-muted">本機後端服務已停止運行，您現在可以關閉此瀏覽器分頁。</p>
        </div>
      `;
    } catch (err) {
      showToast(err.message, true);
    }
  }

  // -------------------- 滑鼠拖曳排序 (HTML5 Drag & Drop) --------------------

  function setupDragAndDropSorting() {
    // AP 編輯列僅在按住 .ap-drag-handle 時開啟 draggable，避免干擾輸入框選字
    const apContainer = document.getElementById("ap-targets-container");
    apContainer.addEventListener("mousedown", (e) => {
      const handle = e.target.closest(".ap-drag-handle");
      if (!handle) return;
      const row = handle.closest(".ap-target-row");
      if (row) row.setAttribute("draggable", "true");
    });
    apContainer.addEventListener("mouseup", () => {
      apContainer.querySelectorAll(".ap-target-row[draggable='true']").forEach((r) => {
        r.removeAttribute("draggable");
      });
    });

    document.body.addEventListener("dragstart", (e) => {
      if (e.target.closest && e.target.closest("button, input, textarea, select")) {
        e.preventDefault();
        return;
      }
      const itemEl = e.target.closest("[data-drag-scope]");
      if (!itemEl) return;

      const scope = itemEl.getAttribute("data-drag-scope");
      const fromIdx = Number(itemEl.getAttribute("data-index"));
      if (isNaN(fromIdx)) return;

      if (scope === "apDrafts") {
        syncApDraftsFromInputs();
      }

      state.dragCtx.scope = scope;
      state.dragCtx.fromIndex = fromIdx;
      itemEl.classList.add("dragging");
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", String(fromIdx));
      }
    });

    document.body.addEventListener("dragover", (e) => {
      if (!state.dragCtx.scope) return;
      const overEl = e.target.closest(`[data-drag-scope="${state.dragCtx.scope}"]`);
      if (!overEl) return;
      e.preventDefault();
      if (e.dataTransfer) {
        e.dataTransfer.dropEffect = "move";
      }
      document.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
      overEl.classList.add("drag-over");
    });

    document.body.addEventListener("dragleave", (e) => {
      const overEl = e.target.closest("[data-drag-scope]");
      if (overEl && !overEl.contains(e.relatedTarget)) {
        overEl.classList.remove("drag-over");
      }
    });

    document.body.addEventListener("drop", (e) => {
      if (!state.dragCtx.scope) return;
      const dropEl = e.target.closest(`[data-drag-scope="${state.dragCtx.scope}"]`);
      document.querySelectorAll(".drag-over").forEach((el) => el.classList.remove("drag-over"));
      if (!dropEl) return;
      e.preventDefault();

      const scope = state.dragCtx.scope;
      const fromIdx = state.dragCtx.fromIndex;
      const toIdx = Number(dropEl.getAttribute("data-index"));
      state.dragCtx.scope = null;
      state.dragCtx.fromIndex = null;

      if (isNaN(fromIdx) || isNaN(toIdx) || fromIdx === toIdx) return;

      if (scope === "profiles") {
        const ids = state.profiles.map((p) => p.id);
        const [moved] = ids.splice(fromIdx, 1);
        ids.splice(toIdx, 0, moved);
        saveReorderedProfiles(ids);
      } else if (scope === "servers") {
        const ids = state.servers.map((s) => s.id);
        const [moved] = ids.splice(fromIdx, 1);
        ids.splice(toIdx, 0, moved);
        saveReorderedServers(ids);
      } else if (scope === "apDrafts") {
        const [moved] = state.apDrafts.splice(fromIdx, 1);
        state.apDrafts.splice(toIdx, 0, moved);
        renderApTargetsDrafts();
      }
    });

    document.body.addEventListener("dragend", () => {
      state.dragCtx.scope = null;
      state.dragCtx.fromIndex = null;
      document.querySelectorAll(".dragging, .drag-over").forEach((el) => {
        el.classList.remove("dragging", "drag-over");
      });
      apContainer.querySelectorAll(".ap-target-row[draggable='true']").forEach((r) => {
        r.removeAttribute("draggable");
      });
    });
  }

  // -------------------- 事件綁定 --------------------

  document.addEventListener("DOMContentLoaded", () => {
    // 頁籤切換
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
    });

    // 頂部匯出、匯入、退出按鈕
    document.getElementById("btn-export-config").addEventListener("click", handleExportConfig);
    document.getElementById("btn-open-import-modal").addEventListener("click", openImportConfigModal);
    document.getElementById("btn-close-import-modal").addEventListener("click", closeImportConfigModal);
    document.getElementById("btn-cancel-import").addEventListener("click", closeImportConfigModal);
    document.getElementById("btn-confirm-import").addEventListener("click", handleConfirmImportConfig);
    document.getElementById("btn-shutdown").addEventListener("click", handleShutdownApp);

    // Tab 1: 重新整理快速列表
    document.getElementById("btn-refresh-deploy-list").addEventListener("click", loadAllData);

    // Tab 2: 佈署設定表單、模式切換與操作
    document.getElementById("btn-new-profile").addEventListener("click", resetProfileForm);
    document.getElementById("btn-reset-profile-form").addEventListener("click", resetProfileForm);
    document.getElementById("profile-server-select").addEventListener("change", updateSelectedServerPreview);
    document.querySelectorAll('input[name="profile-mode-radio"]').forEach((radio) => {
      radio.addEventListener("change", handleProfileModeChange);
    });
    document.getElementById("profile-wl-redeploy-enabled").addEventListener("change", () => {
      syncApDraftsFromInputs();
      updateWeblogicStrategyVisibility();
      renderApTargetsDrafts();
    });
    document.getElementById("profile-wl-upload-mode").addEventListener("change", () => {
      syncApDraftsFromInputs();
      renderApTargetsDrafts();
    });
    document.getElementById("btn-fetch-wl-targets").addEventListener("click", handleFetchWeblogicTargets);
    document.getElementById("btn-infer-ap-template").addEventListener("click", handleInferApTemplate);
    document.getElementById("btn-generate-ap-targets").addEventListener("click", handleGenerateApTargets);
    document.getElementById("profile-wl-batch-codes").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        handleGenerateApTargets();
      }
    });
    document.getElementById("profile-form").addEventListener("submit", handleProfileFormSubmit);

    // Standard 檔案對應按鈕
    document.getElementById("btn-add-file-row").addEventListener("click", () => {
      syncFileDraftsFromInputs();
      state.fileDrafts.push({ id: "", localPath: "", remotePath: "" });
      renderFileMappingsDrafts();
    });

    document.getElementById("file-mappings-container").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-file-action]");
      if (!btn) return;
      syncFileDraftsFromInputs();
      const action = btn.getAttribute("data-file-action");
      const idx = Number(btn.getAttribute("data-index"));
      if (action === "up" && idx > 0) {
        const tmp = state.fileDrafts[idx - 1];
        state.fileDrafts[idx - 1] = state.fileDrafts[idx];
        state.fileDrafts[idx] = tmp;
        renderFileMappingsDrafts();
      } else if (action === "down" && idx < state.fileDrafts.length - 1) {
        const tmp = state.fileDrafts[idx + 1];
        state.fileDrafts[idx + 1] = state.fileDrafts[idx];
        state.fileDrafts[idx] = tmp;
        renderFileMappingsDrafts();
      } else if (action === "remove" && state.fileDrafts.length > 1) {
        state.fileDrafts.splice(idx, 1);
        renderFileMappingsDrafts();
      }
    });

    // WebLogic 多 AP 清單按鈕
    document.getElementById("btn-add-ap-row").addEventListener("click", () => {
      syncApDraftsFromInputs();
      state.apDrafts.push({ id: "", apCode: "", remotePath: "", appName: "", targets: "" });
      renderApTargetsDrafts();
    });

    document.getElementById("ap-targets-container").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-ap-action]");
      if (!btn) return;
      syncApDraftsFromInputs();
      const action = btn.getAttribute("data-ap-action");
      const idx = Number(btn.getAttribute("data-index"));
      if (action === "up" && idx > 0) {
        const tmp = state.apDrafts[idx - 1];
        state.apDrafts[idx - 1] = state.apDrafts[idx];
        state.apDrafts[idx] = tmp;
        renderApTargetsDrafts();
      } else if (action === "down" && idx < state.apDrafts.length - 1) {
        const tmp = state.apDrafts[idx + 1];
        state.apDrafts[idx + 1] = state.apDrafts[idx];
        state.apDrafts[idx] = tmp;
        renderApTargetsDrafts();
      } else if (action === "remove" && state.apDrafts.length > 1) {
        state.apDrafts.splice(idx, 1);
        renderApTargetsDrafts();
      }
    });

    // Tab 3: Server 表單
    document.getElementById("btn-new-server").addEventListener("click", resetServerForm);
    document.getElementById("btn-reset-server-form").addEventListener("click", resetServerForm);
    document.getElementById("server-jump-enabled").addEventListener("change", updateJumpHostFieldsVisibility);
    document.getElementById("server-form").addEventListener("submit", handleServerFormSubmit);

    // Tab 4: 歷史紀錄分頁
    document.getElementById("btn-history-prev").addEventListener("click", () => {
      if (state.historyPage > 1) loadHistoryPage(state.historyPage - 1);
    });
    document.getElementById("btn-history-next").addEventListener("click", () => {
      loadHistoryPage(state.historyPage + 1);
    });
    document.getElementById("btn-history-refresh").addEventListener("click", () => {
      loadHistoryPage(state.historyPage);
    });
    document.getElementById("btn-close-history-detail").addEventListener("click", () => {
      document.getElementById("history-detail-card").classList.add("hidden");
    });

    // 確認佈署 Modal 與單選 AP 切換
    document.getElementById("btn-close-confirm-modal").addEventListener("click", closeConfirmDeployModal);
    document.getElementById("btn-cancel-deploy").addEventListener("click", closeConfirmDeployModal);
    document.getElementById("btn-confirm-deploy").addEventListener("click", handleConfirmAndStartDeploy);
    document.getElementById("confirm-ap-radio-group").addEventListener("click", (e) => {
      const pill = e.target.closest("[data-select-ap-id]");
      if (!pill) return;
      const apId = pill.getAttribute("data-select-ap-id");
      if (apId && apId !== state.pendingConfirmApTargetId) {
        state.pendingConfirmApTargetId = apId;
        renderConfirmDeployModalContent();
        inspectConfirmDeployTarget();
      }
    });
    document.querySelectorAll('input[name="confirm-wl-action-radio"]').forEach((radio) => {
      radio.addEventListener("change", () => {
        state.pendingDeployAction = radio.value;
        renderConfirmActionAndTargetsUi();
      });
    });
    document.getElementById("confirm-wl-target-chips").addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-pick-target]");
      if (!btn) return;
      const targetName = btn.getAttribute("data-pick-target");
      if (targetName) {
        document.getElementById("confirm-wl-targets-input").value = targetName;
        renderConfirmActionAndTargetsUi();
      }
    });
    document.getElementById("confirm-wl-targets-input").addEventListener("input", () => {
      const curVal = document.getElementById("confirm-wl-targets-input").value.trim();
      const parts = curVal.split(",").map((x) => x.trim());
      document.querySelectorAll("#confirm-wl-target-chips button[data-pick-target]").forEach((b) => {
        b.classList.toggle("active", parts.includes(b.getAttribute("data-pick-target")));
      });
    });

    // 委派表格與卡片動作按鈕
    document.body.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-action]");
      if (!btn) return;
      const action = btn.getAttribute("data-action");
      const id = btn.getAttribute("data-id");
      const idx = Number(btn.getAttribute("data-index"));

      if (action === "test-server") {
        handleTestServerConnection(id, btn);
      } else if (action === "test-weblogic") {
        handleTestWeblogicConnection(id, btn);
      } else if (action === "edit-server") {
        editServerForm(id);
      } else if (action === "copy-server") {
        copyServerToDraft(id);
      } else if (action === "delete-server") {
        handleDeleteServer(id);
      } else if (action === "move-server-up") {
        moveServerByOffset(idx, -1);
      } else if (action === "move-server-down") {
        moveServerByOffset(idx, 1);
      } else if (action === "edit-profile") {
        editProfileForm(id);
      } else if (action === "copy-profile") {
        copyProfileToDraft(id);
      } else if (action === "delete-profile") {
        handleDeleteProfile(id);
      } else if (action === "move-profile-up") {
        moveProfileByOffset(idx, -1);
      } else if (action === "move-profile-down") {
        moveProfileByOffset(idx, 1);
      } else if (action === "prepare-deploy") {
        openConfirmDeployModal(id, null);
      } else if (action === "prepare-deploy-ap") {
        const apId = btn.getAttribute("data-ap-id");
        openConfirmDeployModal(id, apId);
      } else if (action === "view-history-job") {
        viewHistoryJobDetail(id);
      }
    });

    setupDragAndDropSorting();
    resetServerForm();
    resetProfileForm();
    loadAllData();
  });
})();
