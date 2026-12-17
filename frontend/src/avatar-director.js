/**
 * HajimiPet Avatar Director (FSM + Progress-Driven Expression Queue + Gesture Sync)
 * 负责：
 * 1. 显式状态机管理表情队列与手势生命周期，取代散乱的裸 setTimeout
 * 2. 进度驱动多段表情队列：依据语音时长或文本长度 x ratio 精准切表情（最小间距 1.2s 防闪屏）
 * 3. 轻/重强度分层：explicit=false 的语义兜底以克制强度播放，不触发夸张满格特效
 * 4. 说话结束 + 1.5s 自然收回手势（安全上限 12s），与余韵系统平滑交接
 */
(function (global) {
  "use strict";

  function createAvatarDirector(hooks) {
    const h = hooks || {};
    let exprTimers = [];
    let gestureReleaseTimer = null;
    let activeGestureAction = "";
    let currentState = "idle"; // idle | speaking | gesture | touch

    function clearExprTimers() {
      for (const t of exprTimers) clearTimeout(t);
      exprTimers = [];
    }

    function clearGestureTimer() {
      if (gestureReleaseTimer) {
        clearTimeout(gestureReleaseTimer);
        gestureReleaseTimer = null;
      }
    }

    /**
     * 按实际语音时长或估算朗读时长调度 expression_queue。
     * @param {Array} queue - [{ expression, expr_hint, ratio, char_offset, explicit, intensity }]
     * @param {Object} opts - { speechDurationMs, textLength, onStep, onComplete }
     */
    function scheduleExpressionQueue(queue, opts) {
      clearExprTimers();
      if (!Array.isArray(queue) || queue.length === 0) return;

      const options = opts || {};
      const textLen = Math.max(1, Number(options.textLength) || 0);
      // 优先使用真实语音时长；无语音时按正常阅读语速（约 6 字/秒，范围 3.5s ~ 16s）估算总播演时长
      const estimatedMs = Math.max(3500, Math.min(16000, Math.round((textLen / 6) * 1000)));
      const totalMs = Number(options.speechDurationMs) > 800
        ? Math.min(24000, Number(options.speechDurationMs))
        : estimatedMs;

      currentState = "speaking";
      let lastScheduledAt = -1200;

      queue.forEach((step, idx) => {
        const ratio = Number.isFinite(Number(step.ratio)) ? Math.max(0, Math.min(0.92, Number(step.ratio))) : (idx / Math.max(1, queue.length));
        let delayMs = idx === 0 ? 0 : Math.round(totalMs * ratio);
        if (idx > 0 && delayMs - lastScheduledAt < 1200) {
          delayMs = lastScheduledAt + 1200;
        }
        lastScheduledAt = delayMs;

        const isLight = step.intensity === "light" || step.explicit === false;
        const runStep = () => {
          if (typeof options.onStep === "function") {
            options.onStep(step, idx, { isLight, delayMs, totalMs });
          } else if (typeof h.applyExpressionStep === "function") {
            h.applyExpressionStep(step, idx, { isLight, delayMs, totalMs });
          }
        };

        if (delayMs === 0) {
          runStep();
        } else {
          const timer = setTimeout(runStep, delayMs);
          exprTimers.push(timer);
        }
      });

      // 队列自然收尾：交给 topicResidue 余韵平滑接管
      const finishAt = Math.max(lastScheduledAt + 2400, totalMs + 800);
      const endTimer = setTimeout(() => {
        if (currentState === "speaking") currentState = "idle";
        if (typeof options.onComplete === "function") {
          options.onComplete();
        } else if (typeof h.onQueueComplete === "function") {
          h.onQueueComplete();
        }
      }, finishAt);
      exprTimers.push(endTimer);
    }

    /**
     * 登记当前聊天/指令触发的配对动作，并按「说话结束 + 1.5s（上限 12s）」或固定兜底时间自动收回。
     */
    function trackGestureLifecycle(actionName, opts) {
      clearGestureTimer();
      activeGestureAction = String(actionName || "").trim();
      if (!activeGestureAction) return;

      const options = opts || {};
      const customMs = Number(options.durationMs) || 0;
      const speechMs = Number(options.speechDurationMs) || 0;
      const holdMs = customMs > 0
        ? Math.min(12000, Math.max(2200, customMs))
        : (speechMs > 0 ? Math.min(12000, Math.max(3500, speechMs + 1500)) : 5500);

      currentState = "gesture";
      gestureReleaseTimer = setTimeout(() => {
        gestureReleaseTimer = null;
        const toRelease = activeGestureAction;
        activeGestureAction = "";
        if (currentState === "gesture") currentState = "idle";
        if (typeof h.onReleaseGesture === "function") {
          h.onReleaseGesture(toRelease);
        }
      }, holdMs);
    }

    /**
     * 当真实 TTS 语音播放结束时调用：若仍有手势处于保持状态，缩短为 1.5s 后自然收回。
     */
    function notifySpeechEnded() {
      if (!activeGestureAction) return;
      clearGestureTimer();
      gestureReleaseTimer = setTimeout(() => {
        gestureReleaseTimer = null;
        const toRelease = activeGestureAction;
        activeGestureAction = "";
        if (currentState === "gesture") currentState = "idle";
        if (typeof h.onReleaseGesture === "function") {
          h.onReleaseGesture(toRelease);
        }
      }, 1500);
    }

    function reset() {
      clearExprTimers();
      clearGestureTimer();
      activeGestureAction = "";
      currentState = "idle";
    }

    return {
      getState: () => currentState,
      getActiveGesture: () => activeGestureAction,
      scheduleExpressionQueue,
      trackGestureLifecycle,
      notifySpeechEnded,
      reset,
    };
  }

  global.HajimiAvatarDirector = {
    createAvatarDirector,
  };
})(window);
