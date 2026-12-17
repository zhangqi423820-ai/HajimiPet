const path = require("path");
const fs = require("fs");
const { pathToFileURL } = require("url");
const { app, BrowserWindow, ipcMain, Tray, screen, nativeImage, dialog, clipboard, desktopCapturer, globalShortcut, session } = require("electron");

// 强制单实例锁：彻底杜绝重复启动叠加出两个桌宠分身
const gotSingleInstanceLock = app.requestSingleInstanceLock();
if (!gotSingleInstanceLock) {
  app.quit();
  process.exit(0);
}
app.on("second-instance", () => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    enforceOverlayZOrder({ includeMain: true });
  }
});

// v4 新标准 100% = 上一版 150% 黄金视觉基准（立绘高 507px，Q版高 282px），缩放范围 50%~150%（动态画布防裁切）
const MODES = {
  chibi: { canvasW: 380, canvasH: 398, baseW: 262, baseH: 282, label: "Q版小桌宠" },
  full: { canvasW: 480, canvasH: 642, baseW: 352, baseH: 507, label: "精致立绘版" },
};

function getDynamicCanvasSize(mode, scale) {
  const cfg = MODES[mode] || MODES.full;
  const s = Math.max(0.5, Math.min(1.5, Number(scale) || 1.0));
  const width = Math.max(cfg.canvasW, Math.round(cfg.canvasW * Math.max(1, s * 0.96)));
  const extraH = mode === "chibi" ? 116 : 135;
  const height = Math.max(cfg.canvasH, Math.round(cfg.baseH * s + extraH));
  return { width, height };
}

const PREFS_PATH = path.resolve(__dirname, "../../data/user_prefs.json");
const PROMPTS_PATH = path.resolve(__dirname, "../../data/quick_prompts.json");
const FONTS_DIR = path.resolve(__dirname, "../../data/fonts");
const BACKEND_HTTP = "http://127.0.0.1:8765";
const CHAT_WIN_SIZE = { width: 404, height: 158 };
const CHAT_DRAWER_EXTRA_H = 284;
const CHAT_PHONE_H = 500;
const BUBBLE_WIN_SIZE = { width: 320, height: 290 };
const BG_TASKS_WIN_SIZE = { width: 176, height: 240 };
const MENU_WIN_SIZE = { width: 308, height: 655 };
const MONITOR_WIN_SIZE = { width: 438, height: 428 };
const PROMPTS_WIN_SIZE = { width: 416, height: 468 };
const STUDIO_WIN_SIZE = { width: 780, height: 680 };
const MEMORY_WIN_SIZE = { width: 510, height: 590 };
const TASKS_WIN_SIZE = { width: 470, height: 540 };
const JOURNAL_WIN_SIZE = { width: 530, height: 610 };
const SOFT_KB_WIN_SIZE = { width: 424, height: 266 };
const INPUT_SETTINGS_WIN_SIZE = { width: 540, height: 660 };

const DEFAULT_INPUT_HUB = {
  features: {
    softKeyboard: true,
    voice: true,
    screenshot: true,
    fileLink: true,
    fileDrop: true,
  },
  screenshot: {
    autoHidePet: true,
  },
  voice: {
    engine: "api",
    preset: "moss",
    baseUrl: "https://api.mosi.cn/v1/audio/transcriptions",
    apiKey: "",
    model: "moss-transcribe-diarize-pro",
    language: "auto",
    customHeaders: "",
    localModelDir: "",
    silenceCutMs: 1200,
  },
  softKeyboard: {
    cloudPinyin: false,
    cloudPreset: "google_cn",
    cloudUrl: "",
    pos: null,
  },
};

function mergeInputHub(raw) {
  const src = raw && typeof raw === "object" ? raw : {};
  const sk = { ...DEFAULT_INPUT_HUB.softKeyboard, ...(src.softKeyboard || {}) };
  if (sk.cloudPreset === "google_input_tools" || !sk.cloudPreset) {
    sk.cloudPreset = "google_cn";
  }
  if (sk.pos && (typeof sk.pos.x !== "number" || typeof sk.pos.y !== "number")) {
    sk.pos = null;
  }
  const voice = { ...DEFAULT_INPUT_HUB.voice, ...(src.voice || {}) };
  delete voice.autoSend;
  const rawCut = Number(voice.silenceCutMs);
  voice.silenceCutMs = Number.isFinite(rawCut) ? Math.max(600, Math.min(4000, Math.round(rawCut / 100) * 100)) : 1200;
  return {
    features: { ...DEFAULT_INPUT_HUB.features, ...(src.features || {}) },
    screenshot: { ...DEFAULT_INPUT_HUB.screenshot, ...(src.screenshot || {}) },
    voice,
    softKeyboard: sk,
  };
}

let mainWindow = null;
let chatWindow = null;
let chatWindowReady = false;
let chatWindowCreatedAt = 0;
let chatWindowWantVisible = false;
let dockWindow = null;
let dockHovering = false;
let dockHideTimer = null;
let dockLastPayload = { buttons: [], scale: 1, chatOpen: false, visible: false };
let bubbleWindow = null;
let bgTasksWindow = null;
let currentBgTasks = [];
let currentBgTasksSide = "right";
let menuWindow = null;
let monitorWindow = null;
let promptsWindow = null;
let studioWindow = null;
let memoryWindow = null;
let tasksWindow = null;
let journalWindow = null;
let monitorPinned = true;
let promptsPinned = true;
let studioPinned = true;
let memoryPinned = true;
let tasksPinned = true;
let journalPinned = true;
let tray = null;
let availableSkins = [];
let modelExpressions = [];
let wsOnline = false;
let chatDrawerOpen = false;
let bubbleHideTimer = null;
let bubbleFadeTimer = null;
let bubbleHovering = false;
let bubblePendingHideMs = 0;
let imageViewerWindow = null;
let softKeyboardWindow = null;
let inputSettingsWindow = null;
let screenshotWindow = null;
let chatExtraHeight = 0;
let kbDragOrigin = null;

let charLocalRect = { left: 120, top: 240, width: 235, height: 338 };

let prefs = {
  mode: "full",
  skinId: "hajimi-official",
  scale: 1.0,
  gazeMode: "smart", // "smart"(灵动) | "follow"(专注跟随) | "free"(自由待机)
  idleExprMode: "calm", // "off"(关闭) | "calm"(安静 20-40s) | "lively"(活泼 10-20s)
  touchNotifyAI: true, // 摸一摸/戳一戳是否同步通知 AI（纯代码即时反应始终生效）
  showVoiceDockIcon: false, // 右键开启：悬浮桌宠时在已有 3 个手绘图标旁显示语音/VoiceStudio 状态 SVG 图标
  touchComboGapMs: 1000, // 连戳最大允许间隔（默认 1000ms，支持连点测手速自校准 500~1800ms）
  alwaysOnTop: true,
  scaleVersion: 4, // v4: 以原 150% (507px / 282px) 作为新标准 100%，范围 50%~150%
  font: {
    activeId: "yozai",
    savedFonts: [],
    sharpness: 45,
  },
  brain: {
    permissionMode: "full",
    modelTier: "auto",
  },
  windowPos: null,
  monitor: {
    x: null,
    y: null,
    pinned: true,
    activeTab: "context",
    capIdx: 0,
    historyScroll: {},
  },
  prompts: {
    x: null,
    y: null,
    pinned: true,
  },
  studio: {
    x: null,
    y: null,
    pinned: true,
  },
  memory: {
    x: null,
    y: null,
    pinned: true,
  },
  inputHub: mergeInputHub(null),
};

let lockedSize = { width: MODES.full.canvasW, height: MODES.full.canvasH };
let dragOrigin = null;

function loadPrefs() {
  try {
    if (fs.existsSync(PREFS_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(PREFS_PATH, "utf8"));
      if (parsed && typeof parsed === "object") {
        // 统一使用宽裕主画布，不再区分 Q版/立绘形态切换
        prefs.mode = "full";
        if (typeof parsed.skinId === "string" && parsed.skinId) prefs.skinId = parsed.skinId;
        if (typeof parsed.alwaysOnTop === "boolean") prefs.alwaysOnTop = parsed.alwaysOnTop;
        if (parsed.font && typeof parsed.font === "object") {
          const savedFonts = Array.isArray(parsed.font.savedFonts) ? parsed.font.savedFonts : [];
          const activeId = typeof parsed.font.activeId === "string" && parsed.font.activeId
            ? parsed.font.activeId
            : "yozai";
          const sharpness =
            typeof parsed.font.sharpness === "number" && Number.isFinite(parsed.font.sharpness)
              ? Math.max(0, Math.min(100, Math.round(parsed.font.sharpness)))
              : 45;
          prefs.font = { activeId, savedFonts, sharpness };
        }
        if (parsed.brain && typeof parsed.brain === "object") {
          const validPerms = ["companion", "readonly", "full"];
          const legacyFake = ["flash_lite", "flash", "pro"];
          const permissionMode = validPerms.includes(parsed.brain.permissionMode)
            ? parsed.brain.permissionMode
            : "full";
          const rawModel = typeof parsed.brain.modelTier === "string" ? parsed.brain.modelTier.trim() : "";
          const modelTier = (!rawModel || legacyFake.includes(rawModel)) ? "auto" : rawModel;
          prefs.brain = { permissionMode, modelTier };
        }
        if (
          parsed.windowPos &&
          typeof parsed.windowPos.x === "number" &&
          typeof parsed.windowPos.y === "number"
        ) {
          prefs.windowPos = {
            x: Math.round(parsed.windowPos.x),
            y: Math.round(parsed.windowPos.y),
          };
        }
        if (parsed.monitor && typeof parsed.monitor === "object") {
          const m = parsed.monitor;
          const validTabs = ["context", "ledger", "history"];
          prefs.monitor = {
            x: typeof m.x === "number" ? Math.round(m.x) : null,
            y: typeof m.y === "number" ? Math.round(m.y) : null,
            pinned: typeof m.pinned === "boolean" ? m.pinned : true,
            activeTab: validTabs.includes(m.activeTab) ? m.activeTab : "context",
            capIdx: typeof m.capIdx === "number" && m.capIdx >= 0 && m.capIdx <= 2 ? m.capIdx : 0,
            historyScroll:
              m.historyScroll && typeof m.historyScroll === "object" ? m.historyScroll : {},
          };
          monitorPinned = prefs.monitor.pinned;
        }
        if (parsed.prompts && typeof parsed.prompts === "object") {
          const pr = parsed.prompts;
          prefs.prompts = {
            x: typeof pr.x === "number" ? Math.round(pr.x) : null,
            y: typeof pr.y === "number" ? Math.round(pr.y) : null,
            pinned: typeof pr.pinned === "boolean" ? pr.pinned : true,
          };
          promptsPinned = prefs.prompts.pinned;
        }
        if (parsed.studio && typeof parsed.studio === "object") {
          const st = parsed.studio;
          prefs.studio = {
            x: typeof st.x === "number" ? Math.round(st.x) : null,
            y: typeof st.y === "number" ? Math.round(st.y) : null,
            pinned: typeof st.pinned === "boolean" ? st.pinned : true,
          };
          studioPinned = prefs.studio.pinned;
        }
        if (parsed.memory && typeof parsed.memory === "object") {
          const mm = parsed.memory;
          prefs.memory = {
            x: typeof mm.x === "number" ? Math.round(mm.x) : null,
            y: typeof mm.y === "number" ? Math.round(mm.y) : null,
            pinned: typeof mm.pinned === "boolean" ? mm.pinned : true,
          };
          memoryPinned = prefs.memory.pinned;
        }
        if (parsed.chatMode === "bubble" || parsed.chatMode === "phone") {
          prefs.chatMode = parsed.chatMode;
        }
        if (parsed.inputHub && typeof parsed.inputHub === "object") {
          prefs.inputHub = mergeInputHub(parsed.inputHub);
        }
        if (["smart", "follow", "free"].includes(parsed.gazeMode)) {
          prefs.gazeMode = parsed.gazeMode;
        }
        if (["off", "calm", "lively"].includes(parsed.idleExprMode)) {
          prefs.idleExprMode = parsed.idleExprMode;
        }
        if (typeof parsed.touchNotifyAI === "boolean") {
          prefs.touchNotifyAI = parsed.touchNotifyAI;
        }
        if (typeof parsed.showVoiceDockIcon === "boolean") {
          prefs.showVoiceDockIcon = parsed.showVoiceDockIcon;
        }
        if (typeof parsed.touchComboGapMs === "number" && parsed.touchComboGapMs >= 500 && parsed.touchComboGapMs <= 1800) {
          prefs.touchComboGapMs = Math.round(parsed.touchComboGapMs);
        }
        if (parsed.scaleVersion === 4 && typeof parsed.scale === "number" && parsed.scale >= 0.5 && parsed.scale <= 1.5) {
          prefs.scale = Math.round(parsed.scale * 100) / 100;
        } else if (parsed.scaleVersion === 3 && typeof parsed.scale === "number" && parsed.scale >= 0.6 && parsed.scale <= 1.5) {
          // 无感迁移：原 150% -> 新 100%，保持屏幕实际视觉大小不变
          prefs.scale = Math.max(0.5, Math.min(1.5, Math.round((parsed.scale / 1.5) * 100) / 100));
          prefs.scaleVersion = 4;
          savePrefs();
        } else {
          prefs.scale = 1.0;
          prefs.scaleVersion = 4;
          savePrefs();
        }
      }
    }
  } catch (_e) {}
}

function savePrefs() {
  try {
    fs.mkdirSync(path.dirname(PREFS_PATH), { recursive: true });
    fs.writeFileSync(PREFS_PATH, JSON.stringify(prefs, null, 2), "utf8");
  } catch (_e) {}
}

function getAttachedUiScale() {
  const s = Math.max(0.5, Math.min(1.5, Number(prefs.scale) || 1.0));
  const raw = s <= 1.0 ? 0.84 + (s - 0.5) * 0.32 : 1.0 + (s - 1.0) * 0.24;
  return Math.round(raw * 1000) / 1000;
}

function applyWindowUiScale(win, baseW, baseH) {
  const uiScale = getAttachedUiScale();
  if (win && !win.isDestroyed() && win.webContents && !win.webContents.isLoading()) {
    try {
      if (Math.abs(win.webContents.getZoomFactor() - uiScale) > 0.005) {
        win.webContents.setZoomFactor(uiScale);
      }
    } catch (_e) {}
  }
  return {
    uiScale,
    width: Math.round(baseW * uiScale),
    height: Math.round(baseH * uiScale),
  };
}

function getCharScreenRect() {
  if (!mainWindow || mainWindow.isDestroyed()) return null;
  const win = mainWindow.getBounds();
  const baseX = Math.round(win.x + charLocalRect.left);
  const baseY = Math.round(win.y + charLocalRect.top);
  const w = Math.round(charLocalRect.width);
  const h = Math.round(charLocalRect.height);
  const headTop = typeof charLocalRect.headTop === "number" ? Math.round(win.y + charLocalRect.headTop) : baseY;
  const bandLeft = typeof charLocalRect.bandLeft === "number" ? Math.round(win.x + charLocalRect.bandLeft) : baseX;
  const bandRight = typeof charLocalRect.bandRight === "number" ? Math.round(win.x + charLocalRect.bandRight) : baseX + w;
  return {
    x: baseX,
    y: baseY,
    width: w,
    height: h,
    headTop,
    bandLeft,
    bandRight,
  };
}

