/* HajimiPet-Tauri Stage 2 Compatibility Shim
 * Bridges ALL 141 window.hajimiAPI members -> Tauri v2 invoke/listen
 * (plus setMemoryPin alias for live memory.html:2658 typo).
 * Preserves Single Source of Truth for click-through & mouseleave:
 * - Rust spawn_cursor_bridge (Win32 GetCursorPos + GetWindowRect) owns bounds exit
 * - Capture-phase blocker suppresses trusted native WebView2 mouseleave on overlay windows
 * - renderer.js keeps the sole 90ms debounce timer (NO duplicate timer here)
 * Zero edits required to copied HajimiPet HTML/JS/CSS files.
 */
(function () {
  "use strict";

  const tauri = window.__TAURI__;
  if (!tauri || !tauri.core || !tauri.event) {
    console.error("[tauri-shim] window.__TAURI__ 未就绪，请检查 withGlobalTauri 配置");
    return;
  }

  const invoke = tauri.core.invoke;
  const listen = tauri.event.listen;

  const detectWindowLabel = () => {
    try {
      if (tauri.window && typeof tauri.window.getCurrentWindow === "function") {
        const lbl = tauri.window.getCurrentWindow().label;
        if (lbl) return String(lbl);
      }
    } catch (_) {}
    const path = String(window.location && window.location.pathname || "").toLowerCase();
    if (path.endsWith("/index.html") || path.endsWith("index.html")) return "main";
    if (path.endsWith("/dock.html") || path.endsWith("dock.html")) return "dock";
    if (path.endsWith("/bubble.html") || path.endsWith("bubble.html")) return "bubble";
    if (path.endsWith("/bg-tasks.html") || path.endsWith("bg-tasks.html")) return "bg-tasks";
    if (path.endsWith("/chat.html") || path.endsWith("chat.html")) return "chat";
    return "other";
  };

  const currentLabel = detectWindowLabel();
  const isClickThroughOverlay =
    currentLabel === "main" ||
    currentLabel === "dock" ||
    currentLabel === "bubble" ||
    currentLabel === "bg-tasks";

  const safeInvoke = (cmd, args) => {
    return invoke(cmd, args || {}).catch((err) => {
      console.error(`[tauri-shim] invoke(${cmd}) 失败:`, err);
    });
  };

  const invokeWithResult = (cmd, args, fallback) => {
    return invoke(cmd, args || {}).catch((err) => {
      console.error(`[tauri-shim] invoke(${cmd}) 失败:`, err);
      return fallback;
    });
  };

  const onEvent = (eventName, cb) => {
    if (typeof cb !== "function") return;
    listen(eventName, (ev) => {
      try {
        cb(ev.payload);
      } catch (err) {
        console.error(`[tauri-shim] event(${eventName}) 回调异常:`, err);
      }
    }).catch((err) => {
      console.error(`[tauri-shim] listen(${eventName}) 失败:`, err);
    });
  };

  const optBool = (v) => (typeof v === "boolean" ? v : null);
  const optStr = (v) => (v === undefined || v === null || v === "" ? null : String(v));
  const optNum = (v) => (typeof v === "number" && Number.isFinite(v) ? v : null);

  let lastSentIgnore = true;
  let lastRealMoveAt = 0;

  // Cache absolute file paths from Tauri native drag-drop events so getPathForFile(file)
  // works seamlessly in chat.html without Electron webUtils.
  const droppedPathByName = new Map();
  let lastDroppedPaths = [];
  let dropCursor = 0;

  const rememberDroppedPaths = (paths) => {
    if (!Array.isArray(paths) || paths.length === 0) return;
    lastDroppedPaths = paths.map((p) => String(p || "")).filter(Boolean);
    dropCursor = 0;
    droppedPathByName.clear();
    for (const p of lastDroppedPaths) {
      const base = p.split(/[\\/]/).pop();
      if (base && !droppedPathByName.has(base)) {
        droppedPathByName.set(base, p);
      }
    }
  };

  listen("tauri://drag-drop", (ev) => {
    const payload = ev && ev.payload;
    if (Array.isArray(payload)) {
      rememberDroppedPaths(payload);
    } else if (payload && Array.isArray(payload.paths)) {
      rememberDroppedPaths(payload.paths);
    }
  }).catch(() => {});

  const resolvePathForFile = (file) => {
    if (!file) return "";
    if (typeof file.path === "string" && file.path) return file.path;
    const name = typeof file.name === "string" ? file.name : "";
    if (name && droppedPathByName.has(name)) {
      return droppedPathByName.get(name) || "";
    }
    if (dropCursor < lastDroppedPaths.length) {
      const hit = lastDroppedPaths[dropCursor++];
      return hit || "";
    }
    return "";
  };

  // Expose exact 141 window.hajimiAPI members (plus setMemoryPin alias for memory.html:2658)
  window.hajimiAPI = {
    // --- Stage 1 core (11 commands) ---
    getInitialState: () => invokeWithResult("get_initial_state", {}, {}),
    setIgnoreMouse: (ignore) => {
      const next = Boolean(ignore);
      if (lastSentIgnore === next) return;
      lastSentIgnore = next;
      safeInvoke("set_ignore_mouse", { ignore: next });
    },
    setDockInteractive: (interactive) =>
      safeInvoke("set_dock_interactive", { interactive: Boolean(interactive) }),
    dragStart: () => safeInvoke("drag_start"),
    dragMove: () => safeInvoke("drag_move"),
    dragEnd: () => safeInvoke("drag_end"),
    syncActionDock: (payload) => safeInvoke("sync_action_dock", { payload: payload || {} }),
    dockHoverState: (hovering) => safeInvoke("dock_hover_state", { hovering: Boolean(hovering) }),
    dockTriggerAction: (actionId) => safeInvoke("dock_trigger_action", { actionId: String(actionId || "") }),
    setTouchProp: (propId) => safeInvoke("set_touch_prop", { propId: String(propId || "hand") }),
    syncSkins: (skins, activeSkinId) =>
      safeInvoke("sync_skins", {
        skins: Array.isArray(skins) ? skins : [],
        activeSkinId: String(activeSkinId || ""),
      }),

    // --- Char / Prefs / System (16 commands) ---
    reportCharRect: (rect) => safeInvoke("report_char_rect", { rect: rect || null }),
    openContextMenu: () => safeInvoke("open_context_menu"),
    closeTrayMenu: () => safeInvoke("close_tray_menu"),
    switchMode: (mode) => safeInvoke("switch_mode", { mode: String(mode || "full") }),
    switchSkin: (skinId) => safeInvoke("switch_skin", { skinId: String(skinId || "") }),
    previewScale: (scale) => safeInvoke("preview_scale", { scale: Number(scale) || 1.0 }),
    setScale: (scale) => safeInvoke("set_scale", { scale: Number(scale) || 1.0 }),
    setGazeMode: (mode) => safeInvoke("set_gaze_mode", { mode: String(mode || "smart") }),
    setIdleExprMode: (mode) => safeInvoke("set_idle_expr_mode", { mode: String(mode || "calm") }),
    setTouchNotifyAI: (flag) => safeInvoke("set_touch_notify_ai", { flag: Boolean(flag) }),
    setVoiceDockIcon: (flag) => safeInvoke("set_voice_dock_icon", { flag: Boolean(flag) }),
    setTouchComboGapMs: (ms) => safeInvoke("set_touch_combo_gap", { ms: Number(ms) || 1000 }),
    setAlwaysOnTop: (flag) => safeInvoke("set_always_on_top", { flag: Boolean(flag) }),
    setFont: (fontPatch) => safeInvoke("set_font", { fontPatch: fontPatch || {} }),
    resetPosition: () => safeInvoke("reset_position"),
    quitApp: () => safeInvoke("quit_app"),

    // --- Model expressions (3 commands) ---
    syncModelExpressions: (list) =>
      safeInvoke("sync_model_expressions", { list: Array.isArray(list) ? list : [] }),
    toggleModelExpression: (idx) => safeInvoke("toggle_model_expression", { idx: idx }),
    resetModelExpressions: () => safeInvoke("reset_model_expressions"),

    // --- Brain / WS relays (6 commands) ---
    setBrainConfig: (brainPatch) => safeInvoke("set_brain_config", { brainPatch: brainPatch || {} }),
    newBrainSession: () => invokeWithResult("new_brain_session", {}, { ok: false }),
    openAgyWindow: () => invokeWithResult("open_agy_window", {}, { ok: false }),
    sendLifeSignal: (signal) => safeInvoke("pet_life_signal", { signal: signal || {} }),
    forwardChatStream: (payload) => safeInvoke("forward_chat_stream", { payload: payload || {} }),
    reportWsStatus: (online) => safeInvoke("report_ws_status", { online: Boolean(online) }),

    // --- Chat & Soft Keyboard (14 commands + getPathForFile) ---
    toggleChatWindow: (forceState) =>
      safeInvoke("toggle_chat_window", { forceState: optBool(forceState) }),
    closeChatWindow: () => safeInvoke("close_chat_window"),
    notifyChatReady: () => safeInvoke("chat_ui_ready"),
    setChatDrawer: (open) => safeInvoke("set_chat_drawer", { open: Boolean(open) }),
    setChatMode: (mode) => safeInvoke("set_chat_mode", { mode: String(mode || "normal") }),
    setChatExtraHeight: (extraH) => safeInvoke("set_chat_extra_height", { extraH: Number(extraH) || 0 }),
    sendChatMessage: (payload) => safeInvoke("send_chat_message", { payload: payload === undefined ? null : payload }),
    getPathForFile: (file) => resolvePathForFile(file),
    setInputHubPrefs: (patch) => safeInvoke("set_input_hub_prefs", { patch: patch || {} }),
    toggleSoftKeyboard: (forceState) =>
      safeInvoke("toggle_soft_keyboard", { forceState: optBool(forceState) }),
    closeSoftKeyboard: () => safeInvoke("close_soft_keyboard"),
    sendSoftKeyboardAction: (action) => safeInvoke("soft_keyboard_action", { action: action || {} }),
    softKeyboardDragStart: () => safeInvoke("soft_keyboard_drag_start"),
    softKeyboardDragMove: () => safeInvoke("soft_keyboard_drag_move"),
    softKeyboardDragEnd: () => safeInvoke("soft_keyboard_drag_end"),

    // --- Bubble / Background Tasks / Image Viewer / Screenshot (11 commands) ---
    showBubble: (text, autoHideMs, options) =>
      safeInvoke("show_bubble", {
        text: text === undefined || text === null ? "" : text,
        autoHideMs: optNum(autoHideMs),
        options: options || null,
      }),
    closeBubble: () => safeInvoke("close_bubble"),
    setBubbleHover: (hovering) => safeInvoke("bubble_hover", { hovering: Boolean(hovering) }),
    setBubbleInteractive: (interactive) =>
      safeInvoke("set_bubble_interactive", { interactive: Boolean(interactive) }),
    updateBackgroundTasks: (tasks) =>
      safeInvoke("update_background_tasks", { tasks: Array.isArray(tasks) ? tasks : [] }),
    setBgTasksInteractive: (interactive) =>
      safeInvoke("set_bg_tasks_interactive", { interactive: Boolean(interactive) }),
    activateBackgroundTask: (payload) =>
      safeInvoke("activate_background_task", { payload: payload || {} }),
    openImageViewer: (payload) => safeInvoke("open_image_viewer", { payload: payload || {} }),
    closeImageViewer: () => safeInvoke("close_image_viewer"),
    startRegionScreenshot: (opts) =>
      invokeWithResult("start_region_screenshot", { opts: opts || {} }, { ok: false, canceled: true }),
    submitScreenshotRegion: (region) =>
      safeInvoke("submit_screenshot_region", { region: region || null }),

    // --- Workbenches (25 commands + setMemoryPin compatibility alias) ---
    toggleMonitorWindow: (forceState, initialTab) =>
      safeInvoke("toggle_monitor_window", {
        forceState: optBool(forceState),
        initialTab: optStr(initialTab),
      }),
    closeMonitorWindow: () => safeInvoke("close_monitor_window"),
    setMonitorPinned: (pinned) => safeInvoke("set_monitor_pinned", { pinned: Boolean(pinned) }),
    setMonitorPrefs: (patch) => safeInvoke("set_monitor_prefs", { patch: patch || {} }),
    togglePromptsWindow: (forceState) =>
      safeInvoke("toggle_prompts_window", { forceState: optBool(forceState) }),
    closePromptsWindow: () => safeInvoke("close_prompts_window"),
    setPromptsPinned: (pinned) => safeInvoke("set_prompts_pinned", { pinned: Boolean(pinned) }),
    getQuickPrompts: () => invokeWithResult("get_quick_prompts", {}, []),
    saveQuickPrompts: (list) =>
      invokeWithResult("save_quick_prompts", { list: Array.isArray(list) ? list : [] }, { ok: false }),
    toggleStudioWindow: (forceState) =>
      safeInvoke("toggle_studio_window", { forceState: optBool(forceState) }),
    closeStudioWindow: () => safeInvoke("close_studio_window"),
    setStudioPinned: (pinned) => safeInvoke("set_studio_pinned", { pinned: Boolean(pinned) }),
    toggleMemoryWindow: (forceState) =>
      safeInvoke("toggle_memory_window", { forceState: optBool(forceState) }),
    closeMemoryWindow: () => safeInvoke("close_memory_window"),
    setMemoryPinned: (pinned) => safeInvoke("set_memory_pinned", { pinned: Boolean(pinned) }),
    setMemoryPin: (pinned) => safeInvoke("set_memory_pinned", { pinned: Boolean(pinned) }),
    notifyMemoryRecorded: (payload) => safeInvoke("memory_recorded", { payload: payload || {} }),
    toggleTasksWindow: (forceState) =>
      safeInvoke("toggle_tasks_window", { forceState: optBool(forceState) }),
    closeTasksWindow: () => safeInvoke("close_tasks_window"),
    setTasksPinned: (pinned) => safeInvoke("set_tasks_pinned", { pinned: Boolean(pinned) }),
    toggleJournalWindow: (forceState, initialTab) =>
      safeInvoke("toggle_journal_window", {
        forceState: optBool(forceState),
        initialTab: optStr(initialTab),
      }),
    closeJournalWindow: () => safeInvoke("close_journal_window"),
    setJournalPinned: (pinned) => safeInvoke("set_journal_pinned", { pinned: Boolean(pinned) }),
    notifyJournalAlert: (payload) => safeInvoke("journal_alert", { payload: payload || {} }),
    toggleInputSettingsWindow: (forceState, initialTab) =>
      safeInvoke("toggle_input_settings_window", {
        forceState: optBool(forceState),
        initialTab: optStr(initialTab),
      }),
    closeInputSettingsWindow: () => safeInvoke("close_input_settings_window"),

    // --- Voice & URL Font (6 commands) ---
    speakText: (payload) => safeInvoke("voice_speak_text", { payload: payload || {} }),
    playVoiceUrl: (payload) => safeInvoke("voice_play_url", { payload: payload || {} }),
    stopSpeaking: () => safeInvoke("voice_stop_speaking"),
    notifyVoicePlaybackState: (state) => safeInvoke("voice_playback_state", { state: state || {} }),
    notifyVoiceSettingsChanged: () => safeInvoke("voice_settings_changed"),
    saveUrlFont: (rawInput) =>
      invokeWithResult("save_url_font", { rawInput: String(rawInput || "") }, { ok: false }),

    // --- Native Win32 / Dialog / Shell (7 commands) ---
    openLogsFolder: () => invokeWithResult("open_logs_folder", {}, { ok: false }),
    copyToClipboard: (text) =>
      invokeWithResult("copy_to_clipboard", { text: String(text === undefined || text === null ? "" : text) }, { ok: false }),
    readFromClipboard: () =>
      invokeWithResult("read_from_clipboard", {}, { text: "", imageDataUrl: "" }),
    exportBackupFile: (payload) =>
      invokeWithResult("export_backup_file", { payload: payload || {} }, { ok: false, canceled: true }),
    pickLocalFiles: () =>
      invokeWithResult("pick_local_files", {}, { ok: false, canceled: true, paths: [] }),
    pickLocalFont: () => invokeWithResult("pick_local_font", {}, null),
    importSkinPack: () =>
      invokeWithResult("import_skin_pack", {}, { ok: false, canceled: true }),

    // --- All 41 Event Subscriptions (matching preload.js verbatim) ---
    onToggleModelExpression: (cb) => onEvent("toggle-model-expression", cb),
    onResetModelExpressions: (cb) => onEvent("reset-model-expressions", cb),
    onActionDockState: (cb) => onEvent("action-dock-state", cb),
    onTouchPropChanged: (cb) => onEvent("touch-prop-changed", cb),
    onDockVisibilityChanged: (cb) => onEvent("dock-visibility-changed", (v) => cb(Boolean(v))),
    onDockHoverChanged: (cb) => onEvent("dock-hover-changed", (v) => cb(Boolean(v))),
    onScreenshotInit: (cb) => onEvent("screenshot-init", cb),
    onSoftKeyboardAction: (cb) => onEvent("soft-keyboard-action", cb),
    onSoftKeyboardState: (cb) => onEvent("soft-keyboard-state", cb),
    onInputSettingsTab: (cb) => onEvent("input-settings-tab", cb),
    onVoiceSpeak: (cb) => onEvent("voice-speak-text", cb),
    onVoicePlayUrl: (cb) => onEvent("voice-play-url", cb),
    onVoiceStop: (cb) => onEvent("voice-stop-speaking", cb),
    onVoicePlaybackState: (cb) => onEvent("voice-playback-state", cb),
    onVoiceSettingsChanged: (cb) => onEvent("voice-settings-changed", cb),
    onLifeSignal: (cb) => onEvent("pet-life-signal", cb),
    onChatStreamEvent: (cb) => onEvent("chat-stream-event", cb),
    onBubbleVisibility: (cb) => onEvent("bubble-visibility", cb),
    onBackgroundTasksUpdate: (cb) => onEvent("background-tasks-update", cb),
    onImageViewerData: (cb) => onEvent("image-viewer-data", cb),
    onModeChanged: (cb) => onEvent("mode-changed", cb),
    onSkinChanged: (cb) => onEvent("skin-changed", cb),
    onSkinsReloaded: (cb) =>
      onEvent("skins-reloaded", (p) => {
        if (Array.isArray(p)) {
          cb(p[0], p[1]);
        } else {
          cb(p && p.skins, p && p.activeSkinId);
        }
      }),
    onSettingsUpdated: (cb) => onEvent("settings-updated", cb),
    onWindowBlurred: (cb) => onEvent("window-blurred", cb),
    onIncomingChatSend: (cb) => onEvent("incoming-chat-send", cb),
    onChatWindowState: (cb) => onEvent("chat-window-state", cb),
    onFocusChatInput: (cb) => onEvent("focus-chat-input", cb),
    onWsStatus: (cb) => onEvent("ws-status", cb),
    onTrayMenuState: (cb) => onEvent("tray-menu-state", cb),
    onBubbleUpdate: (cb) => onEvent("bubble-update", cb),
    onBubbleDock: (cb) => onEvent("bubble-dock", cb),
    onMonitorState: (cb) => onEvent("monitor-state", cb),
    onPromptsState: (cb) => onEvent("prompts-state", cb),
    onPromptsWindowState: (cb) => onEvent("prompts-window-state", cb),
    onStudioState: (cb) => onEvent("studio-state", cb),
    onMemoryState: (cb) => onEvent("memory-state", cb),
    onTasksState: (cb) => onEvent("tasks-state", cb),
    onJournalState: (cb) => onEvent("journal-state", cb),
    onJournalAlert: (cb) => onEvent("journal-alert", cb),
    onMemoryRecorded: (cb) => onEvent("memory-recorded", cb),
  };

  // Diagnostic viewport trace (main canvas only)
  let traceCount = 0;
  const logTrace = (msg) => {
    if (traceCount >= 60) return;
    traceCount++;
    safeInvoke("stage1_noop_log", { event: `[TRACE_JS] ${msg}` });
  };

  window.addEventListener("DOMContentLoaded", () => {
    if (document.getElementById("live2d-canvas")) {
      logTrace(
        `viewport=${window.innerWidth}x${window.innerHeight} dpr=${window.devicePixelRatio || 1}`
      );
    }
  });

  // Single Source of Truth for click-through overlay windows (main, dock, bubble, bg-tasks):
  // Block ALL trusted native WebView2 mouseleave events on window/document so tao's
  // WS_EX_TRANSPARENT toggle never emits bogus leave storms.
  // Genuine exits arrive SOLELY from Rust's Win32 GetCursorPos "win32-cursor-leave".
  if (isClickThroughOverlay) {
    window.addEventListener(
      "mousemove",
      (e) => {
        if (e && e.isTrusted) {
          lastRealMoveAt = performance.now();
        }
      },
      true
    );

    window.addEventListener(
      "mouseleave",
      (e) => {
        if (
          e &&
          e.isTrusted &&
          (e.target === window || e.target === document || e.target === document.documentElement)
        ) {
          e.stopImmediatePropagation();
        }
      },
      true
    );

    onEvent("win32-cursor-leave", (p) => {
      const evInit = {
        clientX: (p && p.clientX) || -1,
        clientY: (p && p.clientY) || -1,
        screenX: (p && p.screenX) || -1,
        screenY: (p && p.screenY) || -1,
        bubbles: false,
      };
      window.dispatchEvent(new MouseEvent("mouseleave", evInit));
      document.dispatchEvent(new MouseEvent("mouseleave", evInit));
    });

    // Forward Win32 global cursor moves ONLY while window is click-through (and inside bounds)
    let lastSyntheticMoveAt = 0;
    onEvent("win32-cursor", (p) => {
      if (!p || !p.inWindow || typeof p.clientX !== "number" || typeof p.clientY !== "number") return;
      const now = performance.now();
      if (now - lastRealMoveAt < 80) return;
      if (now - lastSyntheticMoveAt < 25) return;
      lastSyntheticMoveAt = now;

      const x = p.clientX;
      const y = p.clientY;
      const target = document.elementFromPoint(x, y) || document.body;
      if (!target) return;
      target.dispatchEvent(
        new MouseEvent("mousemove", {
          clientX: x,
          clientY: y,
          screenX: p.screenX,
          screenY: p.screenY,
          bubbles: true,
          cancelable: false,
        })
      );
    });
  }

  // Lightweight toast feedback inside main window
  onEvent("stage1-toast", (p) => {
    if (!p || !p.message) return;
    safeInvoke("stage1_noop_log", { event: p.message });
    let el = document.getElementById("stage1-mini-toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "stage1-mini-toast";
      el.style.cssText =
        "position:fixed;left:50%;top:12px;transform:translateX(-50%);z-index:2147483646;padding:6px 12px;border-radius:12px;background:#fffef9;color:#2b1846;border:2px solid #2b1846;box-shadow:3px 3px 0 rgba(43,24,70,0.85);font-size:12px;font-weight:700;pointer-events:none;white-space:nowrap;opacity:0;transition:opacity .18s ease;";
      document.body.appendChild(el);
    }
    el.textContent = p.message;
    el.style.opacity = "1";
    clearTimeout(el.__t);
    el.__t = setTimeout(() => {
      el.style.opacity = "0";
    }, 2600);
  });

  // Forward JS console errors to Rust log
  const origErr = console.error.bind(console);
  console.error = function (...args) {
    origErr(...args);
    try {
      const msg = args.map((a) => (a && a.stack ? a.stack : String(a))).join(" ").slice(0, 400);
      safeInvoke("stage1_noop_log", { event: `[JS_ERROR:${currentLabel}] ${msg}` });
    } catch (_) {}
  };

  window.addEventListener("DOMContentLoaded", () => {
    // Unified comic tooltip engine (replaces native browser title tooltips in all 16 windows)
    try {
      if (!document.getElementById("hajimi-comic-tooltip")) {
        const style = document.createElement("style");
        style.textContent = `
          #hajimi-comic-tooltip {
            position: fixed;
            z-index: 2147483647;
            pointer-events: none;
            max-width: min(260px, calc(100vw - 16px));
            padding: 5px 10px;
            border-radius: 10px;
            background: #fffef9;
            color: #2b1846;
            border: 2px solid #2b1846;
            box-shadow: 3px 3px 0 rgba(43, 24, 70, 0.88);
            font-family: var(--hajimi-font-family, "Microsoft YaHei UI", "Segoe UI", sans-serif);
            font-size: 11.5px;
            font-weight: 700;
            line-height: 1.4;
            letter-spacing: 0.2px;
            word-break: break-word;
            opacity: 0;
            transform: translateY(3px) scale(0.96);
            transition: opacity 0.14s ease, transform 0.14s cubic-bezier(0.22, 1, 0.36, 1);
            display: none;
          }
          #hajimi-comic-tooltip.show { opacity: 1; transform: translateY(0) scale(1); }
        `;
        (document.head || document.documentElement).appendChild(style);
        const tipEl = document.createElement("div");
        tipEl.id = "hajimi-comic-tooltip";
        document.body.appendChild(tipEl);

        let activeEl = null;
        let showTimer = null;
        const getTipTarget = (node) => {
          let cur = node && node.nodeType === 1 ? node : null;
          while (cur && cur !== document.body && cur !== document.documentElement) {
            const rawTitle = cur.getAttribute("title");
            if (rawTitle) {
              cur.setAttribute("data-hajimi-tip", rawTitle);
              cur.removeAttribute("title");
              return cur;
            }
            if (cur.getAttribute("data-hajimi-tip")) return cur;
            cur = cur.parentElement;
          }
          return null;
        };
        const hideTip = () => {
          if (showTimer) { clearTimeout(showTimer); showTimer = null; }
          activeEl = null;
          tipEl.classList.remove("show");
          tipEl.style.display = "none";
        };
        document.addEventListener("mouseover", (e) => {
          const target = getTipTarget(e.target);
          if (!target) { if (activeEl) hideTip(); return; }
          const freshTitle = target.getAttribute("title");
          if (freshTitle) {
            target.setAttribute("data-hajimi-tip", freshTitle);
            target.removeAttribute("title");
          }
          const text = (target.getAttribute("data-hajimi-tip") || "").trim();
          if (!text) return hideTip();
          if (activeEl === target && tipEl.classList.contains("show")) {
            tipEl.textContent = text;
            return;
          }
          activeEl = target;
          if (showTimer) clearTimeout(showTimer);
          const mx = e.clientX, my = e.clientY;
          showTimer = setTimeout(() => {
            if (activeEl !== target) return;
            tipEl.textContent = text;
            tipEl.style.display = "block";
            const tw = tipEl.offsetWidth || 120, th = tipEl.offsetHeight || 28;
            const rect = target.getBoundingClientRect();
            const vw = window.innerWidth, vh = window.innerHeight;
            const x = Math.max(6, Math.min(vw - tw - 6, mx - tw * 0.5));
            let y = rect.top - th - 8;
            if (y < 6) y = rect.bottom + 8;
            if (y + th > vh - 6) y = Math.max(6, vh - th - 6);
            tipEl.style.left = `${Math.round(x)}px`;
            tipEl.style.top = `${Math.round(y)}px`;
            requestAnimationFrame(() => { if (activeEl === target) tipEl.classList.add("show"); });
          }, 160);
        }, true);
        document.addEventListener("mouseout", (e) => {
          if (activeEl && (!e.relatedTarget || !activeEl.contains(e.relatedTarget))) hideTip();
        }, true);
        document.addEventListener("mousedown", hideTip, true);
        window.addEventListener("blur", hideTip);
      }
    } catch (_) {}

    // Measure first frame + periodic FPS in main window only
    if (document.getElementById("live2d-canvas")) {
      const t0 = performance.now();
      let frames = 0;
      let winStart = t0;
      let firstLogged = false;
      const tick = (now) => {
        frames++;
        if (!firstLogged) {
          firstLogged = true;
          safeInvoke("log_frontend_metric", {
            kind: "FIRST_FRAME",
            detail: `dom_to_raf_ms=${(now - t0).toFixed(1)} dpr=${window.devicePixelRatio || 1}`,
          });
        }
        if (now - winStart >= 10000) {
          const fps = (frames * 1000) / (now - winStart);
          safeInvoke("log_frontend_metric", {
            kind: "FPS",
            detail: `avg_fps=${fps.toFixed(1)}`,
          });
          frames = 0;
          winStart = now;
        }
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
    }
  });
})();
