const BACKEND_HTTP = "http://127.0.0.1:8765";
const BACKEND_WS = "ws://127.0.0.1:8765/ws";

const l2dStageEl = document.getElementById("l2d-stage");
const l2dBgImgEl = document.getElementById("l2d-bg-img");
const l2dHandImgEl = document.getElementById("l2d-hand-img");
const canvas = document.getElementById("live2d-canvas");
const mediaStageEl = document.getElementById("media-stage");
const mediaImgEl = document.getElementById("media-img");
const mediaVideoEl = document.getElementById("media-video");

const workBadgeEl = document.getElementById("work-badge");
const workBadgeTipEl = document.getElementById("work-badge-tip");
let dockVisible = false;
let dockHideRequested = false;
let lastDockButtonRects = [];
let activeWorkState = null;
let workBadgeTickTimer = null;
let workBadgeBaseElapsed = 0;
let workBadgeSyncedAt = 0;
let activeBubbleInfo = { visible: false, dock: "", rect: null };

function rectsOverlap(a, b, pad = 8) {
  if (!a || !b) return false;
  return !(
    a.right + pad <= b.left ||
    a.left - pad >= b.right ||
    a.bottom + pad <= b.top ||
    a.top - pad >= b.bottom
  );
}

function formatElapsedCompact(sec) {
  const s = Math.max(0, Math.floor(Number(sec) || 0));
  if (s < 60) return s > 0 ? `${s}秒` : "";
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return rem > 0 ? `${m}分${rem}秒` : `${m}分`;
}

function getVisibleHoverButtonRects() {
  if (!dockVisible || !lastDockButtonRects.length) return [];
  return lastDockButtonRects.slice();
}

function getHeadVisualBounds(r) {
  const isChibi = currentMode === "chibi";
  const headBottom = r.top + r.height * (isChibi ? 0.44 : 0.22);
  let headLeft = r.left + r.width * (isChibi ? 0.14 : 0.27);
  let headRight = r.right - r.width * (isChibi ? 0.14 : 0.27);
  let headTop = r.top;

  // 对纯立绘 Live2D 模型直接采样离屏 Alpha 像素掩码，精准获取头部/头饰真实左右上边缘
  if (
    currentEngine === "live2d" &&
    !bongoState.bgUrl &&
    window.HajimiCubism5Engine &&
    window.HajimiCubism5Engine.isPixelOpaqueAt
  ) {
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    const step = 4;
    for (let y = Math.floor(r.top); y <= Math.ceil(headBottom); y += step) {
      for (let x = Math.floor(r.left); x <= Math.ceil(r.right); x += step) {
        if (window.HajimiCubism5Engine.isPixelOpaqueAt(x, y)) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
        }
      }
    }
    if (minX < maxX && minY < Infinity) {
      headLeft = minX;
      headRight = maxX;
      headTop = minY;
    }
  }
  return { left: headLeft, right: headRight, top: headTop, bottom: headBottom };
}

function boxTouchesOpaqueCharacter(box) {
  if (
    currentEngine !== "live2d" ||
    bongoState.bgUrl ||
    !window.HajimiCubism5Engine ||
    !window.HajimiCubism5Engine.isPixelOpaqueAt
  ) {
    return false;
  }
  const step = 6;
  const x0 = Math.floor(box.left - 3);
  const x1 = Math.ceil(box.right + 3);
  const y0 = Math.floor(box.top - 3);
  const y1 = Math.ceil(box.bottom + 3);
  for (let y = y0; y <= y1; y += step) {
    for (let x = x0; x <= x1; x += step) {
      if (window.HajimiCubism5Engine.isPixelOpaqueAt(x, y)) {
        return true;
      }
    }
  }
  return false;
}

function getPetOverlayScale() {
  const s = Math.max(0.5, Math.min(1.5, Number(currentScale) || 1.0));
  const base = s <= 1.0 ? 0.72 + (s - 0.5) * 0.56 : 1.0 + (s - 1.0) * 0.44;
  const modeFactor = currentMode === "chibi" ? 0.9 : 1.0;
  return Math.round(base * modeFactor * 1000) / 1000;
}

function getTorsoBandBounds(r) {
  const isChibi = currentMode === "chibi";
  const yTop = r.top + r.height * (isChibi ? 0.25 : 0.24);
  const yBot = r.top + r.height * (isChibi ? 0.85 : 0.74);
  let bandLeft = r.left;
  let bandRight = r.right;
  if (
    currentEngine === "live2d" &&
    !bongoState.bgUrl &&
    window.HajimiCubism5Engine &&
    window.HajimiCubism5Engine.isPixelOpaqueAt
  ) {
    let minX = Infinity;
    let maxX = -Infinity;
    const step = 5;
    for (let y = Math.floor(yTop); y <= Math.ceil(yBot); y += step) {
      for (let x = Math.floor(r.left); x <= Math.ceil(r.right); x += step) {
        if (window.HajimiCubism5Engine.isPixelOpaqueAt(x, y)) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
        }
      }
    }
    if (minX < maxX) {
      bandLeft = minX;
      bandRight = maxX;
    }
  }
  return { left: bandLeft, right: bandRight };
}

function positionWorkBadge() {
  if (!workBadgeEl || workBadgeEl.classList.contains("hidden")) return;
  const r = getCharacterRect();
  if (!r) return;
  const badgeScale = getPetOverlayScale();
  workBadgeEl.style.setProperty("--badge-scale", String(badgeScale));
  const bw = Math.round(38 * badgeScale);
  const bh = Math.round(35 * badgeScale);
  const gap = Math.max(3, Math.round(4 * badgeScale));
  const margin = 6;
  const head = getHeadVisualBounds(r);
  const clamp = (rawX, rawY, side = "left") => {
    const x = Math.max(margin, Math.min(window.innerWidth - bw - margin, Math.round(rawX)));
    const y = Math.max(margin, Math.min(window.innerHeight - bh - margin, Math.round(rawY)));
    return { left: x, top: y, right: x + bw, bottom: y + bh, side };
  };

  // 按人物真实头部轮廓紧贴脑袋左上方（像漫画思考气泡一样自然贴近，同时 0 遮挡头发/头饰）
  const headBox = { left: head.left, top: head.top, right: head.right, bottom: head.bottom };
  const liftY = Math.round(9 * badgeScale);
  const candidates = [
    clamp(head.left - bw - gap, head.top - liftY, "left"),                                // 1. 脑袋左上方贴近位（默认）
    clamp(head.left - bw - gap - 2, head.top + Math.round(4 * badgeScale), "left"),       // 2. 左耳侧上方
    clamp(head.left - bw + 2, head.top - bh - gap, "left"),                               // 3. 左头顶偏上
    clamp(head.left - bw - gap - 4, head.top + Math.round(r.height * 0.08), "left"),      // 4. 左侧面颊外侧
    clamp(head.right + gap, head.top - liftY, "right"),                                   // 5. 右脑侧上方（左侧受阻时备选）
    clamp(r.left - bw - gap - 4, head.top, "left"),                                       // 6. 整身左侧兜底
  ];

  const obstacles = [];
  if (activeBubbleInfo.visible && activeBubbleInfo.rect) {
    obstacles.push(activeBubbleInfo.rect);
  }
  const fabRects = getVisibleHoverButtonRects();
  for (const fr of fabRects) obstacles.push(fr);

  // 第一优先级：绝对不碰人物头部轮廓和真实不透明像素；第二优先级：避开回复气泡与悬浮按钮
  const nonOccluding = candidates.filter(
    (cand) => !rectsOverlap(cand, headBox, 2) && !boxTouchesOpaqueCharacter(cand)
  );
  const pool = nonOccluding.length > 0 ? nonOccluding : candidates;
  let chosen = pool[0];
  for (const cand of pool) {
    const hit = obstacles.some((obs) => rectsOverlap(cand, obs, 6));
    if (!hit) {
      chosen = cand;
      break;
    }
  }
  workBadgeEl.classList.toggle("side-right", chosen.side === "right");
  // 若左侧剩余空间不足以向左展开悬停计时条，则自动切到云朵正上方展开
  const tipRoom = Math.round(108 * badgeScale);
  const needAbove = chosen.side === "left"
    ? chosen.left < tipRoom
    : (window.innerWidth - chosen.right) < tipRoom;
  workBadgeEl.classList.toggle("tip-above", needAbove);
  workBadgeEl.style.left = `${chosen.left}px`;
  workBadgeEl.style.top = `${chosen.top}px`;
}

// -------------------- 手账未读/待审批常驻小徽章 --------------------
const journalBadgeEl = document.getElementById("journal-badge");
const journalBadgeNumEl = document.getElementById("journal-badge-num");
const journalBadgeTipEl = document.getElementById("journal-badge-tip");
let currentJournalSummary = {
  total: 0,
  unread_diaries: 0,
  pending_todos: 0,
  pending_growth: 0,
  suggested_tab: "todos",
  journal_enabled: true,
  proactive_dnd: false,
  journal_badge_in_dnd: true,
};

function positionJournalBadge() {
  if (!journalBadgeEl || journalBadgeEl.classList.contains("hidden")) return;
  const r = getCharacterRect();
  if (!r) return;
  const badgeScale = getPetOverlayScale();
  journalBadgeEl.style.setProperty("--badge-scale", String(badgeScale));
  const bw = Math.round(38 * badgeScale);
  const bh = Math.round(38 * badgeScale);
  const gap = Math.max(5, Math.round(7 * badgeScale));
  const margin = 8;
  const head = getHeadVisualBounds(r);
  const band = getTorsoBandBounds(r);
  const clamp = (rawX, rawY, side = "left") => {
    const x = Math.max(margin, Math.min(window.innerWidth - bw - margin, Math.round(rawX)));
    const y = Math.max(margin, Math.min(window.innerHeight - bh - margin, Math.round(rawY)));
    return { left: x, top: y, right: x + bw, bottom: y + bh, side };
  };
  const candidates = [
    clamp(band.left - bw - gap, head.bottom + Math.round(r.height * 0.06), "left"),
    clamp(r.left - bw - gap, r.top + Math.round(r.height * 0.36), "left"),
    clamp(band.left - bw - gap, r.top + Math.round(r.height * 0.52), "left"),
    clamp(band.right + gap, r.top + Math.round(r.height * 0.42), "right"),
    clamp(r.right + gap, r.top + Math.round(r.height * 0.56), "right"),
  ];
  const obstacles = [];
  if (workBadgeEl && !workBadgeEl.classList.contains("hidden")) {
    const wb = workBadgeEl.getBoundingClientRect();
    if (wb.width > 0 && wb.height > 0) obstacles.push(wb);
  }
  if (activeBubbleInfo.visible && activeBubbleInfo.rect) {
    obstacles.push(activeBubbleInfo.rect);
  }
  for (const fr of getVisibleHoverButtonRects()) obstacles.push(fr);

  const nonOccluding = candidates.filter((cand) => !boxTouchesOpaqueCharacter(cand));
  const pool = nonOccluding.length > 0 ? nonOccluding : candidates;
  let chosen = pool[0];
  for (const cand of pool) {
    if (!obstacles.some((obs) => rectsOverlap(cand, obs, 6))) {
      chosen = cand;
      break;
    }
  }
  journalBadgeEl.classList.toggle("side-right", chosen.side === "right");
  journalBadgeEl.style.left = `${chosen.left}px`;
  journalBadgeEl.style.top = `${chosen.top}px`;
}

function updateJournalBadge(summary) {
  if (!journalBadgeEl) return;
  if (summary && typeof summary === "object") {
    currentJournalSummary = { ...currentJournalSummary, ...summary };
  }
  const s = currentJournalSummary;
  const total = Number(s.total || 0);
  const enabled = s.journal_enabled !== false;
  const dnd = Boolean(s.proactive_dnd);
  const showInDnd = s.journal_badge_in_dnd !== false;
  const shouldShow = enabled && total > 0 && (!dnd || showInDnd);
  if (!shouldShow) {
    journalBadgeEl.classList.add("hidden");
    return;
  }
  if (journalBadgeNumEl) {
    journalBadgeNumEl.textContent = total > 9 ? "9+" : String(total);
  }
  const parts = [];
  if (s.pending_todos > 0) parts.push(`${s.pending_todos}条待审待办`);
  if (s.pending_growth > 0) parts.push(`${s.pending_growth}条待审成长`);
  if (s.unread_diaries > 0) parts.push(`${s.unread_diaries}篇新日记`);
  const tipText = parts.length > 0 ? `手账：${parts.join(" · ")}` : "她的手账有新动态";
  if (journalBadgeTipEl) journalBadgeTipEl.textContent = tipText;
  journalBadgeEl.title = `${tipText}（点击直达）`;
  journalBadgeEl.classList.remove("hidden");
  requestAnimationFrame(positionJournalBadge);
}

async function refreshJournalBadge() {
  try {
    const r = await fetch(`${BACKEND_HTTP}/api/journal/badge`);
    if (!r.ok) return;
    const d = await r.json();
    if (d && d.ok && d.summary) {
      updateJournalBadge(d.summary);
    }
  } catch (err) {
    console.warn("拉取手账徽章状态失败:", err);
  }
}

if (journalBadgeEl) {
  journalBadgeEl.addEventListener("click", (e) => {
    e.stopPropagation();
    const tab = (currentJournalSummary && currentJournalSummary.suggested_tab) || "todos";
    if (window.hajimiAPI && window.hajimiAPI.toggleJournalWindow) {
      window.hajimiAPI.toggleJournalWindow(true, tab);
    }
  });
}

function updateDynamicTopLayout() {
  positionHoverActions();
  positionWorkBadge();
}

function renderWorkBadgeText() {
  if (!activeWorkState || !workBadgeEl) return;
  const who = activeWorkState.display_who || "哈基米";
  const waiting = Boolean(activeWorkState.waiting_user);
  const liveSec = Math.max(
    0,
    workBadgeBaseElapsed + Math.floor((Date.now() - workBadgeSyncedAt) / 1000)
  );
  const elapsedTxt = formatElapsedCompact(liveSec);
  const shortLabel = waiting ? "待确认" : (elapsedTxt ? `思考中 ${elapsedTxt}` : "思考中");
  const fullLabel = waiting
    ? "等待你在 AGY 确认"
    : `${who}${activeWorkState.stage_hint || "正在思考中"}${elapsedTxt ? " · " + elapsedTxt : ""}`;
  if (workBadgeTipEl) workBadgeTipEl.textContent = shortLabel;
  workBadgeEl.title = `${fullLabel}（点击切去 AGY）`;
}

function updateWorkBadge(state) {
  if (!workBadgeEl) return;
  if (!state || !state.active) {
    activeWorkState = null;
    if (workBadgeTickTimer) {
      clearInterval(workBadgeTickTimer);
      workBadgeTickTimer = null;
    }
    workBadgeEl.classList.add("hidden");
    workBadgeEl.classList.remove("waiting");
    return;
  }
  activeWorkState = { ...state };
  workBadgeBaseElapsed = Math.max(0, Math.floor(Number(state.elapsed_sec) || 0));
  workBadgeSyncedAt = Date.now();
  const waiting = Boolean(state.waiting_user);
  workBadgeEl.classList.toggle("waiting", waiting);
  workBadgeEl.classList.remove("hidden");
  renderWorkBadgeText();
  if (!workBadgeTickTimer) {
    workBadgeTickTimer = setInterval(renderWorkBadgeText, 1000);
  }
  requestAnimationFrame(updateDynamicTopLayout);
}

if (workBadgeEl) {
  workBadgeEl.addEventListener("mousedown", (e) => e.stopPropagation());
  workBadgeEl.addEventListener("click", (e) => {
    e.stopPropagation();
    window.hajimiAPI.openAgyWindow();
  });
}

// 预留给后续 TTS / VoiceStudio 语音条播放器的真实音频振幅口型同步钩子（0..1）
window.driveMouthByAudioLevel = (level01) => {
  const v = Math.max(0, Math.min(1, Number(level01) || 0));
  bongoState.mouthTarget = v;
};

// 统一语音播报 + Web Audio 真实音频口型同步 + 后台任务轻提示音
const hajimiVoicePlayer = (() => {
  let voiceCfg = {
    playback: {
      enabled: true,
      auto_play_voice_note: false,
      auto_speak_chat: false,
      auto_speak_poke: false,
      max_auto_chars: 200,
      task_done_chime: true,
      task_done_voice: false,
      volume: 0.85,
    },
  };
  let activeAudio = null;
  let activeVoiceNoteId = "";
  let audioCtx = null;
  let analyser = null;
  let sourceNode = null;
  let lipSyncRaf = 0;
  let activeReqSeq = 0;

  function emitPlaybackState(id, playing) {
    if (window.hajimiAPI && window.hajimiAPI.notifyVoicePlaybackState) {
      window.hajimiAPI.notifyVoicePlaybackState({ id: id || "", playing: Boolean(playing) });
    }
  }

  async function refreshConfig() {
    try {
      const resp = await fetch(`${BACKEND_HTTP}/api/voice/status`);
      if (resp.ok) {
        const data = await resp.json();
        if (data && data.ok) voiceCfg = data;
      }
    } catch (err) {
      console.error("[voice] 拉取语音配置失败:", err);
    }
  }

  function stop() {
    activeReqSeq += 1;
    const prevId = activeVoiceNoteId;
    activeVoiceNoteId = "";
    if (lipSyncRaf) {
      cancelAnimationFrame(lipSyncRaf);
      lipSyncRaf = 0;
    }
    if (activeAudio) {
      try {
        activeAudio.pause();
        activeAudio.src = "";
      } catch (err) {
        console.error("[voice] 停止音频失败:", err);
      }
      activeAudio = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch (_e) {}
      sourceNode = null;
    }
    window.driveMouthByAudioLevel(0);
    if (prevId) emitPlaybackState(prevId, false);
  }

  async function playUrl(audioUrl, noteId = "") {
    const url = String(audioUrl || "").trim();
    if (!url) return;
    if (noteId && activeVoiceNoteId === noteId && activeAudio && !activeAudio.paused) {
      stop();
      return;
    }
    stop();
    const mySeq = activeReqSeq;
    const pb = (voiceCfg && voiceCfg.playback) || {};
    try {
      const audioEl = new Audio();
      audioEl.crossOrigin = "anonymous";
      audioEl.src = url;
      audioEl.volume = Math.max(0, Math.min(1, Number(pb.volume ?? 0.85)));
      activeAudio = audioEl;
      activeVoiceNoteId = noteId || url;
      emitPlaybackState(activeVoiceNoteId, true);
      audioEl.addEventListener("ended", () => {
        if (activeAudio === audioEl) stop();
      });
      audioEl.addEventListener("error", () => {
        if (activeAudio === audioEl) stop();
      });
      startLipSyncLoop(audioEl);
      if (mySeq !== activeReqSeq) {
        stop();
        return;
      }
      await audioEl.play();
    } catch (err) {
      console.error("[voice] 播放语音条失败:", err);
      stop();
    }
  }

  function playTaskDoneChime() {
    const pb = (voiceCfg && voiceCfg.playback) || {};
    if (pb.task_done_chime === false) return;
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
      const now = audioCtx.currentTime;
      const vol = Math.max(0.05, Math.min(0.4, Number(pb.volume ?? 0.85) * 0.28));
      const notes = [880, 1174.66, 1318.51];
      notes.forEach((freq, idx) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = "sine";
        osc.frequency.setValueAtTime(freq, now + idx * 0.085);
        gain.gain.setValueAtTime(0.0001, now + idx * 0.085);
        gain.gain.exponentialRampToValueAtTime(vol, now + idx * 0.085 + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + idx * 0.085 + 0.36);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + idx * 0.085);
        osc.stop(now + idx * 0.085 + 0.38);
      });
    } catch (err) {
      console.error("[voice] 播放任务完成提示音失败:", err);
    }
  }

  function startLipSyncLoop(audioEl) {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === "suspended") audioCtx.resume().catch(() => {});
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      sourceNode = audioCtx.createMediaElementSource(audioEl);
      sourceNode.connect(analyser);
      analyser.connect(audioCtx.destination);
      const dataArr = new Uint8Array(analyser.fftSize);
      const tick = () => {
        if (!activeAudio || activeAudio.paused || activeAudio.ended) {
          window.driveMouthByAudioLevel(0);
          lipSyncRaf = 0;
          return;
        }
        analyser.getByteTimeDomainData(dataArr);
        let sumSq = 0;
        for (let i = 0; i < dataArr.length; i++) {
          const n = (dataArr[i] - 128) / 128;
          sumSq += n * n;
        }
        const rms = Math.sqrt(sumSq / dataArr.length);
        const level = Math.min(1, Math.max(0, (rms - 0.015) * 4.8));
        window.driveMouthByAudioLevel(level);
        if (typeof virtualRig === "object" && virtualRig) {
          virtualRig.speakingUntilMs = performance.now() + 260;
        }
        lipSyncRaf = requestAnimationFrame(tick);
      };
      lipSyncRaf = requestAnimationFrame(tick);
    } catch (err) {
      console.error("[voice] 启动音频口型同步失败:", err);
    }
  }

  async function speak(text, opts = {}) {
    const raw = String(text || "").trim();
    if (!raw) return;
    const pb = (voiceCfg && voiceCfg.playback) || {};
    const manual = Boolean(opts.manual);
    if (!manual) {
      if (!pb.enabled) return;
      if (opts.trigger === "chat" && !pb.auto_speak_chat) return;
      if (opts.trigger === "poke" && !pb.auto_speak_poke) return;
      if (opts.trigger === "task_done" && !pb.task_done_voice) return;
    }

    stop();
    const mySeq = activeReqSeq;
    try {
      const resp = await fetch(`${BACKEND_HTTP}/api/voice/synthesize`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: raw,
          character_id: opts.character_id || "",
          voice_id: opts.voice_id || "",
          force_full: Boolean(opts.force_full || manual),
        }),
      });
      if (!resp.ok || mySeq !== activeReqSeq) return;
      const data = await resp.json();
      if (!data || !data.ok || !data.audio_url || mySeq !== activeReqSeq) {
        if (data && data.error) console.warn("[voice] 合成跳过:", data.error);
        return;
      }
      const audioEl = new Audio();
      audioEl.crossOrigin = "anonymous";
      audioEl.src = data.audio_url;
      audioEl.volume = Math.max(0, Math.min(1, Number(pb.volume ?? 0.85)));
      activeAudio = audioEl;
      audioEl.addEventListener("ended", () => {
        if (activeAudio === audioEl) stop();
      });
      audioEl.addEventListener("error", () => {
        if (activeAudio === audioEl) stop();
      });
      startLipSyncLoop(audioEl);
      await audioEl.play();
    } catch (err) {
      console.error("[voice] 播报失败:", err);
      window.driveMouthByAudioLevel(0);
    }
  }

  function getConfig() {
    return voiceCfg;
  }

  refreshConfig();
  return { speak, playUrl, stop, playTaskDoneChime, refreshConfig, getConfig };
})();
window.hajimiVoicePlayer = hajimiVoicePlayer;

// 可拓展悬停快捷动作注册表：后续新增快捷功能只需调用 registerHoverAction({...})
const HOVER_ACTION_REGISTRY = [
  {
    id: "chat",
    tip: () => "聊聊天",
    ariaLabel: "和哈基米聊天",
    svg: `<svg viewBox="0 0 52 52" class="hand-svg">
      <defs>
        <linearGradient id="handBubbleFill" x1="10%" y1="10%" x2="90%" y2="90%">
          <stop offset="0%" stop-color="#fdf4ff"/>
          <stop offset="55%" stop-color="#e9d5ff"/>
          <stop offset="100%" stop-color="#c4b5fd"/>
        </linearGradient>
        <linearGradient id="handStarFill" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#f9a8d4"/>
          <stop offset="55%" stop-color="#a78bfa"/>
          <stop offset="100%" stop-color="#7dd3fc"/>
        </linearGradient>
      </defs>
      <path d="M12.5 16.5 C11.5 11.2 17.8 8.2 26.2 8.6 C34.8 9 41.2 12.8 40.8 20.5 C40.4 27.6 34.4 31.8 25.5 31.6 C22.5 31.5 19.8 31 17.6 30.2 L10.2 34.4 L12.8 27.2 C11.2 24.4 11.4 20.2 12.5 16.5 Z"
            fill="url(#handBubbleFill)" stroke="#3d2466" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M16.5 13.8 C19.5 12.1 24.5 11.6 28.5 12.2" fill="none" stroke="#ffffff" stroke-width="2" stroke-linecap="round" opacity="0.9"/>
      <circle cx="20.2" cy="20.4" r="2.1" fill="#5b3496"/>
      <circle cx="26.2" cy="20.0" r="2.1" fill="#7c3aed"/>
      <circle cx="32.2" cy="20.4" r="2.1" fill="#db2777"/>
      <path d="M40.5 4.2 C41.3 8.2 43.8 10.7 47.8 11.5 C43.8 12.3 41.3 14.8 40.5 18.8 C39.7 14.8 37.2 12.3 33.2 11.5 C37.2 10.7 39.7 8.2 40.5 4.2 Z"
            fill="url(#handStarFill)" stroke="#3d2466" stroke-width="1.8" stroke-linejoin="round"/>
    </svg>`,
    onClick: () => window.hajimiAPI.toggleChatWindow(),
  },
  {
    id: "prompts",
    tip: () => "快捷提示词",
    ariaLabel: "打开快捷提示词本",
    svg: `<svg viewBox="0 0 52 52" class="hand-svg">
      <defs>
        <linearGradient id="handClipFill" x1="10%" y1="5%" x2="90%" y2="95%">
          <stop offset="0%" stop-color="#fff7fe"/>
          <stop offset="55%" stop-color="#f3e8ff"/>
          <stop offset="100%" stop-color="#fbcfe8"/>
        </linearGradient>
      </defs>
      <rect x="11.5" y="11" width="28" height="33" rx="6.5" fill="url(#handClipFill)" stroke="#3d2466" stroke-width="2.4" stroke-linejoin="round"/>
      <path d="M19.5 8 C19.5 6.3 21.5 5.4 25.5 5.4 C29.5 5.4 31.5 6.3 31.5 8 L31.5 13.2 L19.5 13.2 Z"
            fill="#f9a8d4" stroke="#3d2466" stroke-width="2.2" stroke-linejoin="round"/>
      <path d="M18 21.5 H33 M18 28.5 H31 M18 35.2 H27.2" fill="none" stroke="#5b3496" stroke-width="2.4" stroke-linecap="round"/>
      <path d="M40.8 29.5 C41.4 32.8 43.2 34.6 46.5 35.2 C43.2 35.8 41.4 37.6 40.8 40.9 C40.2 37.6 38.4 35.8 35.1 35.2 C38.4 34.6 40.2 32.8 40.8 29.5 Z"
            fill="#c084fc" stroke="#3d2466" stroke-width="1.6" stroke-linejoin="round"/>
    </svg>`,
    onClick: () => window.hajimiAPI.togglePromptsWindow(),
  },
  {
    id: "props",
    tip: () => "切换互动道具",
    ariaLabel: "切换互动道具",
    svg: "",
    onClick: () => {},
  },
];