function applyLockedBounds(x, y, width, height) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const w = Math.round(width);
  const h = Math.round(height);
  lockedSize = { width: w, height: h };
  mainWindow.setResizable(true);
  mainWindow.setMinimumSize(w, h);
  mainWindow.setMaximumSize(w, h);
  mainWindow.setBounds({ x: Math.round(x), y: Math.round(y), width: w, height: h }, false);
  mainWindow.setResizable(false);
  positionChatWindow();
  positionBubbleWindow();
}

function getTrayIcon() {
  const candidates = [
    path.resolve(__dirname, `../../packs/skins/${prefs.skinId}/tray.ico`),
    path.resolve(__dirname, `../../packs/skins/${prefs.skinId}/tray.png`),
    path.resolve(__dirname, "../../assets/icons/tray.ico"),
    path.resolve(__dirname, "../../assets/icons/tray.png"),
  ];
  for (const p of candidates) {
    if (fs.existsSync(p)) {
      const img = nativeImage.createFromPath(p);
      if (!img.isEmpty()) return img;
    }
  }
  const fallbackDataUrl =
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAYAAAAf8/9hAAAAIUlEQVR42mP8z8Dw/z8DLsD4nwE3GDUAXQCjBqAL0NAAAPQ8AwH4zJ8KAAAAAElFTkSuQmCC";
  return nativeImage.createFromDataURL(fallbackDataUrl);
}

function getBottomRightPosition(width, height) {
  const { workArea } = screen.getPrimaryDisplay();
  return {
    x: Math.round(workArea.x + workArea.width - width - 16),
    y: Math.round(workArea.y + workArea.height - height - 12),
  };
}

function clampPositionToDisplays(x, y, width, height) {
  const displays = screen.getAllDisplays();
  const target =
    displays.find((d) => {
      const wa = d.workArea;
      return x + width / 2 >= wa.x && x + width / 2 <= wa.x + wa.width && y + height / 2 >= wa.y && y + height / 2 <= wa.y + wa.height;
    }) || screen.getPrimaryDisplay();
  const wa = target.workArea;
  return {
    x: Math.max(wa.x - Math.round(width * 0.35), Math.min(Math.round(x), wa.x + wa.width - Math.round(width * 0.65))),
    y: Math.max(wa.y - 20, Math.min(Math.round(y), wa.y + wa.height - 60)),
  };
}

function createWindow() {
  loadPrefs();
  lockedSize = getDynamicCanvasSize(prefs.mode, prefs.scale);
  const pos = prefs.windowPos
    ? clampPositionToDisplays(prefs.windowPos.x, prefs.windowPos.y, lockedSize.width, lockedSize.height)
    : getBottomRightPosition(lockedSize.width, lockedSize.height);

  mainWindow = new BrowserWindow({
    width: lockedSize.width,
    height: lockedSize.height,
    minWidth: lockedSize.width,
    minHeight: lockedSize.height,
    maxWidth: lockedSize.width,
    maxHeight: lockedSize.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: prefs.alwaysOnTop,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });

  if (prefs.alwaysOnTop) {
    mainWindow.setAlwaysOnTop(true, "screen-saver", 0);
  }

  const logsDir = path.resolve(__dirname, "../../logs");
  fs.mkdirSync(logsDir, { recursive: true });
  const logFile = path.join(logsDir, "frontend.log");
  try {
    if (fs.existsSync(logFile) && fs.statSync(logFile).size > 2 * 1024 * 1024) {
      const backup = path.join(logsDir, "frontend.log.1");
      if (fs.existsSync(backup)) fs.unlinkSync(backup);
      fs.renameSync(logFile, backup);
    }
  } catch (_e) {}

  const writeFrontendLog = (level, message) => {
    try {
      const ts = new Date().toISOString().replace("T", " ").slice(0, 19);
      fs.appendFileSync(logFile, `${ts} [${level}] ${message}\n`, "utf8");
    } catch (_e) {}
  };
  writeFrontendLog("INFO", "=== HajimiPet 前端桌面悬浮窗启动 ===");
  process.on("uncaughtException", (err) => {
    writeFrontendLog("ERROR", `uncaughtException: ${err && err.stack ? err.stack : err}`);
  });
  process.on("unhandledRejection", (reason) => {
    writeFrontendLog("ERROR", `unhandledRejection: ${reason}`);
  });
  mainWindow.webContents.on("console-message", (_e, level, message, line, sourceId) => {
    const tag = level >= 3 ? "ERROR" : level === 2 ? "WARN" : "INFO";
    writeFrontendLog(tag, `[renderer] ${message} (${sourceId}:${line})`);
  });

  mainWindow.loadFile(path.join(__dirname, "index.html"));
  mainWindow.setIgnoreMouseEvents(true, { forward: true });

  mainWindow.on("blur", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("window-blurred");
    }
  });
  mainWindow.on("focus", () => {
    enforceOverlayZOrder({ includeMain: false });
  });

  mainWindow.on("closed", () => {
    mainWindow = null;
    if (chatWindow && !chatWindow.isDestroyed()) chatWindow.close();
    if (dockWindow && !dockWindow.isDestroyed()) dockWindow.close();
    if (bubbleWindow && !bubbleWindow.isDestroyed()) bubbleWindow.close();
    if (bgTasksWindow && !bgTasksWindow.isDestroyed()) bgTasksWindow.close();
    if (menuWindow && !menuWindow.isDestroyed()) menuWindow.close();
    if (monitorWindow && !monitorWindow.isDestroyed()) monitorWindow.close();
    if (promptsWindow && !promptsWindow.isDestroyed()) promptsWindow.close();
    if (studioWindow && !studioWindow.isDestroyed()) studioWindow.close();
    if (memoryWindow && !memoryWindow.isDestroyed()) memoryWindow.close();
    if (tasksWindow && !tasksWindow.isDestroyed()) tasksWindow.close();
    if (journalWindow && !journalWindow.isDestroyed()) journalWindow.close();
    if (imageViewerWindow && !imageViewerWindow.isDestroyed()) imageViewerWindow.close();
  });
}

