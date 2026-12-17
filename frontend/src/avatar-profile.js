/**
 * HajimiPet Avatar Profile & Multi-Interface Driver Abstraction
 * 负责：
 * 1. 三类模型驱动统一抽象（vts_avatar / live2d_standard / bongocat / media）
 * 2. 模型能力自省与坑点自动适配（blush_param 脸红参数、EyeBallX 方向归一化、MouthSmile/EyeSmile 解耦、Tap 动作组存在性、冲突静态表情过滤）
 * 3. 四道具注册表（手 / 羽毛 / 皮鞭 / 逗猫棒）与 Part x Gesture x Prop 反馈策略及 AI 客观感知文案生成
 */
(function (global) {
  "use strict";

  const TOUCH_PROPS = [
    {
      id: "hand",
      label: "手",
      shortLabel: "手",
      tip: "默认小手：温柔摸摸、揉脸、贴贴",
      cursorClass: "cursor-prop-hand",
      verbTap: "摸了摸",
      verbHold: "轻轻按着贴贴了",
      verbMulti: "连续摸了摸",
    },
    {
      id: "feather",
      label: "羽毛",
      shortLabel: "羽毛",
      tip: "羽毛：轻挠怕痒、眯眼躲闪、忍不住笑",
      cursorClass: "cursor-prop-feather",
      verbTap: "用羽毛轻挠了一下",
      verbHold: "用羽毛一直轻轻搔痒",
      verbMulti: "用羽毛连续轻挠了",
    },
    {
      id: "wand",
      label: "逗猫棒",
      shortLabel: "逗猫棒",
      tip: "逗猫棒：好奇追看、眨眼歪头、想伸手抓",
      cursorClass: "cursor-prop-wand",
      verbTap: "用逗猫棒晃着逗了一下",
      verbHold: "举着逗猫棒在面前晃来晃去逗",
      verbMulti: "用逗猫棒来回逗了好几下",
    },
    {
      id: "whip",
      label: "皮鞭",
      shortLabel: "皮鞭",
      tip: "小皮鞭：轻抽恶作剧、惊吓微颤、害羞鼓脸娇嗔",
      cursorClass: "cursor-prop-whip",
      verbTap: "用小皮鞭轻抽了一下",
      verbHold: "拿小皮鞭轻轻点着敲了敲",
      verbMulti: "用小皮鞭连续轻抽了",
    },
  ];

  const PROP_MAP = new Map(TOUCH_PROPS.map((p) => [p.id, p]));

  function getProp(propId) {
    return PROP_MAP.get(propId) || TOUCH_PROPS[0];
  }

  function listProps() {
    return TOUCH_PROPS.slice();
  }

  /**
   * 根据后端返回的 avatar_manifest 与前端已加载的 Cubism 模型，构建当前皮肤的能力档案。
   */
  function createAvatarProfile({ skinId, engine, skinSlot, model, manifest }) {
    const quirks = (manifest && manifest.quirks) || {};
    const caps = (manifest && manifest.capabilities) || {};

    let driverType = (manifest && manifest.driver_type) || "media";
    if (engine !== "live2d") {
      driverType = "media";
    } else if (!manifest || !manifest.driver_type) {
      if (skinSlot && skinSlot.bongocat) driverType = "bongocat";
      else if (skinSlot && skinSlot.vtube_url) driverType = "vts_avatar";
      else driverType = "live2d_standard";
    }

    // 1. 探测真实脸红参数（优先 manifest 探测结果，如大肥鱼 -> key7；标准模型 -> ParamCheek）
    let blushParamId = (quirks.blush_param && quirks.blush_param.param_id) || "";
    const blushMax = Number((quirks.blush_param && quirks.blush_param.max) || 1.0);
    if (!blushParamId && model && typeof model.hasParameter === "function") {
      if (model.hasParameter("ParamCheek")) blushParamId = "ParamCheek";
      else if (model.hasParameter("key7")) blushParamId = "key7";
    }

    // 2. 探测 VTS EyeBallX 方向是否反向（OutputRangeLower > OutputRangeUpper）
    const eyeBallXInverted = Boolean(quirks.eye_ball_x_inverted);

    // 3. 探测 VTS MouthSmile 是否同时映射到 EyeSmile 与 ParamMouthForm
    const mouthSmileConflict = Array.isArray(quirks.mouth_smile_conflict_targets)
      ? quirks.mouth_smile_conflict_targets.length > 1
      : Boolean(driverType === "vts_avatar" && model && typeof model.hasParameter === "function" && model.hasParameter("EyeSmile") && model.hasParameter("ParamMouthForm"));

    // 4. 探测 model3.json 是否真的有 Tap 动作组
    let hasTapMotion = Boolean(quirks.has_tap_motion);
    if (!manifest && model && typeof model.hasMotionGroup === "function") {
      hasTapMotion = Boolean(model.hasMotionGroup("Tap") || model.hasMotionGroup("TapBody"));
    }

    // 5. 需要屏蔽的冲突静态开关表情（如 竖食指开 / 竖食指关）
    const filteredConflictExpressions = new Set(
      Array.isArray(quirks.filtered_conflict_expressions)
        ? quirks.filtered_conflict_expressions
        : []
    );

    const profile = {
      skinId: skinId || "",
      driverType,
      manifest: manifest || null,
      blushParamId,
      blushMax,
      eyeBallXInverted,
      mouthSmileConflict,
      hasTapMotion,
      filteredConflictExpressions,
      validExpressions: new Set(Array.isArray(caps.expressions) ? caps.expressions : []),
      pairedActions: Array.isArray(caps.actions) ? caps.actions : [],

      isConflictExpression(expName) {
        if (!expName) return false;
        if (this.filteredConflictExpressions.has(expName)) return true;
        // 兜底保护：大肥鱼竖食指静态开关与配对 motion3 冲突
        if (/(竖食指|竖手指)(开|关|打开|关闭)$/.test(expName)) return true;
        return false;
      },

      /**
       * 将标准逻辑视线 X（-1 左，+1 右）映射为当前模型的真实 ParamEyeBallX 方向。
       */
      mapEyeBallX(logicalX) {
        return this.eyeBallXInverted ? -logicalX : logicalX;
      },

      /**
       * 统一安全写入脸红权重（0 ~ 1），自动路由到当前皮肤真实的脸红参数（如大肥鱼 key7 或标准 ParamCheek）。
       */
      applyBlush(targetModel, weight) {
        if (!targetModel || !this.blushParamId) return false;
        const clamped = Math.max(0, Math.min(1, Number(weight) || 0)) * this.blushMax;
        if (typeof targetModel.setParam === "function") {
          targetModel.setParam(this.blushParamId, clamped);
          return true;
        }
        return false;
      },
    };

    return profile;
  }

  /**
   * 计算 Part x Gesture x Prop 的即时物理/表情反馈调制参数（0 Token 即时响应）。
   */
  function getPropVisualProfile(part, gesture, propId, streak) {
    const pid = getProp(propId).id;
    const isHold = gesture === "hold";
    const s = Math.max(1, Number(streak) || 1);
    const key = (part && part.key) || "body";

    if (pid === "feather") {
      // 羽毛：怕痒微颤 + 眯眼 + 笑 + 轻微脸红 + 高频抖头躲闪
      const sensitive = key === "ear" || key === "ear_l" || key === "ear_r" || key === "neck" || key === "belly" || key === "tail" || key === "cheek" || key === "cheek_l" || key === "cheek_r";
      return {
        propId: "feather",
        mood: sensitive ? "playful" : "happy",
        exprHint: s >= 3 ? "＞＜" : (sensitive ? "害羞" : ""),
        blushTarget: sensitive ? Math.min(0.85, 0.35 + s * 0.14) : Math.min(0.55, 0.2 + s * 0.1),
        squintBoost: isHold ? 0.8 : 0.55,
        shiverAmp: sensitive ? 1.0 : 0.65,
        headTiltDir: key === "ear_l" || key === "cheek_l" ? 1 : -1,
        action: "",
        bubbleText: isHold
          ? "唔哈哈好痒别挠了..."
          : (s >= 3 ? "呀哈哈真的好痒..." : "唔...好痒"),
      };
    }

    if (pid === "wand") {
      // 逗猫棒：好奇追看 + 歪头 + 眨眼 + 连续逗触发举手想抓
      return {
        propId: "wand",
        mood: s >= 3 ? "excited" : "curious",
        exprHint: s >= 4 ? "爱心眼" : "",
        blushTarget: 0.15,
        squintBoost: 0,
        shiverAmp: 0.2,
        headTiltDir: s % 2 === 0 ? 1 : -1,
        action: s >= 3 ? "举手" : "",
        bubbleText: isHold
          ? "盯——这个晃来晃去的..."
          : (s >= 3 ? "别跑，让我抓一下..." : "诶？在晃什么..."),
      };
    }

    if (pid === "whip") {
      // 皮鞭（健康可爱桌宠恶作剧风）：轻抽惊吓微颤 + 害羞脸红 + 连续抽触发鼓脸/娇嗔
      return {
        propId: "whip",
        mood: s >= 3 ? "shy" : "surprised",
        exprHint: s >= 3 ? "脸红" : (isHold ? "委屈" : "惊讶"),
        blushTarget: Math.min(0.95, 0.45 + s * 0.16),
        squintBoost: s >= 2 ? 0.45 : 0,
        shiverAmp: 1.15,
        headTiltDir: key.includes("_l") ? 1 : -1,
        shockPulse: 1.0,
        action: s >= 4 ? "竖手指" : "",
        bubbleText: isHold
          ? "喂...拿这个敲我干嘛..."
          : (s >= 3 ? "唔...不许再抽了啦..." : "呀！吓我一跳..."),
      };
    }

    // hand（默认手）保留原版自然温柔风格
    return {
      propId: "hand",
      mood: "",
      exprHint: "",
      blushTarget: key.includes("cheek") || key.includes("ear") || key === "tail" ? Math.min(0.7, 0.25 + s * 0.12) : 0,
      squintBoost: 0,
      shiverAmp: 0,
      headTiltDir: 0,
      action: "",
      bubbleText: "",
    };
  }

  /**
   * 生成发送给 AI 的客观触碰感知短语（后端会自动拼接 "[触碰感知] 主人刚刚 " 前缀，因此这里直接返回动作短语，避免主语重复和多余括号）。
   */
  function buildTouchAINotification(part, gesture, propId, count, streak) {
    const prop = getProp(propId);
    const label = (part && part.label) || "身体";
    const c = Math.max(1, Number(count) || 1);
    const s = Math.max(c, Number(streak) || c);

    if (prop.id === "hand") {
      if (gesture === "hold") {
        return `用手轻轻按住贴贴了你的${label}`;
      }
      if (gesture === "rub") {
        return `用手轻轻揉了揉你的${label}`;
      }
      if (c > 1 || s >= 3) {
        return `用手连续摸了摸你的${label} ${c} 下`;
      }
      return `用手摸了摸你的${label}`;
    }

    if (gesture === "hold") {
      return `${prop.verbHold}你的${label}`;
    }
    if (c > 1 || s >= 3) {
      return `${prop.verbMulti}你的${label} ${c} 下`;
    }
    return `${prop.verbTap}你的${label}`;
  }

  global.HajimiAvatarProfile = {
    TOUCH_PROPS,
    getProp,
    listProps,
    createAvatarProfile,
    getPropVisualProfile,
    buildTouchAINotification,
  };
})(window);