window.registerHoverAction = function (actionDef) {
  if (!actionDef || !actionDef.id) return;
  const idx = HOVER_ACTION_REGISTRY.findIndex((a) => a.id === actionDef.id);
  if (idx >= 0) HOVER_ACTION_REGISTRY[idx] = actionDef;
  else HOVER_ACTION_REGISTRY.push(actionDef);
  positionHoverActions();
};

let live2dReady = false;
let currentModel = null;
let currentAvatarProfile = null;
let currentTouchProp = "hand";
const hoverPartBadgeEl = document.getElementById("hover-part-badge");

function applyTouchPropCursorClass(propId) {
  const valid = ["hand", "feather", "wand", "whip"];
  currentTouchProp = valid.includes(propId) ? propId : "hand";
  document.body.classList.remove("cursor-prop-hand", "cursor-prop-feather", "cursor-prop-wand", "cursor-prop-whip");
  document.body.classList.add(`cursor-prop-${currentTouchProp}`);
}
applyTouchPropCursorClass("hand");

function hideHoverPartBadge() {
  if (!hoverPartBadgeEl) return;
  hoverPartBadgeEl.classList.add("hidden");
}

function updateHoverPartBadge(clientX, clientY, part) {
  if (!hoverPartBadgeEl || !part || !part.label) {
    hideHoverPartBadge();
    return;
  }
  const propInfo = window.HajimiAvatarProfile
    ? window.HajimiAvatarProfile.getProp(currentTouchProp)
    : { shortLabel: "手" };
  hoverPartBadgeEl.innerHTML = `<span class="hpb-prop">${propInfo.shortLabel}</span><span class="hpb-sep">·</span><span class="hpb-part">${part.label}</span>`;
  hoverPartBadgeEl.classList.remove("hidden");
  const bw = hoverPartBadgeEl.offsetWidth || 84;
  const bh = hoverPartBadgeEl.offsetHeight || 24;
  const pad = 10;
  let tx = clientX + 18;
  let ty = clientY - bh - 10;
  if (tx + bw + pad > window.innerWidth) tx = Math.max(pad, clientX - bw - 16);
  if (ty < pad) ty = Math.min(window.innerHeight - bh - pad, clientY + 20);
  // 若悬停快捷图标可见且默认右上角位置与图标重叠，自动翻到光标左侧避让
  if (dockVisible && lastDockButtonRects.length) {
    const candidate = { left: tx, top: ty, right: tx + bw, bottom: ty + bh };
    const hitDock = lastDockButtonRects.some((br) => rectsOverlap(candidate, br, 10));
    if (hitDock) {
      tx = Math.max(pad, clientX - bw - 18);
    }
  }
  hoverPartBadgeEl.style.transform = `translate3d(${Math.round(tx)}px, ${Math.round(ty)}px, 0)`;
}

const avatarDirector = window.HajimiAvatarDirector
  ? window.HajimiAvatarDirector.createAvatarDirector({
      onReleaseGesture: () => {
        // 当语音提前结束时，若仍有进行中的手势定时器，平滑触发一次正常收回（绝不与原定时器重复撞车）
        if (bongoState.tempActionTimer && typeof releaseCurrentAutoMotionNow === "function") {
          releaseCurrentAutoMotionNow();
        }
      },
    })
  : null;

async function refreshAvatarProfile(skinId, engine, slot, model) {
  let manifest = null;
  try {
    const resp = await fetch(`${BACKEND_HTTP}/api/avatar/active-skin`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skin_id: skinId || "" }),
    });
    if (resp.ok) {
      const data = await resp.json();
      manifest = data && data.manifest ? data.manifest : null;
    }
  } catch (_err) {}

  if (window.HajimiAvatarProfile) {
    currentAvatarProfile = window.HajimiAvatarProfile.createAvatarProfile({
      skinId,
      engine,
      skinSlot: slot,
      model,
      manifest,
    });
    // 过滤与配对 .motion3.json 冲突的静态开关 .exp3.json（如 竖食指开/关）
    if (Array.isArray(bongoState.expressions) && bongoState.expressions.length > 0) {
      const beforeCount = bongoState.expressions.length;
      bongoState.expressions = bongoState.expressions.filter(
        (ex) => !(ex && ex.kind !== "motion" && currentAvatarProfile.isConflictExpression(ex.name))
      );
      if (bongoState.expressions.length !== beforeCount) {
        pushModelExpressionsToMenu();
      }
    }
    console.info(
      `[avatar-profile] skin=${skinId} driver=${currentAvatarProfile.driverType} blush=${currentAvatarProfile.blushParamId || "none"} eyeXInv=${currentAvatarProfile.eyeBallXInverted} smileDecouple=${currentAvatarProfile.mouthSmileConflict} hasTap=${currentAvatarProfile.hasTapMotion}`
    );
  }
}
let currentEngine = "media";
let currentMode = "full";
let currentSkinId = "hajimi-official";
let currentScale = 1.0;
let currentGazeMode = "smart"; // "smart"(灵动) | "follow"(专注跟随) | "free"(自由待机)
let currentIdleExprMode = "calm"; // "off"(关闭) | "calm"(安静 20~40s) | "lively"(活泼 10~20s)
let currentTouchNotifyAI = true; // 摸一摸/戳一戳是否同步通知 AI（纯代码即时反应始终生效）
let currentTouchComboGapMs = 1000; // 连戳允许间隔（默认 1000ms，支持测手速自校准）
let currentBrain = { permissionMode: "full", modelTier: "auto" };
let chatOpen = false;
let currentChatMode = "bubble";
let modesConfig = {
  chibi: { baseW: 262, baseH: 282 },
  full: { baseW: 352, baseH: 507 },
};
let skinsList = [];
let skinsMap = {};
let coreUrl = "";
let ws = null;
let hoverHideTimer = null;
let isDragging = false;
let dragMoved = false;
let dragStartClient = { x: 0, y: 0 };
let lastIgnoreState = null;
let activeStreamMessageId = null;
let currentStreamText = "";

function loadScript(src) {
  return new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = src;
    s.onload = resolve;
    s.onerror = () => reject(new Error(`脚本加载失败: ${src}`));
    document.head.appendChild(s);
  });
}

async function ensureLive2DInitialized() {
  if (live2dReady) return;
  if (!window.Live2DCubismCore) {
    await loadScript(coreUrl);
  }
  if (!window.HajimiCubism5Engine) {
    throw new Error("Cubism 5 引擎未加载");
  }
  window.HajimiCubism5Engine.init(canvas);
  live2dReady = true;
}

function showBubble(text, autoHideMs = 9000, options = {}) {
  // 弹出气泡前立即同步最新人物坐标，确保气泡紧贴当前缩放后的猫耳正上方
  reportCharRectToMain();
  window.hajimiAPI.showBubble(text, autoHideMs, options);
}

let mouseIgnoreReleaseTimer = null;
function setMouseIgnore(ignore) {
  const next = Boolean(ignore);
  if (!next) {
    if (mouseIgnoreReleaseTimer) {
      clearTimeout(mouseIgnoreReleaseTimer);
      mouseIgnoreReleaseTimer = null;
    }
    if (lastIgnoreState === false) return;
    lastIgnoreState = false;
    window.hajimiAPI.setIgnoreMouse(false);
    return;
  }
  if (lastIgnoreState === true) return;
  if (mouseIgnoreReleaseTimer) return;
  // 切回穿透做 90ms 短防抖，防止鼠标在边缘微动时反复触发 Windows SetWindowLong 引发 DWM 重排
  mouseIgnoreReleaseTimer = setTimeout(() => {
    mouseIgnoreReleaseTimer = null;
    if (lastIgnoreState === true) return;
    lastIgnoreState = true;
    window.hajimiAPI.setIgnoreMouse(true);
  }, 90);
}

function syncInputWatcherMode() {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const mode = currentEngine === "live2d" && bongoState.active && bongoState.isBongo ? "full" : "cursor_only";
  try {
    ws.send(JSON.stringify({ type: "input_mode", mode }));
  } catch (_e) {}
}

function getCharacterRect() {
  if (currentEngine === "media") {
    const activeEl = !mediaVideoEl.classList.contains("hidden") ? mediaVideoEl : mediaImgEl;
    if (!activeEl || activeEl.classList.contains("hidden")) return null;
    const r = activeEl.getBoundingClientRect();
    if (r.width <= 10 || r.height <= 10) return null;
    return r;
  }
  if (currentEngine === "live2d" && currentModel) {
    const b = bongoState.bgUrl
      ? currentModel.getCanvasBounds()
      : currentModel.getDisplayBounds();
    if (!b || b.width <= 10 || b.height <= 10) return null;
    return b;
  }
  return null;
}

function reportCharRectToMain() {
  const r = getCharacterRect();
  if (!r) return;
  const head = getHeadVisualBounds(r);
  const band = getTorsoBandBounds(r);
  window.hajimiAPI.reportCharRect({
    left: Math.round(r.left),
    top: Math.round(r.top),
    width: Math.round(r.width),
    height: Math.round(r.height),
    headTop: Math.round(head.top),
    bandLeft: Math.round(band.left),
    bandRight: Math.round(band.right),
  });
}

// 在充裕透明画布内直接应用人物目标尺寸（60% ~ 150%，原 75% 为新 100% 标准）
function applyCharacterScale() {
  const cfg = modesConfig[currentMode] || modesConfig.full;
  const targetH = Math.round(cfg.baseH * currentScale);
  mediaStageEl.style.setProperty("--char-h", `${targetH}px`);

  if (currentEngine === "live2d" && currentModel) {
    fitLive2DModel(currentModel, currentMode);
  }

  requestAnimationFrame(() => {
    positionHoverActions();
    positionWorkBadge();
    positionJournalBadge();
    reportCharRectToMain();
  });
  // 等 Live2D 离屏像素掩码完成新一帧缩放重绘后再精准校准一次头部与肩部轮廓
  clearTimeout(applyCharacterScale._resyncTimer);
  applyCharacterScale._resyncTimer = setTimeout(() => {
    positionHoverActions();
    positionWorkBadge();
    positionJournalBadge();
    reportCharRectToMain();
  }, 220);
}

function syncModeTooltip() {
  // 形态切换按钮已移除，保留空函数兼容旧调用点
}

function positionHoverActions() {
  const r = getCharacterRect();
  if (!r) return;

  const count = HOVER_ACTION_REGISTRY.length;
  if (count === 0) {
    lastDockButtonRects = [];
    return;
  }

  const iconScale = getPetOverlayScale();

  // 以人物真实头部轮廓为圆心与基准半径，全皮肤/全缩放下均贴合头部右上弧线且 0 遮挡头发头饰
  const head = getHeadVisualBounds(r);
  const headW = Math.max(36, head.right - head.left);
  const headH = Math.max(36, head.bottom - head.top);
  const cx = head.left + headW * 0.54;
  const cy = head.top + headH * 0.56;
  const btnHalf = Math.round(20 * iconScale);
  const gap = Math.round(9 * iconScale);
  const baseRx = headW * 0.52 + btnHalf + gap;
  const baseRy = headH * 0.50 + btnHalf + Math.round(7 * iconScale);

  const extra = Math.max(0, count - 3);
  const baseStart = count === 2 ? -84 : (-94 - Math.min(22, extra * 10));
  const baseEnd = count === 2 ? -28 : (-18 + Math.min(16, extra * 7));
  const pad = Math.max(16, Math.round(22 * iconScale));

  const computeArc = (sDeg, eDeg, cxUse, rxUse, ryUse) =>
    HOVER_ACTION_REGISTRY.map((_act, idx) => {
      const t = count === 1 ? 0.5 : idx / (count - 1);
      const rad = ((sDeg + (eDeg - sDeg) * t) * Math.PI) / 180;
      const rawX = cxUse + rxUse * Math.cos(rad);
      const rawY = cy + ryUse * Math.sin(rad);
      const x = Math.round(Math.max(pad, Math.min(rawX, window.innerWidth - pad)));
      const y = Math.round(Math.max(pad, Math.min(rawY, window.innerHeight - pad)));
      return { x, y, rect: { left: x - btnHalf, top: y - btnHalf, right: x + btnHalf, bottom: y + btnHalf } };
    });

  // 自动向外微调半径直至所有按钮与人物真实不透明像素零重叠（适配宽头饰/大双马尾等皮肤）
  let rx = baseRx;
  let ry = baseRy;
  let pts = computeArc(baseStart, baseEnd, cx, rx, ry);
  for (let step = 0; step < 4; step++) {
    if (!pts.some((p) => boxTouchesOpaqueCharacter(p.rect))) break;
    rx += Math.round(6 * iconScale);
    ry += Math.round(6 * iconScale);
    pts = computeArc(baseStart, baseEnd, cx, rx, ry);
  }

  // 默认右上半弧线；若回复气泡正在显示且产生边界碰撞，自动丝滑顺时针让位或翻到左耳侧
  if (activeBubbleInfo.visible && activeBubbleInfo.rect) {
    const bRect = activeBubbleInfo.rect;
    const hasHit = (arr) => arr.some((p) => rectsOverlap(p.rect, bRect, 8));
    if (hasHit(pts)) {
      const candidates = [
        computeArc(baseStart + 28, baseEnd + 30, cx, rx, ry),
        computeArc(baseStart + 46, baseEnd + 48, cx, rx, ry),
        computeArc(-162, -92, head.left + headW * 0.46, rx, ry),
      ];
      for (const alt of candidates) {
        if (!hasHit(alt) && !alt.some((p) => boxTouchesOpaqueCharacter(p.rect))) {
          pts = alt;
          break;
        }
      }
    }
  }

  lastDockButtonRects = pts.map((p) => p.rect);

  // 同步坐标到独立永不穿透的 dockWindow（彻底与主窗穿透/渲染隔离）
  if (window.hajimiAPI && window.hajimiAPI.syncActionDock) {
    window.hajimiAPI.syncActionDock({
      buttons: HOVER_ACTION_REGISTRY.slice(0, pts.length).map((act, idx) => ({
        id: act.id,
        x: pts[idx].x,
        y: pts[idx].y,
      })),
      scale: iconScale,
      chatOpen: Boolean(chatOpen),
    });
  }
}

function showHoverActions(show, immediate = false) {
  clearTimeout(hoverHideTimer);
  hoverHideTimer = null;
  if (show) {
    if (isDragging) return;
    if (!dockVisible) {
      positionHoverActions();
      dockVisible = true;
      dockHideRequested = false;
      requestAnimationFrame(positionWorkBadge);
      if (window.hajimiAPI && window.hajimiAPI.syncActionDock) {
        window.hajimiAPI.syncActionDock({ visible: true, chatOpen: Boolean(chatOpen) });
      }
    } else if (dockHideRequested && window.hajimiAPI && window.hajimiAPI.syncActionDock) {
      // 仅当刚发过非立即隐藏请求时补发一次可见同步以取消主进程隐藏定时器，避免重复重排抖动
      dockHideRequested = false;
      window.hajimiAPI.syncActionDock({ visible: true, chatOpen: Boolean(chatOpen) });
    }
  } else if (immediate) {
    const wasVisible = dockVisible;
    dockVisible = false;
    dockHideRequested = false;
    requestAnimationFrame(positionWorkBadge);
    if (wasVisible && window.hajimiAPI && window.hajimiAPI.syncActionDock) {
      window.hajimiAPI.syncActionDock({ visible: false, immediate: true });
    }
  } else {
    if (!dockVisible || dockHideRequested) return;
    // 不在本地提前把 dockVisible 置为 false，交由主进程按坐标与菜单悬停态保活；真正隐藏时由主进程回推同步
    dockHideRequested = true;
    if (window.hajimiAPI && window.hajimiAPI.syncActionDock) {
      window.hajimiAPI.syncActionDock({ visible: false, immediate: false });
    }
  }
}

if (window.hajimiAPI && window.hajimiAPI.onDockVisibilityChanged) {
  window.hajimiAPI.onDockVisibilityChanged((visible) => {
    const next = Boolean(visible);
    if (!next) {
      dockVisible = false;
      dockHideRequested = false;
      requestAnimationFrame(positionWorkBadge);
    } else {
      dockVisible = true;
      dockHideRequested = false;
    }
  });
}

if (window.hajimiAPI && window.hajimiAPI.onDockHoverChanged) {
  window.hajimiAPI.onDockHoverChanged((hovering) => {
    if (hovering) {
      hideHoverPartBadge();
    }
  });
}

function isPointOnHoverActionZone(x, y) {
  if (!dockVisible || !lastDockButtonRects.length) return false;
  const pad = 16;
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const br of lastDockButtonRects) {
    if (x >= br.left - pad && x <= br.right + pad && y >= br.top - pad && y <= br.bottom + pad) {
      return true;
    }
    if (br.left < minX) minX = br.left;
    if (br.top < minY) minY = br.top;
    if (br.right > maxX) maxX = br.right;
    if (br.bottom > maxY) maxY = br.bottom;
  }
  // 人物头顶到悬浮按钮弧线之间的桥接过渡区：鼠标移向聊天按钮时绝不触发穿透闪烁
  const cr = getCharacterRect();
  if (cr && minX < Infinity) {
    const bridgeLeft = Math.min(minX - pad, cr.left + cr.width * 0.2);
    const bridgeRight = Math.max(maxX + pad, cr.right);
    const bridgeTop = minY - pad;
    const bridgeBottom = Math.max(maxY + pad, cr.top + cr.height * 0.45);
    if (x >= bridgeLeft && x <= bridgeRight && y >= bridgeTop && y <= bridgeBottom) {
      return true;
    }
  }
  return false;
}

function isPointOnCharacter(x, y) {
  const r = getCharacterRect();
  if (!r) return false;
  if (currentEngine === "live2d") {
    if (x < r.left || x > r.right || y < r.top || y > r.bottom) return false;
    // BongoCat 带桌面背景层时整块桌面都可交互；纯悬浮立绘模型使用真像素级 Alpha 命中检测
    if (!bongoState.bgUrl && window.HajimiCubism5Engine && window.HajimiCubism5Engine.isPixelOpaqueAt) {
      return window.HajimiCubism5Engine.isPixelOpaqueAt(x, y);
    }
    const padX = r.width * 0.06;
    const padY = r.height * 0.03;
    return x >= r.left + padX && x <= r.right - padX && y >= r.top + padY && y <= r.bottom - padY;
  }
  return x >= r.left && x <= r.right && y >= r.top && y <= r.bottom;
}

function fitLive2DModel(model, mode) {
  if (!model) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const cfg = modesConfig[mode] || modesConfig.full;
  const targetH = cfg.baseH * currentScale;
  model.fitToViewport(w, h, targetH);
  syncBongoHandOverlayBounds();
}

// ============================================================================
// Live2D 统一驱动层（原生兼容 BongoCat Mver / ayangweb / VTube Studio 三大生态）
// ============================================================================
const bongoState = {
  active: false,       // 任意 Live2D 模型激活
  isBongo: false,      // 是否为 BongoCat 键鼠模型（false 则走通用 VTube Studio 驱动）
  bongocatType: "none",// "mver" | "ayangweb" | "none"
  skinKey: "",
  vks: new Set(),
  lastVk: null,
  ml: false,
  mr: false,
  mx: 0.5,
  my: 0.5,
  smoothMx: 0.5,
  smoothMy: 0.5,
  vkToHandIdx: new Map(),
  handBaseUrl: "",
  idleHandUrl: "",
  bgUrl: "",
  leftKeysBaseUrl: "",
  leftKeysFiles: new Set(),
  paramIds: new Set(),
  paramDefaults: new Map(),
  vtsParamMap: new Map(),      // VTS Input -> Array<{ id, inMin, inMax, outMin, outMax, smoothing, clampIn, clampOut }>
  vtsSmoothValues: new Map(),  // `${input}->${id}` -> smoothed output value
  // Live2D 表情与动作热键列表（统一支持 model3.json Expressions、VTS Exp3/*.exp3.json 与 VTS TriggerAnimation *.motion3.json）
  expressions: [],             // [{ kind: "expression"|"motion", name, fileName, motionUrl?, hotkey: number[], params: [{ Id, Value, Blend }] }]
  activeExprIndices: new Set(),
  lastTriggeredMotionIdx: null,
  exprWeights: new Map(),      // idx -> 0..1 平滑混合权重
  clearHotkey: [],             // config.json -> decoration.emoticonClear 或 VTS RemoveAllExpressions
  firedHotkeys: new Set(),     // 防止长按快捷键重复触发
  tempExprTimer: null,
  tempExprIdx: null,
  tempExprSource: null,
  tempExprQueue: [],
  tempExprQueueTimer: null,
  tempExprEpoch: 0,
  tempActionTimer: null,
  tempActionEnterUrl: "",
  tempActionReturnUrl: "",
  tempActionReturnName: "",
  pendingActionReturns: [],
  pendingActionDrainTimer: null,
  tempActionExprIdx: null,
  tempActionExprTimer: null,
  busyThinking: false,
  busyExprIdx: null,
  mouthOpen: 0,
  mouthTarget: 0,
  mouthDecayTimer: null,
  nextBlinkAt: 0,
  blinkStartAt: 0,
  blinkDoublePending: false,
  autoTiltZ: 0,
  autoGazeX: 0,
  autoGazeY: 0,
  autoPoseUntil: 0,
  lifeLoopTimer: null,
  startTime: performance.now(),
};

const OUTFIT_TOGGLE_KEYWORDS = [
  "体型", "衣服", "裙", "脱鞋", "鞋", "眼镜", "尾巴", "钢盆",
  "水印", "换装", "外套", "帽子", "袜", "裤", "饰品", "开关",
];

function isOutfitOrBodyToggle(name, fileName = "") {
  const s = `${String(name || "")} ${String(fileName || "")}`.trim();
  if (!s) return false;
  if (s.includes("狗尾")) return false;
  return OUTFIT_TOGGLE_KEYWORDS.some((kw) => s.includes(kw));
}

function findSafeAutoExpressionIdx(keywords) {
  if (!Array.isArray(keywords) || !keywords.length) return -1;
  // 严格按 keywords 优先级顺序匹配，避免排在列表前面的非核心表情（如“前倾”）抢走“脸红”
  for (const kw of keywords) {
    const idx = bongoState.expressions.findIndex((ex) => {
      if (!ex || ex.kind === "motion") return false;
      if (isOutfitOrBodyToggle(ex.name)) return false;
      return Boolean(ex.name && ex.name.includes(kw));
    });
    if (idx >= 0) return idx;
  }
  return -1;
}

function findTriggeredMotion(keywords, { excludeUrl = "", preferEnter = false } = {}) {
  if (!Array.isArray(keywords) || !keywords.length) return null;
  const isCloseLike = (s) => /关闭|切回|切默认/.test(String(s || ""));
  for (const rawKw of keywords) {
    const kw = String(rawKw || "").trim().toLowerCase();
    if (!kw) continue;
    const kwLooksClose = isCloseLike(kw);
    const hit = bongoState.expressions.find((ex) => {
      if (!ex || ex.kind !== "motion" || !ex.motionUrl) return false;
      if (excludeUrl && ex.motionUrl === excludeUrl) return false;
      if (isOutfitOrBodyToggle(ex.name, ex.fileName)) return false;
      const nameL = String(ex.name || "").toLowerCase();
      const fileL = String(ex.fileName || "").toLowerCase();
      if (preferEnter && !kwLooksClose && (isCloseLike(nameL) || isCloseLike(fileL))) {
        return false;
      }
      return nameL.includes(kw) || fileL.includes(kw);
    });
    if (hit) return hit;
  }
  return null;
}