function ensureBubbleWindow() {
  if (bubbleWindow && !bubbleWindow.isDestroyed()) return bubbleWindow;
  bubbleWindow = new BrowserWindow({
    width: BUBBLE_WIN_SIZE.width,
    height: BUBBLE_WIN_SIZE.height,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    focusable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  bubbleWindow.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 1);
  bubbleWindow.setIgnoreMouseEvents(true, { forward: true });
  bubbleWindow.loadFile(path.join(__dirname, "bubble.html"));
  bubbleWindow.webContents.on("did-finish-load", () => {
    bubbleWindow.webContents.send("settings-updated", { ...prefs });
  });
  bubbleWindow.on("closed", () => {
    bubbleWindow = null;
  });
  return bubbleWindow;
}

// 紧贴人物实际头顶正上方；靠近屏幕上边缘时自适应贴靠人物左侧/右侧，并随缩放同步调整比例
function positionBubbleWindow() {
  if (!bubbleWindow || bubbleWindow.isDestroyed() || !bubbleWindow.isVisible()) return;
  const charRect = getCharScreenRect();
  if (!charRect) return;

  const display = screen.getDisplayMatching(charRect);
  const wa = display.workArea;
  const scaled = applyWindowUiScale(bubbleWindow, BUBBLE_WIN_SIZE.width, BUBBLE_WIN_SIZE.height);
  const bw = scaled.width;
  const bh = scaled.height;
  const isChibi = prefs.mode === "chibi";
  const topAnchorY = typeof charRect.headTop === "number" ? charRect.headTop : charRect.y;

  let dock = "above";
  let x = Math.round(charRect.x + (charRect.width - bw) / 2);
  let y = Math.round(topAnchorY - bh + 2);

  if (y < wa.y + 4) {
    const spaceLeft = charRect.x - wa.x;
    const spaceRight = wa.x + wa.width - (charRect.x + charRect.width);
    // 头部比裙摆/双臂窄，贴侧停靠时向头侧轻收 12% 宽度，让漫画小尾巴自然指向哈基米耳边而不显得远离人物
    const hugOverlap = Math.round(charRect.width * (isChibi ? 0.06 : 0.12));
    const headCenterY = topAnchorY + charRect.height * (isChibi ? 0.26 : 0.13);

    if (spaceLeft >= spaceRight) {
      dock = "left";
      x = Math.round(charRect.x - bw + hugOverlap);
    } else {
      dock = "right";
      x = Math.round(charRect.x + charRect.width - hugOverlap);
    }
    y = Math.round(headCenterY - bh / 2);
  }

  x = Math.max(wa.x + 6, Math.min(x, wa.x + wa.width - bw - 6));
  y = Math.max(wa.y + 6, Math.min(y, wa.y + wa.height - bh - 6));
  bubbleWindow.setResizable(true);
  bubbleWindow.setBounds({ x, y, width: bw, height: bh }, false);
  bubbleWindow.setResizable(false);
  bubbleWindow.webContents.send("bubble-dock", dock);
  enforceOverlayZOrder({ includeMain: false });
  notifyMainBubbleState(true, dock);
}

function notifyMainBubbleState(visible, dock = "above") {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  if (!visible || !bubbleWindow || bubbleWindow.isDestroyed()) {
    mainWindow.webContents.send("bubble-visibility", { visible: false, dock: "", rect: null });
    return;
  }
  const mb = mainWindow.getBounds();
  const bb = bubbleWindow.getBounds();
  mainWindow.webContents.send("bubble-visibility", {
    visible: true,
    dock,
    rect: {
      left: bb.x - mb.x,
      top: bb.y - mb.y,
      right: bb.x - mb.x + bb.width,
      bottom: bb.y - mb.y + bb.height,
      width: bb.width,
      height: bb.height,
    },
  });
}

function hideBubbleImmediately() {
  clearTimeout(bubbleHideTimer);
  clearTimeout(bubbleFadeTimer);
  bubbleHovering = false;
  bubblePendingHideMs = 0;
  if (bubbleWindow && !bubbleWindow.isDestroyed()) {
    bubbleWindow.setIgnoreMouseEvents(true, { forward: true });
    bubbleWindow.webContents.send("bubble-update", { resetInteractive: true });
    if (bubbleWindow.isVisible()) {
      bubbleWindow.hide();
    }
  }
  notifyMainBubbleState(false);
}

function scheduleBubbleAutoHide(delayMs) {
  clearTimeout(bubbleHideTimer);
  clearTimeout(bubbleFadeTimer);
  bubblePendingHideMs = delayMs > 0 ? delayMs : 0;
  if (delayMs <= 0 || bubbleHovering) return;
  const win = bubbleWindow;
  if (!win || win.isDestroyed()) return;
  bubbleFadeTimer = setTimeout(() => {
    if (bubbleHovering) return;
    if (win && !win.isDestroyed()) {
      win.webContents.send("bubble-update", { fadeOut: true });
    }
    bubbleHideTimer = setTimeout(() => {
      if (bubbleHovering) return;
      hideBubbleImmediately();
    }, 280);
  }, delayMs);
}

function showBubbleInWindow(text, autoHideMs = 10000, options = {}) {
  const images = Array.isArray(options && options.images) ? options.images : [];
  const blocks = Array.isArray(options && options.blocks) ? options.blocks : [];
  const audios = blocks.filter((b) => b && b.type === "audio" && b.url);
  if (!String(text || "").trim() && images.length === 0 && audios.length === 0) {
    hideBubbleImmediately();
    return;
  }
  const win = ensureBubbleWindow();
  clearTimeout(bubbleHideTimer);
  clearTimeout(bubbleFadeTimer);

  const hasFullReply = Boolean(options && options.hasFullReply);
  const hasImages = images.length > 0;
  const hasAudios = audios.length > 0;
  const isLong = String(text || "").length > 120;
  // 短回复约 10 秒自动淡出，长回复/带图约 18 秒，语音条给 28 秒充足点击时间；悬停/滚动时暂停
  const effectiveHideMs =
    autoHideMs > 0
      ? (hasAudios
          ? Math.max(autoHideMs, 28000)
          : ((hasImages || isLong || hasFullReply) ? Math.max(autoHideMs, 18000) : Math.max(autoHideMs, 10000)))
      : 0;

  const sendAndShow = () => {
    if (!win || win.isDestroyed()) return;
    // 默认对透明留白区保持穿透并转发 mousemove，鼠标移到实际气泡壳上时由 bubble.html 精准解锁交互
    win.setIgnoreMouseEvents(true, { forward: true });
    win.webContents.send("bubble-update", {
      text: text || "",
      fadeOut: false,
      hasFullReply,
      images,
      audios,
      blocks,
      conversationId: (options && options.conversationId) || "",
      source: (options && options.source) || "",
    });
    if (!win.isVisible()) {
      win.showInactive();
    }
    positionBubbleWindow();
    scheduleBubbleAutoHide(effectiveHideMs);
  };

  if (win.webContents.isLoading()) {
    win.webContents.once("did-finish-load", sendAndShow);
  } else {
    sendAndShow();
  }
}

function ensureBgTasksWindow() {
  if (bgTasksWindow && !bgTasksWindow.isDestroyed()) return bgTasksWindow;
  bgTasksWindow = new BrowserWindow({
    width: BG_TASKS_WIN_SIZE.width,
    height: BG_TASKS_WIN_SIZE.height,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    focusable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  bgTasksWindow.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 1);
  bgTasksWindow.setIgnoreMouseEvents(true, { forward: true });
  bgTasksWindow.loadFile(path.join(__dirname, "bg-tasks.html"));
  bgTasksWindow.webContents.on("did-finish-load", () => {
    if (!bgTasksWindow || bgTasksWindow.isDestroyed()) return;
    bgTasksWindow.webContents.send("settings-updated", { ...prefs });
    bgTasksWindow.webContents.send("background-tasks-update", {
      tasks: currentBgTasks,
      side: currentBgTasksSide,
    });
  });
  bgTasksWindow.on("closed", () => {
    bgTasksWindow = null;
  });
  return bgTasksWindow;
}

function computeBgTasksBounds(charRect, wa, isChibi, uiScale = 1.0) {
  const bw = Math.round(BG_TASKS_WIN_SIZE.width * uiScale);
  const bh = Math.round(BG_TASKS_WIN_SIZE.height * uiScale);
  const gap = Math.round(9 * uiScale);
  const rightEdge = typeof charRect.bandRight === "number" ? charRect.bandRight : (charRect.x + charRect.width);
  const leftEdge = typeof charRect.bandLeft === "number" ? charRect.bandLeft : charRect.x;
  let side = "right";
  let x = Math.round(rightEdge + gap);
  if (x + bw > wa.x + wa.width - 6) {
    const leftX = Math.round(leftEdge - bw - gap);
    if (leftX >= wa.x + 4) {
      side = "left";
      x = leftX;
    } else {
      x = Math.max(wa.x + 4, wa.x + wa.width - bw - 6);
    }
  }
  let y = Math.round(charRect.y + charRect.height * (isChibi ? 0.34 : 0.28));
  y = Math.max(wa.y + 8, Math.min(y, wa.y + wa.height - bh - 8));
  return { x, y, width: bw, height: bh, side };
}

function positionBgTasksWindow() {
  if (!bgTasksWindow || bgTasksWindow.isDestroyed() || !bgTasksWindow.isVisible()) return;
  const charRect = getCharScreenRect();
  if (!charRect) return;
  const display = screen.getDisplayMatching(charRect);
  const wa = display.workArea;
  const scaled = applyWindowUiScale(bgTasksWindow, BG_TASKS_WIN_SIZE.width, BG_TASKS_WIN_SIZE.height);
  const b = computeBgTasksBounds(charRect, wa, prefs.mode === "chibi", scaled.uiScale);
  const prevSide = currentBgTasksSide;
  currentBgTasksSide = b.side;
  bgTasksWindow.setResizable(true);
  bgTasksWindow.setBounds({ x: b.x, y: b.y, width: b.width, height: b.height }, false);
  bgTasksWindow.setResizable(false);
  if (prevSide !== currentBgTasksSide) {
    bgTasksWindow.webContents.send("background-tasks-update", {
      tasks: currentBgTasks,
      side: currentBgTasksSide,
    });
  }
  enforceOverlayZOrder({ includeMain: false });
}

function updateBackgroundTasksOverlay(tasks) {
  currentBgTasks = Array.isArray(tasks) ? tasks : [];
  if (!currentBgTasks.length) {
    if (bgTasksWindow && !bgTasksWindow.isDestroyed()) {
      bgTasksWindow.setIgnoreMouseEvents(true, { forward: true });
      if (bgTasksWindow.isVisible()) bgTasksWindow.hide();
    }
    return;
  }
  const win = ensureBgTasksWindow();
  const pushAndShow = () => {
    if (!win || win.isDestroyed()) return;
    if (!win.isVisible()) {
      win.setIgnoreMouseEvents(true, { forward: true });
      win.showInactive();
    }
    positionBgTasksWindow();
    win.webContents.send("background-tasks-update", {
      tasks: currentBgTasks,
      side: currentBgTasksSide,
    });
  };
  if (win.webContents.isLoading()) {
    win.webContents.once("did-finish-load", pushAndShow);
  } else {
    pushAndShow();
  }
}

function openImageViewerWindow(payload) {
  const imgs = Array.isArray(payload && payload.images) ? payload.images : [];
  if (!imgs.length) return;
  const display = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  const wa = display.workArea;
  const vw = Math.min(1100, Math.max(640, Math.round(wa.width * 0.72)));
  const vh = Math.min(820, Math.max(500, Math.round(wa.height * 0.78)));
  const vx = Math.round(wa.x + (wa.width - vw) / 2);
  const vy = Math.round(wa.y + (wa.height - vh) / 2);

  if (!imageViewerWindow || imageViewerWindow.isDestroyed()) {
    imageViewerWindow = new BrowserWindow({
      width: vw,
      height: vh,
      x: vx,
      y: vy,
      transparent: true,
      backgroundColor: "#00000000",
      frame: false,
      alwaysOnTop: true,
      resizable: true,
      skipTaskbar: false,
      show: false,
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    imageViewerWindow.setAlwaysOnTop(true, "floating");
    imageViewerWindow.loadFile(path.join(__dirname, "image-viewer.html"));
    imageViewerWindow.on("closed", () => {
      imageViewerWindow = null;
    });
  } else {
    imageViewerWindow.setBounds({ x: vx, y: vy, width: vw, height: vh }, false);
  }

  const sendData = () => {
    if (!imageViewerWindow || imageViewerWindow.isDestroyed()) return;
    imageViewerWindow.webContents.send("image-viewer-data", {
      images: imgs,
      index: Number(payload.index || 0),
    });
    imageViewerWindow.show();
    imageViewerWindow.focus();
  };
  if (imageViewerWindow.webContents.isLoading()) {
    imageViewerWindow.webContents.once("did-finish-load", sendData);
  } else {
    sendData();
  }
}

function logFrontendEvent(tag, message) {
  try {
    const logPath = path.resolve(__dirname, "../../logs/frontend.log");
    fs.appendFileSync(logPath, `${new Date().toISOString()} [${tag}] ${message}\n`, "utf8");
  } catch (_err) {
    console.error(`[${tag}]`, message);
  }
}

function ensureChatWindow(forceRebuild = false) {
  if (forceRebuild && chatWindow && !chatWindow.isDestroyed()) {
    try {
      chatWindow.destroy();
    } catch (err) {
      logFrontendEvent("CHAT-REBUILD-ERR", String(err && err.message ? err.message : err));
    }
    chatWindow = null;
    chatWindowReady = false;
  }
  if (chatWindow && !chatWindow.isDestroyed()) return chatWindow;
  chatWindowReady = false;
  chatWindowCreatedAt = Date.now();
  chatWindow = new BrowserWindow({
    width: CHAT_WIN_SIZE.width,
    height: CHAT_WIN_SIZE.height,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  chatWindow.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 2);
  chatWindow.loadFile(path.join(__dirname, "chat.html"));
  chatWindow.on("focus", () => {
    // 聊天窗获焦时，若软键盘或右键菜单正在显示，立即将其托回最上层，防止软键盘被压到聊天窗后面
    if (softKeyboardWindow && !softKeyboardWindow.isDestroyed() && softKeyboardWindow.isVisible()) {
      softKeyboardWindow.setAlwaysOnTop(true, "screen-saver", 3);
      softKeyboardWindow.moveTop();
    }
    if (menuWindow && !menuWindow.isDestroyed() && menuWindow.isVisible()) {
      menuWindow.setAlwaysOnTop(true, "screen-saver", 4);
      menuWindow.moveTop();
    }
  });
  chatWindow.webContents.on("did-finish-load", () => {
    if (!chatWindow || chatWindow.isDestroyed()) return;
    chatWindow.webContents.send("ws-status", wsOnline);
    chatWindow.webContents.send("settings-updated", { ...prefs });
  });
  chatWindow.webContents.on("did-fail-load", (_e, code, desc) => {
    chatWindowReady = false;
    logFrontendEvent("CHAT-LOAD-FAIL", `code=${code} desc=${desc}`);
  });
  chatWindow.webContents.on("render-process-gone", (_e, details) => {
    chatWindowReady = false;
    logFrontendEvent("CHAT-RENDER-GONE", JSON.stringify(details || {}));
  });
  chatWindow.on("unresponsive", () => {
    chatWindowReady = false;
    logFrontendEvent("CHAT-UNRESPONSIVE", "chatWindow unresponsive, will auto-rebuild on next toggle");
  });
  chatWindow.webContents.on("console-message", (_e, level, msg, line, src) => {
    if (level >= 2) {
      logFrontendEvent(`CHAT-L${level}`, `${msg} (${src}:${line})`);
    }
  });
  chatWindow.on("closed", () => {
    chatWindow = null;
    chatWindowReady = false;
    chatWindowWantVisible = false;
  });
  return chatWindow;
}

function positionChatWindow() {
  if (!chatWindow || chatWindow.isDestroyed() || !chatWindow.isVisible()) return;
  const charRect = getCharScreenRect();
  if (!charRect) return;

  const display = screen.getDisplayMatching(charRect);
  const wa = display.workArea;
  const isPhone = prefs.chatMode === "phone";
  const extraH = Math.max(0, Math.min(300, Math.round(Number(chatExtraHeight) || 0)));
  const rawH = (isPhone ? CHAT_PHONE_H : (chatDrawerOpen ? CHAT_WIN_SIZE.height + CHAT_DRAWER_EXTRA_H : CHAT_WIN_SIZE.height)) + extraH;
  const scaled = applyWindowUiScale(chatWindow, CHAT_WIN_SIZE.width, rawH);
  const cw = scaled.width;
  const baseH = Math.round((CHAT_WIN_SIZE.height + extraH) * scaled.uiScale);
  const ch = scaled.height;
  const gap = Math.round(10 * scaled.uiScale);

  let x;
  let y;
  if (isPhone) {
    // 手机屏模式优先贴靠人物左侧或右侧，不遮挡桌宠本体
    const spaceLeft = charRect.x - wa.x;
    const spaceRight = wa.x + wa.width - (charRect.x + charRect.width);
    x = spaceLeft >= spaceRight
      ? Math.round(charRect.x - cw - gap)
      : Math.round(charRect.x + charRect.width + gap);
    y = Math.round(charRect.y + charRect.height - ch);
  } else {
    x = Math.round(charRect.x + (charRect.width - cw) / 2);
    let bottomY = Math.round(charRect.y + charRect.height + Math.round(6 * scaled.uiScale) + baseH);

    if (bottomY > wa.y + wa.height - 6) {
      const spaceLeft = charRect.x - wa.x;
      const spaceRight = wa.x + wa.width - (charRect.x + charRect.width);
      x = spaceLeft >= spaceRight ? Math.round(charRect.x - cw - gap) : Math.round(charRect.x + charRect.width + gap);
      bottomY = Math.round(charRect.y + charRect.height - 12);
    }
    y = bottomY - ch;
  }

  x = Math.max(wa.x + 8, Math.min(x, wa.x + wa.width - cw - 8));
  y = Math.max(wa.y + 8, Math.min(y, wa.y + wa.height - ch - 8));

  // Windows 下 resizable=false 会锁死 setBounds 高度变化，必须临时解锁再锁回
  chatWindow.setResizable(true);
  chatWindow.setMinimumSize(cw, ch);
  chatWindow.setMaximumSize(cw, ch);
  chatWindow.setBounds({ x, y, width: cw, height: ch }, false);
  chatWindow.setResizable(false);
  chatWindow.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 2);
  enforceOverlayZOrder({ includeMain: false });
}

function showChatWindowNow(win) {
  if (!win || win.isDestroyed()) return;
  win.show();
  positionChatWindow();
  win.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 2);
  win.focus();
  enforceOverlayZOrder({ includeMain: false });
  win.webContents.send("ws-status", wsOnline);
  win.webContents.send("settings-updated", { ...prefs });
  win.webContents.send("focus-chat-input");
}

function toggleChatWindow(forceState) {
  // 主进程单一状态源，同时校验窗口真实可见性，避免隐藏态下状态不同步导致点聊天按钮无反应
  const actuallyVisible = Boolean(chatWindow && !chatWindow.isDestroyed() && chatWindow.isVisible());
  const shouldShow = typeof forceState === "boolean" ? forceState : !(chatWindowWantVisible && actuallyVisible);
  chatWindowWantVisible = shouldShow;
  if (shouldShow) {
    chatDrawerOpen = false;
    const stuckUnready = Boolean(chatWindow && !chatWindow.isDestroyed() && !chatWindowReady && (Date.now() - chatWindowCreatedAt > 2500));
    const win = ensureChatWindow(stuckUnready);
    if (stuckUnready) {
      logFrontendEvent("CHAT-SELF-HEAL", "聊天窗未完成就绪握手，已自动重建");
    }
    showChatWindowNow(win);
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("chat-window-state", true);
    }
    if (dockWindow && !dockWindow.isDestroyed()) {
      dockLastPayload.chatOpen = true;
      dockWindow.webContents.send("action-dock-state", { chatOpen: true });
    }
  } else {
    chatDrawerOpen = false;
    if (chatWindow && !chatWindow.isDestroyed()) {
      chatWindow.hide();
    }
    if (softKeyboardWindow && !softKeyboardWindow.isDestroyed() && softKeyboardWindow.isVisible()) {
      softKeyboardWindow.hide();
      if (chatWindow && !chatWindow.isDestroyed()) {
        chatWindow.webContents.send("soft-keyboard-state", false);
      }
    }
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("chat-window-state", false);
    }
    if (dockWindow && !dockWindow.isDestroyed()) {
      dockLastPayload.chatOpen = false;
      dockWindow.webContents.send("action-dock-state", { chatOpen: false });
    }
  }
}

function ensureDockWindow() {
  if (dockWindow && !dockWindow.isDestroyed()) return dockWindow;
  dockWindow = new BrowserWindow({
    width: 190,
    height: 180,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    focusable: false,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  dockWindow.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 1);
  // 默认透明区穿透鼠标并转发 mousemove，仅在悬停具体图标/功能条时由 dock.html 解锁交互，绝不挡住桌宠立绘拖动
  dockWindow.setIgnoreMouseEvents(true, { forward: true });
  dockWindow.loadFile(path.join(__dirname, "dock.html"));
  dockWindow.webContents.on("did-finish-load", () => {
    if (!dockWindow || dockWindow.isDestroyed()) return;
    dockWindow.webContents.send("settings-updated", { ...prefs });
  });
  dockWindow.on("closed", () => {
    dockWindow = null;
    dockHovering = false;
    dockLastBounds = null;
  });
  return dockWindow;
}

let dockLastBounds = null;

function isCursorInsideDockZone(pad = 12) {
  if (!dockWindow || dockWindow.isDestroyed() || !dockWindow.isVisible()) return false;
  const b = dockLastBounds || dockWindow.getBounds();
  if (!b || b.width <= 0 || b.height <= 0) return false;
  const pt = screen.getCursorScreenPoint();
  return (
    pt.x >= b.x - pad &&
    pt.x <= b.x + b.width + pad &&
    pt.y >= b.y - pad &&
    pt.y <= b.y + b.height + pad
  );
}

function hideDockWindow(immediate = false) {
  clearTimeout(dockHideTimer);
  const doHide = () => {
    if (!immediate && (dockHovering || isCursorInsideDockZone(10))) {
      return;
    }
    if (dockWindow && !dockWindow.isDestroyed()) {
      dockWindow.setIgnoreMouseEvents(true, { forward: true });
      dockWindow.webContents.send("action-dock-state", { visible: false, resetInteractive: true });
      if (dockWindow.isVisible()) {
        dockWindow.hide();
      }
    }
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("dock-visibility-changed", false);
    }
  };
  if (immediate) {
    dockHovering = false;
    doHide();
  } else {
    dockHideTimer = setTimeout(doHide, 340);
  }
}

function syncActionDockFromMain(payload) {
  if (!payload || !mainWindow || mainWindow.isDestroyed()) return;
  if (Array.isArray(payload.buttons) && payload.buttons.length > 0) {
    dockLastPayload.buttons = payload.buttons;
  }
  if (typeof payload.scale === "number" && Number.isFinite(payload.scale)) {
    dockLastPayload.scale = payload.scale;
  }
  if (typeof payload.chatOpen === "boolean") {
    dockLastPayload.chatOpen = payload.chatOpen;
  }
  if (payload.visible === false) {
    hideDockWindow(Boolean(payload.immediate));
    return;
  }
  // 正在拖拽桌宠立绘时，绝不弹出或重排悬停图标窗，避免打断拖拽
  if (dragOrigin) return;

  const win = ensureDockWindow();
  const pts = dockLastPayload.buttons;
  if (!Array.isArray(pts) || pts.length === 0) return;

  const mb = mainWindow.getBounds();
  const display = screen.getDisplayMatching(mb);
  const wa = display.workArea;
  const s = dockLastPayload.scale || 1;
  const showVoice = Boolean(prefs.showVoiceDockIcon);

  const effectivePts = pts.slice();
  if (showVoice && effectivePts.length > 0 && !effectivePts.some((p) => p.id === "voice")) {
    const last = effectivePts[effectivePts.length - 1];
    const prev = effectivePts.length >= 2 ? effectivePts[effectivePts.length - 2] : null;
    const stepY = prev ? Math.max(46 * s, Math.min(64 * s, Math.abs(last.y - prev.y) + 4 * s)) : 50 * s;
    effectivePts.push({
      id: "voice",
      x: last.x + Math.round(2 * s),
      y: last.y + stepY,
    });
  }

  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  let voiceScreenY = -Infinity;
  const screenPts = effectivePts.map((p) => {
    const sx = mb.x + p.x;
    const sy = mb.y + p.y;
    if (sx < minX) minX = sx;
    if (sy < minY) minY = sy;
    if (sx > maxX) maxX = sx;
    if (sy > maxY) maxY = sy;
    if (p.id === "voice") voiceScreenY = sy;
    return { id: p.id, sx, sy };
  });

  // 默认提示标签向外（右侧）展开，大幅收窄左侧留白，彻底避开桌宠头/脸/上半身；靠近屏幕右缘时自动翻向左展开
  const tipRoom = Math.round(176 * s);
  const baseSidePad = Math.round(30 * s);
  const nearRightEdge = maxX + tipRoom > wa.x + wa.width - 4;
  const tipSide = nearRightEdge ? "left" : "right";
  const padLeft = tipSide === "left" ? Math.round(184 * s) : Math.max(baseSidePad, Math.round((showVoice ? 44 : 30) * s));
  const padRight = tipSide === "right" ? Math.max(Math.round(184 * s), Math.round((showVoice ? 52 : 34) * s)) : Math.round((showVoice ? 46 : 30) * s);

  // 第 4 个语音图标快捷菜单：默认向下展开；靠近屏幕底部任务栏时自动改为向上展开防遮挡
  const voiceMenuNeed = Math.round(150 * s);
  const voiceMenuDir = showVoice && voiceScreenY > -Infinity && (voiceScreenY + voiceMenuNeed > wa.y + wa.height - 6) ? "up" : "down";
  const upExtra = voiceMenuDir === "up" && voiceScreenY > -Infinity ? Math.max(0, Math.round(152 * s - (voiceScreenY - minY))) : 0;
  const padTop = Math.round(32 * s) + upExtra;
  const padBottom = Math.round((showVoice && voiceMenuDir === "down" ? 156 : 34) * s);

  const rawWinW = Math.max(110, Math.round(maxX - minX + padLeft + padRight));
  const rawWinH = Math.max(96, Math.round(maxY - minY + padTop + padBottom));
  const winW = Math.min(rawWinW, wa.width - 4);
  const winH = Math.min(rawWinH, wa.height - 4);
  const winX = Math.max(wa.x + 2, Math.min(Math.round(minX - padLeft), wa.x + wa.width - winW - 2));
  const winY = Math.max(wa.y + 2, Math.min(Math.round(minY - padTop), wa.y + wa.height - winH - 2));

  const boundsChanged =
    !dockLastBounds ||
    dockLastBounds.x !== winX ||
    dockLastBounds.y !== winY ||
    dockLastBounds.width !== winW ||
    dockLastBounds.height !== winH;

  if (boundsChanged) {
    win.setResizable(true);
    win.setMinimumSize(winW, winH);
    win.setMaximumSize(winW, winH);
    win.setBounds({ x: winX, y: winY, width: winW, height: winH }, false);
    win.setResizable(false);
    dockLastBounds = { x: winX, y: winY, width: winW, height: winH };
  }

  const localBtns = screenPts.map((p) => ({
    id: p.id,
    x: p.sx - winX,
    y: p.sy - winY,
  }));

  if (payload.visible === true) {
    clearTimeout(dockHideTimer);
    if (!win.isVisible()) {
      win.setIgnoreMouseEvents(true, { forward: true });
      win.setAlwaysOnTop(prefs.alwaysOnTop, prefs.alwaysOnTop ? "screen-saver" : "normal", 1);
      win.showInactive();
      enforceOverlayZOrder({ includeMain: false });
    }
  }

  win.webContents.send("action-dock-state", {
    buttons: localBtns,
    scale: s,
    chatOpen: chatWindowWantVisible,
    showVoiceDockIcon: showVoice,
    tipSide,
    voiceMenuDir,
    visible: payload.visible === true ? true : win.isVisible(),
  });
}

function ensureMenuWindow() {
  if (menuWindow && !menuWindow.isDestroyed()) return menuWindow;
  menuWindow = new BrowserWindow({
    width: MENU_WIN_SIZE.width,
    height: MENU_WIN_SIZE.height,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  menuWindow.setAlwaysOnTop(true, "screen-saver", 4);
  menuWindow.loadFile(path.join(__dirname, "tray-menu.html"));
  menuWindow.on("blur", () => {
    if (menuWindow && !menuWindow.isDestroyed()) {
      menuWindow.hide();
    }
  });
  menuWindow.on("closed", () => {
    menuWindow = null;
  });
  return menuWindow;
}

async function fetchBrainStatusSafe() {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 1500);
    const resp = await fetch(`${BACKEND_HTTP}/api/brain/status`, { signal: controller.signal });
    clearTimeout(timer);
    if (resp.ok) return await resp.json();
  } catch (_e) {}
  return null;
}

function openSettingsMenuAtCursor(preferAbove = false) {
  const win = ensureMenuWindow();
  const cursor = screen.getCursorScreenPoint();
  const display = screen.getDisplayNearestPoint(cursor);
  const wa = display.workArea;
  const scaled = applyWindowUiScale(win, MENU_WIN_SIZE.width, MENU_WIN_SIZE.height);
  const mw = scaled.width;
  const mh = Math.min(scaled.height, Math.max(460, wa.height - 16));

  let x = preferAbove ? Math.round(cursor.x - mw / 2) : Math.round(cursor.x + 12);
  let y = preferAbove ? Math.round(cursor.y - mh - 8) : Math.round(cursor.y - 40);

  if (x + mw > wa.x + wa.width - 8) x = Math.round(cursor.x - mw - 12);
  if (x < wa.x + 8) x = wa.x + 8;
  if (y + mh > wa.y + wa.height - 8) y = Math.round(wa.y + wa.height - mh - 8);
  if (y < wa.y + 8) y = wa.y + 8;

  win.setBounds({ x, y, width: mw, height: mh }, false);
  const payload = { ...prefs, skins: availableSkins, modelExpressions, agyOnline: true };
  const showNow = () => {
    win.webContents.send("tray-menu-state", payload);
    win.show();
    win.focus();
    fetchBrainStatusSafe().then((st) => {
      if (st && win && !win.isDestroyed()) {
        win.webContents.send("tray-menu-state", {
          ...payload,
          agyOnline: Boolean(st.online),
          agyTaskNotify: st.agy_task_notify !== false,
          activeCharacterName: st.active_character_name || "哈基米",
          activePersonaName: st.active_persona_name || "哈基米",
          personaOverridden: Boolean(st.persona_overridden),
        });
      }
    });
  };
  if (win.webContents.isLoading()) {
    win.webContents.once("did-finish-load", showNow);
  } else {
    showNow();
  }
}

function ensureMonitorWindow() {
  if (monitorWindow && !monitorWindow.isDestroyed()) return monitorWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - MONITOR_WIN_SIZE.width - 28);
  const defaultY = Math.round(workArea.y + 36);
  const hasSavedPos =
    prefs.monitor && typeof prefs.monitor.x === "number" && typeof prefs.monitor.y === "number";
  const pos = hasSavedPos
    ? clampPositionToDisplays(prefs.monitor.x, prefs.monitor.y, MONITOR_WIN_SIZE.width, MONITOR_WIN_SIZE.height)
    : { x: defaultX, y: defaultY };

  monitorPinned = prefs.monitor ? Boolean(prefs.monitor.pinned) : true;
  monitorWindow = new BrowserWindow({
    width: MONITOR_WIN_SIZE.width,
    height: MONITOR_WIN_SIZE.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: monitorPinned,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (monitorPinned) {
    monitorWindow.setAlwaysOnTop(true, "floating");
  }
  monitorWindow.loadFile(path.join(__dirname, "monitor.html"));
  monitorWindow.webContents.on("did-finish-load", () => {
    monitorWindow.webContents.send("settings-updated", { ...prefs });
  });
  let monitorMoveTimer = null;
  monitorWindow.on("moved", () => {
    if (!monitorWindow || monitorWindow.isDestroyed()) return;
    clearTimeout(monitorMoveTimer);
    monitorMoveTimer = setTimeout(() => {
      if (!monitorWindow || monitorWindow.isDestroyed()) return;
      const b = monitorWindow.getBounds();
      prefs.monitor = { ...(prefs.monitor || {}), x: b.x, y: b.y };
      savePrefs();
    }, 180);
  });
  monitorWindow.on("closed", () => {
    monitorWindow = null;
  });
  return monitorWindow;
}

function toggleMonitorWindow(forceState, initialTab) {
  const win = ensureMonitorWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    if (initialTab) {
      prefs.monitor = { ...(prefs.monitor || {}), activeTab: initialTab };
      savePrefs();
    }
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("monitor-state", {
        visible: true,
        pinned: monitorPinned,
        activeTab: initialTab || (prefs.monitor && prefs.monitor.activeTab) || "context",
        capIdx: (prefs.monitor && prefs.monitor.capIdx) || 0,
        historyScroll: (prefs.monitor && prefs.monitor.historyScroll) || {},
      });
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) {
      win.webContents.once("did-finish-load", showNow);
    } else {
      showNow();
    }
  } else {
    if (!win.isDestroyed()) {
      win.webContents.send("monitor-state", { visible: false, pinned: monitorPinned });
      win.hide();
    }
  }
}

