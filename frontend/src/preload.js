const { contextBridge, ipcRenderer, webUtils } = require("electron");

contextBridge.exposeInMainWorld("hajimiAPI", {
  setIgnoreMouse: (ignore) => ipcRenderer.send("set-ignore-mouse", ignore),
  dragStart: () => ipcRenderer.send("drag-start"),
  dragMove: () => ipcRenderer.send("drag-move"),
  dragEnd: () => ipcRenderer.send("drag-end"),
  reportCharRect: (rect) => ipcRenderer.send("report-char-rect", rect),
  openContextMenu: () => ipcRenderer.send("open-context-menu"),
  switchMode: (mode) => ipcRenderer.send("request-switch-mode", mode),
  switchSkin: (skinId) => ipcRenderer.send("request-switch-skin", skinId),
  previewScale: (scale) => ipcRenderer.send("request-preview-scale", scale),
  setScale: (scale) => ipcRenderer.send("request-set-scale", scale),
  setGazeMode: (mode) => ipcRenderer.send("request-set-gaze-mode", mode),
  setIdleExprMode: (mode) => ipcRenderer.send("request-set-idle-expr-mode", mode),
  setTouchNotifyAI: (flag) => ipcRenderer.send("request-set-touch-notify-ai", flag),
  setVoiceDockIcon: (flag) => ipcRenderer.send("request-set-voice-dock-icon", flag),
  setTouchComboGapMs: (ms) => ipcRenderer.send("request-set-touch-combo-gap", ms),
  setAlwaysOnTop: (flag) => ipcRenderer.send("request-set-always-on-top", flag),
  setFont: (fontPatch) => ipcRenderer.send("request-set-font", fontPatch),
  setBrainConfig: (brainPatch) => ipcRenderer.send("request-set-brain", brainPatch),
  newBrainSession: () => ipcRenderer.invoke("request-new-session"),
  openAgyWindow: () => ipcRenderer.invoke("request-open-agy"),
  toggleMonitorWindow: (forceState, initialTab) => ipcRenderer.send("toggle-monitor-window", forceState, initialTab),
  closeMonitorWindow: () => ipcRenderer.send("close-monitor-window"),
  openLogsFolder: () => ipcRenderer.invoke("open-logs-folder"),
  setMonitorPinned: (pinned) => ipcRenderer.send("set-monitor-pinned", pinned),
  setMonitorPrefs: (patch) => ipcRenderer.send("set-monitor-prefs", patch),
  togglePromptsWindow: (forceState) => ipcRenderer.send("toggle-prompts-window", forceState),
  closePromptsWindow: () => ipcRenderer.send("close-prompts-window"),
  setPromptsPinned: (pinned) => ipcRenderer.send("set-prompts-pinned", pinned),
  toggleStudioWindow: (forceState) => ipcRenderer.send("toggle-studio-window", forceState),
  closeStudioWindow: () => ipcRenderer.send("close-studio-window"),
  setStudioPinned: (pinned) => ipcRenderer.send("set-studio-pinned", pinned),
  toggleMemoryWindow: (forceState) => ipcRenderer.send("toggle-memory-window", forceState),
  closeMemoryWindow: () => ipcRenderer.send("close-memory-window"),
  setMemoryPinned: (pinned) => ipcRenderer.send("set-memory-pinned", pinned),
  toggleTasksWindow: (forceState) => ipcRenderer.send("toggle-tasks-window", forceState),
  closeTasksWindow: () => ipcRenderer.send("close-tasks-window"),
  setTasksPinned: (pinned) => ipcRenderer.send("set-tasks-pinned", pinned),
  toggleJournalWindow: (forceState, initialTab) => ipcRenderer.send("toggle-journal-window", forceState, initialTab),
  closeJournalWindow: () => ipcRenderer.send("close-journal-window"),
  setJournalPinned: (pinned) => ipcRenderer.send("set-journal-pinned", pinned),
  getQuickPrompts: () => ipcRenderer.invoke("get-quick-prompts"),
  saveQuickPrompts: (list) => ipcRenderer.invoke("save-quick-prompts", list),
  copyToClipboard: (text) => ipcRenderer.invoke("copy-to-clipboard", text),
  readFromClipboard: () => ipcRenderer.invoke("read-from-clipboard"),
  exportBackupFile: (payload) => ipcRenderer.invoke("export-backup-file", payload),
  saveUrlFont: (rawInput) => ipcRenderer.invoke("save-url-font", rawInput),
  pickLocalFont: () => ipcRenderer.invoke("pick-local-font"),
  importSkinPack: () => ipcRenderer.invoke("import-skin-pack"),
  resetPosition: () => ipcRenderer.send("request-reset-position"),
  quitApp: () => ipcRenderer.send("request-quit"),
  syncSkins: (skins, activeSkinId) => ipcRenderer.send("sync-skins", skins, activeSkinId),
  syncModelExpressions: (list) => ipcRenderer.send("sync-model-expressions", list),
  toggleModelExpression: (idx) => ipcRenderer.send("toggle-model-expression", idx),
  resetModelExpressions: () => ipcRenderer.send("reset-model-expressions"),
  onToggleModelExpression: (cb) => ipcRenderer.on("toggle-model-expression", (_e, idx) => cb(idx)),
  onResetModelExpressions: (cb) => ipcRenderer.on("reset-model-expressions", () => cb()),
  toggleChatWindow: (forceState) => ipcRenderer.send("toggle-chat-window", forceState),
  closeChatWindow: () => ipcRenderer.send("close-chat-window"),
  notifyChatReady: () => ipcRenderer.send("chat-ui-ready"),
  syncActionDock: (payload) => ipcRenderer.send("sync-action-dock", payload),
  onActionDockState: (cb) => ipcRenderer.on("action-dock-state", (_e, payload) => cb(payload)),
  dockTriggerAction: (actionId) => ipcRenderer.send("dock-trigger-action", actionId),
  setTouchProp: (propId) => ipcRenderer.send("set-touch-prop", propId),
  onTouchPropChanged: (cb) => ipcRenderer.on("touch-prop-changed", (_e, propId) => cb(propId)),
  dockHoverState: (hovering) => ipcRenderer.send("dock-hover-state", hovering),
  setDockInteractive: (interactive) => ipcRenderer.send("dock-interactive", interactive),
  onDockVisibilityChanged: (cb) => ipcRenderer.on("dock-visibility-changed", (_e, visible) => cb(Boolean(visible))),
  onDockHoverChanged: (cb) => ipcRenderer.on("dock-hover-changed", (_e, hovering) => cb(Boolean(hovering))),
  setChatDrawer: (open) => ipcRenderer.send("set-chat-drawer", open),
  setChatMode: (mode) => ipcRenderer.send("set-chat-mode", mode),
  setChatExtraHeight: (extraH) => ipcRenderer.send("set-chat-extra-height", extraH),
  sendChatMessage: (payload) => ipcRenderer.send("send-chat-message", payload),
  getPathForFile: (file) => {
    try {
      if (webUtils && typeof webUtils.getPathForFile === "function") {
        return webUtils.getPathForFile(file) || "";
      }
      return (file && file.path) || "";
    } catch (err) {
      console.error("获取拖入文件路径失败:", err);
      return (file && file.path) || "";
    }
  },
  setInputHubPrefs: (patch) => ipcRenderer.send("set-input-hub-prefs", patch),
  pickLocalFiles: () => ipcRenderer.invoke("pick-local-files"),
  startRegionScreenshot: (opts) => ipcRenderer.invoke("start-region-screenshot", opts || {}),
  submitScreenshotRegion: (region) => ipcRenderer.send("submit-screenshot-region", region),
  onScreenshotInit: (cb) => ipcRenderer.on("screenshot-init", (_e, payload) => cb(payload)),
  toggleSoftKeyboard: (forceState) => ipcRenderer.send("toggle-soft-keyboard", forceState),
  closeSoftKeyboard: () => ipcRenderer.send("close-soft-keyboard"),
  sendSoftKeyboardAction: (action) => ipcRenderer.send("soft-keyboard-action", action),
  onSoftKeyboardAction: (cb) => ipcRenderer.on("soft-keyboard-action", (_e, action) => cb(action)),
  onSoftKeyboardState: (cb) => ipcRenderer.on("soft-keyboard-state", (_e, open) => cb(open)),
  softKeyboardDragStart: () => ipcRenderer.send("soft-keyboard-drag-start"),
  softKeyboardDragMove: () => ipcRenderer.send("soft-keyboard-drag-move"),
  softKeyboardDragEnd: () => ipcRenderer.send("soft-keyboard-drag-end"),
  toggleInputSettingsWindow: (forceState, initialTab) => ipcRenderer.send("toggle-input-settings-window", forceState, initialTab),
  onInputSettingsTab: (cb) => ipcRenderer.on("input-settings-tab", (_e, tab) => cb(tab)),
  closeInputSettingsWindow: () => ipcRenderer.send("close-input-settings-window"),
  speakText: (payload) => ipcRenderer.send("voice-speak-text", payload),
  playVoiceUrl: (payload) => ipcRenderer.send("voice-play-url", payload),
  stopSpeaking: () => ipcRenderer.send("voice-stop-speaking"),
  onVoiceSpeak: (cb) => ipcRenderer.on("voice-speak-text", (_e, payload) => cb(payload)),
  onVoicePlayUrl: (cb) => ipcRenderer.on("voice-play-url", (_e, payload) => cb(payload)),
  onVoiceStop: (cb) => ipcRenderer.on("voice-stop-speaking", () => cb()),
  notifyVoicePlaybackState: (state) => ipcRenderer.send("voice-playback-state", state),
  onVoicePlaybackState: (cb) => ipcRenderer.on("voice-playback-state", (_e, state) => cb(state)),
  notifyVoiceSettingsChanged: () => ipcRenderer.send("voice-settings-changed"),
  onVoiceSettingsChanged: (cb) => ipcRenderer.on("voice-settings-changed", () => cb()),
  sendLifeSignal: (signal) => ipcRenderer.send("pet-life-signal", signal),
  onLifeSignal: (cb) => ipcRenderer.on("pet-life-signal", (_e, signal) => cb(signal)),
  forwardChatStream: (payload) => ipcRenderer.send("chat-stream-event", payload),
  onChatStreamEvent: (cb) => ipcRenderer.on("chat-stream-event", (_e, payload) => cb(payload)),
  reportWsStatus: (online) => ipcRenderer.send("report-ws-status", online),
  closeTrayMenu: () => ipcRenderer.send("close-tray-menu"),
  showBubble: (text, autoHideMs, options) => ipcRenderer.send("show-bubble", text, autoHideMs, options),
  closeBubble: () => ipcRenderer.send("close-bubble"),
  setBubbleHover: (hovering) => ipcRenderer.send("bubble-hover", hovering),
  setBubbleInteractive: (interactive) => ipcRenderer.send("bubble-interactive", interactive),
  onBubbleVisibility: (cb) => ipcRenderer.on("bubble-visibility", (_e, info) => cb(info)),
  updateBackgroundTasks: (tasks) => ipcRenderer.send("update-background-tasks", tasks),
  onBackgroundTasksUpdate: (cb) => ipcRenderer.on("background-tasks-update", (_e, payload) => cb(payload)),
  setBgTasksInteractive: (interactive) => ipcRenderer.send("bg-tasks-interactive", interactive),
  activateBackgroundTask: (payload) => ipcRenderer.send("activate-background-task", payload),
  openImageViewer: (payload) => ipcRenderer.send("open-image-viewer", payload),
  closeImageViewer: () => ipcRenderer.send("close-image-viewer"),
  onImageViewerData: (cb) => ipcRenderer.on("image-viewer-data", (_e, payload) => cb(payload)),
  notifyMemoryRecorded: (payload) => ipcRenderer.send("memory-recorded", payload),
  notifyJournalAlert: (payload) => ipcRenderer.send("journal-alert", payload),
  getInitialState: () => ipcRenderer.invoke("get-initial-state"),
  onModeChanged: (cb) => ipcRenderer.on("mode-changed", (_e, mode) => cb(mode)),
  onSkinChanged: (cb) => ipcRenderer.on("skin-changed", (_e, skinId) => cb(skinId)),
  onSkinsReloaded: (cb) => ipcRenderer.on("skins-reloaded", (_e, skins, activeSkinId) => cb(skins, activeSkinId)),
  onSettingsUpdated: (cb) => ipcRenderer.on("settings-updated", (_e, prefs) => cb(prefs)),
  onWindowBlurred: (cb) => ipcRenderer.on("window-blurred", () => cb()),
  onIncomingChatSend: (cb) => ipcRenderer.on("incoming-chat-send", (_e, text) => cb(text)),
  onChatWindowState: (cb) => ipcRenderer.on("chat-window-state", (_e, open) => cb(open)),
  onFocusChatInput: (cb) => ipcRenderer.on("focus-chat-input", () => cb()),
  onWsStatus: (cb) => ipcRenderer.on("ws-status", (_e, online) => cb(online)),
  onTrayMenuState: (cb) => ipcRenderer.on("tray-menu-state", (_e, state) => cb(state)),
  onBubbleUpdate: (cb) => ipcRenderer.on("bubble-update", (_e, payload) => cb(payload)),
  onBubbleDock: (cb) => ipcRenderer.on("bubble-dock", (_e, dock) => cb(dock)),
  onMonitorState: (cb) => ipcRenderer.on("monitor-state", (_e, state) => cb(state)),
  onPromptsState: (cb) => ipcRenderer.on("prompts-state", (_e, state) => cb(state)),
  onPromptsWindowState: (cb) => ipcRenderer.on("prompts-window-state", (_e, open) => cb(open)),
  onStudioState: (cb) => ipcRenderer.on("studio-state", (_e, state) => cb(state)),
  onMemoryState: (cb) => ipcRenderer.on("memory-state", (_e, state) => cb(state)),
  onTasksState: (cb) => ipcRenderer.on("tasks-state", (_e, state) => cb(state)),
  onJournalState: (cb) => ipcRenderer.on("journal-state", (_e, state) => cb(state)),
  onJournalAlert: (cb) => ipcRenderer.on("journal-alert", (_e, payload) => cb(payload)),
  onMemoryRecorded: (cb) => ipcRenderer.on("memory-recorded", (_e, payload) => cb(payload)),
});