function releaseCurrentAutoMotionNow() {
  if (bongoState.tempActionTimer) {
    clearTimeout(bongoState.tempActionTimer);
    bongoState.tempActionTimer = null;
  }
  const retUrl = bongoState.tempActionReturnUrl;
  const retName = bongoState.tempActionReturnName;
  bongoState.tempActionEnterUrl = "";
  bongoState.tempActionReturnUrl = "";
  bongoState.tempActionReturnName = "";
  if (currentModel && currentModel.playTriggeredMotionUrl && retUrl) {
    try {
      currentModel.playTriggeredMotionUrl(retUrl, false);
      console.log(`[motion] auto return: name=${retName || ""}, holdLastFrame=false`);
    } catch (_e) {}
    if (bongoState.pendingActionDrainTimer) {
      clearTimeout(bongoState.pendingActionDrainTimer);
      bongoState.pendingActionDrainTimer = null;
    }
    bongoState.pendingActionDrainTimer = setTimeout(() => {
      bongoState.pendingActionDrainTimer = null;
      if (bongoState.pendingActionReturns.length > 0) {
        drainPendingActionReturns();
      } else if (!bongoState.tempActionTimer && currentModel && currentModel.clearHeldActionParams) {
        try {
          currentModel.clearHeldActionParams();
        } catch (_e) {}
      }
    }, 1400);
  } else if (currentModel && currentModel.clearHeldActionParams) {
    try {
      currentModel.clearHeldActionParams();
      console.log("[motion] auto return fallback: clearHeldActionParams");
    } catch (_e) {}
  }
}

function drainPendingActionReturns() {
  if (bongoState.pendingActionDrainTimer) {
    clearTimeout(bongoState.pendingActionDrainTimer);
    bongoState.pendingActionDrainTimer = null;
  }
  if (!Array.isArray(bongoState.pendingActionReturns) || bongoState.pendingActionReturns.length === 0) {
    if (!bongoState.tempActionTimer && currentModel && currentModel.clearHeldActionParams) {
      try {
        currentModel.clearHeldActionParams();
      } catch (_e) {}
    }
    return;
  }
  const next = bongoState.pendingActionReturns.shift();
  if (next && next.url && currentModel && currentModel.playTriggeredMotionUrl) {
    try {
      currentModel.playTriggeredMotionUrl(next.url, false);
      console.log(`[motion] auto return (queued): name=${next.name || ""}, file=${next.fileName || ""}`);
    } catch (_e) {}
  }
  bongoState.pendingActionDrainTimer = setTimeout(() => {
    bongoState.pendingActionDrainTimer = null;
    drainPendingActionReturns();
  }, 1400);
}

function triggerAutoMotionWithReset(enterKeywords, returnKeywords, holdMs = 4200) {
  if (!currentModel || !currentModel.playTriggeredMotionUrl) return false;
  const enterItem = findTriggeredMotion(enterKeywords, { preferEnter: true });
  if (!enterItem) return false;

  let retItem = findTriggeredMotion(returnKeywords, { excludeUrl: enterItem.motionUrl });
  if (!retItem && enterItem.name) {
    const inferred = [];
    if (enterItem.name.endsWith("打开")) inferred.push(enterItem.name.replace(/打开$/, "关闭"));
    else if (enterItem.name.endsWith("开")) inferred.push(enterItem.name.replace(/开$/, "关"));
    if (inferred.length > 0) {
      retItem = findTriggeredMotion(inferred, { excludeUrl: enterItem.motionUrl });
    }
  }

  if (bongoState.pendingActionDrainTimer) {
    clearTimeout(bongoState.pendingActionDrainTimer);
    bongoState.pendingActionDrainTimer = null;
  }

  const sameGestureActive = Boolean(
    bongoState.tempActionTimer && bongoState.tempActionEnterUrl === enterItem.motionUrl
  );
  if (bongoState.tempActionTimer) {
    if (
      !sameGestureActive &&
      bongoState.tempActionReturnUrl &&
      (!retItem || bongoState.tempActionReturnUrl !== retItem.motionUrl) &&
      !bongoState.pendingActionReturns.some((x) => x.url === bongoState.tempActionReturnUrl)
    ) {
      bongoState.pendingActionReturns.push({
        url: bongoState.tempActionReturnUrl,
        name: bongoState.tempActionReturnName || "",
        fileName: "",
      });
    }
    clearTimeout(bongoState.tempActionTimer);
    bongoState.tempActionTimer = null;
  }

  if (!sameGestureActive) {
    const holdEnter = enterItem.stopsOnLastFrame !== undefined ? Boolean(enterItem.stopsOnLastFrame) : true;
    currentModel.playTriggeredMotionUrl(enterItem.motionUrl, holdEnter);
  }
  bongoState.tempActionEnterUrl = enterItem.motionUrl;
  bongoState.tempActionReturnUrl = retItem ? retItem.motionUrl : "";
  bongoState.tempActionReturnName = retItem ? retItem.name : "";
  console.log(
    `[motion] trigger enter: name=${enterItem.name}, file=${enterItem.fileName || ""}, return=${retItem ? `${retItem.name}(${retItem.fileName || ""})` : "NONE"}, holdMs=${holdMs}${sameGestureActive ? " (extended)" : ""}`
  );

  bongoState.tempActionTimer = setTimeout(() => {
    releaseCurrentAutoMotionNow();
  }, holdMs);
  return true;
}

function setPetBusyState(isBusy) {
  const next = Boolean(isBusy);
  if (bongoState.busyThinking === next) return;
  bongoState.busyThinking = next;
  if (next) {
    virtualRig.busyStartMs = performance.now();
    // 触碰触发的思考轮次：严格保持被摸姿态，不切去“圈圈眼/思考歪头”
    if (virtualRig.isTouchThinking) return;
    virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + 0.42);
    virtualRig.browPulse = Math.min(1, virtualRig.browPulse + 0.18);
    const loadIdx = findSafeAutoExpressionIdx(["加载", "思考", "圈圈"]);
    if (loadIdx >= 0 && !bongoState.activeExprIndices.has(loadIdx)) {
      bongoState.activeExprIndices.add(loadIdx);
      bongoState.busyExprIdx = loadIdx;
      pushModelExpressionsToMenu();
    }
  } else {
    virtualRig.busyStartMs = 0;
    virtualRig.isTouchThinking = false;
    if (bongoState.busyExprIdx !== null) {
      bongoState.activeExprIndices.delete(bongoState.busyExprIdx);
      bongoState.busyExprIdx = null;
      pushModelExpressionsToMenu();
    }
  }
}

// ============================================================================
// 统一三层拟真活人微表情引擎（0 额外 Token / 数据表驱动 / 纯 60fps 标量插值）
// 优先级：实时聊天与思考 > 触摸/拖动/打字微交互 > 话题余韵与二段回味 > 待机小表情 > 昼夜生理基调
// ============================================================================
const RESIDUE_PROFILES = {
  happy:   { halfLifeSec: 120, smile: 0.26, mouth: 0.28, brow: 0.05, cheek: 0.0,  squint: 0.0,  breathMul: 1.06, shyAvoid: 0.0,  poutTurn: 0.0,  idleBias: ["soft_smile", "model_accent", "curious"], afterglow: "soft_smile" },
  shy:     { halfLifeSec: 45,  smile: 0.18, mouth: 0.16, brow: 0.02, cheek: 0.22, squint: 0.06, breathMul: 1.03, shyAvoid: 0.45, poutTurn: 0.0,  idleBias: ["shy_blush", "soft_smile", "model_accent"], afterglow: "soft_smile" },
  haqi:    { halfLifeSec: 90,  smile: 0.0,  mouth: -0.26, brow: -0.14, cheek: 0.0, squint: 0.04, breathMul: 1.08, shyAvoid: 0.0,  poutTurn: 0.38, idleBias: ["pout", "curious"], afterglow: "pout" },
  caring:  { halfLifeSec: 150, smile: 0.18, mouth: 0.16, brow: -0.02, cheek: 0.0,  squint: 0.16, breathMul: 0.86, shyAvoid: 0.0,  poutTurn: 0.0,  idleBias: ["soft_smile", "sleepy"], afterglow: "soft_smile" },
  curious: { halfLifeSec: 90,  smile: 0.06, mouth: 0.08, brow: 0.10, cheek: 0.0,  squint: 0.0,  breathMul: 1.0,  shyAvoid: 0.0,  poutTurn: 0.0,  idleBias: ["curious", "soft_smile"], afterglow: "curious" },
  sleepy:  { halfLifeSec: 150, smile: 0.06, mouth: 0.04, brow: -0.08, cheek: 0.0,  squint: 0.28, breathMul: 0.82, shyAvoid: 0.0,  poutTurn: 0.0,  idleBias: ["sleepy", "soft_smile"], afterglow: "sleepy" },
};

const virtualRig = {
  lastMx: 0.5,
  lastMy: 0.5,
  lastMouseMoveMs: 0,
  attentionWeight: 0.4,
  eyeTrackX: 0,
  eyeTrackY: 0,
  headTrackX: 0,
  headTrackY: 0,
  saccadeX: 0,
  saccadeY: 0,
  saccadeTargetX: 0,
  saccadeTargetY: 0,
  nextSaccadeMs: 0,
  nextSighMs: 0,
  sighStartMs: 0,
  // 说话韵律微表情脉冲（随弹簧阻尼自然衰减）
  browPulse: 0,
  smilePulse: 0,
  nodPulse: 0,
  tiltPulse: 0,
  speakingUntilMs: 0,
  breathPauseKick: 0,
  streamLeadJudged: false,
  // 待机程序化微表情通道（聊天/思考/说话时立即让位并平滑归零）
  idleSmile: 0,
  idleSmileTarget: 0,
  idleBrow: 0,
  idleBrowTarget: 0,
  idleSquint: 0,
  idleSquintTarget: 0,
  idleCheek: 0,
  idleCheekTarget: 0,
  idleMouthForm: 0,
  idleMouthFormTarget: 0,
  idleMoodUntilMs: 0,
  lastIdleMoodKind: "",
  // 1) 生理节律与在场感（昼夜精力 + AFK 离开/归来唤醒 + 工作忙碌收敛）
  circadianCheckMs: 0,
  circadianEnergy: 1.0,
  circadianBreathMul: 1.0,
  circadianSleepy: 0.0,
  wasAfk: false,
  welcomeUntilMs: 0,
  busyActivityScore: 0,
  stareAccumSec: 0,
  avertUntilMs: 0,
  avertDirX: 0,
  // 2) 话题余韵 + 静默二段回味
  residueMood: "",
  residueStrength: 0,
  topicTurns: 0,
  afterglowTimer: null,
  // 3) 触碰/拖动/打字/思考分段微交互
  busyStartMs: 0,
  typingUntilMs: 0,
  headpatLevel: 0,
  headpatActiveUntilMs: 0,
  startleUntilMs: 0,
  dragTiltVel: 0,
  dragTiltAngle: 0,
  dropBounce: 0,
  pokeStreak: 0,
  lastPokeMs: 0,
  // 4) 大肥鱼 509 真实专属参数通道（实地核验 .cdi3.json，零空气写参）
  isTouchThinking: false,
  touchFxUntilMs: 0,
  touchPuff: 0,
  touchPuffTarget: 0,
  touchWiggle: 0,
  touchShoulder: 0,
  touchShoulderTarget: 0,
  touchHip: 0,
  touchHipTarget: 0,
  touchShiver: 0,
  touchBrowAngle: 0,
  touchBrowAngleTarget: 0,
  touchShock: 0,
  touchShockTarget: 0,
  touchKey5: 0,
  touchKey5Target: 0,
  touchKey6: 0,
  touchKey6Target: 0,
  touchKey4: 0,
  touchKey4Target: 0,
  touchKey9: 0,
  touchKey9Target: 0,
};

function updateCircadianCache(nowMs) {
  if (virtualRig.circadianCheckMs && nowMs - virtualRig.circadianCheckMs < 30000) return;
  virtualRig.circadianCheckMs = nowMs;
  const h = new Date().getHours();
  if (h >= 23 || h < 6) {
    virtualRig.circadianEnergy = 0.72;
    virtualRig.circadianBreathMul = 0.84;
    virtualRig.circadianSleepy = 0.14;
  } else if (h < 9) {
    virtualRig.circadianEnergy = 0.86;
    virtualRig.circadianBreathMul = 0.92;
    virtualRig.circadianSleepy = 0.06;
  } else {
    virtualRig.circadianEnergy = 1.0;
    virtualRig.circadianBreathMul = 1.0;
    virtualRig.circadianSleepy = 0.0;
  }
}

function clearAfterglowTimer() {
  if (virtualRig.afterglowTimer) {
    clearTimeout(virtualRig.afterglowTimer);
    virtualRig.afterglowTimer = null;
  }
}

const CHAT_EXPR_HOLD_MS = 15000;
const CHAT_EXPR_STEP_MS = 4500;
const CHAT_EXPR_SPEAK_EXTEND_MS = 5000;
const IDLE_EXPR_HOLD_MS = 5200;

function applyTopicResidue(mood) {
  const key = String(mood || "").trim();
  if (!RESIDUE_PROFILES[key] || currentIdleExprMode === "off") return;
  const depthBoost = Math.min(1.0, 0.55 + virtualRig.topicTurns * 0.1);
  virtualRig.residueMood = key;
  virtualRig.residueStrength = Math.max(virtualRig.residueStrength * 0.6, depthBoost);
  clearAfterglowTimer();
  // 等本轮即时聊天表情完整淡出后的静默期（约 25~33 秒后），再触发一次性轻柔二段回味
  const delayMs = CHAT_EXPR_HOLD_MS + 10000 + Math.floor(Math.random() * 8000);
  virtualRig.afterglowTimer = setTimeout(() => {
    virtualRig.afterglowTimer = null;
    if (currentIdleExprMode === "off" || virtualRig.residueStrength < 0.25) return;
    const nowMs = performance.now();
    if (
      bongoState.busyThinking ||
      nowMs < virtualRig.speakingUntilMs ||
      bongoState.tempExprTimer ||
      bongoState.tempExprQueueTimer ||
      bongoState.tempExprSource === "chat"
    ) {
      return;
    }
    const prof = RESIDUE_PROFILES[virtualRig.residueMood];
    if (prof && prof.afterglow) {
      triggerIdleMoodKind(prof.afterglow, 0.82);
    }
  }, delayMs);
}

function resetTopicResidue() {
  clearAfterglowTimer();
  virtualRig.residueMood = "";
  virtualRig.residueStrength = 0;
  virtualRig.topicTurns = 0;
}

function triggerIdleMoodKind(kind, scaleMul = 1.0) {
  const nowMs = performance.now();
  clearIdleMicroExpression(false);
  const k = Math.max(0.4, Math.min(1.25, scaleMul));
  if (kind === "soft_smile") {
    virtualRig.idleSmileTarget = 0.62 * k;
    virtualRig.idleMouthFormTarget = 0.55 * k;
    virtualRig.idleBrowTarget = 0.06 * k;
    const dur = 4800 + Math.random() * 1800;
    virtualRig.idleMoodUntilMs = nowMs + dur;
    bongoState.autoTiltZ = (Math.random() > 0.5 ? 1 : -1) * (3.6 + Math.random() * 2.6) * k;
    bongoState.autoPoseUntil = nowMs + dur;
    return true;
  }
  if (kind === "curious") {
    virtualRig.idleBrowTarget = 0.24 * k;
    virtualRig.idleMouthFormTarget = 0.12 * k;
    const dur = 4500 + Math.random() * 1600;
    virtualRig.idleMoodUntilMs = nowMs + dur;
    bongoState.autoTiltZ = (Math.random() > 0.5 ? 1 : -1) * (5.8 + Math.random() * 3.5) * k;
    bongoState.autoGazeX = (Math.random() * 2 - 1) * 0.40;
    bongoState.autoGazeY = (Math.random() * 2 - 1) * 0.22;
    bongoState.autoPoseUntil = nowMs + dur;
    return true;
  }
  if (kind === "sleepy") {
    virtualRig.idleSquintTarget = 0.70 * k;
    virtualRig.idleBrowTarget = -0.14 * k;
    virtualRig.idleSmileTarget = 0.16 * k;
    const dur = 5000 + Math.random() * 1800;
    virtualRig.idleMoodUntilMs = nowMs + dur;
    virtualRig.nextSighMs = nowMs;
    virtualRig.sighStartMs = nowMs;
    bongoState.autoTiltZ = (Math.random() > 0.5 ? 1 : -1) * (3.0 + Math.random() * 2.2) * k;
    bongoState.autoGazeY = -0.16;
    bongoState.autoPoseUntil = nowMs + dur;
    return true;
  }
  if (kind === "pout") {
    virtualRig.idleMouthFormTarget = -0.55 * k;
    virtualRig.idleBrowTarget = -0.12 * k;
    const dur = 4600 + Math.random() * 1600;
    virtualRig.idleMoodUntilMs = nowMs + dur;
    bongoState.autoTiltZ = (Math.random() > 0.5 ? 1 : -1) * (4.0 + Math.random() * 2.4) * k;
    bongoState.autoGazeX = (Math.random() > 0.5 ? 1 : -1) * (0.28 + Math.random() * 0.18);
    bongoState.autoPoseUntil = nowMs + dur;
    return true;
  }
  if (kind === "shy_blush") {
    virtualRig.idleCheekTarget = 0.65 * k;
    virtualRig.idleSmileTarget = 0.38 * k;
    virtualRig.idleMouthFormTarget = 0.32 * k;
    const dur = 4800 + Math.random() * 1600;
    virtualRig.idleMoodUntilMs = nowMs + dur;
    bongoState.autoTiltZ = (Math.random() > 0.5 ? 1 : -1) * (4.2 + Math.random() * 2.5) * k;
    bongoState.autoGazeX = (Math.random() > 0.5 ? 1 : -1) * 0.26;
    bongoState.autoGazeY = -0.10;
    bongoState.autoPoseUntil = nowMs + dur;
    return true;
  }
  return false;
}

function clearIdleMicroExpression(clearIdleTempExpr = false) {
  virtualRig.idleSmileTarget = 0;
  virtualRig.idleBrowTarget = 0;
  virtualRig.idleSquintTarget = 0;
  virtualRig.idleCheekTarget = 0;
  virtualRig.idleMouthFormTarget = 0;
  virtualRig.idleMoodUntilMs = 0;
  virtualRig.touchPuffTarget = 0;
  virtualRig.touchShoulderTarget = 0;
  virtualRig.touchHipTarget = 0;
  virtualRig.touchBrowAngleTarget = 0;
  virtualRig.touchShockTarget = 0;
  virtualRig.touchKey5Target = 0;
  virtualRig.touchKey6Target = 0;
  virtualRig.touchKey4Target = 0;
  virtualRig.touchKey9Target = 0;
  bongoState.autoPoseUntil = 0;
  if (clearIdleTempExpr && bongoState.tempExprTimer && bongoState.tempExprSource === "idle") {
    clearTimeout(bongoState.tempExprTimer);
    bongoState.tempExprTimer = null;
    if (bongoState.tempExprIdx !== null) {
      bongoState.activeExprIndices.delete(bongoState.tempExprIdx);
      bongoState.tempExprIdx = null;
    }
    bongoState.tempExprSource = null;
  }
}

function organicNoise1D(t, seed = 0) {
  const x = t + seed * 37.13;
  const i = Math.floor(x);
  const f = x - i;
  const u = f * f * (3 - 2 * f);
  const hash = (n) => {
    const s = Math.sin(n * 127.1 + seed * 311.7) * 43758.5453123;
    return (s - Math.floor(s)) * 2 - 1;
  };
  return hash(i) * (1 - u) + hash(i + 1) * u;
}

function driveSpeechMouth(deltaText) {
  const s = String(deltaText || "");
  if (!s) return;
  const nowMs = performance.now();
  virtualRig.speakingUntilMs = nowMs + 420;
  const isSentenceEnd = /[。！？.!?]/.test(s);
  const isCommaPause = /[，、；：,;…]/.test(s);
  const isPunctOnly = /^[，。！？、；：,.!?\s…~～]+$/.test(s);

  // 表情领先于语言：新回复刚吐出前 18 字内，零成本先起微表情再配口型
  if (!virtualRig.streamLeadJudged && currentStreamText.length <= 24) {
    if (/[哈嘻嘿开心太棒喜欢早安晚安耶~～!]/.test(currentStreamText)) {
      virtualRig.smilePulse = Math.min(1, virtualRig.smilePulse + 0.55);
      virtualRig.streamLeadJudged = true;
    } else if (/[？?咦嗯怎么]/.test(currentStreamText)) {
      virtualRig.browPulse = Math.min(1, virtualRig.browPulse + 0.42);
      virtualRig.tiltPulse = 4.8;
      virtualRig.streamLeadJudged = true;
    } else if (/[抱歉辛苦抱抱难过累]/.test(currentStreamText)) {
      virtualRig.tiltPulse = -4.2;
      virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + 0.35);
      virtualRig.streamLeadJudged = true;
    }
  }

  // 说话呼吸断句：逗号短停、句号闭嘴并轻吸一口气
  if (isSentenceEnd) {
    bongoState.mouthTarget = 0.02;
    virtualRig.breathPauseKick = 0.22;
  } else if (isCommaPause && isPunctOnly) {
    bongoState.mouthTarget = 0.05;
  } else {
    bongoState.mouthTarget = isPunctOnly ? 0.06 : (0.36 + Math.random() * 0.36);
  }

  // 韵律驱动面部微表情脉冲：问句挑眉歪头、感叹/笑声眯眼微笑点头、省略号/波浪号轻柔偏头
  if (/[？?]/.test(s)) {
    virtualRig.browPulse = Math.min(1, virtualRig.browPulse + 0.48);
    virtualRig.tiltPulse = Math.max(-8, Math.min(8, virtualRig.tiltPulse + 5.5));
  }
  if (/[！!哈嘻嘿呵]/.test(s)) {
    virtualRig.smilePulse = Math.min(1, virtualRig.smilePulse + 0.65);
    virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + 0.55);
  }
  if (/[…~～]/.test(s)) {
    virtualRig.tiltPulse = Math.max(-8, Math.min(8, virtualRig.tiltPulse - 4.2));
    virtualRig.smilePulse = Math.min(1, virtualRig.smilePulse + 0.25);
  }
  if (!isPunctOnly && Math.random() < 0.26) {
    virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + 0.22);
  }

  if (bongoState.mouthDecayTimer) clearTimeout(bongoState.mouthDecayTimer);
  const holdMs = isSentenceEnd ? 230 : (isCommaPause ? 120 : 185);
  bongoState.mouthDecayTimer = setTimeout(() => {
    bongoState.mouthTarget = 0;
  }, holdMs);
}

function startAutonomousLifeLoop(isModeSwitch = false) {
  if (bongoState.lifeLoopTimer) {
    clearTimeout(bongoState.lifeLoopTimer);
    bongoState.lifeLoopTimer = null;
  }
  if (currentIdleExprMode === "off") {
    clearIdleMicroExpression(true);
    return;
  }
  let isFirst = Boolean(isModeSwitch);
  const scheduleNext = () => {
    if (currentIdleExprMode === "off") return;
    let delayMs;
    if (currentIdleExprMode === "lively") {
      delayMs = isFirst
        ? 4500 + Math.floor(Math.random() * 3500)
        : 10000 + Math.floor(Math.random() * 10000); // 活泼：10~20 秒
    } else {
      delayMs = isFirst
        ? 9000 + Math.floor(Math.random() * 6000)
        : 20000 + Math.floor(Math.random() * 20000); // 安静：20~40 秒
    }
    isFirst = false;
    bongoState.lifeLoopTimer = setTimeout(() => {
      try {
        runOneAutonomousBehavior();
      } catch (_e) {}
      scheduleNext();
    }, delayMs);
  };
  scheduleNext();
}

function runOneAutonomousBehavior() {
  if (currentIdleExprMode === "off") return;
  if (currentEngine !== "live2d" || !currentModel || !bongoState.active) return;
  const nowMs = performance.now();
  const isSpeakingNow = nowMs < virtualRig.speakingUntilMs || bongoState.mouthOpen > 0.04;
  // 聊天优先仲裁：思考中、说话中、聊天表情队列或临时表情/手势激活时，待机小表情绝不插队
  if (
    bongoState.isBongo ||
    bongoState.busyThinking ||
    isSpeakingNow ||
    bongoState.tempExprTimer ||
    bongoState.tempExprQueueTimer ||
    bongoState.tempExprSource === "chat" ||
    bongoState.tempActionTimer
  ) {
    return;
  }

  // 情绪余韵加权抽签 + 深夜偏向安静柔和 + 忙碌时缩小动作幅度乖巧陪读
  const prof = virtualRig.residueStrength > 0.18 ? RESIDUE_PROFILES[virtualRig.residueMood] : null;
  let poolKinds = ["soft_smile", "curious", "sleepy", "pout", "shy_blush", "model_accent"];
  if (prof && prof.idleBias && Math.random() < 0.72) {
    poolKinds = prof.idleBias;
  } else if (virtualRig.circadianSleepy > 0.1 && Math.random() < 0.5) {
    poolKinds = ["sleepy", "soft_smile"];
  }
  const choices = poolKinds.filter((k) => k !== virtualRig.lastIdleMoodKind);
  const pickPool = choices.length > 0 ? choices : poolKinds;
  const kind = pickPool[Math.floor(Math.random() * pickPool.length)];
  virtualRig.lastIdleMoodKind = kind;

  const busyDamp = virtualRig.busyActivityScore > 0.55 ? 0.58 : 1.0;
  const modeGain = currentIdleExprMode === "lively" ? 1.12 : 0.88;
  if (triggerIdleMoodKind(kind, busyDamp * modeGain)) {
    return;
  }

  // model_accent：安全模型小表情（严格排除“前倾”与所有换装/体型开关）或成对手势（忙碌时不抢戏）
  if (virtualRig.busyActivityScore > 0.65) {
    triggerIdleMoodKind("soft_smile", 0.55);
    return;
  }
  if (Math.random() < 0.68) {
    const pool = ["兔牙", "＞＜", "爱心", "脸红"];
    const candidates = pool
      .map((kw) => findSafeAutoExpressionIdx([kw]))
      .filter((idx) => idx >= 0 && !bongoState.activeExprIndices.has(idx));
    if (candidates.length > 0) {
      const pick = candidates[Math.floor(Math.random() * candidates.length)];
      bongoState.activeExprIndices.add(pick);
      bongoState.tempExprIdx = pick;
      bongoState.tempExprSource = "idle";
      bongoState.tempExprTimer = setTimeout(() => {
        if (bongoState.tempExprSource === "idle" && bongoState.tempExprIdx !== null) {
          bongoState.activeExprIndices.delete(bongoState.tempExprIdx);
          bongoState.tempExprIdx = null;
        }
        if (bongoState.tempExprSource === "idle") {
          bongoState.tempExprTimer = null;
          bongoState.tempExprSource = null;
        }
      }, IDLE_EXPR_HOLD_MS);
      return;
    }
  }

  // 兜底或手势概率：做一次成对手势小动作（举手 / 狗尾草）并在 3.8 秒后自动切回默认手
  const pairs = [
    [["抚胸手打开", "默认手切举手", "举手"], ["抚胸手关闭", "举手切默认手"]],
    [["狗尾巴草打开", "狗尾草切换出来", "狗尾巴草", "狗尾草"], ["狗尾巴草关闭", "狗尾草切回默认手"]],
  ];
  const pair = pairs[Math.floor(Math.random() * pairs.length)];
  triggerAutoMotionWithReset(pair[0], pair[1], 3800);
}