const DEFAULT_QUICK_PROMPTS = [
  {
    id: "qp_default_1",
    title: "动手前防跑偏",
    tag: "协作",
    content: "动手前先别急着执行！用大白话复述你认为我要干嘛、解决什么问题，我确认了再做。",
  },
  {
    id: "qp_default_2",
    title: "外行借专家脑",
    tag: "协作",
    content: "我缺乏描述这件事的专业词汇，请列出该领域顶级专家会用的术语和关键动作，再帮我重写需求。",
  },
  {
    id: "qp_default_3",
    title: "脑乱反向采访",
    tag: "协作",
    content: "我还有哪些关键信息或隐性标准没交代清楚？请每次只问我 1 个问题，问透再动手。",
  },
  {
    id: "qp_default_4",
    title: "提炼大白话要点",
    tag: "效率",
    content: "请用大白话提炼下面内容的 3 个核心要点，每条不超过两句话：",
  },
];

function loadQuickPrompts() {
  try {
    if (fs.existsSync(PROMPTS_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(PROMPTS_PATH, "utf8"));
      if (Array.isArray(parsed)) return parsed;
    }
  } catch (_e) {}
  saveQuickPrompts(DEFAULT_QUICK_PROMPTS);
  return [...DEFAULT_QUICK_PROMPTS];
}

function saveQuickPrompts(list) {
  try {
    fs.mkdirSync(path.dirname(PROMPTS_PATH), { recursive: true });
    fs.writeFileSync(PROMPTS_PATH, JSON.stringify(Array.isArray(list) ? list : [], null, 2), "utf8");
  } catch (_e) {}
}

function ensurePromptsWindow() {
  if (promptsWindow && !promptsWindow.isDestroyed()) return promptsWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - PROMPTS_WIN_SIZE.width - 48);
  const defaultY = Math.round(workArea.y + 64);
  const hasSavedPos =
    prefs.prompts && typeof prefs.prompts.x === "number" && typeof prefs.prompts.y === "number";
  const pos = hasSavedPos
    ? clampPositionToDisplays(prefs.prompts.x, prefs.prompts.y, PROMPTS_WIN_SIZE.width, PROMPTS_WIN_SIZE.height)
    : { x: defaultX, y: defaultY };

  promptsPinned = prefs.prompts ? Boolean(prefs.prompts.pinned) : true;
  promptsWindow = new BrowserWindow({
    width: PROMPTS_WIN_SIZE.width,
    height: PROMPTS_WIN_SIZE.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: promptsPinned,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (promptsPinned) {
    promptsWindow.setAlwaysOnTop(true, "floating");
  }
  promptsWindow.loadFile(path.join(__dirname, "prompts.html"));
  promptsWindow.webContents.on("did-finish-load", () => {
    promptsWindow.webContents.send("settings-updated", { ...prefs });
  });
  let promptsMoveTimer = null;
  promptsWindow.on("moved", () => {
    if (!promptsWindow || promptsWindow.isDestroyed()) return;
    clearTimeout(promptsMoveTimer);
    promptsMoveTimer = setTimeout(() => {
      if (!promptsWindow || promptsWindow.isDestroyed()) return;
      const b = promptsWindow.getBounds();
      prefs.prompts = { ...(prefs.prompts || {}), x: b.x, y: b.y };
      savePrefs();
    }, 180);
  });
  promptsWindow.on("closed", () => {
    promptsWindow = null;
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("prompts-window-state", false);
    }
  });
  return promptsWindow;
}

function togglePromptsWindow(forceState) {
  const win = ensurePromptsWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("prompts-state", { visible: true, pinned: promptsPinned });
      win.show();
      win.focus();
      if (mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send("prompts-window-state", true);
      }
    };
    if (win.webContents.isLoading()) {
      win.webContents.once("did-finish-load", showNow);
    } else {
      showNow();
    }
  } else {
    if (!win.isDestroyed()) {
      win.webContents.send("prompts-state", { visible: false, pinned: promptsPinned });
      win.hide();
    }
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("prompts-window-state", false);
    }
  }
}

function ensureStudioWindow() {
  if (studioWindow && !studioWindow.isDestroyed()) return studioWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - STUDIO_WIN_SIZE.width - 72);
  const defaultY = Math.round(workArea.y + 52);
  const hasSavedPos =
    prefs.studio && typeof prefs.studio.x === "number" && typeof prefs.studio.y === "number";
  const pos = hasSavedPos
    ? clampPositionToDisplays(prefs.studio.x, prefs.studio.y, STUDIO_WIN_SIZE.width, STUDIO_WIN_SIZE.height)
    : { x: defaultX, y: defaultY };

  studioPinned = prefs.studio ? Boolean(prefs.studio.pinned) : true;
  const winW = Math.max(
    640,
    Math.min(
      workArea.width - 40,
      prefs.studio && typeof prefs.studio.width === "number" ? prefs.studio.width : STUDIO_WIN_SIZE.width
    )
  );
  const winH = Math.max(
    540,
    Math.min(
      workArea.height - 40,
      prefs.studio && typeof prefs.studio.height === "number" ? prefs.studio.height : STUDIO_WIN_SIZE.height
    )
  );
  const centeredPos = hasSavedPos
    ? clampPositionToDisplays(prefs.studio.x, prefs.studio.y, winW, winH)
    : {
        x: Math.round(workArea.x + (workArea.width - winW) / 2),
        y: Math.round(workArea.y + (workArea.height - winH) / 2),
      };

  studioWindow = new BrowserWindow({
    width: winW,
    height: winH,
    minWidth: 640,
    minHeight: 540,
    x: centeredPos.x,
    y: centeredPos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: studioPinned,
    hasShadow: false,
    resizable: true,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (studioPinned) {
    studioWindow.setAlwaysOnTop(true, "floating");
  }
  studioWindow.loadFile(path.join(__dirname, "studio.html"));
  studioWindow.webContents.on("did-finish-load", () => {
    studioWindow.webContents.send("settings-updated", { ...prefs });
  });
  let studioBoundsTimer = null;
  const persistStudioBounds = () => {
    if (!studioWindow || studioWindow.isDestroyed()) return;
    clearTimeout(studioBoundsTimer);
    studioBoundsTimer = setTimeout(() => {
      if (!studioWindow || studioWindow.isDestroyed()) return;
      const b = studioWindow.getBounds();
      prefs.studio = { ...(prefs.studio || {}), x: b.x, y: b.y, width: b.width, height: b.height };
      savePrefs();
    }, 180);
  };
  studioWindow.on("moved", persistStudioBounds);
  studioWindow.on("resized", persistStudioBounds);
  studioWindow.on("closed", () => {
    studioWindow = null;
  });
  return studioWindow;
}

function toggleStudioWindow(forceState) {
  const win = ensureStudioWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("studio-state", { visible: true, pinned: studioPinned });
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) {
      win.webContents.once("did-finish-load", showNow);
    } else {
      showNow();
    }
  } else {
    if (!win.isDestroyed()) {
      win.webContents.send("studio-state", { visible: false, pinned: studioPinned });
      win.hide();
    }
  }
}

