/* HajimiPet-Tauri non-destructive WebGL texture cap (MAX_DIM = 4096)
 * - Leaves original PNG files on disk and live2d-cubism5.bundle.js completely untouched.
 * - Downscales ONLY textures where max(width, height) > 4096 proportionally to fit 4096x4096.
 * - Keeps WebGL generateMipmap untouched so hair/lace edges remain crisp with zero aliasing.
 * - Textures <= 4096 pass through verbatim with zero overhead and zero pixel change.
 * - Disable anytime for A/B verification: window.__HAJIMI_DISABLE_TEXTURE_CAP__ = true or ?notexcap=1
 */
(function () {
  "use strict";

  var MAX_DIM = 4096;
  var GLOBAL_KEY = "__HAJIMI_TEXTURE_CAP__";
  if (window[GLOBAL_KEY] && window[GLOBAL_KEY].installed) return;

  function isDisabled() {
    if (window.__HAJIMI_DISABLE_TEXTURE_CAP__ === true) return true;
    try {
      var params = new URLSearchParams(window.location.search || "");
      var flag = params.get("notexcap");
      if (flag === "1" || flag === "true") return true;
    } catch (_) {}
    return false;
  }

  function getSourceInfo(src) {
    if (!src || typeof src !== "object") return null;
    if (typeof HTMLImageElement !== "undefined" && src instanceof HTMLImageElement) {
      if (!src.complete) return null;
      var nw = src.naturalWidth || src.width || 0;
      var nh = src.naturalHeight || src.height || 0;
      return nw > 0 && nh > 0 ? { kind: "HTMLImageElement", width: nw, height: nh } : null;
    }
    if (typeof ImageBitmap !== "undefined" && src instanceof ImageBitmap) {
      return src.width > 0 && src.height > 0 ? { kind: "ImageBitmap", width: src.width, height: src.height } : null;
    }
    if (typeof HTMLCanvasElement !== "undefined" && src instanceof HTMLCanvasElement) {
      return src.width > 0 && src.height > 0 ? { kind: "HTMLCanvasElement", width: src.width, height: src.height } : null;
    }
    if (typeof OffscreenCanvas !== "undefined" && src instanceof OffscreenCanvas) {
      return src.width > 0 && src.height > 0 ? { kind: "OffscreenCanvas", width: src.width, height: src.height } : null;
    }
    return null;
  }

  function computeTargetSize(w, h, maxDim) {
    var longest = Math.max(w, h);
    if (longest <= maxDim) return null;
    var scale = maxDim / longest;
    return {
      width: Math.max(1, Math.round(w * scale)),
      height: Math.max(1, Math.round(h * scale)),
    };
  }

  function downscaleToCanvas(src, dstW, dstH) {
    var canvas = document.createElement("canvas");
    canvas.width = dstW;
    canvas.height = dstH;
    var ctx = canvas.getContext("2d", { alpha: true });
    if (!ctx) return null;
    ctx.clearRect(0, 0, dstW, dstH);
    ctx.globalCompositeOperation = "copy";
    ctx.imageSmoothingEnabled = true;
    try {
      ctx.imageSmoothingQuality = "high";
    } catch (_) {}
    ctx.drawImage(src, 0, 0, dstW, dstH);
    return canvas;
  }

  function formatMB(bytes) {
    return (bytes / 1048576).toFixed(2);
  }

  var state = {
    installed: true,
    maxDim: MAX_DIM,
    cappedCount: 0,
    passthroughCount: 0,
    savedRgbaBytes: 0,
    savedMipmapBytes: 0,
    entries: [],
  };
  window[GLOBAL_KEY] = state;

  function patchContextProto(proto, apiName) {
    if (!proto || typeof proto.texImage2D !== "function") return;
    var origTexImage2D = proto.texImage2D;
    if (origTexImage2D.__hajimiTextureCapWrapped) return;

    var wrapped = function texImage2D() {
      if (isDisabled()) {
        return origTexImage2D.apply(this, arguments);
      }

      // 6-arg overload: (target, level, internalformat, format, type, source)
      // 9-arg overload: (target, level, internalformat, width, height, border, format, type, source)
      var srcIndex = -1;
      if (arguments.length === 6) {
        srcIndex = 5;
      } else if (arguments.length === 9) {
        srcIndex = 8;
      } else {
        return origTexImage2D.apply(this, arguments);
      }

      var src = arguments[srcIndex];
      var info = getSourceInfo(src);
      if (!info) {
        return origTexImage2D.apply(this, arguments);
      }

      var targetSize = computeTargetSize(info.width, info.height, MAX_DIM);
      if (!targetSize) {
        state.passthroughCount++;
        return origTexImage2D.apply(this, arguments);
      }

      var level = arguments[1];
      if (level !== 0) {
        return origTexImage2D.apply(this, arguments);
      }

      var scaledCanvas = null;
      try {
        scaledCanvas = downscaleToCanvas(src, targetSize.width, targetSize.height);
      } catch (err) {
        console.warn("[texture-cap] downscale failed, falling back to original:", err);
        return origTexImage2D.apply(this, arguments);
      }
      if (!scaledCanvas) {
        return origTexImage2D.apply(this, arguments);
      }

      var args = Array.prototype.slice.call(arguments);
      args[srcIndex] = scaledCanvas;
      if (args.length === 9) {
        args[3] = targetSize.width;
        args[4] = targetSize.height;
      }

      var origRgba = info.width * info.height * 4;
      var newRgba = targetSize.width * targetSize.height * 4;
      var savedRgba = Math.max(0, origRgba - newRgba);
      var savedWithMip = Math.round((savedRgba * 4) / 3);

      try {
        var result = origTexImage2D.apply(this, args);
        state.cappedCount++;
        state.savedRgbaBytes += savedRgba;
        state.savedMipmapBytes += savedWithMip;
        state.entries.push({
          api: apiName,
          from: info.width + "x" + info.height,
          to: targetSize.width + "x" + targetSize.height,
          savedRgbaMB: Number(formatMB(savedRgba)),
          savedWithMipMB: Number(formatMB(savedWithMip)),
        });
        console.info(
          "[texture-cap] " +
            info.width + "x" + info.height + " -> " +
            targetSize.width + "x" + targetSize.height +
            " | saved RGBA8=" + formatMB(savedRgba) + "MB" +
            " (w/mipmap=" + formatMB(savedWithMip) + "MB)" +
            " | total saved RGBA8=" + formatMB(state.savedRgbaBytes) + "MB"
        );
        return result;
      } finally {
        // Release temporary 2D canvas backing store immediately after GPU upload
        scaledCanvas.width = 0;
        scaledCanvas.height = 0;
      }
    };

    wrapped.__hajimiTextureCapWrapped = true;
    proto.texImage2D = wrapped;
  }

  if (typeof WebGL2RenderingContext !== "undefined") {
    patchContextProto(WebGL2RenderingContext.prototype, "webgl2");
  }
  if (typeof WebGLRenderingContext !== "undefined") {
    patchContextProto(WebGLRenderingContext.prototype, "webgl1");
  }

  if (isDisabled()) {
    console.info("[texture-cap] disabled via flag/query (?notexcap=1)");
  } else {
    console.info("[texture-cap] active (MAX_DIM=" + MAX_DIM + ", mipmaps preserved)");
  }
})();