// VTube Studio 热键名 -> Windows 虚拟键码映射（支持 Alt/Shift/Ctrl + 字母/数字/功能键）
const VTS_TRIGGER_TO_VK = {
  Alt: 18, LeftAlt: 18, RightAlt: 18,
  Shift: 16, LeftShift: 16, RightShift: 16,
  Control: 17, Ctrl: 17, LeftControl: 17, RightControl: 17,
  Delete: 46, Backspace: 8, Space: 32, Enter: 13, Return: 13, Tab: 9, Escape: 27,
  N0: 48, N1: 49, N2: 50, N3: 51, N4: 52, N5: 53, N6: 54, N7: 55, N8: 56, N9: 57,
  Alpha0: 48, Alpha1: 49, Alpha2: 50, Alpha3: 51, Alpha4: 52, Alpha5: 53, Alpha6: 54, Alpha7: 55, Alpha8: 56, Alpha9: 57,
  Keypad0: 96, Keypad1: 97, Keypad2: 98, Keypad3: 99, Keypad4: 100, Keypad5: 101, Keypad6: 102, Keypad7: 103, Keypad8: 104, Keypad9: 105,
};
for (let c = 65; c <= 90; c++) {
  VTS_TRIGGER_TO_VK[String.fromCharCode(c)] = c;
}
for (let f = 1; f <= 12; f++) {
  VTS_TRIGGER_TO_VK[`F${f}`] = 111 + f;
}

function parseVtsTriggersToVks(triggers) {
  if (!triggers || typeof triggers !== "object") return [];
  const vks = [];
  for (const k of ["Trigger1", "Trigger2", "Trigger3"]) {
    const raw = triggers[k];
    if (!raw || typeof raw !== "string") continue;
    const vk = VTS_TRIGGER_TO_VK[raw.trim()];
    if (vk && !vks.includes(vk)) vks.push(vk);
  }
  return vks;
}

function triggerModelItemByIndex(idx, showToast = false) {
  const item = bongoState.expressions[idx];
  if (!item) return;
  if (item.kind === "motion") {
    if (currentModel && item.motionUrl && currentModel.playTriggeredMotionUrl) {
      const holdLast = item.stopsOnLastFrame !== undefined ? Boolean(item.stopsOnLastFrame) : true;
      currentModel.playTriggeredMotionUrl(item.motionUrl, holdLast);
      bongoState.lastTriggeredMotionIdx = idx;
      pushModelExpressionsToMenu();
      if (showToast) showBubble(`已触发动作：${item.name}`, 2200);
    }
    return;
  }
  let isOn = false;
  if (bongoState.activeExprIndices.has(idx)) {
    bongoState.activeExprIndices.delete(idx);
  } else {
    bongoState.activeExprIndices.add(idx);
    isOn = true;
  }
  saveBongoActiveExpressions();
  pushModelExpressionsToMenu();
  if (showToast) showBubble(`${isOn ? "已开启" : "已关闭"}：${item.name}`, 2200);
}

// Windows 虚拟键码 -> ayangweb/BongoCat resources/left-keys 文件名映射
const VK_TO_AYANGWEB_KEY = {
  13: "Return.png",
  16: "Shift.png", 160: "Shift.png", 161: "Shift.png",
  17: "Control.png", 162: "Control.png", 163: "Control.png",
  18: "Alt.png", 164: "Alt.png", 165: "Alt.png",
  32: "Space.png",
  48: "Num0.png", 49: "Num1.png", 50: "Num2.png", 51: "Num3.png", 52: "Num4.png",
  53: "Num5.png", 54: "Num6.png", 55: "Num7.png", 56: "Num8.png", 57: "Num9.png",
  65: "KeyA.png", 66: "KeyB.png", 67: "KeyC.png", 68: "KeyD.png", 69: "KeyE.png",
  70: "KeyF.png", 71: "KeyG.png", 72: "KeyH.png", 73: "KeyI.png", 74: "KeyJ.png",
  75: "KeyK.png", 76: "KeyL.png", 77: "KeyM.png", 78: "KeyN.png", 79: "KeyO.png",
  80: "KeyP.png", 81: "KeyQ.png", 82: "KeyR.png", 83: "KeyS.png", 84: "KeyT.png",
  85: "KeyU.png", 86: "KeyV.png", 87: "KeyW.png", 88: "KeyX.png", 89: "KeyY.png",
  90: "KeyZ.png",
};

// Windows 虚拟键码 -> BongoCat Live2D 通用单键参数 ID（同时兼容心月狐 Mver 与守岸人 ayangweb）
const VK_TO_L2D_KEYS = {
  8: ["backspace"],
  9: ["TAB", "Tab"],
  13: ["Enter", "Enter1"],
  16: ["Shiftl", "Shift"],
  160: ["Shiftl", "Shift"],
  161: ["shiftr", "Shift"],
  17: ["ctrl", "Ctrl"],
  162: ["ctrl", "Ctrl"],
  163: ["ctrl", "Ctrl"],
  18: ["alt", "Alt"],
  164: ["alt", "Alt"],
  165: ["alt", "Alt"],
  20: ["Caps"],
  27: ["Esc"],
  32: ["space", "Space"],
  37: ["left"],
  38: ["up"],
  39: ["right"],
  40: ["down"],
  48: ["f0"], 49: ["f1", "F0"], 50: ["f2m", "F2"], 51: ["f3m", "F3"], 52: ["f4m", "F4"],
  53: ["f5m", "F5"], 54: ["f6"], 55: ["f7"], 56: ["f8"], 57: ["f9"],
  65: ["A", "A1"], 66: ["B", "B1"], 67: ["C", "C1"], 68: ["D", "D1"], 69: ["E", "E1"],
  70: ["F", "F1"], 71: ["G", "G1"], 72: ["H", "H1"], 73: ["I", "I1"], 74: ["J", "J1"],
  75: ["K", "K1"], 76: ["L", "L1"], 77: ["M", "M1"], 78: ["N", "N1"], 79: ["O", "O1"],
  80: ["P", "P1"], 81: ["Q", "Q1"], 82: ["R", "R1"], 83: ["S", "S1"], 84: ["T2", "T", "T1"],
  85: ["U", "U1"], 86: ["V", "V1"], 87: ["W", "W1"], 88: ["X", "X1"], 89: ["Y", "Y1"],
  90: ["Z", "Z1"],
  91: ["win2"],
  96: ["F0"], 97: ["f1m2"], 98: ["f4"], 99: ["f10"], 100: ["f5"],
  101: ["F6"], 102: ["d10"], 103: ["d7"], 104: ["d8"], 105: ["d9"],
  106: ["xing"], 107: ["jia"], 109: ["dian4"], 110: ["dian9"], 111: ["xg"],
  112: ["F1"], 113: ["F2"], 114: ["F3"], 115: ["F4"], 116: ["F5m2"], 117: ["F6m2"],
  118: ["F7"], 119: ["F8"], 120: ["F11"], 121: ["F10"], 122: ["F11m"], 123: ["F12"],
  144: ["num"],
  186: ["dian11"], 187: ["dian6"], 188: ["dian15"], 189: ["dian5"],
  190: ["dian16"], 191: ["dian17"], 192: ["dian14"],
  219: ["dian8"], 220: ["dian7"], 221: ["dian10"], 222: ["dian12"],
};

function syncBongoHandOverlayBounds() {
  if (!currentModel) return;
  const b = currentModel.getCanvasBounds();
  if (!b || b.width <= 10 || b.height <= 10) return;
  const applyBox = (el) => {
    el.style.left = `${b.left}px`;
    el.style.top = `${b.top}px`;
    el.style.width = `${b.width}px`;
    el.style.height = `${b.height}px`;
  };
  applyBox(l2dBgImgEl);
  applyBox(l2dHandImgEl);
}

function updateBongoHandSprite() {
  if (!bongoState.active || !bongoState.isBongo) {
    l2dHandImgEl.classList.add("hidden");
    return;
  }

  // 模式 A：ayangweb/BongoCat (resources/left-keys/KeyA.png 等)
  if (bongoState.bongocatType === "ayangweb" && bongoState.leftKeysBaseUrl) {
    let fname = null;
    const tryVk = (vk) => {
      const f = VK_TO_AYANGWEB_KEY[vk];
      return f && bongoState.leftKeysFiles.has(f) ? f : null;
    };
    if (bongoState.lastVk !== null && bongoState.vks.has(bongoState.lastVk)) {
      fname = tryVk(bongoState.lastVk);
    }
    if (!fname) {
      for (const vk of bongoState.vks) {
        fname = tryVk(vk);
        if (fname) break;
      }
    }
    if (!fname) {
      l2dHandImgEl.classList.add("hidden");
      return;
    }
    const url = `${bongoState.leftKeysBaseUrl}/${fname}`;
    if (l2dHandImgEl.src !== url) l2dHandImgEl.src = url;
    syncBongoHandOverlayBounds();
    l2dHandImgEl.classList.remove("hidden");
    return;
  }

  // 模式 B：BongoCat Mver (img/standard/hand/{idx}.png + 可选 up.png)
  let activeIdx = null;
  if (bongoState.lastVk !== null && bongoState.vks.has(bongoState.lastVk) && bongoState.vkToHandIdx.has(bongoState.lastVk)) {
    activeIdx = bongoState.vkToHandIdx.get(bongoState.lastVk);
  } else {
    for (const vk of bongoState.vks) {
      if (bongoState.vkToHandIdx.has(vk)) {
        activeIdx = bongoState.vkToHandIdx.get(vk);
        break;
      }
    }
  }
  if (activeIdx === null) {
    if (bongoState.idleHandUrl) {
      if (l2dHandImgEl.src !== bongoState.idleHandUrl) l2dHandImgEl.src = bongoState.idleHandUrl;
      syncBongoHandOverlayBounds();
      l2dHandImgEl.classList.remove("hidden");
    } else {
      l2dHandImgEl.classList.add("hidden");
    }
    return;
  }
  if (!bongoState.handBaseUrl) {
    l2dHandImgEl.classList.add("hidden");
    return;
  }
  const url = `${bongoState.handBaseUrl}/${activeIdx}.png`;
  if (l2dHandImgEl.src !== url) l2dHandImgEl.src = url;
  syncBongoHandOverlayBounds();
  l2dHandImgEl.classList.remove("hidden");
}

function pushModelExpressionsToMenu() {
  if (!window.hajimiAPI || !window.hajimiAPI.syncModelExpressions) return;
  const list = [];
  bongoState.expressions.forEach((ex, idx) => {
    if (!ex) return;
    // 通用桌宠只向右键菜单暴露外观/体型/换装开关，情绪表情与肢体动作全部交由 AI 与活体循环自动演出
    if (!bongoState.isBongo) {
      if (ex.kind === "motion") return;
      if (!isOutfitOrBodyToggle(ex.name, ex.fileName)) return;
    }
    list.push({
      idx,
      kind: ex.kind || "expression",
      name: ex.kind === "motion" ? `[动作] ${ex.name}` : ex.name,
      active: ex.kind === "motion"
        ? bongoState.lastTriggeredMotionIdx === idx
        : bongoState.activeExprIndices.has(idx),
    });
  });
  window.hajimiAPI.syncModelExpressions(list);
}

function vkSetHas(vkSet, vk) {
  if (vkSet.has(vk)) return true;
  if (vk === 16) return vkSet.has(160) || vkSet.has(161);
  if (vk === 17) return vkSet.has(162) || vkSet.has(163);
  if (vk === 18) return vkSet.has(164) || vkSet.has(165);
  return false;
}

function isComboPressed(vkSet, combo) {
  return Array.isArray(combo) && combo.length > 0 && combo.every((vk) => vkSetHas(vkSet, vk));
}

function saveBongoActiveExpressions() {
  if (!bongoState.skinKey) return;
  try {
    const toSave = Array.from(bongoState.activeExprIndices).filter((idx) => {
      const ex = bongoState.expressions[idx];
      if (!ex) return false;
      return bongoState.isBongo || isOutfitOrBodyToggle(ex.name, ex.fileName);
    });
    localStorage.setItem(
      `hajimi_bongo_exprs_${bongoState.skinKey}`,
      JSON.stringify(toSave)
    );
  } catch (_e) {}
}

function loadBongoActiveExpressions() {
  bongoState.activeExprIndices.clear();
  if (!bongoState.skinKey) return;
  try {
    const raw = localStorage.getItem(`hajimi_bongo_exprs_${bongoState.skinKey}`);
    if (!raw) return;
    const arr = JSON.parse(raw);
    if (Array.isArray(arr)) {
      for (const idx of arr) {
        if (typeof idx === "number" && idx >= 0 && idx < bongoState.expressions.length) {
          bongoState.activeExprIndices.add(idx);
        }
      }
    }
  } catch (_e) {}
}

function handleBongoExpressionHotkeys() {
  // 仅 BongoCat 键鼠模型启用全局快捷键；通用桌宠禁用全局 VTS 热键（防止日常打字 Shift+1(!) / Shift+2(@) / Shift+S 误触尾巴/体型/衣服开关）
  if (!bongoState.active || !bongoState.isBongo || bongoState.expressions.length === 0) return;

  if (bongoState.clearHotkey.length > 0) {
    if (isComboPressed(bongoState.vks, bongoState.clearHotkey)) {
      if (!bongoState.firedHotkeys.has("__clear__")) {
        bongoState.firedHotkeys.add("__clear__");
        bongoState.activeExprIndices.clear();
        bongoState.lastTriggeredMotionIdx = null;
        if (currentModel && currentModel.clearHeldActionParams) {
          currentModel.clearHeldActionParams();
        }
        saveBongoActiveExpressions();
        pushModelExpressionsToMenu();
        showBubble("已重置模型表情与动作", 2000);
      }
    } else {
      bongoState.firedHotkeys.delete("__clear__");
    }
  }

  bongoState.expressions.forEach((expr, idx) => {
    if (!expr.hotkey || expr.hotkey.length === 0) return;
    const key = `expr_${idx}`;
    if (isComboPressed(bongoState.vks, expr.hotkey)) {
      if (!bongoState.firedHotkeys.has(key)) {
        bongoState.firedHotkeys.add(key);
        triggerModelItemByIndex(idx, true);
      }
    } else {
      bongoState.firedHotkeys.delete(key);
    }
  });
}