function ensureMemoryWindow() {
  if (memoryWindow && !memoryWindow.isDestroyed()) return memoryWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - MEMORY_WIN_SIZE.width - 96);
  const defaultY = Math.round(workArea.y + 72);
  const hasSavedPos =
    prefs.memory && typeof prefs.memory.x === "number" && typeof prefs.memory.y === "number";
  const pos = hasSavedPos
    ? clampPositionToDisplays(prefs.memory.x, prefs.memory.y, MEMORY_WIN_SIZE.width, MEMORY_WIN_SIZE.height)
    : { x: defaultX, y: defaultY };

  memoryPinned = prefs.memory ? Boolean(prefs.memory.pinned) : true;
  memoryWindow = new BrowserWindow({
    width: MEMORY_WIN_SIZE.width,
    height: MEMORY_WIN_SIZE.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: memoryPinned,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (memoryPinned) {
    memoryWindow.setAlwaysOnTop(true, "floating");
  }
  memoryWindow.loadFile(path.join(__dirname, "memory.html"));
  memoryWindow.webContents.on("did-finish-load", () => {
    memoryWindow.webContents.send("settings-updated", { ...prefs });
  });
  let memoryMoveTimer = null;
  memoryWindow.on("moved", () => {
    if (!memoryWindow || memoryWindow.isDestroyed()) return;
    clearTimeout(memoryMoveTimer);
    memoryMoveTimer = setTimeout(() => {
      if (!memoryWindow || memoryWindow.isDestroyed()) return;
      const b = memoryWindow.getBounds();
      prefs.memory = { ...(prefs.memory || {}), x: b.x, y: b.y };
      savePrefs();
    }, 180);
  });
  memoryWindow.on("closed", () => {
    memoryWindow = null;
  });
  return memoryWindow;
}

function toggleMemoryWindow(forceState) {
  const win = ensureMemoryWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("memory-state", { visible: true, pinned: memoryPinned });
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) {
      win.webContents.once("did-finish-load", showNow);
    } else {
      showNow();
    }
  } else {
    if (!win.isDestroyed()) {
      win.webContents.send("memory-state", { visible: false, pinned: memoryPinned });
      win.hide();
    }
  }
}

function ensureTasksWindow() {
  if (tasksWindow && !tasksWindow.isDestroyed()) return tasksWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - TASKS_WIN_SIZE.width - 120);
  const defaultY = Math.round(workArea.y + 84);
  const hasSavedPos = prefs.tasks && typeof prefs.tasks.x === "number" && typeof prefs.tasks.y === "number";
  const pos = hasSavedPos ? clampToWorkArea(prefs.tasks.x, prefs.tasks.y, TASKS_WIN_SIZE.width, TASKS_WIN_SIZE.height) : { x: defaultX, y: defaultY };
  tasksPinned = prefs.tasks ? Boolean(prefs.tasks.pinned) : true;
  tasksWindow = new BrowserWindow({
    width: TASKS_WIN_SIZE.width,
    height: TASKS_WIN_SIZE.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (tasksPinned) tasksWindow.setAlwaysOnTop(true, "floating");
  tasksWindow.loadFile(path.join(__dirname, "tasks.html"));
  tasksWindow.webContents.on("did-finish-load", () => {
    tasksWindow.webContents.send("settings-updated", { ...prefs });
  });
  let tasksMoveTimer = null;
  tasksWindow.on("moved", () => {
    if (!tasksWindow || tasksWindow.isDestroyed()) return;
    clearTimeout(tasksMoveTimer);
    tasksMoveTimer = setTimeout(() => {
      if (!tasksWindow || tasksWindow.isDestroyed()) return;
      const b = tasksWindow.getBounds();
      prefs.tasks = { ...(prefs.tasks || {}), x: b.x, y: b.y };
      savePrefs();
    }, 180);
  });
  tasksWindow.on("closed", () => { tasksWindow = null; });
  return tasksWindow;
}

function toggleTasksWindow(forceState) {
  const win = ensureTasksWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("tasks-state", { visible: true, pinned: tasksPinned });
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) win.webContents.once("did-finish-load", showNow);
    else showNow();
  } else if (!win.isDestroyed()) {
    win.webContents.send("tasks-state", { visible: false, pinned: tasksPinned });
    win.hide();
  }
}

function ensureJournalWindow() {
  if (journalWindow && !journalWindow.isDestroyed()) return journalWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const defaultX = Math.round(workArea.x + workArea.width - JOURNAL_WIN_SIZE.width - 80);
  const defaultY = Math.round(workArea.y + 64);
  const hasSavedPos = prefs.journal && typeof prefs.journal.x === "number" && typeof prefs.journal.y === "number";
  const pos = hasSavedPos ? clampToWorkArea(prefs.journal.x, prefs.journal.y, JOURNAL_WIN_SIZE.width, JOURNAL_WIN_SIZE.height) : { x: defaultX, y: defaultY };
  journalPinned = prefs.journal ? Boolean(prefs.journal.pinned) : true;
  journalWindow = new BrowserWindow({
    width: JOURNAL_WIN_SIZE.width,
    height: JOURNAL_WIN_SIZE.height,
    x: pos.x,
    y: pos.y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    resizable: false,
    skipTaskbar: true,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  if (journalPinned) journalWindow.setAlwaysOnTop(true, "floating");
  journalWindow.loadFile(path.join(__dirname, "journal.html"));
  journalWindow.webContents.on("did-finish-load", () => {
    journalWindow.webContents.send("settings-updated", { ...prefs });
  });
  let journalMoveTimer = null;
  journalWindow.on("moved", () => {
    if (!journalWindow || journalWindow.isDestroyed()) return;
    clearTimeout(journalMoveTimer);
    journalMoveTimer = setTimeout(() => {
      if (!journalWindow || journalWindow.isDestroyed()) return;
      const b = journalWindow.getBounds();
      prefs.journal = { ...(prefs.journal || {}), x: b.x, y: b.y };
      savePrefs();
    }, 180);
  });
  journalWindow.on("closed", () => { journalWindow = null; });
  return journalWindow;
}

function toggleJournalWindow(forceState, initialTab) {
  const win = ensureJournalWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      win.webContents.send("journal-state", {
        visible: true,
        pinned: journalPinned,
        initialTab: initialTab || "",
      });
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) win.webContents.once("did-finish-load", showNow);
    else showNow();
  } else if (!win.isDestroyed()) {
    win.webContents.send("journal-state", { visible: false, pinned: journalPinned });
    win.hide();
  }
}

function broadcastSettings() {
  const snap = { ...prefs, skins: availableSkins, modelExpressions };
  [
    mainWindow,
    menuWindow,
    bubbleWindow,
    bgTasksWindow,
    chatWindow,
    softKeyboardWindow,
    inputSettingsWindow,
    monitorWindow,
    promptsWindow,
    studioWindow,
    memoryWindow,
    tasksWindow,
    journalWindow,
  ].forEach((w) => {
    if (w && !w.isDestroyed()) {
      w.webContents.send("settings-updated", snap);
    }
  });
}

function switchMode(newMode) {
  if (!MODES[newMode] || !mainWindow || mainWindow.isDestroyed()) return;
  const oldBounds = mainWindow.getBounds();
  prefs.mode = newMode;
  savePrefs();

  const nextCfg = MODES[prefs.mode];
  const nextX = oldBounds.x + Math.round((oldBounds.width - nextCfg.canvasW) / 2);
  const nextY = oldBounds.y + (oldBounds.height - nextCfg.canvasH);
  applyLockedBounds(nextX, nextY, nextCfg.canvasW, nextCfg.canvasH);
  prefs.windowPos = { x: Math.round(nextX), y: Math.round(nextY) };
  savePrefs();

  mainWindow.webContents.send("mode-changed", prefs.mode);
  broadcastSettings();
}

function setScale(newScale, persist = true) {
  const clamped = Math.max(0.5, Math.min(1.5, Math.round(Number(newScale) * 100) / 100));
  if (Number.isNaN(clamped)) return;
  prefs.scale = clamped;
  if (mainWindow && !mainWindow.isDestroyed()) {
    const nextSize = getDynamicCanvasSize(prefs.mode, clamped);
    if (nextSize.width !== lockedSize.width || nextSize.height !== lockedSize.height) {
      const oldBounds = mainWindow.getBounds();
      // 以底部中心为锚点动态扩容画布，拖滑条时人物脚底稳稳踩在原位不乱跳
      const nextX = oldBounds.x + Math.round((oldBounds.width - nextSize.width) / 2);
      const nextY = oldBounds.y + (oldBounds.height - nextSize.height);
      const pos = clampPositionToDisplays(nextX, nextY, nextSize.width, nextSize.height);
      applyLockedBounds(pos.x, pos.y, nextSize.width, nextSize.height);
      prefs.windowPos = { x: pos.x, y: pos.y };
    }
  }
  if (persist) savePrefs();
  broadcastSettings();
  positionBubbleWindow();
  positionBgTasksWindow();
  positionChatWindow();
}

function setGazeMode(mode) {
  if (!["smart", "follow", "free"].includes(mode)) return;
  prefs.gazeMode = mode;
  savePrefs();
  broadcastSettings();
}

function setIdleExprMode(mode) {
  if (!["off", "calm", "lively"].includes(mode)) return;
  prefs.idleExprMode = mode;
  savePrefs();
  broadcastSettings();
}

function setTouchNotifyAI(flag) {
  prefs.touchNotifyAI = Boolean(flag);
  savePrefs();
  broadcastSettings();
}

function setVoiceDockIcon(flag) {
  prefs.showVoiceDockIcon = Boolean(flag);
  savePrefs();
  broadcastSettings();
  if (dockWindow && !dockWindow.isDestroyed() && dockWindow.isVisible()) {
    syncActionDockFromMain({ visible: true });
  }
}

function setTouchComboGapMs(ms) {
  const v = Math.max(500, Math.min(1800, Math.round(Number(ms) || 1000)));
  prefs.touchComboGapMs = v;
  savePrefs();
  broadcastSettings();
}

// 统一四层窗口秩序管家（绝不抢焦点，彻底杜绝立绘置顶掉线与软键盘被聊天窗压盖）
// 1 层：mainWindow（立绘基底）
// 2 层：bubbleWindow / bgTasksWindow / dockWindow（贴身伴随层，永远高于立绘）
// 3 层：chatWindow（主动聊天窗）
// 4 层：softKeyboardWindow（星光软键盘，永远高于聊天窗）
// 5 层：menuWindow（临时右键菜单，最高）
function enforceOverlayZOrder(opts = {}) {
  const includeMain = opts.includeMain !== false;
  const top = Boolean(prefs.alwaysOnTop);
  const level = top ? "screen-saver" : "normal";

  if (includeMain && mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setAlwaysOnTop(top, level, 0);
  }
  const layer2 = [bubbleWindow, bgTasksWindow, dockWindow];
  for (const w of layer2) {
    if (w && !w.isDestroyed() && w.isVisible()) {
      w.setAlwaysOnTop(top, level, 1);
      w.moveTop();
    }
  }
  if (chatWindow && !chatWindow.isDestroyed() && chatWindow.isVisible()) {
    chatWindow.setAlwaysOnTop(top, level, 2);
    chatWindow.moveTop();
  }
  if (softKeyboardWindow && !softKeyboardWindow.isDestroyed() && softKeyboardWindow.isVisible()) {
    softKeyboardWindow.setAlwaysOnTop(true, "screen-saver", 3);
    softKeyboardWindow.moveTop();
  }
  if (menuWindow && !menuWindow.isDestroyed() && menuWindow.isVisible()) {
    menuWindow.setAlwaysOnTop(true, "screen-saver", 4);
    menuWindow.moveTop();
  }
}

function setAlwaysOnTop(flag) {
  prefs.alwaysOnTop = Boolean(flag);
  savePrefs();
  const top = prefs.alwaysOnTop;
  const level = top ? "screen-saver" : "normal";
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setAlwaysOnTop(top, level, 0);
  }
  if (bubbleWindow && !bubbleWindow.isDestroyed()) {
    bubbleWindow.setAlwaysOnTop(top, level, 1);
  }
  if (bgTasksWindow && !bgTasksWindow.isDestroyed()) {
    bgTasksWindow.setAlwaysOnTop(top, level, 1);
  }
  if (dockWindow && !dockWindow.isDestroyed()) {
    dockWindow.setAlwaysOnTop(top, level, 1);
  }
  if (chatWindow && !chatWindow.isDestroyed()) {
    chatWindow.setAlwaysOnTop(top, level, 2);
  }
  enforceOverlayZOrder({ includeMain: true });
  broadcastSettings();
}

function extractCleanFontUrl(raw) {
  if (!raw || typeof raw !== "string") return "";
  const s = raw.trim();
  const importMatch = s.match(/url\(\s*['"]?([^'")\s]+)['"]?\s*\)/i);
  if (importMatch) return importMatch[1];
  const hrefMatch = s.match(/href\s*=\s*['"]([^'"]+)['"]/i);
  if (hrefMatch) return hrefMatch[1];
  return s.replace(/^['"]|['";]+$/g, "").trim();
}

function setFont(fontPatch) {
  if (!fontPatch || typeof fontPatch !== "object") return;
  const savedFonts = Array.isArray(fontPatch.savedFonts)
    ? fontPatch.savedFonts
    : Array.isArray(prefs.font.savedFonts)
      ? prefs.font.savedFonts
      : [];
  const activeId = fontPatch.activeId || prefs.font.activeId || "yozai";
  const sharpness =
    typeof fontPatch.sharpness === "number" && Number.isFinite(fontPatch.sharpness)
      ? Math.max(0, Math.min(100, Math.round(fontPatch.sharpness)))
      : typeof prefs.font.sharpness === "number"
        ? prefs.font.sharpness
        : 45;
  prefs.font = { activeId, savedFonts, sharpness };
  savePrefs();
  broadcastSettings();
}

function switchSkin(skinId) {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  prefs.skinId = skinId;
  savePrefs();
  if (tray) tray.setImage(getTrayIcon());
  mainWindow.webContents.send("skin-changed", prefs.skinId);
  broadcastSettings();
}

function resetPosition() {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  const pos = getBottomRightPosition(lockedSize.width, lockedSize.height);
  applyLockedBounds(pos.x, pos.y, lockedSize.width, lockedSize.height);
  prefs.windowPos = { x: pos.x, y: pos.y };
  savePrefs();
}

function createTray() {
  tray = new Tray(getTrayIcon());
  tray.setToolTip("哈基米 · 桌面伙伴");
  tray.on("right-click", () => {
    openSettingsMenuAtCursor(true);
  });
  tray.on("click", () => {
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.show();
      mainWindow.focus();
    }
  });
  tray.on("double-click", () => {
    toggleChatWindow(true);
  });
}

// IPC handlers
ipcMain.on("set-ignore-mouse", (_event, ignore) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.setIgnoreMouseEvents(Boolean(ignore), { forward: true });
  }
});