// ============================================================================
// 全局统一「星光漫画风」自定义 Tooltip 引擎（自动接管全项目 12 个窗口所有原生 title）
// ============================================================================
window.addEventListener("DOMContentLoaded", () => {
  try {
    if (document.getElementById("hajimi-comic-tooltip")) return;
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
      #hajimi-comic-tooltip.show {
        opacity: 1;
        transform: translateY(0) scale(1);
      }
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

    const placeTip = (target, mouseX, mouseY) => {
      const rect = target.getBoundingClientRect();
      tipEl.style.display = "block";
      const tw = tipEl.offsetWidth || 120;
      const th = tipEl.offsetHeight || 28;
      const vw = window.innerWidth;
      const vh = window.innerHeight;
      let x = (typeof mouseX === "number" ? mouseX : rect.left + rect.width * 0.5) - tw * 0.5;
      x = Math.max(6, Math.min(vw - tw - 6, x));
      let y = rect.top - th - 8;
      if (y < 6) y = rect.bottom + 8;
      if (y + th > vh - 6) y = Math.max(6, vh - th - 6);
      tipEl.style.left = `${Math.round(x)}px`;
      tipEl.style.top = `${Math.round(y)}px`;
    };

    const hideTip = () => {
      if (showTimer) {
        clearTimeout(showTimer);
        showTimer = null;
      }
      activeEl = null;
      tipEl.classList.remove("show");
      tipEl.style.display = "none";
    };

    document.addEventListener("mouseover", (e) => {
      const target = getTipTarget(e.target);
      if (!target) {
        if (activeEl) hideTip();
        return;
      }
      // 若动态修改了 .title，实时同步到 data-hajimi-tip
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
      const mx = e.clientX;
      const my = e.clientY;
      showTimer = setTimeout(() => {
        if (activeEl !== target) return;
        tipEl.textContent = text;
        placeTip(target, mx, my);
        requestAnimationFrame(() => {
          if (activeEl === target) tipEl.classList.add("show");
        });
      }, 160);
    }, true);

    document.addEventListener("mouseout", (e) => {
      if (!activeEl) return;
      const next = e.relatedTarget;
      if (!next || !activeEl.contains(next)) hideTip();
    }, true);

    document.addEventListener("mousedown", hideTip, true);
    window.addEventListener("blur", hideTip);
  } catch (_e) {}
});