function applyBongoLive2DParams(model, dtSec = 0.016) {
  if (!bongoState.active || !model) return;
  const setP = (id, val) => {
    if (!id) return;
    if (!bongoState.paramIds.size || bongoState.paramIds.has(id)) {
      model.setParameterValueById(id, val);
    }
  };
  // 按 VTube Studio 规范执行一对多映射：精准还原输入/输出区间、正反方向与独立 Smoothing 阻尼
  const setVts = (vtsKey, fallbackIds, rawInputVal, fallbackVal = rawInputVal) => {
    const entries = bongoState.vtsParamMap.get(vtsKey);
    if (entries && entries.length > 0) {
      let applied = false;
      for (const entry of entries) {
        if (!entry || !entry.id || !bongoState.paramIds.has(entry.id)) continue;
        let inVal = rawInputVal;
        const inLo = Math.min(entry.inMin, entry.inMax);
        const inHi = Math.max(entry.inMin, entry.inMax);
        if (entry.clampIn) {
          inVal = Math.max(inLo, Math.min(inHi, inVal));
        }
        const span = entry.inMax - entry.inMin;
        const t = Math.abs(span) < 1e-6 ? 0 : (inVal - entry.inMin) / span;
        let outVal = entry.outMin + t * (entry.outMax - entry.outMin);
        if (entry.clampOut) {
          const outLo = Math.min(entry.outMin, entry.outMax);
          const outHi = Math.max(entry.outMin, entry.outMax);
          outVal = Math.max(outLo, Math.min(outHi, outVal));
        }
        const range = model.getParameterRange ? model.getParameterRange(entry.id) : null;
        if (range) {
          outVal = Math.max(range.min, Math.min(range.max, outVal));
        }
        const sKey = `${vtsKey}->${entry.id}`;
        const prev = bongoState.vtsSmoothValues.has(sKey) ? bongoState.vtsSmoothValues.get(sKey) : outVal;
        const smooth = Math.max(0, Math.min(99, entry.smoothing || 0));
        // VTS smoothing 0 = 立即响应，越大越柔和（指数阻尼，帧率无关）
        const rate = smooth <= 0 ? 1.0 : Math.min(1.0, 1.0 - Math.pow(smooth / 100, dtSec * 30));
        const finalVal = prev + (outVal - prev) * rate;
        bongoState.vtsSmoothValues.set(sKey, finalVal);
        model.setParameterValueById(entry.id, finalVal);
        applied = true;
      }
      if (applied) return;
    }
    for (const fid of fallbackIds) {
      if (bongoState.paramIds.has(fid)) {
        model.setParameterValueById(fid, fallbackVal);
        return;
      }
    }
  };

  // 平滑插值鼠标位置
  const lerp = Math.min(1, dtSec * 12);
  bongoState.smoothMx += (bongoState.mx - bongoState.smoothMx) * lerp;
  bongoState.smoothMy += (bongoState.my - bongoState.smoothMy) * lerp;
  const elapsedSec = (performance.now() - bongoState.startTime) / 1000;

  if (bongoState.isBongo) {
    // BongoCatMouseTracking 标准映射: Input [1, -1] -> Output [-30, 30]
    const mouseParamX = (1 - 2 * bongoState.smoothMx) * 30;
    const mouseParamY = (1 - 2 * bongoState.smoothMy) * 30;
    setP("ParamMouseX", mouseParamX);
    setP("ParamMouseY", mouseParamY);
    setP("ParamMouseLeftDown", bongoState.ml ? 1 : 0);
    setP("ParamMouseRightDown", bongoState.mr ? 1 : 0);
    setP("CatParamLeftHandDown", bongoState.vks.size > 0 ? 1 : 0);

    // 头部与眼神随鼠标自然微动
    setP("ParamAngleX", (bongoState.smoothMx * 2 - 1) * 16);
    setP("ParamAngleY", (1 - bongoState.smoothMy * 2) * 12);
    setP("ParamEyeBallX", (bongoState.smoothMx * 2 - 1) * 0.8);
    setP("ParamEyeBallY", (1 - bongoState.smoothMy * 2) * 0.65);

    // 逐键驱动 Live2D 单键高亮/气泡参数
    for (const [vkStr, paramNames] of Object.entries(VK_TO_L2D_KEYS)) {
      const down = bongoState.vks.has(Number(vkStr)) ? 1 : 0;
      for (const pid of paramNames) {
        if (bongoState.paramIds.has(pid)) {
          setP(pid, down);
        }
      }
    }
  } else {
    // 无摄像头 AI 虚拟面捕驱动（三层拟真活人引擎：生理节律 + 情绪余韵与微社交 + 聊天优先仲裁）
    const nowMs = performance.now();
    // 以立绘头部双眼在屏幕上的真实绝对坐标为原点，计算鼠标相对头部的方向向量（无论立绘拖到屏幕哪个角落都能精准对视）
    const scrW = Math.max(640, (window.screen && window.screen.width) || 1920);
    const scrH = Math.max(480, (window.screen && window.screen.height) || 1080);
    const scrLeft = (window.screen && typeof window.screen.availLeft === "number") ? window.screen.availLeft : 0;
    const scrTop = (window.screen && typeof window.screen.availTop === "number") ? window.screen.availTop : 0;
    let headLocalX = window.innerWidth * 0.5;
    let headLocalY = window.innerHeight * 0.30;
    try {
      const charR = getCharacterVisualRect();
      if (charR && charR.width > 10 && charR.height > 10) {
        const hb = getHeadVisualBounds(charR);
        if (hb && hb.width > 6 && hb.height > 6) {
          headLocalX = hb.left + hb.width * 0.5;
          headLocalY = hb.top + hb.height * 0.48;
        }
      }
    } catch (_e) {}
    const headScreenX = (typeof window.screenX === "number" ? window.screenX : 0) + headLocalX;
    const headScreenY = (typeof window.screenY === "number" ? window.screenY : 0) + headLocalY;
    const cursorScreenX = scrLeft + bongoState.smoothMx * scrW;
    const cursorScreenY = scrTop + bongoState.smoothMy * scrH;
    const gazeRadiusX = Math.max(260, scrW * 0.24);
    const gazeRadiusY = Math.max(200, scrH * 0.24);
    const rawNx = Math.tanh((cursorScreenX - headScreenX) / gazeRadiusX);   // -1 ~ 1（相对立绘头部的左到右）
    const rawNy = Math.tanh((headScreenY - cursorScreenY) / gazeRadiusY);   // -1 ~ 1（相对立绘头部的下到上）
    const lifeEnabled = currentIdleExprMode !== "off";
    const lifeScale = !lifeEnabled ? 0 : (currentIdleExprMode === "lively" ? 1.12 : 0.88);
    updateCircadianCache(nowMs);

    // 1. 检测鼠标活跃度：三档视线权重 + AFK 离开/归来唤醒 + 高频工作忙碌陪读收敛
    const prevIdleMouseMs = virtualRig.lastMouseMoveMs ? nowMs - virtualRig.lastMouseMoveMs : 0;
    const movedDx = Math.abs(bongoState.mx - virtualRig.lastMx);
    const movedDy = Math.abs(bongoState.my - virtualRig.lastMy);
    if (movedDx > 0.008 || movedDy > 0.008) {
      virtualRig.lastMx = bongoState.mx;
      virtualRig.lastMy = bongoState.my;
      virtualRig.lastMouseMoveMs = nowMs;
      virtualRig.busyActivityScore = Math.min(1, virtualRig.busyActivityScore + (movedDx + movedDy) * 1.4);
      // 离开 6 分钟后动鼠标归来：触发 1.1 秒自然亮眼浅笑唤醒
      if (lifeEnabled && (virtualRig.wasAfk || prevIdleMouseMs > 360000)) {
        virtualRig.wasAfk = false;
        virtualRig.welcomeUntilMs = nowMs + 1150;
        virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + 0.35);
      }
    } else {
      virtualRig.busyActivityScore = Math.max(0, virtualRig.busyActivityScore - dtSec * 0.22);
    }
    const idleMouseMs = virtualRig.lastMouseMoveMs ? nowMs - virtualRig.lastMouseMoveMs : 0;
    const isAfkRest = lifeEnabled && idleMouseMs > 360000 && !bongoState.busyThinking && nowMs > virtualRig.speakingUntilMs;
    if (isAfkRest) virtualRig.wasAfk = true;
    const welcomeActive = lifeEnabled && nowMs < virtualRig.welcomeUntilMs;

    // 1b. 话题余韵指数半衰期衰减
    const resProf = virtualRig.residueStrength > 0.005 ? RESIDUE_PROFILES[virtualRig.residueMood] : null;
    if (resProf && lifeEnabled) {
      virtualRig.residueStrength *= Math.exp(-dtSec * (0.693 / resProf.halfLifeSec));
      if (virtualRig.residueStrength < 0.01) {
        virtualRig.residueStrength = 0;
        virtualRig.residueMood = "";
      }
    } else if (!lifeEnabled && virtualRig.residueStrength > 0) {
      virtualRig.residueStrength = Math.max(0, virtualRig.residueStrength - dtSec * 1.2);
    }
    const resW = resProf && lifeEnabled ? virtualRig.residueStrength * lifeScale : 0;

    // 1c. 视线注意力 + 对视害羞回避 + 气鼓鼓短暂偏头
    let targetAttention = 0;
    if (currentGazeMode === "follow") {
      targetAttention = 1.0;
    } else if (currentGazeMode === "smart") {
      targetAttention = idleMouseMs < 3200 ? 0.92 : (idleMouseMs < 6500 ? 0.32 : 0.12);
    } else {
      targetAttention = 0.0;
    }
    if (isAfkRest) targetAttention *= 0.1;
    if (bongoState.busyThinking) targetAttention *= 0.25;
    if (resProf && resProf.poutTurn > 0 && resW > 0.35) targetAttention *= 0.35;
    virtualRig.attentionWeight += (targetAttention - virtualRig.attentionWeight) * Math.min(1, dtSec * 3.0);

    // 持续直视鼠标超 4 秒时自然轻移视线 0.85 秒（害羞余韵期更敏感）
    if (lifeEnabled && virtualRig.attentionWeight > 0.65 && currentGazeMode === "smart" && !bongoState.busyThinking) {
      virtualRig.stareAccumSec += dtSec * (resProf && resProf.shyAvoid > 0 ? 1.6 : 1.0);
      if (virtualRig.stareAccumSec > 4.2) {
        virtualRig.stareAccumSec = 0;
        virtualRig.avertUntilMs = nowMs + 850;
        virtualRig.avertDirX = (rawNx >= 0 ? -1 : 1) * (0.28 + (resProf ? resProf.shyAvoid * 0.25 : 0));
      }
    } else {
      virtualRig.stareAccumSec = Math.max(0, virtualRig.stareAccumSec - dtSec * 0.8);
    }
    const avertX = nowMs < virtualRig.avertUntilMs ? virtualRig.avertDirX : 0;

    // 2. 眼-头延迟协同：眼珠先动（快），脑袋慢半拍跟上（柔和阻尼）
    const goalX = rawNx * virtualRig.attentionWeight;
    const goalY = rawNy * virtualRig.attentionWeight;
    virtualRig.eyeTrackX += (goalX - virtualRig.eyeTrackX) * Math.min(1, dtSec * 14.0);
    virtualRig.eyeTrackY += (goalY - virtualRig.eyeTrackY) * Math.min(1, dtSec * 14.0);
    virtualRig.headTrackX += (goalX - virtualRig.headTrackX) * Math.min(1, dtSec * 4.2);
    virtualRig.headTrackY += (goalY - virtualRig.headTrackY) * Math.min(1, dtSec * 4.2);

    // 3. 自然微扫视（Micro-Saccades）：注意力未锁死鼠标时，瞳孔每隔 1.8~4.2 秒自然轻扫
    if (!virtualRig.nextSaccadeMs || nowMs >= virtualRig.nextSaccadeMs) {
      virtualRig.nextSaccadeMs = nowMs + 1800 + Math.random() * 2400;
      if (Math.random() < 0.42) {
        virtualRig.saccadeTargetX = 0;
        virtualRig.saccadeTargetY = 0;
      } else {
        virtualRig.saccadeTargetX = (Math.random() * 2 - 1) * 0.36;
        virtualRig.saccadeTargetY = (Math.random() * 2 - 1) * 0.22;
      }
    }
    const sacStrength = Math.max(0, 1 - virtualRig.attentionWeight * 0.85);
    virtualRig.saccadeX += (virtualRig.saccadeTargetX * sacStrength - virtualRig.saccadeX) * Math.min(1, dtSec * 9.5);
    virtualRig.saccadeY += (virtualRig.saccadeTargetY * sacStrength - virtualRig.saccadeY) * Math.min(1, dtSec * 9.5);

    // 4. 说话韵律、摸头享受、拖动惯性、落地回弹、惊吓反射平滑衰减
    const pulseDecay = Math.exp(-dtSec * 2.4);
    virtualRig.browPulse *= pulseDecay;
    virtualRig.smilePulse *= Math.exp(-dtSec * 1.6);
    virtualRig.nodPulse *= Math.exp(-dtSec * 4.2);
    virtualRig.tiltPulse *= Math.exp(-dtSec * 1.8);
    virtualRig.breathPauseKick *= Math.exp(-dtSec * 3.8);

    const headpatTarget = lifeEnabled && nowMs < virtualRig.headpatActiveUntilMs ? 1.0 : 0.0;
    virtualRig.headpatLevel += (headpatTarget - virtualRig.headpatLevel) * Math.min(1, dtSec * 5.2);
    const dragTargetAngle = isDragging ? Math.max(-14, Math.min(14, virtualRig.dragTiltVel)) : 0;
    virtualRig.dragTiltVel *= Math.exp(-dtSec * 8.0);
    virtualRig.dragTiltAngle += (dragTargetAngle - virtualRig.dragTiltAngle) * Math.min(1, dtSec * 11.0);
    virtualRig.dropBounce *= Math.exp(-dtSec * 6.5);
    const startleActive = nowMs < virtualRig.startleUntilMs;
    const typingExpect = lifeEnabled && nowMs < virtualRig.typingUntilMs && !bongoState.busyThinking;

    // 5. 空闲自主偏头与视线（到期平滑回 0；触碰思考保姿期间不被常规思考打断）
    const effectiveThinking = bongoState.busyThinking && !virtualRig.isTouchThinking;
    const autoActive = (nowMs < bongoState.autoPoseUntil || virtualRig.isTouchThinking) && !effectiveThinking;
    const autoRate = Math.min(1, dtSec * 3.2);
    bongoState.autoTiltZ += ((autoActive ? bongoState.autoTiltZ : 0) - bongoState.autoTiltZ) * (autoActive ? 0.02 : autoRate);
    bongoState.autoGazeX += ((autoActive ? bongoState.autoGazeX : 0) - bongoState.autoGazeX) * (autoActive ? 0.02 : autoRate);
    bongoState.autoGazeY += ((autoActive ? bongoState.autoGazeY : 0) - bongoState.autoGazeY) * (autoActive ? 0.02 : autoRate);

    // 6. 思考态三段微表演（仅常规文字思考启用；摸一摸触发的思考严格保持被摸姿态不切态）
    const busyElapsedSec = effectiveThinking && virtualRig.busyStartMs ? (nowMs - virtualRig.busyStartMs) / 1000 : 0;
    const busyDeepFocus = effectiveThinking && busyElapsedSec > 15;
    const busyTilt = effectiveThinking
      ? (busyDeepFocus ? 4.2 : 6.8) + organicNoise1D(elapsedSec * 0.45, 7) * 2.1
      : 0;
    const busyGazeX = effectiveThinking ? -0.26 + organicNoise1D(elapsedSec * 0.55, 8) * 0.14 : 0;
    const busyGazeY = effectiveThinking ? (busyDeepFocus ? 0.14 : 0.25) + organicNoise1D(elapsedSec * 0.4, 9) * 0.08 : 0;

    // 7. 偶发放松深呼吸（每隔 18~34 秒柔和吐气一次，打破匀速呼吸机械感）
    if (!virtualRig.nextSighMs) virtualRig.nextSighMs = nowMs + 14000 + Math.random() * 14000;
    let sighOffset = 0;
    if (nowMs >= virtualRig.nextSighMs) {
      if (!virtualRig.sighStartMs) virtualRig.sighStartMs = nowMs;
      const sp = (nowMs - virtualRig.sighStartMs) / 2600;
      if (sp < 1.0) {
        sighOffset = Math.sin(sp * Math.PI) * 0.35;
      } else {
        virtualRig.sighStartMs = 0;
        virtualRig.nextSighMs = nowMs + 18000 + Math.random() * 16000;
      }
    }

    // 8. 非周期柏林有机微动 + 久坐缓慢重心漂移 + 昼夜精力缩放 + 拖动惯性/落地回弹
    const isSpeaking = nowMs < virtualRig.speakingUntilMs || bongoState.mouthOpen > 0.04;
    // 严格表情层级优先级：Layer 1 即时聊天表情队列/思考/说话 > Layer 2 话题情绪余韵 > Layer 3 待机微表情
    const chatExprActive =
      bongoState.tempExprSource === "chat" &&
      Boolean(bongoState.tempExprTimer || bongoState.tempExprQueueTimer || bongoState.tempExprIdx !== null);
    const chatPriorityActive = effectiveThinking || isSpeaking || chatExprActive;
    const effectiveResW = chatPriorityActive ? 0 : resW;

    const motionEnergy = (isAfkRest ? 0.42 : virtualRig.circadianEnergy) * (virtualRig.busyActivityScore > 0.65 && !isSpeaking ? 0.68 : 1.0);
    const postureShift = lifeEnabled ? organicNoise1D(elapsedSec * 0.035, 11) * 4.2 : 0;
    const speechNod = isSpeaking ? -Math.sin(elapsedSec * 6.5) * bongoState.mouthOpen * 3.8 - virtualRig.nodPulse * 5.2 : -virtualRig.nodPulse * 4.5;
    const dropBob = Math.sin(elapsedSec * 24) * virtualRig.dropBounce * 6.5;
    const sway = (organicNoise1D(elapsedSec * 0.38, 1) * 7.2 + organicNoise1D(elapsedSec * 0.92, 2) * 2.1) * motionEnergy + postureShift;
    const bob = (organicNoise1D(elapsedSec * 0.52, 3) * 3.8) * motionEnergy - sighOffset * 4.5 + speechNod + dropBob - (isAfkRest ? 3.5 : 0) + (virtualRig.headpatLevel * 2.2);
    const poutTilt = resProf && resProf.poutTurn > 0 ? resProf.poutTurn * effectiveResW * 12 : 0;
    const tilt = organicNoise1D(elapsedSec * 0.31, 4) * 5.2 * motionEnergy + busyTilt + bongoState.autoTiltZ + virtualRig.tiltPulse + virtualRig.dragTiltAngle + poutTilt + (typingExpect ? 3.2 : 0);

    setVts("FaceAngleX", ["ParamAngleX", "AngleX"], virtualRig.headTrackX * 22 + sway + poutTilt * 0.8);
    setVts("FaceAngleY", ["ParamAngleY", "AngleY"], virtualRig.headTrackY * 14 + bob + (startleActive ? 4.5 : 0));
    setVts("FaceAngleZ", ["ParamAngleZ", "AngleZ"], virtualRig.headTrackX * -7 + tilt);
    setVts("BodyAngleX", ["ParamBodyAngleX", "BodyAngleX"], virtualRig.headTrackX * 7.5 + sway * 0.58 + postureShift * 0.45);
    setVts("BodyAngleY", ["ParamBodyAngleY", "BodyAngleY"], virtualRig.headTrackY * 4.2 + bob * 0.45);
    setVts("BodyAngleZ", ["ParamBodyAngleZ", "BodyAngleZ"], organicNoise1D(elapsedSec * 0.26, 5) * 3.2 * motionEnergy + busyTilt * 0.25 + virtualRig.dragTiltAngle * 0.55);

    // 9. 眼神融合（眼先动追踪 + 微扫视 + 思考斜上瞟 + 空闲自主 + 害羞回避 + 打字期待）
    const typingGazeY = typingExpect ? -0.18 : 0;
    const effectiveAvertX = chatPriorityActive ? 0 : avertX;
    const eyeX = Math.max(-0.68, Math.min(0.68, virtualRig.eyeTrackX * 0.54 + virtualRig.saccadeX + busyGazeX + bongoState.autoGazeX + effectiveAvertX));
    const eyeY = Math.max(-0.68, Math.min(0.68, virtualRig.eyeTrackY * 0.52 + virtualRig.saccadeY + busyGazeY + bongoState.autoGazeY + typingGazeY));
    const mappedEyeX = currentAvatarProfile ? currentAvatarProfile.mapEyeBallX(eyeX) : eyeX;
    setVts("EyeRightX", ["ParamEyeBallX", "EyeBallX"], mappedEyeX, mappedEyeX * 1.5);
    setVts("EyeRightY", ["ParamEyeBallY", "EyeBallY"], eyeY, eyeY * 1.3);
    setVts("EyeLeftX", [], mappedEyeX);
    setVts("EyeLeftY", [], eyeY);

    // 10. 眉毛与笑眼/嘴角弧度/腮红 + 大肥鱼 509 真实专属参数实绑（聊天优先仲裁 + 触碰思考保姿不切态）
    if (chatPriorityActive && bongoState.tempExprTimer && bongoState.tempExprSource === "idle") {
      clearIdleMicroExpression(true);
    }
    const touchHoldAlive = virtualRig.isTouchThinking || nowMs < (virtualRig.touchFxUntilMs || 0);
    const idleMoodAlive =
      !chatPriorityActive &&
      (lifeEnabled || touchHoldAlive) &&
      (nowMs < virtualRig.idleMoodUntilMs || virtualRig.isTouchThinking);
    const idleRate = Math.min(1, dtSec * (chatPriorityActive ? 7.5 : 5.6));
    virtualRig.idleSmile += ((idleMoodAlive ? virtualRig.idleSmileTarget : 0) - virtualRig.idleSmile) * idleRate;
    virtualRig.idleBrow += ((idleMoodAlive ? virtualRig.idleBrowTarget : 0) - virtualRig.idleBrow) * idleRate;
    virtualRig.idleSquint += ((idleMoodAlive ? virtualRig.idleSquintTarget : 0) - virtualRig.idleSquint) * idleRate;
    virtualRig.idleCheek += ((idleMoodAlive ? virtualRig.idleCheekTarget : 0) - virtualRig.idleCheek) * idleRate;
    virtualRig.idleMouthForm += ((idleMoodAlive ? virtualRig.idleMouthFormTarget : 0) - virtualRig.idleMouthForm) * idleRate;

    // 大肥鱼真实专属微交互通道平滑插值
    const fxAlive = !chatPriorityActive && touchHoldAlive;
    virtualRig.touchPuff += ((fxAlive ? virtualRig.touchPuffTarget : 0) - virtualRig.touchPuff) * idleRate;
    virtualRig.touchShoulder += ((fxAlive ? virtualRig.touchShoulderTarget : 0) - virtualRig.touchShoulder) * idleRate;
    virtualRig.touchHip += ((fxAlive ? virtualRig.touchHipTarget : 0) - virtualRig.touchHip) * idleRate;
    virtualRig.touchBrowAngle += ((fxAlive ? virtualRig.touchBrowAngleTarget : 0) - virtualRig.touchBrowAngle) * idleRate;
    virtualRig.touchShock += ((fxAlive ? virtualRig.touchShockTarget : 0) - virtualRig.touchShock) * Math.min(1, dtSec * 12);
    virtualRig.touchKey5 += ((fxAlive ? virtualRig.touchKey5Target : 0) - virtualRig.touchKey5) * Math.min(1, dtSec * 11);
    virtualRig.touchKey6 += ((fxAlive ? virtualRig.touchKey6Target : 0) - virtualRig.touchKey6) * Math.min(1, dtSec * 10);
    virtualRig.touchKey4 += ((fxAlive ? virtualRig.touchKey4Target : 0) - virtualRig.touchKey4) * Math.min(1, dtSec * 10);
    virtualRig.touchKey9 += ((fxAlive ? virtualRig.touchKey9Target : 0) - virtualRig.touchKey9) * Math.min(1, dtSec * 10);
    virtualRig.touchWiggle *= Math.exp(-dtSec * 5.2);
    virtualRig.touchShiver *= Math.exp(-dtSec * 4.5);

    const resBrow = !chatPriorityActive && resProf ? resProf.brow * resW : 0;
    const resSmile = !chatPriorityActive && resProf ? resProf.smile * resW : 0;
    const resMouth = !chatPriorityActive && resProf ? resProf.mouth * resW : 0;
    const resCheek = !chatPriorityActive && resProf ? resProf.cheek * resW : 0;
    const resSquint = !chatPriorityActive && resProf ? resProf.squint * resW : 0;

    const dragBrow = isDragging ? 0.16 : 0;
    const focusBrow = busyDeepFocus ? -0.10 : (effectiveThinking ? 0.06 : 0);
    const browOffset = virtualRig.idleBrow + resBrow + dragBrow + (typingExpect ? 0.09 : 0) + (startleActive ? 0.22 : 0);
    const browVal = 0.45 + virtualRig.headTrackY * 0.06 + virtualRig.browPulse * 0.28 + browOffset * 0.35 + focusBrow;
    setVts("Brows", ["ParamBrowLY", "ParamBrowRY"], browVal, virtualRig.headTrackY * 0.2 + virtualRig.browPulse * 0.65 + browOffset * 1.4 + focusBrow);
    if (Math.abs(virtualRig.touchBrowAngle) > 0.01) {
      if (bongoState.paramIds.has("ParamBrowLAngle")) setP("ParamBrowLAngle", virtualRig.touchBrowAngle);
      if (bongoState.paramIds.has("ParamBrowRAngle")) setP("ParamBrowRAngle", virtualRig.touchBrowAngle);
      if (virtualRig.touchBrowAngle < -0.1 && bongoState.paramIds.has("BrowInnerUp")) {
        setP("BrowInnerUp", Math.min(1, -virtualRig.touchBrowAngle));
      }
    }

    const combinedSmile = Math.max(
      virtualRig.smilePulse * 0.72,
      virtualRig.idleSmile,
      resSmile,
      virtualRig.headpatLevel * 0.58,
      welcomeActive ? 0.52 : 0
    );
    if (combinedSmile > 0.012) {
      setVts("EyeSmileLeft", ["ParamEyeLSmile"], combinedSmile);
      setVts("EyeSmileRight", ["ParamEyeRSmile"], combinedSmile);
      if (bongoState.paramIds.has("EyeSmile")) setP("EyeSmile", Math.min(1, combinedSmile));
    }
    const combinedMouthForm =
      virtualRig.smilePulse > 0.02
        ? virtualRig.smilePulse * 0.65
        : (Math.abs(virtualRig.idleMouthForm) > 0.02
            ? virtualRig.idleMouthForm
            : (virtualRig.headpatLevel > 0.05 ? virtualRig.headpatLevel * 0.42 : (welcomeActive ? 0.45 : resMouth)));
    if (Math.abs(combinedMouthForm) > 0.012) {
      if (currentAvatarProfile && currentAvatarProfile.mouthSmileConflict && bongoState.paramIds.has("ParamMouthForm")) {
        // 解耦 VTS MouthSmile -> EyeSmile 冲突：直接驱动嘴角弧度，避免覆盖 EyeSmile 引起回弹跳帧
        setP("ParamMouthForm", Math.max(-1, Math.min(1, combinedMouthForm)));
      } else {
        setVts("MouthSmile", ["ParamMouthForm"], Math.max(0, Math.min(1, 0.5 + combinedMouthForm * 0.5)), combinedMouthForm);
      }
    }
    const combinedCheek = Math.max(virtualRig.idleCheek, resCheek, virtualRig.headpatLevel * 0.48);
    if (combinedCheek > 0.012 && !chatPriorityActive) {
      if (currentAvatarProfile && currentAvatarProfile.blushParamId) {
        // 统一路由至真实脸红参数（标准模型 -> ParamCheek；大肥鱼 -> key7 渐进权重，受聊天态互斥保护）
        const cap = currentAvatarProfile.blushParamId === "key7" ? 0.72 : 1.0;
        const w = Math.min(cap, combinedCheek);
        if (bongoState.paramIds.has(currentAvatarProfile.blushParamId)) {
          setP(currentAvatarProfile.blushParamId, w);
        }
      } else if (bongoState.paramIds.has("ParamCheek")) {
        setP("ParamCheek", Math.min(1, combinedCheek));
      }
    }

    // 写入大肥鱼真实专属面部/身体参数（鼓脸、Q弹脸盘抖动、缩肩、扭腰动腿、怕痒微颤、惊吓眼、＞＜/屑屑/爱心/兔牙）
    if (virtualRig.touchPuff > 0.015) {
      if (bongoState.paramIds.has("CheeckPuff")) setP("CheeckPuff", Math.min(1, virtualRig.touchPuff));
      if (bongoState.paramIds.has("Mouthpucker")) setP("Mouthpucker", Math.min(1, virtualRig.touchPuff * 0.85));
    }
    if (virtualRig.touchWiggle > 0.015) {
      const wig = Math.sin(elapsedSec * 36) * virtualRig.touchWiggle;
      if (bongoState.paramIds.has("CheeksWiggleX")) setP("CheeksWiggleX", wig);
      if (bongoState.paramIds.has("CheeksWiggleY")) setP("CheeksWiggleY", wig * 0.7);
    }
    if (Math.abs(virtualRig.touchShoulder) > 0.015 && bongoState.paramIds.has("ShoulderYy")) {
      setP("ShoulderYy", virtualRig.touchShoulder);
    }
    if (Math.abs(virtualRig.touchHip) > 0.015) {
      if (bongoState.paramIds.has("HipAngleZ")) setP("HipAngleZ", virtualRig.touchHip * 10);
      if (bongoState.paramIds.has("LEGAngleZ2")) setP("LEGAngleZ2", virtualRig.touchHip * 12);
    }
    if (virtualRig.touchShiver > 0.015 && bongoState.paramIds.has("Param138")) {
      setP("Param138", Math.sin(elapsedSec * 40) * virtualRig.touchShiver);
    }
    if (virtualRig.touchShock > 0.02 && bongoState.paramIds.has("SHOCKEYE")) setP("SHOCKEYE", Math.min(1, virtualRig.touchShock));
    if (virtualRig.touchKey5 > 0.02 && bongoState.paramIds.has("key5")) setP("key5", Math.min(1, virtualRig.touchKey5));
    if (virtualRig.touchKey6 > 0.02 && bongoState.paramIds.has("key6")) setP("key6", Math.min(1, virtualRig.touchKey6));
    if (virtualRig.touchKey4 > 0.02 && bongoState.paramIds.has("key4")) setP("key4", Math.min(1, virtualRig.touchKey4));
    if (virtualRig.touchKey9 > 0.02 && bongoState.paramIds.has("key9")) setP("key9", Math.min(1, virtualRig.touchKey9));

    // 11. 有机呼吸（叠加偶发深呼吸 + 说话句末吸气 + 昼夜/余韵呼吸节奏）
    const resBreathMul = resProf && lifeEnabled ? 1 + (resProf.breathMul - 1) * resW : 1.0;
    const breathSpeed = (effectiveThinking ? 2.45 : 1.85) * virtualRig.circadianBreathMul * resBreathMul * (isAfkRest ? 0.8 : 1.0);
    const breathVal = Math.max(0, Math.min(1, 0.48 + 0.42 * Math.sin(elapsedSec * breathSpeed + organicNoise1D(elapsedSec * 0.15, 6) * 0.5) + sighOffset + virtualRig.breathPauseKick));
    setVts("Auto Breath", ["ParamBreath", "Breath"], breathVal);
    if (bongoState.paramIds.has("ParamBreath")) {
      setP("ParamBreath", breathVal);
    }

    // 不规则有机自然眨眼（2.2~5.6 秒随机间隔，22% 概率轻眨两次；叠加微困/摸头/AFK 轻憩/惊吓快眨）
    if (!bongoState.nextBlinkAt) {
      bongoState.nextBlinkAt = nowMs + 1800 + Math.random() * 2400;
    }
    let eyeFactor = 1.0;
    const blinkDurMs = startleActive ? 115 : (virtualRig.circadianSleepy > 0.1 ? 210 : 170);
    if (nowMs >= bongoState.nextBlinkAt) {
      if (!bongoState.blinkStartAt) {
        bongoState.blinkStartAt = nowMs;
      }
      const prog = (nowMs - bongoState.blinkStartAt) / blinkDurMs;
      if (prog < 1.0) {
        eyeFactor = Math.abs(prog * 2 - 1);
      } else {
        bongoState.blinkStartAt = 0;
        if (bongoState.blinkDoublePending) {
          bongoState.blinkDoublePending = false;
          bongoState.nextBlinkAt = nowMs + 120;
        } else {
          bongoState.blinkDoublePending = Math.random() < 0.22;
          bongoState.nextBlinkAt = nowMs + 2200 + Math.random() * 3400;
        }
      }
    }
    const combinedSquint = Math.min(
      0.85,
      Math.max(
        virtualRig.idleSquint,
        resSquint,
        virtualRig.headpatLevel * 0.65,
        isAfkRest ? 0.62 : (lifeEnabled ? virtualRig.circadianSleepy : 0)
      )
    );
    if (combinedSquint > 0.012 && !startleActive && !welcomeActive) {
      eyeFactor *= 1 - combinedSquint * 0.44;
      if (bongoState.paramIds.has("LEyeSquint")) setP("LEyeSquint", Math.min(1, combinedSquint));
      if (bongoState.paramIds.has("REyeSquint")) setP("REyeSquint", Math.min(1, combinedSquint));
    }
    setVts("EyeOpenLeft", ["ParamEyeLOpen"], eyeFactor * 0.55, eyeFactor);
    setVts("EyeOpenRight", ["ParamEyeROpen"], eyeFactor * 0.55, eyeFactor);

    // 实时说话嘴型平滑插值（Lip-Sync）
    const mouthLerp = Math.min(1, dtSec * 16);
    bongoState.mouthOpen += (bongoState.mouthTarget - bongoState.mouthOpen) * mouthLerp;
    if (bongoState.mouthOpen > 0.002) {
      setVts("JawOpen", ["ParamMouthOpenY", "JawOpen"], bongoState.mouthOpen);
      setVts("MouthOpen", [], bongoState.mouthOpen);
    }
  }

  // 驱动 Live2D 多表情平滑混合（含免费版 Alt+1 去水印及 VTS Exp3/*.exp3.json）
  if (bongoState.expressions.length > 0) {
    const fadeRate = Math.min(1, dtSec * 6.5);
    for (let idx = 0; idx < bongoState.expressions.length; idx++) {
      const expr = bongoState.expressions[idx];
      if (!expr || expr.kind === "motion") continue;
      const target = bongoState.activeExprIndices.has(idx) ? 1 : 0;
      const prev = bongoState.exprWeights.get(idx) || 0;
      const next = Math.abs(target - prev) < 0.005 ? target : prev + (target - prev) * fadeRate;
      bongoState.exprWeights.set(idx, next);
      if (next <= 0.001) continue;

      for (const p of expr.params) {
        if (!bongoState.paramIds.has(p.Id)) continue;
        const blend = (p.Blend || "Overwrite").toLowerCase();
        if (blend === "add") {
          model.addParameterValueById(p.Id, p.Value * next, 1.0);
        } else if (blend === "multiply") {
          model.multiplyParameterValueById(p.Id, 1 + (p.Value - 1) * next, 1.0);
        } else {
          model.setParameterValueById(p.Id, p.Value, next);
        }
      }
    }
  }
}

