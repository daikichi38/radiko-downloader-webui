(() => {
  "use strict";

  const state = {
    activeTab: "programs",
    isRunning: false,
    lastLogId: 0,
    logs: [],
    programs: [],
    statusTimer: null,
    logTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "ok") {
    const container = $("toastContainer");
    const el = document.createElement("div");
    el.className = `toast ${type === "error" ? "toast-error" : type === "warn" ? "toast-warn" : ""}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 4200);
  }

  async function api(path, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const res = await fetch(path, opts);
    let data = null;
    const contentType = res.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      data = await res.json();
    } else {
      data = await res.text();
    }
    if (!res.ok) {
      const msg = (data && data.detail) ? data.detail : `HTTP ${res.status} エラー`;
      throw new Error(msg);
    }
    return data;
  }

  function formatSize(mb) {
    const n = Number(mb || 0);
    if (n >= 1024) {
      return `${(n / 1024).toFixed(2)} GB`;
    }
    return `${n.toFixed(1)} MB`;
  }

  // ---------- Tabs ----------
  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".tab").forEach((btn) => {
      const isActive = btn.dataset.tab === tabName;
      btn.classList.toggle("active", isActive);
      btn.setAttribute("aria-selected", String(isActive));
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });

    if (tabName === "programs") {
      loadPrograms();
    } else if (tabName === "downloads") {
      loadDownloads();
      loadArchive();
    } else if (tabName === "logs") {
      loadLogs(false);
    } else if (tabName === "settings") {
      loadSettings();
    }
  }

  // ---------- Status ----------
  async function loadStatus() {
    try {
      const s = await api("/api/status");
      const wasRunning = state.isRunning;
      state.isRunning = Boolean(s.running);

      const badge = $("statusBadge");
      if (s.running) {
        badge.className = "badge badge-running";
        badge.textContent = s.stop_requested ? "停止中..." : "ダウンロード中";
      } else if (s.config_error) {
        badge.className = "badge badge-error";
        badge.textContent = "設定エラー";
      } else {
        badge.className = "badge badge-idle";
        badge.textContent = "待機中";
      }

      $("runNowBtn").classList.toggle("hidden", s.running);
      $("stopBtn").classList.toggle("hidden", !s.running);
      $("stopBtn").disabled = Boolean(s.stop_requested);

      const banner = $("configErrorBanner");
      if (s.config_error) {
        banner.classList.remove("hidden");
        $("configErrorText").textContent = s.config_error;
      } else {
        banner.classList.add("hidden");
      }

      $("statPrograms").textContent = `${s.enabled_program_count} / ${s.program_count}`;
      $("statCurrent").textContent = s.running
        ? `確認中: ${s.current_program || "..."}`
        : "現在処理なし";

      $("statNextRun").textContent = s.next_run_at || "-";
      $("statScheduleSub").textContent = `毎日 ${s.run_time} / 起動時: ${s.run_on_startup ? "ON" : "OFF"}`;

      $("statFiles").textContent = `${s.total_files} 件`;
      $("statSize").textContent = formatSize(s.total_size_mb);

      $("statLastRun").textContent = s.last_finished_at || "未実行";
      const sum = s.last_summary || {};
      if (s.last_finished_at) {
        const parts = [`保存 ${sum.downloaded ?? 0}`];
        if ((sum.skipped ?? 0) > 0) parts.push(`スキップ ${sum.skipped}`);
        if ((sum.errors ?? 0) > 0) parts.push(`エラー ${sum.errors}`);
        if (sum.cancelled) parts.push("中断");
        $("statLastSummary").textContent = parts.join(" / ");
      } else {
        $("statLastSummary").textContent = "-";
      }

      if (wasRunning && !state.isRunning) {
        loadPrograms();
        if (state.activeTab === "downloads") {
          loadDownloads();
          loadArchive();
        }
        loadLogs(true);
      }
    } catch (err) {
      console.error("Status error:", err);
    }
  }

  function updateFolderSuggestions(programs) {
    const datalist = $("adhocFolderSuggestions");
    if (!datalist) return;
    const folders = Array.from(
      new Set((programs || []).map((p) => p.sanitized_folder || p.folder).filter(Boolean))
    );
    datalist.innerHTML = folders
      .map((f) => `<option value="${escapeHtml(f)}"></option>`)
      .join("");
  }

  // ---------- Programs ----------
  async function loadPrograms() {
    const container = $("programList");
    try {
      const programs = await api("/api/programs");
      state.programs = programs;
      updateFolderSuggestions(programs);

      if (!programs.length) {
        container.innerHTML = `<div class="empty-state">登録されている番組がありません。「＋ 番組を追加」から radiko URL を登録してください。</div>`;
        return;
      }

      container.innerHTML = programs
        .map((p) => {
          const overrideText = p.program_name ? `表示名: ${escapeHtml(p.program_name)}` : "表示名: 自動取得";
          const latestText = p.latest_file
            ? `最新: ${escapeHtml(p.latest_file)} (${escapeHtml(p.latest_mtime || "")})`
            : "まだ保存ファイルはありません";
          return `
            <article class="program-card ${p.enabled ? "" : "disabled"}" data-id="${escapeHtml(p.id)}">
              <div class="program-main">
                <div class="program-title-row">
                  <label class="switch" title="自動ダウンロードの有効 / 無効">
                    <input type="checkbox" class="toggle-program" data-id="${escapeHtml(p.id)}" ${p.enabled ? "checked" : ""} />
                    <span class="slider"></span>
                  </label>
                  <div class="program-title">${escapeHtml(p.folder)}</div>
                  ${p.enabled ? "" : '<span class="pill">一時停止</span>'}
                </div>
                <div class="program-meta">
                  <span>フォルダ: <code>${escapeHtml(p.sanitized_folder)}</code></span>
                  <span>${overrideText}</span>
                  <a href="${escapeHtml(p.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(p.url)}</a>
                </div>
                <div class="program-stats">
                  <span class="stat-chip">${p.file_count} 件 / ${formatSize(p.total_size_mb)}</span>
                  <span class="stat-chip">${latestText}</span>
                </div>
              </div>
              <div class="program-actions">
                <button class="btn btn-secondary btn-sm run-single-btn" type="button" data-id="${escapeHtml(p.id)}">今すぐ確認</button>
                <button class="btn btn-ghost btn-sm edit-program-btn" type="button" data-id="${escapeHtml(p.id)}">編集</button>
                <button class="btn btn-ghost btn-ghost-danger btn-sm delete-program-btn" type="button" data-id="${escapeHtml(p.id)}">削除</button>
              </div>
            </article>
          `;
        })
        .join("");
    } catch (err) {
      container.innerHTML = `<div class="empty-state">番組一覧の取得に失敗しました: ${escapeHtml(err.message)}</div>`;
    }
  }

  function openProgramModal(program = null) {
    $("modalTitle").textContent = program ? "番組を編集" : "番組を追加";
    $("programIdInput").value = program ? program.id : "";
    $("programUrlInput").value = program ? program.url : "";
    $("programFolderInput").value = program ? program.folder : "";
    $("programNameInput").value = program ? program.program_name : "";
    $("programEnabledInput").checked = program ? Boolean(program.enabled) : true;
    $("probeResultText").textContent = "シーズンURLを入力して「情報取得」を押すと番組名を自動取得できます。";
    $("programModal").classList.remove("hidden");
    $("programUrlInput").focus();
  }

  function closeProgramModal() {
    $("programModal").classList.add("hidden");
  }

  async function handleProbeUrl() {
    const url = $("programUrlInput").value.trim();
    if (!url) {
      showToast("先に URL を入力してください", "warn");
      return;
    }
    const btn = $("probeUrlBtn");
    btn.disabled = true;
    btn.textContent = "取得中...";
    $("probeResultText").textContent = "radiko から番組情報を取得しています...";
    try {
      const res = await api("/api/programs/probe", {
        method: "POST",
        body: JSON.stringify({ url }),
      });
      if (res.ok) {
        if (!$("programFolderInput").value.trim() && res.suggested_folder) {
          $("programFolderInput").value = res.suggested_folder;
        }
        const label = res.series || res.title || "取得完了";
        $("probeResultText").textContent = `取得成功: ${label}（検出エピソード数: ${res.episode_count}）`;
        showToast("番組情報を取得しました");
      } else {
        $("probeResultText").textContent = `取得失敗: ${res.error}`;
        showToast("番組情報の取得に失敗しました", "warn");
      }
    } catch (err) {
      $("probeResultText").textContent = `取得エラー: ${err.message}`;
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "情報取得";
    }
  }

  function parseAdhocUrls(rawText) {
    const tokens = String(rawText || "").split(/[\r\n\s,]+/);
    const seen = new Set();
    const urls = [];
    for (const tok of tokens) {
      const u = tok.trim();
      if (!u || seen.has(u)) continue;
      seen.add(u);
      urls.push(u);
    }
    return urls;
  }

  function updateAdhocUrlCount() {
    const urls = parseAdhocUrls($("adhocUrlsInput").value);
    $("adhocUrlCount").textContent = `${urls.length} 件`;
  }

  async function handleAdhocProbe() {
    const urls = parseAdhocUrls($("adhocUrlsInput").value);
    if (!urls.length) {
      showToast("先に URL を入力してください", "warn");
      return;
    }
    const firstUrl = urls[0];
    const btn = $("adhocProbeBtn");
    btn.disabled = true;
    btn.textContent = "取得中...";
    $("adhocProbeText").textContent = "radiko から先頭 URL の番組情報を取得しています...";
    try {
      const res = await api("/api/programs/probe", {
        method: "POST",
        body: JSON.stringify({ url: firstUrl }),
      });
      if (res.ok) {
        if (!$("adhocFolderInput").value.trim() && res.suggested_folder) {
          $("adhocFolderInput").value = res.suggested_folder;
        }
        const label = res.title || res.series || "取得完了";
        const dtStr = res.release_date
          ? (res.release_time ? `${res.release_date} ${res.release_time}` : res.release_date)
          : "";
        const datePart = dtStr ? ` / 放送日時: ${dtStr}` : "";
        const multiPart = urls.length > 1 ? `（指定URL: 計${urls.length}件）` : "";
        const countPart = res.episode_count > 1 ? ` / 掲載エピソード数: ${res.episode_count}件` : "";
        $("adhocProbeText").textContent = `取得成功: ${label}${datePart}${countPart}${multiPart}`;
        showToast("番組情報を取得しました");
      } else {
        $("adhocProbeText").textContent = `取得失敗: ${res.error}`;
        showToast("番組情報の取得に失敗しました", "warn");
      }
    } catch (err) {
      $("adhocProbeText").textContent = `取得エラー: ${err.message}`;
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
      btn.textContent = "先頭URLを確認";
    }
  }

  async function handleAdhocDownload(e) {
    e.preventDefault();
    const urls = parseAdhocUrls($("adhocUrlsInput").value);
    if (!urls.length) {
      showToast("URL を1件以上入力してください", "warn");
      return;
    }
    const invalid = urls.find((u) => !(u.startsWith("https://") || u.startsWith("http://")));
    if (invalid) {
      showToast(`無効なURLが含まれています: ${invalid}`, "error");
      return;
    }
    const payload = {
      urls,
      folder: $("adhocFolderInput").value.trim(),
      program_name: $("adhocProgramNameInput").value.trim(),
      use_archive: $("adhocUseArchiveInput").checked,
    };

    const btn = $("adhocDownloadBtn");
    btn.disabled = true;
    try {
      const res = await api("/api/download-once", {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast(res.message);
      $("adhocUrlsInput").value = "";
      updateAdhocUrlCount();
      $("adhocProbeText").textContent = `${urls.length}件の単発ダウンロードを開始しました。進捗は「実行ログ」タブで確認できます。`;
      await loadStatus();
      switchTab("logs");
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  async function handleSaveProgram(e) {
    e.preventDefault();
    const id = $("programIdInput").value.trim();
    const payload = {
      url: $("programUrlInput").value.trim(),
      folder: $("programFolderInput").value.trim(),
      program_name: $("programNameInput").value.trim(),
      enabled: $("programEnabledInput").checked,
    };

    const btn = $("saveProgramBtn");
    btn.disabled = true;
    try {
      if (id) {
        await api(`/api/programs/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        showToast("番組を更新しました");
      } else {
        await api("/api/programs", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        showToast("番組を追加しました");
      }
      closeProgramModal();
      await Promise.all([loadPrograms(), loadStatus()]);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- Downloads & Archive ----------
  async function loadDownloads() {
    const select = $("downloadFolderFilter");
    const currentFolder = select.value;
    const tbody = $("downloadsTableBody");
    try {
      const qs = currentFolder ? `?folder=${encodeURIComponent(currentFolder)}` : "";
      const data = await api(`/api/downloads${qs}`);

      const opts = ['<option value="">すべてのフォルダ</option>']
        .concat(
          (data.folders || []).map(
            (f) => `<option value="${escapeHtml(f)}" ${f === currentFolder ? "selected" : ""}>${escapeHtml(f)}</option>`
          )
        );
      select.innerHTML = opts.join("");

      if (!data.files || !data.files.length) {
        tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">保存された音声ファイルはありません</td></tr>`;
        return;
      }

      tbody.innerHTML = data.files
        .map(
          (f) => `
          <tr>
            <td>${escapeHtml(f.folder)}</td>
            <td><code>${escapeHtml(f.filename)}</code></td>
            <td class="num">${formatSize(f.size_mb)}</td>
            <td>${escapeHtml(f.mtime)}</td>
          </tr>
        `
        )
        .join("");
    } catch (err) {
      tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">読み込みエラー: ${escapeHtml(err.message)}</td></tr>`;
    }
  }

  async function loadArchive() {
    const q = $("archiveSearchInput").value.trim();
    const listEl = $("archiveList");
    try {
      const qs = q ? `?q=${encodeURIComponent(q)}` : "";
      const data = await api(`/api/archive${qs}`);
      $("archiveCount").textContent = `${data.count} 件`;

      if (!data.entries.length) {
        listEl.innerHTML = `<div class="empty-state">該当するアーカイブはありません</div>`;
        return;
      }

      listEl.innerHTML = data.entries
        .map(
          (entry) => `
          <div class="archive-item">
            <span title="${escapeHtml(entry)}">${escapeHtml(entry)}</span>
            <button class="btn btn-ghost btn-ghost-danger btn-sm remove-archive-btn" type="button" data-entry="${escapeHtml(entry)}">削除</button>
          </div>
        `
        )
        .join("");
    } catch (err) {
      listEl.innerHTML = `<div class="empty-state">読み込みエラー: ${escapeHtml(err.message)}</div>`;
    }
  }

  // ---------- Logs ----------
  function renderLogs() {
    const consoleEl = $("logConsole");
    const filter = $("logLevelFilter").value;
    const filtered = filter === "ALL" ? state.logs : state.logs.filter((l) => l.level === filter);

    if (!filtered.length) {
      consoleEl.innerHTML = `<div class="log-empty">表示するログはありません</div>`;
      return;
    }

    consoleEl.innerHTML = filtered
      .map(
        (l) => `
        <div class="log-line">
          <span class="log-ts">${escapeHtml(l.timestamp)}</span>
          <span class="log-lvl log-lvl-${escapeHtml(l.level)}">${escapeHtml(l.level)}</span>
          <span class="log-msg">${escapeHtml(l.message)}</span>
        </div>
      `
      )
      .join("");

    if ($("autoScrollToggle").checked) {
      consoleEl.scrollTop = consoleEl.scrollHeight;
    }
  }

  async function loadLogs(incremental = true) {
    try {
      const afterId = incremental ? state.lastLogId : 0;
      const data = await api(`/api/logs?after_id=${afterId}&limit=500`);
      if (!incremental) {
        state.logs = data.entries || [];
      } else if (data.entries && data.entries.length) {
        state.logs.push(...data.entries);
        if (state.logs.length > 1200) {
          state.logs = state.logs.slice(-1200);
        }
      }
      if (data.latest_id > state.lastLogId) {
        state.lastLogId = data.latest_id;
      }
      if (state.activeTab === "logs") {
        if (!incremental || (data.entries && data.entries.length)) {
          renderLogs();
        }
      }
    } catch (err) {
      console.error("Log fetch error:", err);
    }
  }

  // ---------- Settings ----------
  async function loadSettings() {
    try {
      const s = await api("/api/settings");
      $("settingRunTime").value = s.run_time || "04:30";
      $("settingRunOnStartup").checked = Boolean(s.run_on_startup);
      $("settingEmbyUrl").value = s.emby_url || "";
      $("settingEmbyApiKey").value = "";
      $("clearEmbyApiKey").checked = false;
      $("embyKeyState").textContent = s.has_emby_api_key ? "設定済み（変更しない場合は空欄のまま）" : "未設定";

      $("settingNtfyUrl").value = s.ntfy_url || "";
      $("settingNtfyToken").value = "";
      $("clearNtfyToken").checked = false;
      $("ntfyTokenState").textContent = s.has_ntfy_token ? "設定済み（変更しない場合は空欄のまま）" : "未設定";
      $("settingNtfyUser").value = s.ntfy_user || "";
      $("settingNtfyPassword").value = "";
      $("clearNtfyPassword").checked = false;
      $("ntfyPasswordState").textContent = s.has_ntfy_password ? "設定済み（変更しない場合は空欄のまま）" : "未設定";

      $("settingRadikoEmail").value = s.radiko_email || "";
      $("settingRadikoPassword").value = "";
      $("clearRadikoPassword").checked = false;
      $("radikoPwState").textContent = s.has_radiko_password ? "設定済み（変更しない場合は空欄のまま）" : "未設定";

      const env = s.env_overrides || {};
      $("envEmbyUrl").classList.toggle("hidden", !env.emby_url);
      $("envEmbyApiKey").classList.toggle("hidden", !env.emby_api_key);
      $("envNtfyUrl").classList.toggle("hidden", !env.ntfy_url);
      $("envNtfyToken").classList.toggle("hidden", !env.ntfy_token);
      $("envNtfyUser").classList.toggle("hidden", !env.ntfy_user);
      $("envNtfyPassword").classList.toggle("hidden", !env.ntfy_password);
      $("envRadikoEmail").classList.toggle("hidden", !env.radiko_email);
      $("envRadikoPassword").classList.toggle("hidden", !env.radiko_password);

      $("settingEmbyUrl").disabled = Boolean(env.emby_url);
      $("settingEmbyApiKey").disabled = Boolean(env.emby_api_key);
      $("settingNtfyUrl").disabled = Boolean(env.ntfy_url);
      $("settingNtfyToken").disabled = Boolean(env.ntfy_token);
      $("settingNtfyUser").disabled = Boolean(env.ntfy_user);
      $("settingNtfyPassword").disabled = Boolean(env.ntfy_password);
      $("settingRadikoEmail").disabled = Boolean(env.radiko_email);
      $("settingRadikoPassword").disabled = Boolean(env.radiko_password);

      const versions = s.versions || {};
      $("systemVersions").innerHTML = Object.entries(versions)
        .map(
          ([k, v]) => `
          <div class="kv-item">
            <dt>${escapeHtml(k)}</dt>
            <dd>${escapeHtml(v)}</dd>
          </div>
        `
        )
        .join("");
      $("sysConfigPath").textContent = s.config_path || "-";
      $("sysDownloadDir").textContent = s.download_dir || "-";
    } catch (err) {
      showToast(`設定の読み込みに失敗しました: ${err.message}`, "error");
    }
  }

  async function handleSaveSettings(e) {
    e.preventDefault();
    const payload = {
      run_time: $("settingRunTime").value.trim(),
      run_on_startup: $("settingRunOnStartup").checked,
      emby_url: $("settingEmbyUrl").disabled ? undefined : $("settingEmbyUrl").value.trim(),
      emby_api_key: $("settingEmbyApiKey").disabled ? undefined : ($("settingEmbyApiKey").value.trim() || undefined),
      clear_emby_api_key: $("clearEmbyApiKey").checked,
      ntfy_url: $("settingNtfyUrl").disabled ? undefined : $("settingNtfyUrl").value.trim(),
      ntfy_token: $("settingNtfyToken").disabled ? undefined : ($("settingNtfyToken").value.trim() || undefined),
      clear_ntfy_token: $("clearNtfyToken").checked,
      ntfy_user: $("settingNtfyUser").disabled ? undefined : $("settingNtfyUser").value.trim(),
      ntfy_password: $("settingNtfyPassword").disabled ? undefined : ($("settingNtfyPassword").value.trim() || undefined),
      clear_ntfy_password: $("clearNtfyPassword").checked,
      radiko_email: $("settingRadikoEmail").disabled ? undefined : $("settingRadikoEmail").value.trim(),
      radiko_password: $("settingRadikoPassword").disabled ? undefined : ($("settingRadikoPassword").value.trim() || undefined),
      clear_radiko_password: $("clearRadikoPassword").checked,
    };

    const btn = $("saveSettingsBtn");
    btn.disabled = true;
    try {
      await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      showToast("設定を保存しました");
      await Promise.all([loadSettings(), loadStatus()]);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  }

  // ---------- Event Wiring ----------
  function bindEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("runNowBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/run", { method: "POST", body: JSON.stringify({}) });
        showToast(res.message);
        await loadStatus();
        switchTab("logs");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("stopBtn").addEventListener("click", async () => {
      try {
        const res = await api("/api/stop", { method: "POST" });
        showToast(res.message, "warn");
        await loadStatus();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("adhocUrlsInput").addEventListener("input", updateAdhocUrlCount);
    $("adhocProbeBtn").addEventListener("click", handleAdhocProbe);
    $("adhocForm").addEventListener("submit", handleAdhocDownload);

    $("addProgramBtn").addEventListener("click", () => openProgramModal(null));
    $("probeUrlBtn").addEventListener("click", handleProbeUrl);
    $("programForm").addEventListener("submit", handleSaveProgram);

    document.querySelectorAll("[data-close-modal='true']").forEach((el) => {
      el.addEventListener("click", closeProgramModal);
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !$("programModal").classList.contains("hidden")) {
        closeProgramModal();
      }
    });

    $("programList").addEventListener("click", async (e) => {
      const target = e.target;
      const runBtn = target.closest(".run-single-btn");
      if (runBtn) {
        const id = runBtn.dataset.id;
        try {
          const res = await api("/api/run", { method: "POST", body: JSON.stringify({ program_id: id }) });
          showToast(res.message);
          await loadStatus();
          switchTab("logs");
        } catch (err) {
          showToast(err.message, "error");
        }
        return;
      }

      const editBtn = target.closest(".edit-program-btn");
      if (editBtn) {
        const prog = state.programs.find((p) => p.id === editBtn.dataset.id);
        if (prog) openProgramModal(prog);
        return;
      }

      const delBtn = target.closest(".delete-program-btn");
      if (delBtn) {
        const prog = state.programs.find((p) => p.id === delBtn.dataset.id);
        if (!prog) return;
        if (!confirm(`「${prog.folder}」を登録リストから削除しますか？\n（すでに保存済みの音声ファイルは削除されません）`)) {
          return;
        }
        try {
          await api(`/api/programs/${encodeURIComponent(prog.id)}`, { method: "DELETE" });
          showToast("番組を削除しました");
          await Promise.all([loadPrograms(), loadStatus()]);
        } catch (err) {
          showToast(err.message, "error");
        }
      }
    });

    $("programList").addEventListener("change", async (e) => {
      const toggle = e.target.closest(".toggle-program");
      if (!toggle) return;
      const id = toggle.dataset.id;
      const enabled = toggle.checked;
      try {
        await api(`/api/programs/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify({ enabled }),
        });
        showToast(enabled ? "自動ダウンロードを有効にしました" : "自動ダウンロードを一時停止しました");
        await Promise.all([loadPrograms(), loadStatus()]);
      } catch (err) {
        toggle.checked = !enabled;
        showToast(err.message, "error");
      }
    });

    $("downloadFolderFilter").addEventListener("change", loadDownloads);
    $("refreshDownloadsBtn").addEventListener("click", loadDownloads);
    $("refreshArchiveBtn").addEventListener("click", loadArchive);
    $("archiveSearchInput").addEventListener("input", () => loadArchive());

    $("archiveList").addEventListener("click", async (e) => {
      const btn = e.target.closest(".remove-archive-btn");
      if (!btn) return;
      const entry = btn.dataset.entry;
      if (!confirm(`アーカイブから「${entry}」を削除しますか？\n次回チェック時に再度ダウンロードを試みます。`)) {
        return;
      }
      try {
        await api("/api/archive/delete", {
          method: "POST",
          body: JSON.stringify({ entry }),
        });
        showToast("アーカイブエントリを削除しました");
        await loadArchive();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("logLevelFilter").addEventListener("change", renderLogs);
    $("refreshLogsBtn").addEventListener("click", () => loadLogs(false));
    $("clearLogsBtn").addEventListener("click", async () => {
      if (!confirm("ログをクリアしますか？")) return;
      try {
        await api("/api/logs", { method: "DELETE" });
        state.logs = [];
        state.lastLogId = 0;
        await loadLogs(false);
        showToast("ログをクリアしました");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    $("settingsForm").addEventListener("submit", handleSaveSettings);

    $("testEmbyBtn").addEventListener("click", async () => {
      const btn = $("testEmbyBtn");
      btn.disabled = true;
      try {
        const res = await api("/api/actions/test-emby", { method: "POST" });
        showToast(res.message, res.ok ? "ok" : "warn");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });

    $("testNtfyBtn").addEventListener("click", async () => {
      const btn = $("testNtfyBtn");
      btn.disabled = true;
      try {
        const res = await api("/api/actions/test-ntfy", { method: "POST" });
        showToast(res.message, res.ok ? "ok" : "warn");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
      }
    });
  }

  // ---------- Init ----------
  async function init() {
    bindEvents();
    await Promise.all([loadStatus(), loadPrograms(), loadLogs(false)]);

    state.statusTimer = setInterval(loadStatus, 4000);
    state.logTimer = setInterval(() => {
      if (state.activeTab === "logs" || state.isRunning) {
        loadLogs(true);
      }
    }, 2500);
  }

  init();
})();