ipcMain.on("drag-start", () => {
  if (!mainWindow || mainWindow.isDestroyed()) return;
  hideDockWindow(true);
  if (bubbleWindow && !bubbleWindow.isDestroyed()) {
    bubbleWindow.setIgnoreMouseEvents(true, { forward: true });
  }
  if (bgTasksWindow && !bgTasksWindow.isDestroyed()) {
    bgTasksWindow.setIgnoreMouseEvents(true, { forward: true });
  }
  const cursor = screen.getCursorScreenPoint();
  const bounds = mainWindow.getBounds();
  dragOrigin = {
    cursorX: cursor.x,
    cursorY: cursor.y,
    winX: bounds.x,
    winY: bounds.y,
  };
});

ipcMain.on("drag-move", () => {
  if (!mainWindow || mainWindow.isDestroyed() || !dragOrigin) return;
  const cursor = screen.getCursorScreenPoint();
  const nextX = dragOrigin.winX + (cursor.x - dragOrigin.cursorX);
  const nextY = dragOrigin.winY + (cursor.y - dragOrigin.cursorY);
  mainWindow.setBounds(
    {
      x: Math.round(nextX),
      y: Math.round(nextY),
      width: lockedSize.width,
      height: lockedSize.height,
    },
    false
  );
  positionChatWindow();
  positionBubbleWindow();
  positionBgTasksWindow();
});

ipcMain.on("drag-end", () => {
  dragOrigin = null;
  if (mainWindow && !mainWindow.isDestroyed()) {
    const b = mainWindow.getBounds();
    prefs.windowPos = { x: b.x, y: b.y };
    savePrefs();
  }
  enforceOverlayZOrder({ includeMain: true });
});

ipcMain.on("report-char-rect", (_event, rect) => {
  if (!rect || typeof rect.width !== "number" || rect.width <= 10) return;
  charLocalRect = rect;
  positionChatWindow();
  positionBubbleWindow();
  positionBgTasksWindow();
});

ipcMain.on("open-context-menu", () => {
  openSettingsMenuAtCursor(false);
});

function setBrainConfig(brainPatch) {
  if (!brainPatch || typeof brainPatch !== "object") return;
  const validPerms = ["companion", "readonly", "full"];
  const legacyFake = ["flash_lite", "flash", "pro"];
  const nextPerm = validPerms.includes(brainPatch.permissionMode)
    ? brainPatch.permissionMode
    : prefs.brain.permissionMode;
  const rawNextModel = typeof brainPatch.modelTier === "string" ? brainPatch.modelTier.trim() : "";
  const nextModel = rawNextModel
    ? (legacyFake.includes(rawNextModel) ? "auto" : rawNextModel)
    : prefs.brain.modelTier;
  prefs.brain = { permissionMode: nextPerm, modelTier: nextModel };
  savePrefs();
  broadcastSettings();

  fetch(`${BACKEND_HTTP}/api/brain/config`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      permission_mode: nextPerm,
      model_tier: nextModel,
    }),
  }).catch(() => {});

  if (!brainPatch.silent) {
    const permLabels = { companion: "纯陪伴", readonly: "只读助手", full: "完全体 AGY" };
    const modelLabel = brainPatch.modelLabel || (nextModel === "auto" ? "跟随 AGY" : nextModel);
    showBubbleInWindow(
      `好哒~ 已切换为「${permLabels[nextPerm]}」模式（模型：${modelLabel}）`,
      4500
    );
  }
}

ipcMain.on("show-bubble", (_event, text, autoHideMs, options) => {
  showBubbleInWindow(text, autoHideMs, options);
});

ipcMain.on("bubble-hover", (_event, hovering) => {
  bubbleHovering = Boolean(hovering);
  if (bubbleHovering) {
    clearTimeout(bubbleHideTimer);
    clearTimeout(bubbleFadeTimer);
    if (bubbleWindow && !bubbleWindow.isDestroyed()) {
      bubbleWindow.webContents.send("bubble-update", { fadeOut: false, keepContent: true });
    }
  } else if (bubblePendingHideMs > 0 && bubbleWindow && !bubbleWindow.isDestroyed() && bubbleWindow.isVisible()) {
    scheduleBubbleAutoHide(Math.min(bubblePendingHideMs, 4500));
  }
});

ipcMain.on("close-bubble", () => {
  hideBubbleImmediately();
});

ipcMain.on("bubble-interactive", (_event, interactive) => {
  if (bubbleWindow && !bubbleWindow.isDestroyed()) {
    const allow = Boolean(interactive) && !dragOrigin;
    bubbleWindow.setIgnoreMouseEvents(!allow, { forward: true });
  }
});

ipcMain.on("update-background-tasks", (_event, tasks) => {
  updateBackgroundTasksOverlay(tasks);
});

ipcMain.on("bg-tasks-interactive", (_event, interactive) => {
  if (bgTasksWindow && !bgTasksWindow.isDestroyed()) {
    const allow = Boolean(interactive) && !dragOrigin;
    bgTasksWindow.setIgnoreMouseEvents(!allow, { forward: true });
  }
});

ipcMain.on("activate-background-task", async (_event, payload) => {
  const src = String((payload && payload.source) || "agy_external");
  const convId = String((payload && payload.conversationId) || "").trim();
  if (src === "pet_topic" && convId) {
    try {
      const resp = await fetch(`${BACKEND_HTTP}/api/sessions/attach`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conversation_id: convId }),
      });
      if (resp.ok) {
        toggleChatWindow(true);
        setTimeout(() => {
          if (chatWindow && !chatWindow.isDestroyed()) {
            chatWindow.webContents.send("chat-stream-event", {
              kind: "session_switched",
              conversation_id: convId,
            });
          }
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send("pet-life-signal", { type: "topic_reset" });
          }
        }, 120);
        return;
      }
    } catch (_e) {}
  }
  try {
    await fetch(`${BACKEND_HTTP}/api/brain/open-agy`, { method: "POST" });
  } catch (_e) {}
});

ipcMain.on("open-image-viewer", (_event, payload) => {
  openImageViewerWindow(payload);
});

ipcMain.on("close-image-viewer", () => {
  if (imageViewerWindow && !imageViewerWindow.isDestroyed()) {
    imageViewerWindow.hide();
  }
});

ipcMain.on("memory-recorded", (_event, payload) => {
  if (bubbleWindow && !bubbleWindow.isDestroyed() && bubbleWindow.isVisible()) {
    bubbleWindow.webContents.send("memory-recorded", payload);
  }
  if (memoryWindow && !memoryWindow.isDestroyed()) {
    memoryWindow.webContents.send("memory-recorded", payload);
  }
});

ipcMain.on("journal-alert", (_event, payload) => {
  if (journalWindow && !journalWindow.isDestroyed()) {
    journalWindow.webContents.send("journal-alert", payload);
  }
  if (inputSettingsWindow && !inputSettingsWindow.isDestroyed()) {
    inputSettingsWindow.webContents.send("journal-alert", payload);
  }
});

ipcMain.on("toggle-chat-window", (_event, forceState) => toggleChatWindow(forceState));
ipcMain.on("close-chat-window", () => toggleChatWindow(false));
ipcMain.on("chat-ui-ready", () => {
  chatWindowReady = true;
  if (chatWindowWantVisible && chatWindow && !chatWindow.isDestroyed()) {
    showChatWindowNow(chatWindow);
  }
});
ipcMain.on("sync-action-dock", (_event, payload) => {
  syncActionDockFromMain(payload);
});
ipcMain.on("dock-hover-state", (_event, hovering) => {
  dockHovering = Boolean(hovering);
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("dock-hover-changed", dockHovering);
  }
  if (dockHovering) {
    clearTimeout(dockHideTimer);
  } else {
    hideDockWindow(false);
  }
});
ipcMain.on("dock-interactive", (_event, interactive) => {
  if (dockWindow && !dockWindow.isDestroyed()) {
    const allow = Boolean(interactive) && !dragOrigin && dockWindow.isVisible();
    dockWindow.setIgnoreMouseEvents(!allow, { forward: true });
  }
});
ipcMain.on("dock-trigger-action", (_event, actionId) => {
  if (actionId === "chat") {
    toggleChatWindow();
  } else if (actionId === "prompts") {
    togglePromptsWindow();
  } else if (actionId === "voice-settings") {
    toggleInputSettingsWindow(true, "voice");
  }
});
ipcMain.on("set-touch-prop", (_event, propId) => {
  const valid = new Set(["hand", "feather", "wand", "whip"]);
  const next = valid.has(String(propId)) ? String(propId) : "hand";
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("touch-prop-changed", next);
  }
  if (dockWindow && !dockWindow.isDestroyed()) {
    dockWindow.webContents.send("touch-prop-changed", next);
  }
});
ipcMain.on("toggle-monitor-window", (_event, forceState, initialTab) => toggleMonitorWindow(forceState, initialTab));
ipcMain.on("close-monitor-window", () => toggleMonitorWindow(false));
ipcMain.handle("open-logs-folder", async () => {
  const { shell } = require("electron");
  const logsDir = path.resolve(__dirname, "../../logs");
  fs.mkdirSync(logsDir, { recursive: true });
  await shell.openPath(logsDir);
  return { ok: true };
});
ipcMain.on("toggle-prompts-window", (_event, forceState) => togglePromptsWindow(forceState));
ipcMain.on("close-prompts-window", () => togglePromptsWindow(false));
ipcMain.on("toggle-studio-window", (_event, forceState) => toggleStudioWindow(forceState));
ipcMain.on("close-studio-window", () => toggleStudioWindow(false));
ipcMain.on("toggle-memory-window", (_event, forceState) => toggleMemoryWindow(forceState));
ipcMain.on("close-memory-window", () => toggleMemoryWindow(false));
ipcMain.on("set-memory-pinned", (_event, pinned) => {
  memoryPinned = Boolean(pinned);
  prefs.memory = { ...(prefs.memory || {}), pinned: memoryPinned };
  savePrefs();
  if (memoryWindow && !memoryWindow.isDestroyed()) {
    memoryWindow.setAlwaysOnTop(memoryPinned, memoryPinned ? "floating" : "normal");
  }
});
ipcMain.on("toggle-tasks-window", (_event, forceState) => toggleTasksWindow(forceState));
ipcMain.on("close-tasks-window", () => toggleTasksWindow(false));
ipcMain.on("set-tasks-pinned", (_event, pinned) => {
  tasksPinned = Boolean(pinned);
  prefs.tasks = { ...(prefs.tasks || {}), pinned: tasksPinned };
  savePrefs();
  if (tasksWindow && !tasksWindow.isDestroyed()) {
    tasksWindow.setAlwaysOnTop(tasksPinned, tasksPinned ? "floating" : "normal");
  }
});
ipcMain.on("toggle-journal-window", (_event, forceState, initialTab) => toggleJournalWindow(forceState, initialTab));
ipcMain.on("close-journal-window", () => toggleJournalWindow(false));
ipcMain.on("set-journal-pinned", (_event, pinned) => {
  journalPinned = Boolean(pinned);
  prefs.journal = { ...(prefs.journal || {}), pinned: journalPinned };
  savePrefs();
  if (journalWindow && !journalWindow.isDestroyed()) {
    journalWindow.setAlwaysOnTop(journalPinned, journalPinned ? "floating" : "normal");
  }
});
ipcMain.on("set-studio-pinned", (_event, pinned) => {
  studioPinned = Boolean(pinned);
  prefs.studio = { ...(prefs.studio || {}), pinned: studioPinned };
  savePrefs();
  if (studioWindow && !studioWindow.isDestroyed()) {
    studioWindow.setAlwaysOnTop(studioPinned, studioPinned ? "floating" : "normal");
  }
});
ipcMain.on("set-prompts-pinned", (_event, pinned) => {
  promptsPinned = Boolean(pinned);
  prefs.prompts = { ...(prefs.prompts || {}), pinned: promptsPinned };
  savePrefs();
  if (promptsWindow && !promptsWindow.isDestroyed()) {
    promptsWindow.setAlwaysOnTop(promptsPinned, promptsPinned ? "floating" : "normal");
  }
});
ipcMain.handle("get-quick-prompts", () => loadQuickPrompts());
ipcMain.handle("save-quick-prompts", (_event, list) => {
  saveQuickPrompts(list);
  return { ok: true };
});
ipcMain.handle("copy-to-clipboard", (_event, text) => {
  clipboard.writeText(String(text || ""));
  return { ok: true };
});
ipcMain.handle("read-from-clipboard", () => {
  const text = clipboard.readText() || "";
  let imageDataUrl = "";
  if (!text) {
    try {
      const img = clipboard.readImage();
      if (img && !img.isEmpty()) {
        imageDataUrl = img.toDataURL();
      }
    } catch (_e) {}
  }
  return { text, imageDataUrl };
});
ipcMain.handle("export-backup-file", async (_event, payload) => {
  try {
    const filename = String((payload && payload.filename) || "backup.json");
    const ext = String((payload && payload.ext) || "json").replace(/^\./, "");
    const content = String((payload && payload.content) || "");
    const res = await dialog.showSaveDialog(studioWindow && !studioWindow.isDestroyed() ? studioWindow : undefined, {
      title: "导出手动备份文件",
      defaultPath: filename,
      filters: [
        { name: ext.toUpperCase() + " 配置文件", extensions: [ext] },
        { name: "所有文件", extensions: ["*"] },
      ],
    });
    if (res.canceled || !res.filePath) return { ok: false, canceled: true };
    fs.writeFileSync(res.filePath, content, "utf8");
    return { ok: true, filePath: res.filePath };
  } catch (err) {
    return { ok: false, error: String(err && err.message ? err.message : err) };
  }
});
ipcMain.on("set-monitor-pinned", (_event, pinned) => {
  monitorPinned = Boolean(pinned);
  prefs.monitor = { ...(prefs.monitor || {}), pinned: monitorPinned };
  savePrefs();
  if (monitorWindow && !monitorWindow.isDestroyed()) {
    monitorWindow.setAlwaysOnTop(monitorPinned, monitorPinned ? "floating" : "normal");
  }
});
ipcMain.on("set-monitor-prefs", (_event, patch) => {
  if (!patch || typeof patch !== "object") return;
  const cur = prefs.monitor || {};
  const next = { ...cur };
  if (["context", "ledger", "history", "sessions", "logs"].includes(patch.activeTab)) next.activeTab = patch.activeTab;
  if (typeof patch.capIdx === "number" && patch.capIdx >= 0 && patch.capIdx <= 2) next.capIdx = patch.capIdx;
  if (patch.historyScroll && typeof patch.historyScroll === "object") {
    const merged = { ...(cur.historyScroll || {}), ...patch.historyScroll };
    // 只保留最近 20 条会话的滚动位置，防文件膨胀
    const keys = Object.keys(merged);
    if (keys.length > 20) {
      keys.slice(0, keys.length - 20).forEach((k) => delete merged[k]);
    }
    next.historyScroll = merged;
  }
  prefs.monitor = next;
  savePrefs();
});
ipcMain.on("send-chat-message", (_event, payload) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("incoming-chat-send", payload);
  }
});
ipcMain.on("set-chat-extra-height", (_event, extraH) => {
  const next = Math.max(0, Math.min(300, Math.round(Number(extraH) || 0)));
  if (next !== chatExtraHeight) {
    chatExtraHeight = next;
    positionChatWindow();
  }
});
ipcMain.on("set-input-hub-prefs", (_event, patch) => {
  if (!patch || typeof patch !== "object") return;
  const cur = mergeInputHub(prefs.inputHub);
  prefs.inputHub = mergeInputHub({
    ...cur,
    ...patch,
    features: { ...cur.features, ...(patch.features || {}) },
    screenshot: { ...cur.screenshot, ...(patch.screenshot || {}) },
    voice: { ...cur.voice, ...(patch.voice || {}) },
    softKeyboard: { ...cur.softKeyboard, ...(patch.softKeyboard || {}) },
  });
  savePrefs();
  broadcastSettings();
  positionChatWindow();
});