async function setupBongoCatForModel(model, slot) {
  bongoState.active = false;
  bongoState.isBongo = false;
  bongoState.bongocatType = slot.bongocat_type || "none";
  bongoState.skinKey = `${currentSkinId}`;
  bongoState.vkToHandIdx.clear();
  bongoState.paramIds.clear();
  bongoState.paramDefaults = new Map();
  bongoState.vtsParamMap.clear();
  bongoState.vtsSmoothValues.clear();
  bongoState.expressions = [];
  bongoState.activeExprIndices.clear();
  bongoState.lastTriggeredMotionIdx = null;
  bongoState.exprWeights.clear();
  bongoState.clearHotkey = [];
  bongoState.firedHotkeys.clear();
  bongoState.handBaseUrl = slot.hand_base_url || "";
  bongoState.idleHandUrl = slot.idle_hand_url || "";
  bongoState.bgUrl = slot.bg_url || "";
  bongoState.leftKeysBaseUrl = slot.left_keys_base_url || "";
  bongoState.leftKeysFiles = new Set(Array.isArray(slot.left_keys_files) ? slot.left_keys_files : []);
  bongoState.mouthOpen = 0;
  bongoState.startTime = performance.now();

  l2dBgImgEl.classList.add("hidden");
  l2dBgImgEl.removeAttribute("src");
  l2dHandImgEl.classList.add("hidden");
  l2dHandImgEl.removeAttribute("src");

  // 读取模型全部参数 ID 与默认值
  const ids = model.getParameterIds();
  const defs = model.getParameterDefaults();
  for (const pid of ids) {
    bongoState.paramIds.add(pid);
    bongoState.paramDefaults.set(pid, defs.has(pid) ? defs.get(pid) : 0);
  }

  const isBongo = Boolean(
    slot.bongocat ||
    bongoState.leftKeysBaseUrl ||
    bongoState.paramIds.has("ParamMouseX") ||
    bongoState.paramIds.has("CatParamLeftHandDown")
  );
  bongoState.active = true;
  bongoState.isBongo = isBongo;
  if (isBongo && bongoState.bongocatType === "none") {
    bongoState.bongocatType = bongoState.leftKeysBaseUrl ? "ayangweb" : "mver";
  }
  syncInputWatcherMode();

  // 0. 读取 VTube Studio *.vtube.json 完整配置（一对多参数映射、物理配置、Hotkeys 热键、默认表情）
  let vtsHotkeys = [];
  let vtsSavedActiveExprs = [];
  if (slot.vtube_url) {
    try {
      const vResp = await fetch(slot.vtube_url);
      if (vResp.ok) {
        const vJson = await vResp.json();
        const settings = Array.isArray(vJson && vJson.ParameterSettings) ? vJson.ParameterSettings : [];
        for (const item of settings) {
          if (!item || !item.Input || !item.OutputLive2D) continue;
          const list = bongoState.vtsParamMap.get(item.Input) || [];
          list.push({
            id: item.OutputLive2D,
            inMin: typeof item.InputRangeLower === "number" ? item.InputRangeLower : -30,
            inMax: typeof item.InputRangeUpper === "number" ? item.InputRangeUpper : 30,
            outMin: typeof item.OutputRangeLower === "number" ? item.OutputRangeLower : -30,
            outMax: typeof item.OutputRangeUpper === "number" ? item.OutputRangeUpper : 30,
            smoothing: typeof item.Smoothing === "number" ? item.Smoothing : 0,
            clampIn: Boolean(item.ClampInput),
            clampOut: Boolean(item.ClampOutput),
          });
          bongoState.vtsParamMap.set(item.Input, list);
        }
        if (vJson && vJson.PhysicsSettings && model.configurePhysics) {
          model.configurePhysics({
            enabled: vJson.PhysicsSettings.Use !== false,
            fps: 60,
          });
        }
        if (Array.isArray(vJson && vJson.Hotkeys)) {
          vtsHotkeys = vJson.Hotkeys;
        }
        if (Array.isArray(vJson && vJson.SavedActiveExpressions)) {
          vtsSavedActiveExprs = vJson.SavedActiveExpressions.filter((x) => typeof x === "string");
        }
      }
    } catch (_e) {}
  }

  // 1. 加载 BongoCatMver config.json 中的按键手部 PNG 映射与表情快捷键
  let l2dExprHotkeys = [];
  if (slot.config_url) {
    try {
      const resp = await fetch(slot.config_url);
      if (resp.ok) {
        const raw = await resp.text();
        const cleaned = raw.replace(/\/\/[^\n\r]*/g, "").replace(/,\s*([}\]])/g, "$1");
        const cfg = JSON.parse(cleaned);
        const hands = cfg && cfg.standard && Array.isArray(cfg.standard.hand) ? cfg.standard.hand : [];
        hands.forEach((vkList, idx) => {
          if (Array.isArray(vkList)) {
            for (const vk of vkList) {
              if (!bongoState.vkToHandIdx.has(vk)) {
                bongoState.vkToHandIdx.set(vk, idx);
              }
            }
          }
        });
        if (cfg && cfg.standard && Array.isArray(cfg.standard.l2d_expression)) {
          l2dExprHotkeys = cfg.standard.l2d_expression;
        }
        if (cfg && cfg.decoration && Array.isArray(cfg.decoration.emoticonClear)) {
          bongoState.clearHotkey = cfg.decoration.emoticonClear;
        }
      }
    } catch (_e) {}
  }

  // 2. 加载 model3.json 中的 Expressions + VTS 扫描到的 extra_expressions（去重）
  const loadedExprUrls = new Set();
  if (slot.model_url) {
    try {
      const mResp = await fetch(slot.model_url);
      if (mResp.ok) {
        const mJson = await mResp.json();
        const exprList = (mJson && mJson.FileReferences && Array.isArray(mJson.FileReferences.Expressions))
          ? mJson.FileReferences.Expressions
          : [];
        for (let i = 0; i < exprList.length; i++) {
          const item = exprList[i];
          if (!item || !item.File) continue;
          try {
            const expUrl = new URL(item.File, slot.model_url).href;
            loadedExprUrls.add(expUrl);
            const eResp = await fetch(expUrl);
            if (!eResp.ok) continue;
            const eJson = await eResp.json();
            const params = Array.isArray(eJson.Parameters) ? eJson.Parameters : [];
            bongoState.expressions.push({
              kind: "expression",
              name: item.Name || `表情${i + 1}`,
              fileName: String(item.File).split("/").pop() || "",
              hotkey: Array.isArray(l2dExprHotkeys[i]) ? l2dExprHotkeys[i] : [],
              params,
            });
          } catch (_e) {}
        }
      }
    } catch (_e) {}
  }

  // 构建 VTS Hotkeys 索引（用于给 Exp3 挂上热键与友好名称，并识别 TriggerAnimation / RemoveAllExpressions）
  const vtsExprHotkeyByFile = new Map();
  const vtsMotionHotkeys = [];
  for (const hk of vtsHotkeys) {
    if (!hk || typeof hk !== "object") continue;
    const action = String(hk.Action || "");
    const file = String(hk.File || "").trim();
    const vks = parseVtsTriggersToVks(hk.Triggers);
    if (action === "ToggleExpression" && file) {
      vtsExprHotkeyByFile.set(file.toLowerCase(), {
        name: String(hk.Name || "").trim(),
        hotkey: vks,
      });
    } else if (action === "TriggerAnimation" && file) {
      vtsMotionHotkeys.push({
        name: String(hk.Name || file.replace(/\.motion3\.json$/i, "")).trim(),
        file,
        hotkey: vks,
        stopsOnLastFrame: Boolean(hk.StopsOnLastFrame),
      });
    } else if (action === "RemoveAllExpressions" && vks.length > 0 && bongoState.clearHotkey.length === 0) {
      bongoState.clearHotkey = vks;
    }
  }

  if (Array.isArray(slot.extra_expressions)) {
    for (const item of slot.extra_expressions) {
      if (!item || !item.url || loadedExprUrls.has(item.url)) continue;
      try {
        const eResp = await fetch(item.url);
        if (!eResp.ok) continue;
        const eJson = await eResp.json();
        const params = Array.isArray(eJson.Parameters) ? eJson.Parameters : [];
        if (params.length === 0) continue;
        loadedExprUrls.add(item.url);
        const fileName = item.file_name || decodeURIComponent(item.url.split("/").pop() || "");
        const hkInfo = vtsExprHotkeyByFile.get(fileName.toLowerCase());
        bongoState.expressions.push({
          kind: "expression",
          name: (hkInfo && hkInfo.name) || item.name || "表情",
          fileName,
          hotkey: (hkInfo && hkInfo.hotkey) || [],
          params,
        });
      } catch (_e) {}
    }
  }

  // 2b. 接入 VTS TriggerAnimation（如大肥鱼的抚胸手/竖手指/狗尾巴草切换动画）
  const extraMotions = Array.isArray(slot.extra_motions) ? slot.extra_motions : [];
  if (extraMotions.length > 0 && vtsMotionHotkeys.length > 0) {
    const motionUrlByFile = new Map();
    for (const m of extraMotions) {
      if (!m || !m.url) continue;
      const fn = (m.file_name || decodeURIComponent(m.url.split("/").pop() || "")).toLowerCase();
      motionUrlByFile.set(fn, m.url);
    }
    for (const mk of vtsMotionHotkeys) {
      const mUrl = motionUrlByFile.get(mk.file.toLowerCase());
      if (!mUrl) continue;
      bongoState.expressions.push({
        kind: "motion",
        name: mk.name,
        fileName: mk.file,
        motionUrl: mUrl,
        hotkey: mk.hotkey,
        stopsOnLastFrame: Boolean(mk.stopsOnLastFrame),
        params: [],
      });
    }
  }

  loadBongoActiveExpressions();
  // 若本地尚未记忆任何表情，自动应用 VTS SavedActiveExpressions
  if (bongoState.activeExprIndices.size === 0 && vtsSavedActiveExprs.length > 0) {
    const savedSet = new Set(vtsSavedActiveExprs.map((s) => s.toLowerCase()));
    bongoState.expressions.forEach((ex, idx) => {
      if (ex.kind === "expression" && ex.fileName && savedSet.has(ex.fileName.toLowerCase())) {
        bongoState.activeExprIndices.add(idx);
      }
    });
  }
  for (const idx of bongoState.activeExprIndices) {
    bongoState.exprWeights.set(idx, 1.0);
  }
  pushModelExpressionsToMenu();

  // 3. ayangweb/BongoCat 背景层（放在模型底层 #l2d-bg-img）
  if (bongoState.bgUrl) {
    l2dBgImgEl.src = bongoState.bgUrl;
    l2dBgImgEl.classList.remove("hidden");
    syncBongoHandOverlayBounds();
  }

  // 4. 手部按键叠加层（放在模型顶层 #l2d-hand-img）
  if (
    (bongoState.vkToHandIdx.size > 0 && bongoState.handBaseUrl) ||
    bongoState.idleHandUrl ||
    (bongoState.leftKeysBaseUrl && bongoState.leftKeysFiles.size > 0)
  ) {
    updateBongoHandSprite();
    syncBongoHandOverlayBounds();
  }

  model.setBeforeUpdate((m, dtSec) => applyBongoLive2DParams(m, dtSec));
}

function getActiveSlot(skin) {
  if (!skin || !skin.slots) return null;
  const slots = skin.slots;
  if (skin.default_mode && slots[skin.default_mode]) return slots[skin.default_mode];
  if (slots.full) return slots.full;
  if (slots.chibi) return slots.chibi;
  const firstKey = Object.keys(slots)[0];
  return firstKey ? slots[firstKey] : null;
}

function showMediaState(stateName = "idle") {
  const skin = skinsMap[currentSkinId];
  const slot = getActiveSlot(skin);
  if (!slot || slot.engine !== "media") return;

  const urls = slot.state_urls || {};
  const targetUrl = urls[stateName] || urls.idle;
  if (!targetUrl) return;

  const isVideo = /\.webm(\?.*)?$/i.test(targetUrl);
  if (isVideo) {
    mediaImgEl.classList.add("hidden");
    mediaVideoEl.classList.remove("hidden");
    if (mediaVideoEl.src !== targetUrl) {
      mediaVideoEl.src = targetUrl;
      mediaVideoEl.play().catch(() => {});
    }
  } else {
    mediaVideoEl.classList.add("hidden");
    mediaImgEl.classList.remove("hidden");
    if (mediaImgEl.src !== targetUrl) {
      mediaImgEl.src = targetUrl;
    }
  }
}

function playBounceEffect() {
  const el = !mediaVideoEl.classList.contains("hidden") ? mediaVideoEl : mediaImgEl;
  if (!el || el.classList.contains("hidden")) return;
  el.classList.remove("bouncing");
  void el.offsetWidth;
  el.classList.add("bouncing");
  setTimeout(() => el.classList.remove("bouncing"), 480);
}

async function renderCurrentSlot() {
  const skin = skinsMap[currentSkinId];
  const slot = getActiveSlot(skin);
  if (!slot) {
    showBubble("当前皮肤包缺少可用的展示资源", 5000);
    return;
  }

  currentEngine = slot.engine || "media";

  if (currentEngine === "media") {
    l2dStageEl.classList.add("hidden");
    if (window.HajimiCubism5Engine) {
      window.HajimiCubism5Engine.setPaused(true);
    }
    mediaStageEl.classList.remove("hidden");
    bongoState.active = false;
    bongoState.expressions = [];
    pushModelExpressionsToMenu();
    showMediaState("idle");
    applyCharacterScale();
    return;
  }

  if (currentEngine === "live2d") {
    mediaStageEl.classList.add("hidden");
    l2dStageEl.classList.remove("hidden");
    try {
      await ensureLive2DInitialized();
      window.HajimiCubism5Engine.resize(window.innerWidth, window.innerHeight);
      const model = await window.HajimiCubism5Engine.loadModel(slot.model_url, {
        extraIdleMotionUrl: slot.idle_motion_url || "",
      });
      currentModel = model;
      await setupBongoCatForModel(model, slot);
      await refreshAvatarProfile(currentSkinId, "live2d", slot, model);
      applyCharacterScale();
    } catch (err) {
      console.error("Live2D 加载失败:", err);
      showBubble(`Live2D 加载失败：${err.message}`, 6000);
    }
    return;
  }

  if (currentEngine === "vrm") {
    mediaStageEl.classList.add("hidden");
    l2dStageEl.classList.add("hidden");
    showBubble("已识别 VRM 3D 骨骼拓展位（待安装 Three.js VRM 模块后即可启用）", 6000);
  }
}

function clearChatExpressionState(removeActive = true) {
  if (bongoState.tempExprQueueTimer) {
    clearTimeout(bongoState.tempExprQueueTimer);
    bongoState.tempExprQueueTimer = null;
  }
  if (bongoState.tempExprTimer) {
    clearTimeout(bongoState.tempExprTimer);
    bongoState.tempExprTimer = null;
  }
  bongoState.tempExprQueue = [];
  if (removeActive && bongoState.tempExprIdx !== null) {
    bongoState.activeExprIndices.delete(bongoState.tempExprIdx);
    bongoState.tempExprIdx = null;
  }
  bongoState.tempExprSource = null;
}

function resolveAvatarExpressionIdx(emotion, exprHint) {
  let matchIdx = -1;
  const hint = String(exprHint || "").trim();
  if (hint) {
    matchIdx = findSafeAutoExpressionIdx([hint]);
  }
  if (matchIdx < 0 && emotion) {
    const kwMap = {
      happy: ["＞＜", "爱心", "兴奋", "笑", "兔牙"],
      shy: ["脸红", "害羞"],
      haqi: ["黑脸", "屑", "生气"],
      caring: ["爱心", "＞＜", "兔牙"],
      curious: ["圈圈", "加载"],
      sleepy: ["冷汗", "流泪", "发呆"],
    };
    const kws = kwMap[emotion] || [];
    const poolIndices = [];
    for (const kw of kws) {
      const idx = findSafeAutoExpressionIdx([kw]);
      if (idx >= 0 && !poolIndices.includes(idx)) poolIndices.push(idx);
    }
    if (poolIndices.length === 1) {
      matchIdx = poolIndices[0];
    } else if (poolIndices.length > 1) {
      const filtered = poolIndices.filter((idx) => idx !== bongoState.tempExprIdx);
      const pickFrom = filtered.length > 0 ? filtered : poolIndices;
      matchIdx = pickFrom[Math.floor(Math.random() * pickFrom.length)];
    }
  }
  return matchIdx;
}

function scheduleChatExprRelease(epoch, waitMs) {
  if (bongoState.tempExprTimer) {
    clearTimeout(bongoState.tempExprTimer);
    bongoState.tempExprTimer = null;
  }
  bongoState.tempExprTimer = setTimeout(() => {
    if (epoch !== bongoState.tempExprEpoch) return;
    const nowMs = performance.now();
    const stillSpeaking = nowMs < virtualRig.speakingUntilMs || bongoState.mouthOpen > 0.04;
    if (stillSpeaking) {
      // 语音或打字仍在输出时自动顺延，绝不在说话中途突然撤表情
      scheduleChatExprRelease(epoch, CHAT_EXPR_SPEAK_EXTEND_MS);
      return;
    }
    const prevIdx = bongoState.tempExprIdx;
    const prevExpr = prevIdx !== null ? bongoState.expressions[prevIdx] : null;
    if (prevIdx !== null) {
      bongoState.activeExprIndices.delete(prevIdx);
      bongoState.tempExprIdx = null;
      pushModelExpressionsToMenu();
    }
    bongoState.tempExprTimer = null;
    bongoState.tempExprSource = null;
    console.log(
      `[expr] chat expression released: #${prevIdx}(${prevExpr ? prevExpr.name : ""}), epoch=${epoch}`
    );
  }, waitMs);
}

function triggerTempActionExpression(actionName, holdMs = 6500) {
  const idx = findSafeAutoExpressionIdx([actionName]);
  if (idx < 0) return false;
  if (bongoState.tempActionExprTimer) {
    clearTimeout(bongoState.tempActionExprTimer);
    bongoState.tempActionExprTimer = null;
  }
  if (bongoState.tempActionExprIdx !== null && bongoState.tempActionExprIdx !== idx) {
    bongoState.activeExprIndices.delete(bongoState.tempActionExprIdx);
  }
  bongoState.activeExprIndices.add(idx);
  bongoState.tempActionExprIdx = idx;
  pushModelExpressionsToMenu();
  bongoState.tempActionExprTimer = setTimeout(() => {
    if (bongoState.tempActionExprIdx !== null) {
      bongoState.activeExprIndices.delete(bongoState.tempActionExprIdx);
      bongoState.tempActionExprIdx = null;
      pushModelExpressionsToMenu();
    }
    bongoState.tempActionExprTimer = null;
  }, holdMs);
  return true;
}

function triggerAvatarCommand(cmd) {
  setPetBusyState(false);
  if (cmd && cmd.reset) {
    if (avatarDirector) avatarDirector.reset();
    clearChatExpressionState(true);
    clearIdleMicroExpression(true);
    if (bongoState.tempActionTimer) {
      clearTimeout(bongoState.tempActionTimer);
      bongoState.tempActionTimer = null;
    }
    if (bongoState.pendingActionDrainTimer) {
      clearTimeout(bongoState.pendingActionDrainTimer);
      bongoState.pendingActionDrainTimer = null;
    }
    bongoState.tempActionEnterUrl = "";
    bongoState.tempActionReturnUrl = "";
    bongoState.tempActionReturnName = "";
    bongoState.pendingActionReturns = [];
    if (currentModel && currentModel.clearHeldActionParams) {
      try {
        currentModel.clearHeldActionParams();
      } catch (_e) {}
    }
    console.info("[avatar-director] reset executed (actions + expressions cleared)");
    return;
  }
  if (currentEngine === "media") {
    showMediaState(cmd.expression || "idle");
    playBounceEffect();
    return;
  }
  if (currentEngine === "live2d" && currentModel) {
    if (currentAvatarProfile && currentAvatarProfile.hasTapMotion) {
      try {
        currentModel.playMotionGroup(cmd.motion || "Tap");
      } catch (_e) {}
    }

    // 1. 优先响应 AI 指定的肢体动作标签 [act:举手/竖手指/狗尾草/前倾]，成对动作同步说话时长（上限 12s）自动柔和收回
    const actName = String(cmd.action || "").trim();
    const speechMs = Number(cmd.speech_duration_ms) || 0;
    const customDurMs = Number(cmd.duration_ms) || 0;
    const actionHoldMs = customDurMs > 0
      ? Math.min(12000, Math.max(2200, customDurMs))
      : (speechMs > 0 ? Math.min(12000, Math.max(3500, speechMs + 1500)) : 5500);

    if (actName && bongoState.expressions.length > 0) {
      let motionOk = false;
      if (actName.includes("举手") || actName.includes("抚胸")) {
        motionOk = triggerAutoMotionWithReset(
          ["抚胸手打开", "默认手切举手", "举手"],
          ["抚胸手关闭", "举手切默认手"],
          actionHoldMs
        );
      } else if (actName.includes("狗尾草") || actName.includes("狗尾巴草") || actName.includes("草")) {
        motionOk = triggerAutoMotionWithReset(
          ["狗尾巴草打开", "狗尾草切换出来", "狗尾巴草", "狗尾草"],
          ["狗尾巴草关闭", "狗尾草切回默认手"],
          actionHoldMs
        );
      } else if (actName.includes("竖手指") || actName.includes("指")) {
        motionOk = triggerAutoMotionWithReset(
          ["竖手指打开", "竖手指切出来动画", "竖手指"],
          ["竖手指关闭", "竖手指切回默认", "竖手指切回默认手"],
          actionHoldMs
        );
      } else {
        motionOk = triggerAutoMotionWithReset([actName], ["关闭", "切回默认", "默认手"], actionHoldMs);
      }
      if (!motionOk) {
        triggerTempActionExpression(actName, Math.min(12000, actionHoldMs + 1000));
      } else if (avatarDirector) {
        avatarDirector.trackGestureLifecycle(actName, { durationMs: actionHoldMs, speechDurationMs: speechMs });
      }
    } else if (cmd.expression === "happy" && Math.random() < 0.35) {
      triggerAutoMotionWithReset(
        ["抚胸手打开", "默认手切举手", "举手"],
        ["抚胸手关闭", "举手切默认手"],
        4500
      );
    }

    // 2. 构建本轮有序表情队列（由 AvatarDirector 按真实 ratio 进度驱动，取代固定 4.5s 死定时）
    const rawQueue = Array.isArray(cmd.expression_queue) && cmd.expression_queue.length > 0
      ? cmd.expression_queue
      : (cmd.expr_hint || cmd.expression
          ? [{ expression: cmd.expression || "", expr_hint: cmd.expr_hint || "", ratio: 0, explicit: true, intensity: "full" }]
          : []);

    if (bongoState.expressions.length > 0 && rawQueue.length > 0) {
      bongoState.tempExprEpoch += 1;
      const epoch = bongoState.tempExprEpoch;
      const hadPrevQueue = Boolean(bongoState.tempExprQueueTimer || bongoState.tempExprTimer);
      clearIdleMicroExpression(true);
      clearAfterglowTimer();
      if (bongoState.tempExprQueueTimer) {
        clearTimeout(bongoState.tempExprQueueTimer);
        bongoState.tempExprQueueTimer = null;
      }
      if (bongoState.tempExprTimer) {
        clearTimeout(bongoState.tempExprTimer);
        bongoState.tempExprTimer = null;
      }
      bongoState.tempExprQueue = rawQueue.slice(0, 6);

      if (hadPrevQueue) {
        console.log(`[expr] interrupted previous expression state by new command, epoch=${epoch}, queueLen=${bongoState.tempExprQueue.length}`);
      }

      const applyStep = (step, stepIdx, meta) => {
        if (epoch !== bongoState.tempExprEpoch) return;
        const emo = String(step.expression || "").trim();
        const hint = String(step.expr_hint || "").trim();
        const isLast = stepIdx === bongoState.tempExprQueue.length - 1;
        const isLight = Boolean(meta && meta.isLight);
        const matchIdx = resolveAvatarExpressionIdx(emo, hint);

        if (emo && emo !== "shy") {
          virtualRig.idleCheek = 0;
          virtualRig.idleCheekTarget = 0;
        }

        if (matchIdx >= 0 && !isLight) {
          const matchedExpr = bongoState.expressions[matchIdx];
          if (bongoState.tempExprIdx !== null && bongoState.tempExprIdx !== matchIdx) {
            bongoState.activeExprIndices.delete(bongoState.tempExprIdx);
          }
          bongoState.activeExprIndices.add(matchIdx);
          bongoState.tempExprIdx = matchIdx;
          bongoState.tempExprSource = "chat";
          pushModelExpressionsToMenu();
          console.log(
            `[expr] avatar_command step ${stepIdx + 1}/${bongoState.tempExprQueue.length}: emotion=${emo}, hint=${hint}, matched=#${matchIdx}(${matchedExpr ? matchedExpr.name : ""}), delayMs=${meta ? meta.delayMs : 0}, epoch=${epoch}`
          );
        } else if (isLight && emo) {
          // 语义兜底（无显式标签）：仅触发温和微表情脉冲，克制不浮夸
          triggerIdleMoodKind(emo, 0.72);
          console.log(
            `[expr] avatar_command light-fallback step ${stepIdx + 1}/${bongoState.tempExprQueue.length}: emotion=${emo}, epoch=${epoch}`
          );
        } else {
          console.log(
            `[expr] avatar_command no match step ${stepIdx + 1}/${bongoState.tempExprQueue.length}: emotion=${emo}, hint=${hint}, poolSize=${bongoState.expressions.length}`
          );
        }

        if (isLast) {
          if (emo) applyTopicResidue(emo);
          scheduleChatExprRelease(epoch, customDurMs > 0 ? customDurMs : CHAT_EXPR_HOLD_MS);
        }
      };

      if (avatarDirector) {
        avatarDirector.scheduleExpressionQueue(bongoState.tempExprQueue, {
          speechDurationMs: speechMs,
          textLength: currentStreamText ? currentStreamText.length : 28,
          onStep: applyStep,
        });
      } else {
        applyStep(bongoState.tempExprQueue[0], 0, { isLight: false, delayMs: 0 });
      }
    } else if (cmd.expression) {
      applyTopicResidue(cmd.expression);
    }
  }
}

