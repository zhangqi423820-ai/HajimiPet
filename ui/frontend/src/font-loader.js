// 统一字体加载器：预置悠哉手写体（默认）等 6 款风格字体 + 已保存的本地字体 / 字体网链（自动兼容 @import / <link> / CSS / 字体直链）
(function () {
  const BUILTIN_FONTS = {
    yozai: {
      label: "悠哉手写体（本机离线内置）",
      stack: '"Yozai", "YouYuan", "Microsoft YaHei UI", sans-serif',
    },
    kuaile: {
      label: "站酷快乐体（手绘漫画）",
      stack: '"ZCOOL KuaiLe", "Yozai", "YouYuan", "Microsoft YaHei UI", sans-serif',
    },
    youyuan: {
      label: "软萌幼圆体（本机零延迟）",
      stack: '"YouYuan", "STYuanti", "Microsoft YaHei UI", sans-serif',
    },
    xiaowei: {
      label: "站酷小薇体（轻盈绘本）",
      stack: '"ZCOOL XiaoWei", "KaiTi", "Microsoft YaHei UI", serif',
    },
    mashanzheng: {
      label: "手写毛笔体（元气涂鸦）",
      stack: '"Ma Shan Zheng", "KaiTi", "Microsoft YaHei UI", cursive',
    },
    yahei: {
      label: "清爽雅黑体（极简）",
      stack: '"Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", sans-serif',
    },
  };

  window.HAJIMI_BUILTIN_FONTS = BUILTIN_FONTS;

  let dynamicStyleEl = null;
  let loadedCssUrls = new Set();
  let lastAppliedSig = "";

  function ensureStyleEl() {
    if (!dynamicStyleEl) {
      dynamicStyleEl = document.createElement("style");
      dynamicStyleEl.id = "hajimi-dynamic-font-style";
      document.head.appendChild(dynamicStyleEl);
    }
    return dynamicStyleEl;
  }

  function ensureCssLink(cssUrl) {
    if (!cssUrl || loadedCssUrls.has(cssUrl)) return;
    const existing = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).some(
      (el) => el.href === cssUrl
    );
    if (existing) {
      loadedCssUrls.add(cssUrl);
      return;
    }
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.media = "print";
    link.onload = () => { link.media = "all"; };
    link.href = cssUrl;
    document.head.appendChild(link);
    loadedCssUrls.add(cssUrl);
  }

  function extractCleanUrl(raw) {
    if (!raw || typeof raw !== "string") return "";
    const s = raw.trim();
    const importMatch = s.match(/url\(\s*['"]?([^'")\s]+)['"]?\s*\)/i);
    if (importMatch) return importMatch[1];
    const hrefMatch = s.match(/href\s*=\s*['"]([^'"]+)['"]/i);
    if (hrefMatch) return hrefMatch[1];
    return s.replace(/^['"]|['";]+$/g, "").trim();
  }

  function applySharpness(rawVal) {
    const num = Number(rawVal);
    const level = Number.isFinite(num) ? Math.max(0, Math.min(100, Math.round(num))) : 45;
    const t = level / 100;

    // 连续 RGB 线性插值：从柔和深紫 rgb(84, 52, 130) 平滑过渡到高对比墨紫 rgb(20, 7, 42)
    const r = Math.round(84 + (20 - 84) * t);
    const g = Math.round(52 + (7 - 52) * t);
    const b = Math.round(130 + (42 - 130) * t);
    const textColor = `rgb(${r}, ${g}, ${b})`;

    // 连续光学加粗（使用 currentColor 自适应，不触发浏览器伪粗体阶梯跳变，不染脏彩色字）
    const strokePx = (t * 0.56).toFixed(3);
    const shadowBlur = (t * 0.32).toFixed(3);

    const root = document.documentElement.style;
    root.setProperty("--pet-text-color", textColor);
    root.setProperty("--pet-text-weight", "400");
    root.setProperty(
      "--pet-text-stroke",
      level <= 0 ? "0px transparent" : `${strokePx}px currentColor`
    );
    root.setProperty(
      "--pet-text-shadow",
      level <= 0 ? "none" : `0 0 ${shadowBlur}px currentColor`
    );
  }

  window.applyHajimiFont = function (fontCfg) {
    if (!fontCfg || typeof fontCfg !== "object") return;

    const activeId = fontCfg.activeId || fontCfg.presetId || "yozai";
    const savedFonts = Array.isArray(fontCfg.savedFonts) ? fontCfg.savedFonts : [];
    const savedItem = savedFonts.find((f) => f && f.id === activeId);
    const sharpness =
      typeof fontCfg.sharpness === "number" && Number.isFinite(fontCfg.sharpness)
        ? Math.max(0, Math.min(100, Math.round(fontCfg.sharpness)))
        : 45;

    applySharpness(sharpness);

    const sig = JSON.stringify({
      activeId,
      savedItem: savedItem || null,
      mode: fontCfg.mode || "",
      localFileUrl: fontCfg.localFileUrl || "",
      customUrl: fontCfg.customUrl || "",
    });
    if (sig === lastAppliedSig) return;
    lastAppliedSig = sig;

    // 1. 优先匹配已保存的自定义字体（网链或本地）
    if (savedItem) {
      if (savedItem.type === "local" && savedItem.url) {
        const famName = `HajimiLocal_${savedItem.id.replace(/[^a-zA-Z0-9_]/g, "")}`;
        ensureStyleEl().textContent = `@font-face { font-family: "${famName}"; src: url("${savedItem.url}"); font-display: swap; }`;
        document.documentElement.style.setProperty(
          "--pet-font",
          `"${famName}", "Yozai", "YouYuan", "Microsoft YaHei UI", sans-serif`
        );
        return;
      }
      if (savedItem.type === "url" && savedItem.url) {
        const cleanUrl = extractCleanUrl(savedItem.url);
        if (/\.(ttf|otf|woff2?|eot)(\?.*)?$/i.test(cleanUrl)) {
          const famName = `HajimiUrl_${savedItem.id.replace(/[^a-zA-Z0-9_]/g, "")}`;
          ensureStyleEl().textContent = `@font-face { font-family: "${famName}"; src: url("${cleanUrl}"); font-display: swap; }`;
          document.documentElement.style.setProperty(
            "--pet-font",
            `"${famName}", "Yozai", "YouYuan", "Microsoft YaHei UI", sans-serif`
          );
        } else {
          ensureCssLink(cleanUrl);
          const fam = (savedItem.family || "").trim();
          const stack = fam
            ? `"${fam}", "Yozai", "YouYuan", "Microsoft YaHei UI", sans-serif`
            : BUILTIN_FONTS.yozai.stack;
          document.documentElement.style.setProperty("--pet-font", stack);
        }
        return;
      }
    }

    // 2. 匹配内置预置字体（默认 yozai 悠哉手写体）
    const builtin = BUILTIN_FONTS[activeId] || BUILTIN_FONTS.yozai;
    if (builtin.cssUrl) {
      ensureCssLink(builtin.cssUrl);
    }
    document.documentElement.style.setProperty("--pet-font", builtin.stack);
  };

  // 本机离线内置悠哉手写体（Medium 字重，且不锁死 100-900 以便粗体与文字清晰度正常生效）
  (function injectLocalBuiltinFont() {
    if (typeof document === "undefined") return;
    if (document.getElementById("hajimi-local-yozai-font")) return;
    const s = document.createElement("style");
    s.id = "hajimi-local-yozai-font";
    s.textContent = `
      @font-face {
        font-family: "Yozai";
        src: url("../../assets/fonts/Yozai-Medium.ttf") format("truetype");
        font-weight: 400;
        font-style: normal;
        font-display: swap;
      }
    `;
    (document.head || document.documentElement).appendChild(s);
  })();

  // 全局手绘细滚动条归一化（覆盖所有容器与 textarea，彻底杜绝 Windows 原生灰白粗滚动条）
  (function injectGlobalScrollbarStyle() {
    if (typeof document === "undefined") return;
    if (document.getElementById("hajimi-global-scrollbar")) return;
    const s = document.createElement("style");
    s.id = "hajimi-global-scrollbar";
    s.textContent = `
      *::-webkit-scrollbar { width: 5px; height: 5px; }
      *::-webkit-scrollbar-track { background: transparent; }
      *::-webkit-scrollbar-thumb {
        background: rgba(147, 51, 234, 0.36);
        border-radius: 999px;
      }
      *::-webkit-scrollbar-thumb:hover {
        background: rgba(219, 39, 119, 0.58);
      }
      *::-webkit-scrollbar-button { display: none; width: 0; height: 0; }
      *::-webkit-scrollbar-corner { background: transparent; }
    `;
    (document.head || document.documentElement).appendChild(s);
  })();
})();