function ensureSoftKeyboardWindow() {
  if (softKeyboardWindow && !softKeyboardWindow.isDestroyed()) return softKeyboardWindow;
  softKeyboardWindow = new BrowserWindow({
    width: SOFT_KB_WIN_SIZE.width,
    height: SOFT_KB_WIN_SIZE.height,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    skipTaskbar: true,
    focusable: false, // 关键：点击软键盘绝不抢占聊天气泡输入框焦点
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  softKeyboardWindow.setAlwaysOnTop(true, "screen-saver", 3);
  softKeyboardWindow.loadFile(path.join(__dirname, "soft-keyboard.html"));
  softKeyboardWindow.webContents.on("did-finish-load", () => {
    softKeyboardWindow.webContents.send("settings-updated", { ...prefs });
  });
  softKeyboardWindow.webContents.on("console-message", (_e, level, msg, line, src) => {
    if (level >= 2) {
      try {
        const logPath = path.resolve(__dirname, "../../logs/frontend.log");
        fs.appendFileSync(logPath, `${new Date().toISOString()} [SOFTKB-L${level}] ${msg} (${src}:${line})\n`, "utf8");
      } catch (_err) {}
    }
  });
  softKeyboardWindow.on("closed", () => {
    softKeyboardWindow = null;
  });
  return softKeyboardWindow;
}

function positionSoftKeyboardWindow() {
  if (!softKeyboardWindow || softKeyboardWindow.isDestroyed()) return;
  const charRect = getCharScreenRect();
  const chatBounds = (chatWindow && !chatWindow.isDestroyed() && chatWindow.isVisible())
    ? chatWindow.getBounds()
    : null;
  const anchorRect = chatBounds || charRect || { x: 200, y: 200, width: 356, height: 92 };
  const display = screen.getDisplayMatching(anchorRect);
  const wa = display.workArea;
  const kw = SOFT_KB_WIN_SIZE.width;
  const kh = SOFT_KB_WIN_SIZE.height;

  const savedPos = prefs.inputHub && prefs.inputHub.softKeyboard && prefs.inputHub.softKeyboard.pos;
  let x;
  let y;
  if (savedPos && typeof savedPos.x === "number" && typeof savedPos.y === "number") {
    x = Math.round(savedPos.x);
    y = Math.round(savedPos.y);
  } else {
    // 默认贴在聊天气泡正下方；若下方空间不够，贴到聊天气泡外侧（远离大肥鱼立绘一侧）
    x = Math.round(anchorRect.x + (anchorRect.width - kw) / 2);
    y = Math.round(anchorRect.y + anchorRect.height + 8);
    if (y + kh > wa.y + wa.height - 8) {
      const charMidX = charRect ? charRect.x + charRect.width / 2 : anchorRect.x + anchorRect.width / 2;
      const chatMidX = anchorRect.x + anchorRect.width / 2;
      const placeLeft = chatMidX <= charMidX;
      x = placeLeft ? Math.round(anchorRect.x - kw - 10) : Math.round(anchorRect.x + anchorRect.width + 10);
      y = Math.round(anchorRect.y + anchorRect.height - kh);
      if (x < wa.x + 8 || x + kw > wa.x + wa.width - 8) {
        x = Math.round(anchorRect.x + (anchorRect.width - kw) / 2);
        y = Math.round(anchorRect.y - kh - 8);
      }
    }
  }
  x = Math.max(wa.x + 8, Math.min(x, wa.x + wa.width - kw - 8));
  y = Math.max(wa.y + 8, Math.min(y, wa.y + wa.height - kh - 8));
  softKeyboardWindow.setBounds({ x, y, width: kw, height: kh }, false);
  softKeyboardWindow.setAlwaysOnTop(true, "screen-saver", 3);
  softKeyboardWindow.moveTop();
}

function toggleSoftKeyboard(forceState) {
  const win = ensureSoftKeyboardWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    positionSoftKeyboardWindow();
    win.showInactive();
    win.setAlwaysOnTop(true, "screen-saver", 3);
    win.moveTop();
    enforceOverlayZOrder({ includeMain: false });
    win.webContents.send("settings-updated", { ...prefs });
    if (chatWindow && !chatWindow.isDestroyed()) {
      chatWindow.webContents.send("soft-keyboard-state", true);
    }
  } else {
    win.hide();
    if (chatWindow && !chatWindow.isDestroyed()) {
      chatWindow.webContents.send("soft-keyboard-state", false);
    }
  }
}

ipcMain.on("toggle-soft-keyboard", (_event, forceState) => toggleSoftKeyboard(forceState));
ipcMain.on("close-soft-keyboard", () => toggleSoftKeyboard(false));
ipcMain.on("soft-keyboard-action", (_event, action) => {
  if (chatWindow && !chatWindow.isDestroyed()) {
    chatWindow.webContents.send("soft-keyboard-action", action);
  }
});
ipcMain.on("soft-keyboard-drag-start", () => {
  if (!softKeyboardWindow || softKeyboardWindow.isDestroyed()) return;
  const b = softKeyboardWindow.getBounds();
  const cur = screen.getCursorScreenPoint();
  kbDragOrigin = { curX: cur.x, curY: cur.y, winX: b.x, winY: b.y, w: b.width, h: b.height };
});
ipcMain.on("soft-keyboard-drag-move", () => {
  if (!kbDragOrigin || !softKeyboardWindow || softKeyboardWindow.isDestroyed()) return;
  const cur = screen.getCursorScreenPoint();
  const nx = Math.round(kbDragOrigin.winX + (cur.x - kbDragOrigin.curX));
  const ny = Math.round(kbDragOrigin.winY + (cur.y - kbDragOrigin.curY));
  softKeyboardWindow.setBounds({ x: nx, y: ny, width: kbDragOrigin.w, height: kbDragOrigin.h }, false);
});
ipcMain.on("soft-keyboard-drag-end", () => {
  if (!kbDragOrigin || !softKeyboardWindow || softKeyboardWindow.isDestroyed()) {
    kbDragOrigin = null;
    return;
  }
  const b = softKeyboardWindow.getBounds();
  kbDragOrigin = null;
  prefs.inputHub = mergeInputHub({
    ...prefs.inputHub,
    softKeyboard: {
      ...(prefs.inputHub && prefs.inputHub.softKeyboard ? prefs.inputHub.softKeyboard : {}),
      pos: { x: b.x, y: b.y },
    },
  });
  savePrefs();
});

function ensureInputSettingsWindow() {
  if (inputSettingsWindow && !inputSettingsWindow.isDestroyed()) return inputSettingsWindow;
  const { workArea } = screen.getPrimaryDisplay();
  const x = Math.round(workArea.x + (workArea.width - INPUT_SETTINGS_WIN_SIZE.width) / 2);
  const y = Math.round(workArea.y + Math.max(24, (workArea.height - INPUT_SETTINGS_WIN_SIZE.height) / 2));
  inputSettingsWindow = new BrowserWindow({
    width: INPUT_SETTINGS_WIN_SIZE.width,
    height: INPUT_SETTINGS_WIN_SIZE.height,
    x,
    y,
    transparent: true,
    backgroundColor: "#00000000",
    frame: false,
    alwaysOnTop: true,
    hasShadow: false,
    resizable: false,
    skipTaskbar: false,
    show: false,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  inputSettingsWindow.setAlwaysOnTop(true, "floating");
  inputSettingsWindow.loadFile(path.join(__dirname, "input-settings.html"));
  inputSettingsWindow.webContents.on("did-finish-load", () => {
    inputSettingsWindow.webContents.send("settings-updated", { ...prefs });
  });
  inputSettingsWindow.webContents.on("console-message", (_e, level, msg, line, src) => {
    if (level >= 2) {
      try {
        const logPath = path.resolve(__dirname, "../../logs/frontend.log");
        fs.appendFileSync(logPath, `${new Date().toISOString()} [INSET-L${level}] ${msg} (${src}:${line})\n`, "utf8");
      } catch (_err) {}
    }
  });
  inputSettingsWindow.on("closed", () => {
    inputSettingsWindow = null;
  });
  return inputSettingsWindow;
}

function toggleInputSettingsWindow(forceState, initialTab) {
  const win = ensureInputSettingsWindow();
  const shouldShow = typeof forceState === "boolean" ? forceState : !win.isVisible();
  if (shouldShow) {
    const showNow = () => {
      win.webContents.send("settings-updated", { ...prefs });
      if (initialTab) {
        win.webContents.send("input-settings-tab", String(initialTab));
      }
      win.show();
      win.focus();
    };
    if (win.webContents.isLoading()) win.webContents.once("did-finish-load", showNow);
    else showNow();
  } else {
    win.hide();
  }
}

ipcMain.on("toggle-input-settings-window", (_event, forceState, initialTab) => {
  toggleInputSettingsWindow(forceState, initialTab);
});
ipcMain.on("close-input-settings-window", () => {
  if (inputSettingsWindow && !inputSettingsWindow.isDestroyed()) {
    inputSettingsWindow.hide();
  }
});

ipcMain.handle("pick-local-files", async () => {
  const res = await dialog.showOpenDialog(chatWindow && !chatWindow.isDestroyed() ? chatWindow : undefined, {
    title: "选择任意本地文件作为对话链接或附件",
    properties: ["openFile", "multiSelections"],
  });
  if (res.canceled || !res.filePaths || res.filePaths.length === 0) {
    return { ok: false, canceled: true, paths: [] };
  }
  return { ok: true, canceled: false, paths: res.filePaths };
});

let screenshotBusy = false;
let screenshotWindowReady = false;

function ensureWarmScreenshotWindow(bounds) {
  const b = bounds || screen.getPrimaryDisplay().bounds;
  if (screenshotWindow && !screenshotWindow.isDestroyed()) {
    screenshotWindow.setBounds({
      x: b.x,
      y: b.y,
      width: b.width,
      height: b.height,
    });
    return Promise.resolve(screenshotWindow);
  }
  screenshotWindowReady = false;
  return new Promise((resolve) => {
    screenshotWindow = new BrowserWindow({
      x: b.x,
      y: b.y,
      width: b.width,
      height: b.height,
      frame: false,
      transparent: false,
      backgroundColor: "#000000",
      alwaysOnTop: true,
      skipTaskbar: true,
      resizable: false,
      movable: false,
      fullscreenable: false,
      show: false,
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
      },
    });
    screenshotWindow.setAlwaysOnTop(true, "screen-saver");
    screenshotWindow.webContents.once("did-finish-load", () => {
      screenshotWindowReady = true;
      resolve(screenshotWindow);
    });
    screenshotWindow.on("closed", () => {
      screenshotWindow = null;
      screenshotWindowReady = false;
    });
    screenshotWindow.loadFile(path.join(__dirname, "screenshot-overlay.html"));
  });
}

ipcMain.handle("start-region-screenshot", async (_event, opts = {}) => {
  if (screenshotBusy) {
    return { ok: false, canceled: true, error: "截图正在进行中" };
  }
  screenshotBusy = true;
  const autoHide =
    opts && typeof opts.autoHidePet === "boolean"
      ? opts.autoHidePet
      : !(prefs.inputHub && prefs.inputHub.screenshot && prefs.inputHub.screenshot.autoHidePet === false);
  const toRestore = [];
  if (autoHide) {
    [mainWindow, chatWindow, bubbleWindow, bgTasksWindow, softKeyboardWindow].forEach((w) => {
      if (w && !w.isDestroyed() && w.isVisible()) {
        toRestore.push(w);
        w.hide();
      }
    });
    await new Promise((r) => setTimeout(r, 55));
  }

  const restoreWindows = () => {
    toRestore.forEach((w) => {
      if (w && !w.isDestroyed()) {
        if (w === softKeyboardWindow) w.showInactive();
        else w.show();
      }
    });
    enforceOverlayZOrder({ includeMain: true });
    if (chatWindow && !chatWindow.isDestroyed() && chatWindow.isVisible()) {
      chatWindow.focus();
      chatWindow.webContents.send("focus-chat-input");
    }
  };

  try {
    const cursorPt = screen.getCursorScreenPoint();
    const targetDisplay = screen.getDisplayNearestPoint(cursorPt);
    const bounds = targetDisplay.bounds;
    const sf = targetDisplay.scaleFactor || 1;
    const physOriginX = Math.round(bounds.x * sf);
    const physOriginY = Math.round(bounds.y * sf);
    const capW = Math.max(1, Math.round(bounds.width * sf));
    const capH = Math.max(1, Math.round(bounds.height * sf));

    // 1. 优先走后端 Win32 GDI 高速截屏 + 顶层可见窗口嗅探（~60ms，告别卡顿）
    let dataUrl = "";
    let imgSize = { width: capW, height: capH };
    let rawWindows = [];
    let captureToken = "";
    let fallbackFullImg = null;

    const [warmWin, fastCap] = await Promise.all([
      ensureWarmScreenshotWindow(bounds),
      fetch("http://127.0.0.1:8765/api/input/capture-screen", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ x: physOriginX, y: physOriginY, width: capW, height: capH }),
        signal: AbortSignal.timeout(1800),
      })
        .then((r) => (r.ok ? r.json() : null))
        .catch((err) => {
          console.warn("[screenshot] 高速截屏接口不可用，自动降级为 desktopCapturer:", err && err.message ? err.message : err);
          return null;
        }),
    ]);

    if (fastCap && fastCap.ok && fastCap.data_url) {
      dataUrl = fastCap.data_url;
      imgSize = { width: fastCap.width || capW, height: fastCap.height || capH };
      rawWindows = Array.isArray(fastCap.windows) ? fastCap.windows : [];
      captureToken = String(fastCap.token || "");
    } else {
      const sources = await desktopCapturer.getSources({
        types: ["screen"],
        thumbnailSize: { width: capW, height: capH },
      });
      if (!sources || sources.length === 0) {
        restoreWindows();
        screenshotBusy = false;
        return { ok: false, error: "未能捕获屏幕画面" };
      }
      const matched =
        sources.find((s) => String(s.display_id) === String(targetDisplay.id)) ||
        sources[0];
      fallbackFullImg = matched.thumbnail;
      imgSize = fallbackFullImg.getSize();
      const jpegBuf = fallbackFullImg.toJPEG(90);
      dataUrl = `data:image/jpeg;base64,${jpegBuf.toString("base64")}`;
    }

    // 2. 把物理像素的 Windows 窗口矩形准确转换为当前显示器逻辑坐标（修复原 w.w/w.h 字段错位）
    const windowRects = [];
    for (const w of rawWindows) {
      const ww = Number(w.width ?? w.w ?? 0);
      const wh = Number(w.height ?? w.h ?? 0);
      if (ww <= 0 || wh <= 0) continue;
      const lx = Math.max(0, Math.round((w.x - physOriginX) / sf));
      const ly = Math.max(0, Math.round((w.y - physOriginY) / sf));
      const rx = Math.min(bounds.width, Math.round((w.x + ww - physOriginX) / sf));
      const ry = Math.min(bounds.height, Math.round((w.y + wh - physOriginY) / sf));
      const lw = rx - lx;
      const lh = ry - ly;
      if (lw >= 32 && lh >= 32) {
        windowRects.push({ x: lx, y: ly, w: lw, h: lh, title: w.title || "" });
      }
    }

    // 3. 复用已预热的常驻截图窗，零冷启动瞬间弹出
    const region = await new Promise((resolve) => {
      let settled = false;
      const done = (val) => {
        if (settled) return;
        settled = true;
        ipcMain.removeListener("submit-screenshot-region", onRegion);
        if (warmWin && !warmWin.isDestroyed()) {
          warmWin.hide();
        }
        resolve(val);
      };
      const onRegion = (_ev, reg) => done(reg || { canceled: true });
      ipcMain.once("submit-screenshot-region", onRegion);
      warmWin.once("closed", () => done({ canceled: true }));

      warmWin.setBounds({ x: bounds.x, y: bounds.y, width: bounds.width, height: bounds.height });
      warmWin.setAlwaysOnTop(true, "screen-saver");
      warmWin.webContents.send("screenshot-init", {
        dataUrl,
        windowRects,
        displayBounds: bounds,
        scaleFactor: sf,
        imageWidth: imgSize.width,
        imageHeight: imgSize.height,
      });
      warmWin.show();
      warmWin.focus();
    });

    restoreWindows();
    screenshotBusy = false;

    if (!region || region.canceled || !region.width || !region.height) {
      return { ok: false, canceled: true };
    }

    if (region.annotatedPngBase64) {
      return {
        ok: true,
        pngBase64: region.annotatedPngBase64,
        width: region.pixelWidth || Math.round(region.width * sf),
        height: region.pixelHeight || Math.round(region.height * sf),
      };
    }

    const scaleX = imgSize.width / Math.max(1, region.viewportWidth || bounds.width);
    const scaleY = imgSize.height / Math.max(1, region.viewportHeight || bounds.height);
    const cropX = Math.max(0, Math.min(imgSize.width - 1, Math.round(region.x * scaleX)));
    const cropY = Math.max(0, Math.min(imgSize.height - 1, Math.round(region.y * scaleY)));
    const cropW = Math.max(1, Math.min(imgSize.width - cropX, Math.round(region.width * scaleX)));
    const cropH = Math.max(1, Math.min(imgSize.height - cropY, Math.round(region.height * scaleY)));

    if (captureToken) {
      const cropResp = await fetch("http://127.0.0.1:8765/api/input/crop-capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: captureToken, x: cropX, y: cropY, width: cropW, height: cropH }),
        signal: AbortSignal.timeout(3000),
      }).then((r) => r.json());
      if (cropResp && cropResp.ok && cropResp.png_base64) {
        return { ok: true, pngBase64: cropResp.png_base64, width: cropResp.width || cropW, height: cropResp.height || cropH };
      }
      return { ok: false, error: (cropResp && cropResp.error) || "截图裁剪失败" };
    }

    const cropped = fallbackFullImg.crop({ x: cropX, y: cropY, width: cropW, height: cropH });
    const pngBase64 = cropped.toPNG().toString("base64");
    return { ok: true, pngBase64, width: cropW, height: cropH };
  } catch (err) {
    restoreWindows();
    screenshotBusy = false;
    try {
      const logPath = path.resolve(__dirname, "../../logs/frontend.log");
      fs.appendFileSync(logPath, `${new Date().toISOString()} [SCREENSHOT-ERR] ${err && err.stack ? err.stack : err}\n`, "utf8");
    } catch (logErr) {
      console.error("[screenshot] 写入日志失败:", logErr);
    }
    return { ok: false, error: `截图失败：${err && err.message ? err.message : err}` };
  }
});
ipcMain.on("pet-life-signal", (_event, signal) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("pet-life-signal", signal);
  }
});
ipcMain.on("set-chat-drawer", (_event, open) => {
  chatDrawerOpen = Boolean(open);
  positionChatWindow();
});
ipcMain.on("set-chat-mode", (_event, mode) => {
  if (mode !== "bubble" && mode !== "phone") return;
  prefs.chatMode = mode;
  if (mode === "phone") chatDrawerOpen = false;
  savePrefs();
  broadcastSettings();
  positionChatWindow();
});
ipcMain.on("chat-stream-event", (_event, payload) => {
  if (chatWindow && !chatWindow.isDestroyed()) {
    chatWindow.webContents.send("chat-stream-event", payload);
  }
});
ipcMain.on("report-ws-status", (_event, online) => {
  wsOnline = Boolean(online);
  if (chatWindow && !chatWindow.isDestroyed()) {
    chatWindow.webContents.send("ws-status", wsOnline);
  }
});
ipcMain.on("close-tray-menu", () => {
  if (menuWindow && !menuWindow.isDestroyed()) menuWindow.hide();
});