function connectWebSocket() {
  ws = new WebSocket(BACKEND_WS);
  ws.onopen = () => {
    window.hajimiAPI.reportWsStatus(true);
    syncInputWatcherMode();
    refreshJournalBadge();
  };
  ws.onclose = () => {
    setPetBusyState(false);
    updateWorkBadge(null);
    if (window.hajimiAPI && window.hajimiAPI.updateBackgroundTasks) {
      window.hajimiAPI.updateBackgroundTasks([]);
    }
    bongoState.mouthTarget = 0;
    showBubble("", 0);
    window.hajimiAPI.reportWsStatus(false);
    if (window.hajimiAPI && window.hajimiAPI.forwardChatStream) {
      window.hajimiAPI.forwardChatStream({ kind: "disconnected" });
    }
    setTimeout(connectWebSocket, 2500);
  };
  ws.onmessage = (event) => {
    let msg = null;
    try {
      msg = JSON.parse(event.data);
    } catch (_e) {
      return;
    }

    if (msg.type === "input_activity") {
      const nextVks = Array.isArray(msg.vks) ? msg.vks : [];
      for (const vk of nextVks) {
        if (!bongoState.vks.has(vk)) bongoState.lastVk = vk;
      }
      bongoState.vks = new Set(nextVks);
      bongoState.ml = Boolean(msg.ml);
      bongoState.mr = Boolean(msg.mr);
      if (typeof msg.mx === "number") bongoState.mx = msg.mx;
      if (typeof msg.my === "number") bongoState.my = msg.my;
      if (currentEngine === "live2d" && bongoState.active) {
        updateBongoHandSprite();
        handleBongoExpressionHotkeys();
      }
      return;
    }

    if (msg.type === "proactive_trigger") {
      triggerAvatarCommand(msg);
      showBubble(msg.text || "", 8000);
    } else if (msg.type === "background_tasks") {
      reportCharRectToMain();
      if (window.hajimiAPI && window.hajimiAPI.updateBackgroundTasks) {
        window.hajimiAPI.updateBackgroundTasks(Array.isArray(msg.tasks) ? msg.tasks : []);
      }
    } else if (msg.type === "agy_task_done") {
      triggerAvatarCommand({ expression: "happy", motion: "Tap" });
      const doneText = msg.text || "AGY 后台任务已经跑完啦~";
      showBubble(doneText, 12000, {
        hasFullReply: true,
        conversationId: msg.conversation_id || "",
        source: msg.source || "agy_external",
      });
      hajimiVoicePlayer.playTaskDoneChime();
    } else if (msg.type === "memory_recorded") {
      if (window.hajimiAPI && window.hajimiAPI.notifyMemoryRecorded) {
        window.hajimiAPI.notifyMemoryRecorded(msg);
      }
    } else if (msg.type === "journal_alert") {
      if (msg.summary) {
        updateJournalBadge(msg.summary);
      }
      if (window.hajimiAPI && window.hajimiAPI.notifyJournalAlert) {
        window.hajimiAPI.notifyJournalAlert(msg);
      }
      // 轻气泡闪一下：未开勿扰、非手机模式且当前不在展示完整回复时，头顶轻飘 4.5 秒自动收起
      const isPhoneOpen = Boolean(chatOpen && currentChatMode === "phone");
      if (msg.flash_bubble && msg.text && !isPhoneOpen && !activeBubbleInfo.visible) {
        showBubble(msg.text, 4500);
      }
    } else if (msg.type === "task_status") {
      const isActive = Boolean(msg.active);
      setPetBusyState(isActive);
      updateWorkBadge(isActive ? msg : null);
      if (window.hajimiAPI && window.hajimiAPI.forwardChatStream) {
        window.hajimiAPI.forwardChatStream({
          kind: "task_status",
          active: isActive,
          waiting_user: Boolean(msg.waiting_user),
          elapsed_sec: Number(msg.elapsed_sec || 0),
          stage_hint: msg.stage_hint || "",
          display_who: msg.display_who || "",
          conversation_id: msg.conversation_id || "",
          is_initial: Boolean(msg.is_initial),
        });
      }
      // 等待人工确认时顺手弹一句简短提示（带去 AGY 按钮）；平时只用轻量呼吸徽章，不霸屏
      if (isActive && msg.waiting_user && !(chatOpen && currentChatMode === "phone")) {
        const who = msg.display_who || "哈基米";
        showBubble(`${who}正在等你在 Antigravity 里点允许，确认后就会继续……`, 0, {
          hasFullReply: true,
          conversationId: msg.conversation_id || "",
        });
      }
    } else if (msg.type === "status_hint") {
      setPetBusyState(msg.busy !== false);
      if (window.hajimiAPI && window.hajimiAPI.forwardChatStream) {
        window.hajimiAPI.forwardChatStream({
          kind: "status",
          text: msg.text || "正在回复中……",
          waiting_user: Boolean(msg.waiting_user),
          conversation_id: msg.conversation_id || "",
        });
      }
      if (!(chatOpen && currentChatMode === "phone")) {
        // 摸一摸触发思考期间，保留已经弹出的分部位过渡微气泡，不用通用的“唔……”覆盖
        if (!(virtualRig.isTouchThinking && !msg.waiting_user)) {
          showBubble(msg.text || "正在回复中……", msg.waiting_user ? 0 : 60000, {
            hasFullReply: Boolean(msg.waiting_user),
            conversationId: msg.conversation_id || "",
          });
        }
      }
    } else if (msg.type === "avatar_command") {
      triggerAvatarCommand(msg);
    } else if (msg.type === "assistant_stream") {
      if (msg.message_id !== activeStreamMessageId) {
        activeStreamMessageId = msg.message_id;
        currentStreamText = "";
        virtualRig.streamLeadJudged = false;
      }
      if (msg.delta) {
        if (virtualRig.isTouchThinking) {
          virtualRig.isTouchThinking = false;
        }
        currentStreamText += msg.delta;
        driveSpeechMouth(msg.delta);
        if (!(chatOpen && currentChatMode === "phone")) {
          showBubble(currentStreamText, 0);
        } else if (activeBubbleInfo && activeBubbleInfo.visible) {
          showBubble("", 0);
        }
      }
      if (msg.is_end) {
        bongoState.mouthTarget = 0;
        if (avatarDirector) avatarDirector.notifySpeechEnded();
        if (msg.turn_done !== false) {
          setPetBusyState(false);
        }
      }
      const images = Array.isArray(msg.images) ? msg.images : [];
      const blocks = Array.isArray(msg.blocks) ? msg.blocks : [];
      if (window.hajimiAPI && window.hajimiAPI.forwardChatStream) {
        window.hajimiAPI.forwardChatStream({
          kind: "stream",
          message_id: msg.message_id || activeStreamMessageId || "",
          delta: msg.delta || "",
          text: msg.is_end && msg.full_text ? msg.full_text : currentStreamText,
          bubble_text: currentStreamText,
          is_end: Boolean(msg.is_end),
          turn_done: msg.turn_done !== false,
          has_full_reply: Boolean(msg.has_full_reply),
          conversation_id: msg.conversation_id || "",
          images,
          blocks,
        });
      }
      if (msg.is_end) {
        const finalSpokenText = currentStreamText.trim();
        const audioBlocks = blocks.filter((b) => b && b.type === "audio" && b.url);
        if (!(chatOpen && currentChatMode === "phone") && (finalSpokenText || images.length > 0 || audioBlocks.length > 0)) {
          showBubble(currentStreamText, 11000, {
            hasFullReply: Boolean(msg.has_full_reply),
            conversationId: msg.conversation_id || "",
            images,
            blocks,
          });
        } else {
          showBubble("", 0);
        }
        if (audioBlocks.length > 0) {
          const cfg = hajimiVoicePlayer.getConfig() || {};
          const pb = cfg.playback || {};
          if (pb.enabled !== false && pb.auto_play_voice_note) {
            hajimiVoicePlayer.playUrl(audioBlocks[0].url, audioBlocks[0].id || audioBlocks[0].url);
          }
        }
      }
    }
  };
  startAutonomousLifeLoop();
}

let lastInteractionType = "chat";

function sendUserMessage(payloadOrText, interaction = "chat") {
  lastInteractionType = interaction || "chat";
  hajimiVoicePlayer.stop();
  const isObj = payloadOrText && typeof payloadOrText === "object";
  const text = isObj ? String(payloadOrText.text || "") : String(payloadOrText || "");
  const attachments = isObj && Array.isArray(payloadOrText.attachments) ? payloadOrText.attachments : [];

  if (interaction !== "poke") {
    virtualRig.isTouchThinking = false;
    clearIdleMicroExpression(true);
  }
  clearAfterglowTimer();
  virtualRig.typingUntilMs = 0;
  if (interaction === "chat") {
    virtualRig.topicTurns = Math.min(12, virtualRig.topicTurns + 1);
  }
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    showBubble("后台大脑正在连接中，请稍等两秒再试~", 4000);
    return;
  }
  if (interaction === "chat" && window.hajimiAPI && window.hajimiAPI.forwardChatStream) {
    window.hajimiAPI.forwardChatStream({ kind: "user", text, attachments });
  }
  ws.send(
    JSON.stringify({
      type: "user_message",
      interaction,
      text,
      attachments,
      persona_id: "hajimi",
      permission_mode: currentBrain.permissionMode || "full",
      model_tier: currentBrain.modelTier || "auto",
      timestamp: new Date().toISOString(),
    })
  );
}

// ============================================================================
// 真·Live2D 网格级精细部位识别 + 15+ 部位即时反馈（0 Token）+ 连戳合并 AI 感知
// ============================================================================
const touchBatchState = {
  timer: null,
  partKey: "",
  partLabel: "",
  gesture: "tap",
  count: 0,
  lastRubNotifyMs: 0,
};

function resolveBodyPartAt(clientX, clientY) {
  const r = getCharacterRect();
  const centerX = r ? (r.left + r.right) * 0.5 : window.innerWidth * 0.5;
  const sideDir = clientX < centerX ? -1 : 1; // -1 人物画面左侧, +1 人物画面右侧

  // 1. 优先走 Cubism 5 真实网格三角形命中（跟着动作/换装/开关尾巴 100% 实时贴合）
  if (currentEngine === "live2d" && currentModel && typeof currentModel.hitTestPartAtClientPoint === "function") {
    const hit = currentModel.hitTestPartAtClientPoint(clientX, clientY);
    if (hit && hit.partName) {
      const name = String(hit.partName).trim();
      const lx = typeof hit.localX === "number" ? hit.localX : 0.5;
      const ly = typeof hit.localY === "number" ? hit.localY : 0.5;

      if (/呆毛|发饰/.test(name)) return { key: "ahoge", label: name.includes("呆毛") ? "呆毛" : "发饰", side: sideDir, raw: name };
      if (/耳朵/.test(name)) {
        const isLeft = name.includes("←") || (!name.includes("→") && sideDir < 0);
        return { key: isLeft ? "ear_left" : "ear_right", label: isLeft ? "左耳" : "右耳", side: isLeft ? -1 : 1, raw: name };
      }
      if (/前发|后发|侧发|厚度头发|后脑勺|头发/.test(name)) return { key: "head_top", label: "头顶头发", side: sideDir, raw: name };
      if (/眼|眉|镜/.test(name)) return { key: "eyes", label: "眼睛附近", side: sideDir, raw: name };
      if (/鼻/.test(name)) return { key: "nose", label: "鼻子", side: 0, raw: name };
      if (/嘴|口/.test(name)) return { key: "mouth_chin", label: "嘴角", side: 0, raw: name };
      if (/脸/.test(name)) {
        if (ly < 0.34) return { key: "forehead", label: "额头", side: 0, raw: name };
        if (ly > 0.74) return { key: "mouth_chin", label: "下巴", side: 0, raw: name };
        if (lx < 0.45) return { key: "cheek_left", label: "左脸颊", side: -1, raw: name };
        if (lx > 0.55) return { key: "cheek_right", label: "右脸颊", side: 1, raw: name };
        return { key: "nose", label: "鼻尖", side: 0, raw: name };
      }
      if (/脖子|领子/.test(name)) return { key: "neck", label: "脖子", side: sideDir, raw: name };
      if (/胸/.test(name)) return { key: "chest", label: "胸口", side: 0, raw: name };
      if (/尾巴/.test(name)) return { key: "tail", label: "尾巴", side: sideDir, raw: name };
      if (/手|举手|竖食指|狗尾草/.test(name) && !/手臂/.test(name)) {
        return { key: "hand", label: name.includes("狗尾草") ? "手里的狗尾草" : "手", side: sideDir, raw: name };
      }
      if (/肩|大臂|手臂/.test(name)) {
        const isLeft = sideDir < 0;
        return { key: isLeft ? "shoulder_left" : "shoulder_right", label: isLeft ? "左肩/手臂" : "右肩/手臂", side: sideDir, raw: name };
      }
      if (/腰|裙|蝴蝶结/.test(name)) {
        return { key: name.includes("腰") ? "waist" : "skirt", label: name.includes("腰") ? "腰腹" : "裙摆", side: sideDir, raw: name };
      }
      if (/腿/.test(name)) {
        const isLeft = name.includes("左") || (!name.includes("右") && sideDir < 0);
        const s = isLeft ? -1 : 1;
        const sideLabel = isLeft ? "左" : "右";
        if (ly < 0.36) return { key: isLeft ? "thigh_left" : "thigh_right", label: `${sideLabel}大腿`, side: s, raw: name };
        if (ly < 0.54) return { key: isLeft ? "knee_left" : "knee_right", label: `${sideLabel}膝盖`, side: s, raw: name };
        if (ly < 0.80) return { key: isLeft ? "calf_left" : "calf_right", label: `${sideLabel}小腿`, side: s, raw: name };
        return { key: isLeft ? "foot_left" : "foot_right", label: `${sideLabel}脚丫`, side: s, raw: name };
      }
    }
  }

  // 2. 兜底：非 Live2D 或无命名部件皮肤，按人物真实包围盒精细解剖比例划分
  if (!r || r.height <= 10) return { key: "head_top", label: "头顶", side: 0, raw: "fallback" };
  const ry = Math.max(0, Math.min(1, (clientY - r.top) / r.height));
  const rx = Math.max(0, Math.min(1, (clientX - r.left) / Math.max(1, r.width)));
  const isLeft = rx < 0.5;
  const s = isLeft ? -1 : 1;
  const sideLabel = isLeft ? "左" : "右";
  if (ry < 0.11) return { key: "head_top", label: "头顶头发", side: s, raw: "fallback" };
  if (ry < 0.19) return rx < 0.28 || rx > 0.72 ? { key: isLeft ? "ear_left" : "ear_right", label: `${sideLabel}耳`, side: s, raw: "fallback" } : { key: "forehead", label: "额头", side: 0, raw: "fallback" };
  if (ry < 0.29) return Math.abs(rx - 0.5) > 0.14 ? { key: isLeft ? "cheek_left" : "cheek_right", label: `${sideLabel}脸颊`, side: s, raw: "fallback" } : { key: "eyes", label: "眼睛附近", side: s, raw: "fallback" };
  if (ry < 0.34) return { key: "neck", label: "脖子", side: s, raw: "fallback" };
  if (ry < 0.48) return Math.abs(rx - 0.5) > 0.22 ? { key: isLeft ? "shoulder_left" : "shoulder_right", label: `${sideLabel}肩/手臂`, side: s, raw: "fallback" } : { key: "chest", label: "胸口", side: 0, raw: "fallback" };
  if (ry < 0.62) return { key: "waist", label: "腰腹/裙摆", side: s, raw: "fallback" };
  if (ry < 0.76) return { key: isLeft ? "thigh_left" : "thigh_right", label: `${sideLabel}大腿`, side: s, raw: "fallback" };
  if (ry < 0.90) return { key: isLeft ? "calf_left" : "calf_right", label: `${sideLabel}小腿`, side: s, raw: "fallback" };
  return { key: isLeft ? "foot_left" : "foot_right", label: `${sideLabel}脚丫`, side: s, raw: "fallback" };
}

function applyTouchFeedback(part, gesture = "tap", streak = 1) {
  const nowMs = performance.now();
  const key = part.key || "head_top";
  const side = part.side || 0;
  const isMid = streak === 2 || streak === 3;
  const isRapid = streak >= 4;
  const isSoft = gesture === "rub" || gesture === "hold";

  clearIdleMicroExpression(false);

  const propMod = window.HajimiAvatarProfile && currentTouchProp !== "hand"
    ? window.HajimiAvatarProfile.getPropVisualProfile(part, gesture, currentTouchProp, streak)
    : null;

  const setExpr = (opts) => {
    const dur = opts.dur || 2800;
    const mergedCheek = Math.max(opts.cheek || 0, propMod ? propMod.blushTarget || 0 : 0);
    const mergedSquint = Math.max(opts.squint || 0, propMod ? propMod.squintBoost || 0 : 0);
    const mergedShiver = Math.max(opts.shiver || 0, propMod ? propMod.shiverAmp || 0 : 0);
    const mergedShock = Math.max(opts.shock || 0, propMod ? propMod.shockPulse || 0 : 0);
    virtualRig.idleSmileTarget = opts.smile || 0;
    virtualRig.idleMouthFormTarget = opts.mouth || 0;
    virtualRig.idleBrowTarget = opts.brow || 0;
    virtualRig.idleSquintTarget = mergedSquint;
    virtualRig.idleCheekTarget = mergedCheek;
    virtualRig.touchPuffTarget = opts.puff || 0;
    virtualRig.touchShoulderTarget = opts.shoulder || 0;
    virtualRig.touchHipTarget = opts.hip || 0;
    virtualRig.touchBrowAngleTarget = opts.browAngle || 0;
    virtualRig.touchShockTarget = mergedShock;
    virtualRig.touchKey5Target = opts.key5 || 0;
    virtualRig.touchKey6Target = opts.key6 || 0;
    virtualRig.touchKey4Target = opts.key4 || 0;
    virtualRig.touchKey9Target = opts.key9 || 0;
    if (opts.wiggle) virtualRig.touchWiggle = Math.max(virtualRig.touchWiggle, opts.wiggle);
    if (mergedShiver) virtualRig.touchShiver = Math.max(virtualRig.touchShiver, mergedShiver);
    virtualRig.idleMoodUntilMs = nowMs + dur;
    virtualRig.touchFxUntilMs = nowMs + dur;
    bongoState.autoTiltZ = (opts.tilt || 0) + (propMod && propMod.headTiltDir ? propMod.headTiltDir * 4.5 : 0);
    bongoState.autoGazeX = opts.gazeX || 0;
    bongoState.autoGazeY = opts.gazeY || 0;
    bongoState.autoPoseUntil = nowMs + dur;
    if (opts.nod) virtualRig.nodPulse = Math.min(1, virtualRig.nodPulse + opts.nod);
    if (opts.blink) bongoState.nextBlinkAt = nowMs;
    if (opts.startle || mergedShock > 0.5) virtualRig.startleUntilMs = nowMs + 260;

    // 道具触发的配对动作（如逗猫棒连逗触发举手想抓、皮鞭连抽触发竖手指抗议）
    if (propMod && propMod.action && !bongoState.tempActionTimer) {
      if (propMod.action === "举手") {
        triggerAutoMotionWithReset(["抚胸手打开", "默认手切举手", "举手"], ["抚胸手关闭", "举手切默认手"], 3200);
      } else if (propMod.action === "竖手指") {
        triggerAutoMotionWithReset(["竖手指打开", "竖手指切出来动画", "竖手指"], ["竖手指关闭", "竖手指切回默认", "竖手指切回默认手"], 3200);
      }
    }
  };

  if (key === "head_top") {
    if (isRapid) {
      return setExpr({ cheek: 0.68, puff: 0.85, brow: -0.22, browAngle: -0.65, mouth: -0.45, key6: 0.9, tilt: -side * 9, gazeX: side * 0.25, shoulder: 0.45, dur: 2800 });
    }
    if (isSoft) {
      return setExpr({ smile: 0.95, squint: 0.72, cheek: 0.75, mouth: 0.65, key4: 0.85, nod: 0.45, tilt: side * 5.5, dur: 3000 });
    }
    if (isMid) {
      return setExpr({ smile: 0.95, squint: 0.55, cheek: 0.65, mouth: 0.55, key9: 0.85, nod: 0.4, tilt: side * 6.5, dur: 2800 });
    }
    return setExpr({ smile: 0.85, squint: 0.42, cheek: 0.48, mouth: 0.52, nod: 0.42, tilt: side * 4.5, dur: 2600 });
  }
  if (key === "ahoge") {
    if (isRapid) {
      return setExpr({ cheek: 0.75, puff: 0.9, brow: -0.24, browAngle: -0.7, mouth: -0.5, key5: 0.9, shiver: 0.85, tilt: -side * 10, dur: 2800 });
    }
    return setExpr({ brow: 0.35, smile: 0.42, cheek: 0.35, mouth: 0.35, key9: 0.9, tilt: side * 7.5, gazeY: 0.35, blink: true, shoulder: 0.35, dur: 2600 });
  }
  if (key === "ear_left" || key === "ear_right") {
    if (isRapid) {
      return setExpr({ cheek: 1.0, key5: 0.95, shiver: 1.0, shoulder: 0.85, browAngle: -0.5, mouth: -0.35, tilt: -side * 11, gazeX: -side * 0.4, dur: 2900 });
    }
    return setExpr({ cheek: 0.92, squint: 0.58, shoulder: 0.72, shiver: 0.85, brow: 0.16, mouth: 0.18, tilt: -side * 9.5, gazeX: -side * 0.38, blink: !isSoft, dur: 2800 });
  }
  if (key === "forehead") {
    if (isSoft) return setExpr({ smile: 0.78, squint: 0.52, cheek: 0.55, mouth: 0.42, gazeY: -0.18, dur: 2700 });
    if (isRapid) return setExpr({ cheek: 0.65, puff: 0.88, key6: 0.92, brow: -0.26, browAngle: -0.7, tilt: -7.5, dur: 2700 });
    return setExpr({ brow: -0.24, browAngle: -0.55, puff: 0.45, mouth: -0.32, tilt: -6.0, gazeY: 0.18, blink: true, startle: true, dur: 2500 });
  }
  if (key === "eyes") {
    return setExpr({ key5: 0.95, squint: 0.85, brow: -0.28, browAngle: -0.65, mouth: -0.28, shoulder: 0.6, shiver: 0.65, tilt: -side * 8.5, blink: true, startle: true, dur: 2300 });
  }
  if (key === "cheek_left" || key === "cheek_right") {
    if (isRapid) {
      return setExpr({ cheek: 0.95, puff: 1.0, wiggle: 1.0, brow: -0.2, browAngle: -0.65, key6: 0.85, mouth: -0.55, tilt: -side * 10, gazeX: -side * 0.4, dur: 2900 });
    }
    if (isMid) {
      return setExpr({ cheek: 0.85, puff: 0.92, wiggle: 0.95, smile: 0.35, tilt: side * 8.0, gazeX: side * 0.25, dur: 2700 });
    }
    return setExpr({ cheek: 0.82, smile: 0.78, squint: isSoft ? 0.62 : 0.35, wiggle: 0.95, puff: isSoft ? 0.35 : 0.55, mouth: 0.45, tilt: side * 7.5, gazeX: side * 0.22, dur: 2700 });
  }
  if (key === "nose" || key === "mouth_chin") {
    if (key === "nose") {
      return setExpr({ cheek: 0.58, squint: 0.55, key9: 0.85, wiggle: 0.7, brow: -0.15, blink: true, tilt: 5.5, dur: 2400 });
    }
    return setExpr({ cheek: 0.78, smile: 0.75, key4: isSoft ? 0.75 : 0, key9: isSoft ? 0 : 0.75, mouth: 0.45, gazeY: -0.26, tilt: 5.8, dur: 2700 });
  }
  if (key === "neck") {
    return setExpr({ cheek: 0.95, shoulder: 0.92, shiver: 1.0, squint: 0.55, key5: isRapid ? 0.9 : 0, brow: 0.14, tilt: -side * 10.5, gazeX: -side * 0.42, gazeY: -0.16, startle: !isSoft, dur: 2800 });
  }
  if (key === "shoulder_left" || key === "shoulder_right") {
    return setExpr({ brow: 0.32, smile: 0.55, shoulder: 0.65, mouth: 0.32, tilt: side * 8.2, gazeX: side * 0.52, dur: 2600 });
  }
  if (key === "hand") {
    setExpr({ smile: 0.85, cheek: 0.62, key4: isSoft ? 0.8 : 0, key9: isSoft ? 0 : 0.65, mouth: 0.52, tilt: side * 5.8, gazeY: -0.28, dur: 2800 });
    if (!isSoft && !bongoState.tempActionTimer && Math.random() < 0.55) {
      triggerAutoMotionWithReset(
        ["抚胸手打开", "默认手切举手", "举手"],
        ["抚胸手关闭", "举手切默认手"],
        3000
      );
    }
    return;
  }
  if (key === "chest") {
    if (isRapid) {
      return setExpr({ cheek: 1.0, key5: 0.95, puff: 0.75, brow: -0.26, browAngle: -0.8, shoulder: 0.85, shiver: 0.9, mouth: -0.58, tilt: -10.5, gazeX: -0.48, startle: true, dur: 3000 });
    }
    return setExpr({ cheek: 1.0, shock: 0.85, brow: 0.34, shoulder: 0.78, shiver: 0.75, mouth: -0.28, tilt: 7.5, gazeX: 0.22, startle: true, blink: true, dur: 2900 });
  }
  if (key === "tail") {
    if (isRapid) {
      return setExpr({ cheek: 1.0, key5: 0.95, shiver: 1.0, hip: -side * 0.9, shoulder: 0.8, browAngle: -0.65, mouth: -0.45, tilt: -side * 10.5, dur: 2900 });
    }
    return setExpr({ cheek: 0.95, shock: isSoft ? 0 : 0.75, squint: isSoft ? 0.72 : 0.25, smile: isSoft ? 0.6 : 0.15, shiver: 1.0, hip: -side * 0.75, shoulder: 0.6, tilt: -side * 9.0, gazeX: side * 0.38, startle: !isSoft, dur: 2900 });
  }
  if (key === "waist" || key === "skirt") {
    return setExpr({ cheek: 0.78, hip: -side * 0.88, shiver: 0.8, smile: key === "waist" ? 0.68 : 0.28, key5: isRapid ? 0.88 : 0, brow: isRapid ? -0.2 : 0.2, mouth: isRapid ? -0.42 : 0.32, tilt: -side * 8.5, gazeY: -0.34, startle: !isSoft, dur: 2700 });
  }
  if (key === "thigh_left" || key === "thigh_right") {
    return setExpr({ cheek: 0.95, hip: -side * 0.85, shock: isRapid ? 0 : 0.65, key5: isRapid ? 0.92 : 0, shoulder: 0.65, shiver: 0.85, brow: isRapid ? -0.22 : 0.24, mouth: isRapid ? -0.48 : -0.18, tilt: -side * 9.2, gazeX: side * 0.25, gazeY: -0.4, startle: !isSoft, dur: 2800 });
  }
  if (key === "knee_left" || key === "knee_right" || key === "calf_left" || key === "calf_right") {
    return setExpr({ cheek: 0.52, hip: -side * 0.68, brow: 0.26, smile: 0.38, tilt: -side * 6.5, gazeY: -0.42, blink: true, dur: 2500 });
  }
  // foot_left / foot_right：脚踝/脚丫怕痒敏感
  return setExpr({ cheek: 0.85, key5: 0.88, smile: 0.65, squint: 0.62, hip: -side * 0.95, shiver: 1.0, shoulder: 0.68, tilt: -side * 9.2, gazeY: -0.48, startle: !isSoft, blink: true, dur: 2800 });
}

function pickTouchTransitionBubble(partKey, gesture, count) {
  const pick = (arr) => arr[Math.floor(Math.random() * arr.length)];
  const rapid = count >= 4;
  const mid = count === 2 || count === 3;
  const soft = gesture === "hold" || gesture === "rub";

  if (partKey === "head_top") {
    if (rapid) return pick(["头发乱啦…", "别揉啦…", "轻点呀…"]);
    if (soft) return pick(["嗯~", "暖暖的…", "很舒服~"]);
    if (mid) return pick(["嘿嘿~", "揉好啦？", "嗯哼~"]);
    return pick(["嗯？", "摸头呀~", "嘿嘿"]);
  }
  if (partKey === "ahoge") {
    if (rapid) return pick(["别拽呆毛！", "要翘坏啦…"]);
    return pick(["呀，呆毛！", "会翘的…", "嗯？"]);
  }
  if (partKey === "ear_left" || partKey === "ear_right") {
    if (rapid) return pick(["耳朵不行…", "别捏啦！", "好痒呀…"]);
    if (mid || soft) return pick(["唔…好痒", "耳朵敏感…"]);
    return pick(["唔…！", "痒…"]);
  }
  if (partKey === "forehead") {
    if (rapid) return pick(["弹肿啦…", "别戳额头！"]);
    return soft ? pick(["唔…", "暖暖的"]) : pick(["痛…", "干嘛弹我"]);
  }
  if (partKey === "eyes") {
    return pick(["呀！眯眼啦", "别戳眼睛…"]);
  }
  if (partKey === "cheek_left" || partKey === "cheek_right") {
    if (rapid) return pick(["脸要扁啦…", "别捏啦！", "唔唔唔…"]);
    if (mid) return pick(["脸鼓起来啦", "软不软？"]);
    return soft ? pick(["嗯~软乎乎", "唔~"]) : pick(["唔~", "捏脸呀？"]);
  }
  if (partKey === "nose") {
    return pick(["阿嚏…", "别点鼻子~", "痒痒的"]);
  }
  if (partKey === "mouth_chin") {
    return rapid ? pick(["唔唔…！", "别乱戳啦"]) : pick(["唔？", "嗯哼~"]);
  }
  if (partKey === "neck") {
    return rapid ? pick(["好痒呀！", "别碰脖子…"]) : pick(["唔…痒！", "缩脖子啦"]);
  }
  if (partKey === "shoulder_left" || partKey === "shoulder_right") {
    return rapid ? pick(["怎么啦怎么啦？", "拍这么多下~"]) : pick(["嗯？找我？", "怎么啦~"]);
  }
  if (partKey === "hand") {
    return soft ? pick(["牵着呀~", "手暖暖的"]) : pick(["击掌？", "牵手呀~"]);
  }
  if (partKey === "chest") {
    if (rapid) return pick(["干嘛呀…！", "不许乱戳！", "哼…！"]);
    return pick(["呀…！", "喂…！", "干嘛呀…"]);
  }
  if (partKey === "tail") {
    if (rapid) return pick(["别拽尾巴…！", "尾巴不行！"]);
    return soft ? pick(["唔…轻点摸", "尾巴软吧…"]) : pick(["呜呀…！", "尾巴敏感…"]);
  }
  if (partKey === "waist" || partKey === "skirt") {
    return rapid ? pick(["好痒别挠！", "别乱碰呀…"]) : pick(["呀…痒！", "别戳腰呀"]);
  }
  if (partKey === "thigh_left" || partKey === "thigh_right") {
    return rapid ? pick(["喂！不许乱摸", "干嘛呀…！"]) : pick(["呀…！", "喂…"]);
  }
  if (partKey === "foot_left" || partKey === "foot_right") {
    return rapid ? pick(["别挠脚心啦！", "哈哈好痒！"]) : pick(["呀…好痒！", "脚丫怕痒…"]);
  }
  return rapid ? pick(["别戳啦…", "干嘛呀~"]) : pick(["嗯？", "怎么啦？"]);
}

function queueTouchAINotification(part, gesture, count) {
  if (!currentTouchNotifyAI) return;
  const now = performance.now();
  // 慢抚摸通知做 8 秒冷却，避免滑一下就狂发消息
  if (gesture === "rub") {
    if (now - touchBatchState.lastRubNotifyMs < 8000 || bongoState.busyThinking) return;
    touchBatchState.lastRubNotifyMs = now;
  }

  if (touchBatchState.timer) {
    clearTimeout(touchBatchState.timer);
    touchBatchState.timer = null;
  }
  if (gesture === "tap" && touchBatchState.gesture === "tap" && touchBatchState.partKey === part.key) {
    touchBatchState.count += count;
  } else {
    touchBatchState.partKey = part.key;
    touchBatchState.partLabel = part.label;
    touchBatchState.gesture = gesture;
    touchBatchState.count = count;
  }

  // 停手超过专属连戳间隔（默认 1.0 秒，支持右键测手速自校准）后将整波连戳合并成 1 条纯客观感知发给 AI
  const flushDelayMs = gesture === "tap" ? Math.max(500, Math.min(1800, currentTouchComboGapMs || 1000)) : 350;
  touchBatchState.timer = setTimeout(() => {
    const { partKey, partLabel, gesture: g, count: c } = touchBatchState;
    touchBatchState.timer = null;
    touchBatchState.count = 0;
    if (!currentTouchNotifyAI) return;

    let factText = "";
    if (window.HajimiAvatarProfile) {
      factText = window.HajimiAvatarProfile.buildTouchAINotification(
        { key: partKey, label: partLabel },
        g,
        currentTouchProp,
        c,
        virtualRig.pokeStreak || c
      );
    } else if (g === "rub") {
      factText = `轻轻揉了揉你的${partLabel}`;
    } else if (g === "hold") {
      factText = `把手轻轻贴在了你的${partLabel}上一会儿`;
    } else if (c > 1) {
      factText = `连续轻戳了你的${partLabel} ${c} 下`;
    } else {
      factText = `轻轻碰了碰你的${partLabel}`;
    }

    // 锁定被摸姿态不切常规思考动作，同时弹出分部位+道具+连戳的 1~4 字条件反射过渡气泡
    const lockUntil = performance.now() + 14000;
    virtualRig.isTouchThinking = true;
    virtualRig.idleMoodUntilMs = Math.max(virtualRig.idleMoodUntilMs, lockUntil);
    virtualRig.touchFxUntilMs = Math.max(virtualRig.touchFxUntilMs || 0, lockUntil);
    bongoState.autoPoseUntil = Math.max(bongoState.autoPoseUntil || 0, lockUntil);

    if (!(chatOpen && currentChatMode === "phone")) {
      const propVisual = window.HajimiAvatarProfile && currentTouchProp !== "hand"
        ? window.HajimiAvatarProfile.getPropVisualProfile({ key: partKey, label: partLabel }, g, currentTouchProp, virtualRig.pokeStreak || c)
        : null;
      const reflexText = (propVisual && propVisual.bubbleText) || pickTouchTransitionBubble(partKey, g, c);
      showBubble(reflexText, 9000);
    }

    sendUserMessage(factText, "poke");
  }, flushDelayMs);
}

function setupInteractions() {
  let lastHitCheckTs = 0;
  let lastHitX = -9999;
  let lastHitY = -9999;
  let lastDragClientX = 0;
  let lastHoverSampleTs = 0;
  let lastHoverClientX = 0;
  let lastHoverClientY = 0;
  let lastRubFxTs = 0;
  let holdTimer = null;
  let holdTriggered = false;
  let downClient = { x: 0, y: 0 };

  window.addEventListener("mousemove", (e) => {
    if (isDragging) {
      const dx = e.clientX - dragStartClient.x;
      const dy = e.clientY - dragStartClient.y;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) {
        dragMoved = true;
        if (holdTimer) {
          clearTimeout(holdTimer);
          holdTimer = null;
        }
      }
      if (dragMoved) {
        const vx = e.clientX - lastDragClientX;
        lastDragClientX = e.clientX;
        virtualRig.dragTiltVel = Math.max(-14, Math.min(14, virtualRig.dragTiltVel * 0.55 + vx * 0.65));
        window.hajimiAPI.dragMove();
      }
      setMouseIgnore(false);
      return;
    }

    const now = performance.now();
    // 仅在当前已可交互时做 36ms/3px 节流；若当前处于鼠标穿透态，绝不跳过命中检测以免错过解锁时机
    if (lastIgnoreState === false && now - lastHitCheckTs < 36 && Math.abs(e.clientX - lastHitX) < 3 && Math.abs(e.clientY - lastHitY) < 3) {
      return;
    }
    lastHitCheckTs = now;
    lastHitX = e.clientX;
    lastHitY = e.clientY;

    const el = document.elementFromPoint(e.clientX, e.clientY);
    const overRealUI = Boolean(el && el.closest(".ui-interactive"));
    const overActionBridge = !overRealUI && isPointOnHoverActionZone(e.clientX, e.clientY);
    const overChar = overRealUI ? false : isPointOnCharacter(e.clientX, e.clientY);

    // 核心交互解锁优先执行，绝不允许任何下游特效异常阻断点击/拖拽/右键/悬停按钮
    showHoverActions(Boolean(overChar || overRealUI || overActionBridge));
    // 仅在光标位于真实人物像素或主窗控件上时解锁主窗交互；透明过渡桥保持穿透，避免与独立 dockWindow 互相抢事件
    setMouseIgnore(!(overChar || overRealUI));
    document.body.classList.toggle("cursor-pet-hover", Boolean(overChar && !overRealUI));

    // 悬停肉身部位视觉小标签（pointer-events: none，精准确认当前命中部位）
    if (overChar && !overRealUI && !isDragging) {
      try {
        const hoverPart = resolveBodyPartAt(e.clientX, e.clientY);
        updateHoverPartBadge(e.clientX, e.clientY, hoverPart);
      } catch (_badgeErr) {
        hideHoverPartBadge();
      }
    } else {
      hideHoverPartBadge();
    }
  });

  window.addEventListener("mouseleave", () => {
    hideHoverPartBadge();
    if (!isDragging) {
      showHoverActions(false);
      setMouseIgnore(true);
      document.body.classList.remove("cursor-pet-hover", "cursor-pet-grab");
    }
  });

  if (window.hajimiAPI && window.hajimiAPI.onTouchPropChanged) {
    window.hajimiAPI.onTouchPropChanged((propId) => {
      applyTouchPropCursorClass(propId);
      const propInfo = window.HajimiAvatarProfile ? window.HajimiAvatarProfile.getProp(propId) : { label: propId };
      console.info(`[touch-prop] switched to ${propId}(${propInfo.label})`);
    });
  }

  const startCharDrag = (e) => {
    if (e.button !== 0) return;
    if (!isPointOnCharacter(e.clientX, e.clientY)) return;
    isDragging = true;
    dragMoved = false;
    holdTriggered = false;
    hideHoverPartBadge();
    dragStartClient = { x: e.clientX, y: e.clientY };
    downClient = { x: e.clientX, y: e.clientY };
    lastDragClientX = e.clientX;
    virtualRig.dragTiltVel = 0;
    document.body.classList.add("cursor-pet-grab");
    window.hajimiAPI.dragStart();
    setMouseIgnore(false);

    if (holdTimer) clearTimeout(holdTimer);
    holdTimer = setTimeout(() => {
      holdTimer = null;
      if (!isDragging || dragMoved) return;
      holdTriggered = true;
      try {
        const part = resolveBodyPartAt(downClient.x, downClient.y);
        console.info(`[touch] hold part=${part.label}(${part.raw})`);
        applyTouchFeedback(part, "hold", 1);
        queueTouchAINotification(part, "hold", 1);
      } catch (_err) {
        console.error("[touch-hold]", _err);
      }
    }, 520);
  };

  canvas.addEventListener("mousedown", startCharDrag);
  mediaImgEl.addEventListener("mousedown", startCharDrag);
  mediaVideoEl.addEventListener("mousedown", startCharDrag);

  window.addEventListener("mouseup", (e) => {
    if (!isDragging) return;
    if (holdTimer) {
      clearTimeout(holdTimer);
      holdTimer = null;
    }
    const wasClick = !dragMoved && !holdTriggered;
    isDragging = false;
    document.body.classList.remove("cursor-pet-grab");
    window.hajimiAPI.dragEnd();
    if (!wasClick) {
      if (dragMoved) virtualRig.dropBounce = 0.85;
      return;
    }
    try {
      const now = performance.now();
      const part = resolveBodyPartAt(e.clientX || downClient.x, e.clientY || downClient.y);
      const comboWin = Math.max(2500, (currentTouchComboGapMs || 1000) * 4);
      if (now - virtualRig.lastPokeMs < comboWin && touchBatchState.partKey === part.key) {
        virtualRig.pokeStreak += 1;
      } else if (now - virtualRig.lastPokeMs < comboWin) {
        virtualRig.pokeStreak = Math.min(4, virtualRig.pokeStreak + 1);
      } else {
        virtualRig.pokeStreak = 1;
      }
      virtualRig.lastPokeMs = now;
      console.info(`[touch] tap part=${part.label}(${part.raw}) streak=${virtualRig.pokeStreak}`);
      // 1) 始终立刻给 0 Token 即时精细部位反应
      applyTouchFeedback(part, "tap", virtualRig.pokeStreak);
      // 2) 若开启了「摸一摸通知 AI」，按专属连戳间隔停手合并发 1 条纯客观事实
      queueTouchAINotification(part, "tap", 1);
    } catch (_err) {
      console.error("[touch-tap]", _err);
    }
  });

  // 接收聊天输入框打字期待 / 放弃发送疑惑 / 切新话题余韵清零信号
  if (window.hajimiAPI && window.hajimiAPI.onLifeSignal) {
    window.hajimiAPI.onLifeSignal((sig) => {
      if (!sig || !sig.type) return;
      const now = performance.now();
      if (sig.type === "typing") {
        virtualRig.typingUntilMs = now + 2600;
      } else if (sig.type === "typing_abandoned") {
        virtualRig.typingUntilMs = 0;
        if (currentIdleExprMode !== "off" && !bongoState.busyThinking && now > virtualRig.speakingUntilMs) {
          triggerIdleMoodKind("curious", 0.85);
        }
      } else if (sig.type === "topic_reset") {
        virtualRig.typingUntilMs = 0;
        resetTopicResidue();
      }
    });
  }

  // 右键直接唤出独立星光设置窗，绝不受人物尺寸大小裁切！
  const handleContextMenu = (e) => {
    e.preventDefault();
    if (!isPointOnCharacter(e.clientX, e.clientY) && !e.target.closest(".ui-interactive")) return;
    window.hajimiAPI.openContextMenu();
  };
  canvas.addEventListener("contextmenu", handleContextMenu);
  mediaImgEl.addEventListener("contextmenu", handleContextMenu);
  mediaVideoEl.addEventListener("contextmenu", handleContextMenu);

  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      window.hajimiAPI.closeChatWindow();
      window.hajimiAPI.closeTrayMenu();
    }
  });

  window.addEventListener("blur", () => showHoverActions(false));
  window.hajimiAPI.onWindowBlurred(() => showHoverActions(false));

  mediaImgEl.addEventListener("load", () => {
    applyCharacterScale();
  });
  mediaVideoEl.addEventListener("loadeddata", () => {
    applyCharacterScale();
  });

  window.hajimiAPI.onModeChanged(async (mode) => {
    currentMode = mode;
    syncModeTooltip();
    await renderCurrentSlot();
  });

  window.hajimiAPI.onSkinChanged(async (skinId) => {
    currentSkinId = skinId;
    await renderCurrentSlot();
  });

  if (window.hajimiAPI.onSkinsReloaded) {
    window.hajimiAPI.onSkinsReloaded(async (skins, activeSkinId) => {
      skinsList = Array.isArray(skins) ? skins : [];
      skinsMap = {};
      for (const s of skinsList) {
        skinsMap[s.id] = s;
      }
      if (activeSkinId) currentSkinId = activeSkinId;
      await renderCurrentSlot();
    });
  }

  if (window.hajimiAPI.onToggleModelExpression) {
    window.hajimiAPI.onToggleModelExpression((idx) => {
      if (typeof idx !== "number" || idx < 0 || idx >= bongoState.expressions.length) return;
      triggerModelItemByIndex(idx, false);
    });
  }

  if (window.hajimiAPI.onResetModelExpressions) {
    window.hajimiAPI.onResetModelExpressions(() => {
      bongoState.activeExprIndices.clear();
      bongoState.lastTriggeredMotionIdx = null;
      if (currentModel && currentModel.clearHeldActionParams) {
        currentModel.clearHeldActionParams();
      }
      saveBongoActiveExpressions();
      pushModelExpressionsToMenu();
    });
  }

  window.hajimiAPI.onSettingsUpdated((prefs) => {
    if (!prefs) return;
    currentMode = prefs.mode || currentMode;
    currentSkinId = prefs.skinId || currentSkinId;
    currentScale = typeof prefs.scale === "number" ? prefs.scale : currentScale;
    if (["smart", "follow", "free"].includes(prefs.gazeMode)) currentGazeMode = prefs.gazeMode;
    if (["off", "calm", "lively"].includes(prefs.idleExprMode) && prefs.idleExprMode !== currentIdleExprMode) {
      currentIdleExprMode = prefs.idleExprMode;
      startAutonomousLifeLoop(true);
    }
    if (typeof prefs.touchNotifyAI === "boolean") {
      currentTouchNotifyAI = prefs.touchNotifyAI;
    }
    if (typeof prefs.touchComboGapMs === "number" && prefs.touchComboGapMs >= 500) {
      currentTouchComboGapMs = Math.round(prefs.touchComboGapMs);
    }
    if (prefs.brain) currentBrain = { ...currentBrain, ...prefs.brain };
    if (prefs.chatMode === "bubble" || prefs.chatMode === "phone") currentChatMode = prefs.chatMode;
    if (prefs.font && window.applyHajimiFont) window.applyHajimiFont(prefs.font);
    syncModeTooltip();
    applyCharacterScale();
  });

  window.hajimiAPI.onIncomingChatSend((text) => {
    sendUserMessage(text, "chat");
  });

  window.hajimiAPI.onChatWindowState((open) => {
    chatOpen = Boolean(open);
    // 无论打开还是关闭输入框，只要当前焦点已离开人物就立刻收起悬浮球，彻底杜绝残留
    showHoverActions(false, true);
    setMouseIgnore(true);
  });

  window.hajimiAPI.onPromptsWindowState((_open) => {
    // 快捷提示词按钮由独立 dockWindow 渲染
  });

  if (window.hajimiAPI.onBubbleVisibility) {
    window.hajimiAPI.onBubbleVisibility((info) => {
      activeBubbleInfo = info && info.visible
        ? { visible: true, dock: info.dock || "above", rect: info.rect || null }
        : { visible: false, dock: "", rect: null };
      requestAnimationFrame(updateDynamicTopLayout);
    });
  }

  if (window.hajimiAPI.onVoiceSpeak) {
    window.hajimiAPI.onVoiceSpeak((payload) => {
      if (!payload || !payload.text) return;
      hajimiVoicePlayer.speak(payload.text, {
        manual: true,
        force_full: payload.force_full !== false,
        voice_id: payload.voice_id || "",
        character_id: payload.character_id || currentSkinId || "hajimi",
      });
    });
  }

  if (window.hajimiAPI.onVoicePlayUrl) {
    window.hajimiAPI.onVoicePlayUrl((payload) => {
      if (!payload || !payload.url) return;
      hajimiVoicePlayer.playUrl(payload.url, payload.id || payload.url);
    });
  }

  if (window.hajimiAPI.onVoiceStop) {
    window.hajimiAPI.onVoiceStop(() => {
      hajimiVoicePlayer.stop();
    });
  }

  if (window.hajimiAPI.onVoiceSettingsChanged) {
    window.hajimiAPI.onVoiceSettingsChanged(() => {
      hajimiVoicePlayer.refreshConfig();
    });
  }

  window.addEventListener("resize", () => {
    if (currentEngine === "live2d" && window.HajimiCubism5Engine) {
      window.HajimiCubism5Engine.resize(window.innerWidth, window.innerHeight);
    }
    applyCharacterScale();
  });
}

async function init() {
  setupInteractions();
  connectWebSocket();

  const initial = await window.hajimiAPI.getInitialState();
  currentMode = initial.mode || "full";
  currentSkinId = initial.skinId || "hajimi-official";
  currentScale = typeof initial.scale === "number" ? initial.scale : 1.0;
  if (["smart", "follow", "free"].includes(initial.gazeMode)) currentGazeMode = initial.gazeMode;
  if (["off", "calm", "lively"].includes(initial.idleExprMode)) {
    currentIdleExprMode = initial.idleExprMode;
    startAutonomousLifeLoop(false);
  }
  if (typeof initial.touchNotifyAI === "boolean") {
    currentTouchNotifyAI = initial.touchNotifyAI;
  }
  if (typeof initial.touchComboGapMs === "number" && initial.touchComboGapMs >= 500) {
    currentTouchComboGapMs = Math.round(initial.touchComboGapMs);
  }
  if (initial.brain) currentBrain = { ...currentBrain, ...initial.brain };
  if (initial.chatMode === "bubble" || initial.chatMode === "phone") currentChatMode = initial.chatMode;
  if (initial.modes) modesConfig = initial.modes;
  if (initial.font && window.applyHajimiFont) window.applyHajimiFont(initial.font);
  syncModeTooltip();

  try {
    const resp = await fetch(`${BACKEND_HTTP}/api/skins`);
    const data = await resp.json();
    coreUrl = data.cubism_core_url || data.core_url || `${BACKEND_HTTP}/assets/core/live2dcubismcore.min.js`;
    skinsList = data.skins || [];
    skinsMap = {};
    for (const s of skinsList) {
      skinsMap[s.id] = s;
    }
    if (!skinsMap[currentSkinId] && skinsList.length > 0) {
      currentSkinId = skinsList[0].id;
    }
    window.hajimiAPI.syncSkins(skinsList, currentSkinId);
    await renderCurrentSlot();
  } catch (err) {
    console.error("获取皮肤包列表失败:", err);
    showBubble("后台还没启动好，请确认后端服务已运行~", 6000);
  }
}

init();