ipcMain.on("request-switch-mode", (_event, mode) => switchMode(mode));
ipcMain.on("request-switch-skin", (_event, skinId) => switchSkin(skinId));
ipcMain.on("request-preview-scale", (_event, scale) => setScale(scale, false));
ipcMain.on("request-set-scale", (_event, scale) => setScale(scale, true));
ipcMain.on("request-set-gaze-mode", (_event, mode) => setGazeMode(mode));
ipcMain.on("request-set-idle-expr-mode", (_event, mode) => setIdleExprMode(mode));
ipcMain.on("request-set-touch-notify-ai", (_event, flag) => setTouchNotifyAI(flag));
ipcMain.on("request-set-voice-dock-icon", (_event, flag) => setVoiceDockIcon(flag));
ipcMain.on("request-set-touch-combo-gap", (_event, ms) => setTouchComboGapMs(ms));
ipcMain.on("request-set-always-on-top", (_event, flag) => setAlwaysOnTop(flag));
ipcMain.on("request-set-font", (_event, fontPatch) => setFont(fontPatch));
ipcMain.on("request-set-brain", (_event, brainPatch) => setBrainConfig(brainPatch));
ipcMain.handle("request-new-session", async () => {
  try {
    const resp = await fetch(`${BACKEND_HTTP}/api/brain/new-session`, { method: "POST" });
    const data = resp.ok ? await resp.json() : { ok: false };
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("pet-life-signal", { type: "topic_reset" });
    }
    showBubbleInWindow("好哒！已经开启全新话题，之前聊的先放一边啦~", 4500);
    return data;
  } catch (_e) {
    return { ok: false };
  }
});
ipcMain.handle("request-open-agy", async () => {
  try {
    const resp = await fetch(`${BACKEND_HTTP}/api/brain/open-agy`, { method: "POST" });
    return resp.ok ? await resp.json() : { ok: false };
  } catch (_e) {
    return { ok: false };
  }
});
ipcMain.on("request-reset-position", () => resetPosition());
ipcMain.on("voice-speak-text", (_event, payload) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("voice-speak-text", payload || {});
  }
});
ipcMain.on("voice-play-url", (_event, payload) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("voice-play-url", payload || {});
  }
});
ipcMain.on("voice-playback-state", (_event, state) => {
  if (chatWindow && !chatWindow.isDestroyed()) {
    chatWindow.webContents.send("voice-playback-state", state || {});
  }
  if (bubbleWindow && !bubbleWindow.isDestroyed()) {
    bubbleWindow.webContents.send("voice-playback-state", state || {});
  }
});
ipcMain.on("voice-stop-speaking", () => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("voice-stop-speaking");
  }
});
ipcMain.on("voice-settings-changed", () => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("voice-settings-changed");
  }
});
ipcMain.on("request-quit", async () => {
  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 500);
    await fetch(`${BACKEND_BASE}/api/shutdown`, { method: "POST", signal: controller.signal });
    clearTimeout(timer);
  } catch (_e) {}
  app.quit();
});

ipcMain.handle("save-url-font", async (_event, rawInput) => {
  const cleanUrl = extractCleanFontUrl(rawInput);
  if (!cleanUrl || !/^https?:\/\//i.test(cleanUrl)) {
    return { ok: false, error: "请输入有效的字体链接或 @import 代码" };
  }

  // 如果贴的就是内置的悠哉字体，直接切到悠哉字体避免重复
  if (/fontsapi\.zeoseven\.com\/192\//i.test(cleanUrl)) {
    setFont({ activeId: "yozai" });
    return { ok: true, id: "yozai", label: "悠哉手写体" };
  }

  let family = "";
  let label = "";
  const isDirectFont = /\.(ttf|otf|woff2?|eot)(\?.*)?$/i.test(cleanUrl);

  if (isDirectFont) {
    try {
      const u = new URL(cleanUrl);
      const base = decodeURIComponent(path.basename(u.pathname)).replace(/\.[^.]+$/, "");
      label = base || "网链字体";
    } catch (_e) {
      label = "网链字体";
    }
  } else {
    // 在线 CSS 字体链接（如 ZeoSeven / Google Fonts），直接由主进程拉取解析真实 font-family
    try {
      const controller = new AbortController();
      const timer = setTimeout(() => controller.abort(), 6000);
      const resp = await fetch(cleanUrl, { signal: controller.signal });
      clearTimeout(timer);
      if (resp.ok) {
        const cssText = await resp.text();
        const famMatch = cssText.match(/font-family\s*:\s*['"]?([^'";}]+)['"]?/i);
        if (famMatch) family = famMatch[1].trim();
        const fullMatch = cssText.match(/(?:FullFontName|FontFamilyName)\s+([^\r\n*]+)/i);
        if (fullMatch) label = fullMatch[1].trim();
      }
    } catch (_e) {}

    if (!family) {
      const gm = cleanUrl.match(/family=([^:&]+)/i);
      if (gm) family = decodeURIComponent(gm[1]).replace(/\+/g, " ");
    }
    if (!label) label = family || "自定义网链字体";
  }

  const savedFonts = Array.isArray(prefs.font.savedFonts) ? [...prefs.font.savedFonts] : [];
  const existing = savedFonts.find((f) => f.type === "url" && f.url === cleanUrl);
  let targetId = "";
  if (existing) {
    if (family) existing.family = family;
    if (label) existing.label = label;
    targetId = existing.id;
  } else {
    targetId = `url_${Date.now()}`;
    savedFonts.push({
      id: targetId,
      type: "url",
      url: cleanUrl,
      family,
      label,
    });
  }

  setFont({ activeId: targetId, savedFonts });
  return { ok: true, id: targetId, label };
});

ipcMain.handle("pick-local-font", async () => {
  const res = await dialog.showOpenDialog({
    title: "选择本地字体文件",
    properties: ["openFile"],
    filters: [{ name: "字体文件", extensions: ["ttf", "otf", "woff", "woff2"] }],
  });
  if (res.canceled || !res.filePaths || res.filePaths.length === 0) return null;
  const srcFile = res.filePaths[0];
  fs.mkdirSync(FONTS_DIR, { recursive: true });
  const baseName = path.basename(srcFile);
  const destFile = path.join(FONTS_DIR, baseName);
  fs.copyFileSync(srcFile, destFile);
  const fileUrl = pathToFileURL(destFile).href;
  const label = baseName.replace(/\.[^.]+$/, "");

  const savedFonts = Array.isArray(prefs.font.savedFonts) ? [...prefs.font.savedFonts] : [];
  const existing = savedFonts.find((f) => f.type === "local" && f.url === fileUrl);
  let targetId = "";
  if (existing) {
    targetId = existing.id;
  } else {
    targetId = `local_${Date.now()}`;
    savedFonts.push({
      id: targetId,
      type: "local",
      url: fileUrl,
      label,
    });
  }

  setFont({ activeId: targetId, savedFonts });
  return { id: targetId, label, localFileUrl: fileUrl, localFileName: baseName };
});

ipcMain.handle("import-skin-pack", async () => {
  const res = await dialog.showOpenDialog({
    title: "选择 Live2D / BongoCat 模型压缩包 (.zip)",
    properties: ["openFile"],
    filters: [{ name: "模型压缩包 (ZIP)", extensions: ["zip"] }],
  });
  if (res.canceled || !res.filePaths || res.filePaths.length === 0) {
    return { ok: false, canceled: true };
  }
  const zipPath = res.filePaths[0];
  try {
    const resp = await fetch(`${BACKEND_HTTP}/api/skins/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ zip_path: zipPath }),
    });
    const data = await resp.json();
    if (!data || !data.ok || !data.skin) {
      return { ok: false, error: (data && data.error) || "导入失败" };
    }
    availableSkins = Array.isArray(data.skins) ? data.skins : availableSkins;
    prefs.skinId = data.skin.id;
    savePrefs();
    if (tray) tray.setImage(getTrayIcon());
    if (mainWindow && !mainWindow.isDestroyed()) {
      mainWindow.webContents.send("skins-reloaded", availableSkins, prefs.skinId);
    }
    broadcastSettings();
    showBubbleInWindow(`已导入并切换皮肤：${data.skin.name || data.skin.id}`, 4500);
    return { ok: true, skin: data.skin };
  } catch (err) {
    return { ok: false, error: `导入失败：${err && err.message ? err.message : err}` };
  }
});

ipcMain.on("sync-skins", (_event, skins, activeSkinId) => {
  availableSkins = Array.isArray(skins) ? skins : [];
  if (activeSkinId) prefs.skinId = activeSkinId;
  if (tray) tray.setImage(getTrayIcon());
});

ipcMain.on("sync-model-expressions", (_event, list) => {
  modelExpressions = Array.isArray(list) ? list : [];
  broadcastSettings();
});

ipcMain.on("toggle-model-expression", (_event, idx) => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("toggle-model-expression", idx);
  }
});

ipcMain.on("reset-model-expressions", () => {
  if (mainWindow && !mainWindow.isDestroyed()) {
    mainWindow.webContents.send("reset-model-expressions");
  }
});

ipcMain.handle("get-initial-state", () => ({
  ...prefs,
  modes: MODES,
}));

app.whenReady().then(() => {
  // 零公网样式/脚本阻塞拦截：禁止任何本地 UI 窗口因外部 CDN 超时而首屏白屏或隐形
  try {
    session.defaultSession.webRequest.onBeforeRequest(
      { urls: ["http://*/*", "https://*/*"] },
      (details, callback) => {
        const url = String(details.url || "");
        const isLocal = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?(\/|$)/i.test(url);
        const rtype = details.resourceType;
        const savedFonts = (prefs && prefs.font && Array.isArray(prefs.font.savedFonts)) ? prefs.font.savedFonts : [];
        const isUserSavedFont = savedFonts.some((f) => f && f.type === "url" && f.url && url.startsWith(String(f.url).trim()));
        if (!isLocal && !isUserSavedFont && (rtype === "stylesheet" || rtype === "script")) {
          logFrontendEvent("NET-BLOCK", `拦截外部阻塞资源 (${rtype}): ${url}`);
          callback({ cancel: true });
          return;
        }
        callback({ cancel: false });
      }
    );
  } catch (err) {
    logFrontendEvent("NET-BLOCK-INIT-ERR", String(err && err.message ? err.message : err));
  }

  createWindow();
  ensureChatWindow();
  ensureDockWindow();
  setTimeout(() => {
    ensureWarmScreenshotWindow().catch((err) => {
      console.warn("[screenshot] 预热隐藏截图窗失败:", err && err.message ? err.message : err);
    });
  }, 1800);
  ensureBubbleWindow();
  ensureMenuWindow();
  createTray();

  // 全局零依赖硬入口快捷键：无论渲染层处于何种状态，Alt+Q 均可直达聊天窗
  try {
    globalShortcut.register("Alt+Q", () => {
      toggleChatWindow();
    });
  } catch (err) {
    logFrontendEvent("SHORTCUT-ERR", String(err && err.message ? err.message : err));
  }
});

app.on("will-quit", () => {
  try {
    globalShortcut.unregisterAll();
  } catch (_e) {}
});

app.on("window-all-closed", () => {
  app.quit();
});
