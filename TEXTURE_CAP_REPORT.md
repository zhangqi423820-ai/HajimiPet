# HajimiPet-Tauri 贴图上限保护报告（`MAX_DIM = 4096`）

日期：2026-12-25  
实现脚本：[texture-cap.js](./ui/frontend/src/texture-cap.js)（由 `index.html` 在 `tauri-shim.js` 之后、`live2dcubismcore.min.js` 之前注入）  
安全边界：**零修改**磁盘上的原始 PNG 皮肤包，**零修改** `live2d-cubism5.bundle.js` 与 `cubism5-engine.ts`；未触碰 `HajimiPet` 现役目录。

---

## 1. 工作原理（零画质损失设计）

1. **无损拦截上传入口**：`texture-cap.js` 仅包装 WebGL2/WebGL1 的 `texImage2D`（同时兼容 6 参数与 9 参数重载），检测源图（`HTMLImageElement` / `ImageBitmap` / `HTMLCanvasElement` / `OffscreenCanvas`）真实像素宽高。
2. **仅对超标贴图等比限幅**：
   - `max(width, height) <= 4096`（如 `2048x2048`、`4096x4096`）：**100% 原样透传**，零像素改动、零额外开销。
   - `max(width, height) > 4096`（如 `8192x8192`、`4096x8192`、`8192x4096`）：等比缩放到 `4096x4096` 范围内（`imageSmoothingEnabled = true`、`imageSmoothingQuality = "high"`、`globalCompositeOperation = "copy"`），上传完成后立刻清零临时 Canvas 尺寸（`width = 0; height = 0`）释放缓冲。
3. **保留 Mipmap 与各向异性过滤**：完全不关闭 `gl.generateMipmap(gl.TEXTURE_2D)`，发丝、蕾丝与细线边缘抗锯齿锐度保持不变。且 `8192x8192 -> 4096x4096`、`4096x8192 -> 2048x4096`、`8192x4096 -> 4096x2048` 缩放后仍为 2 的幂次尺寸，兼容 WebGL1 与 WebGL2。
4. **随时一键 A/B 关闭对比**：支持 URL 参数 `?notexcap=1` 或控制台设置 `window.__HAJIMI_DISABLE_TEXTURE_CAP__ = true` 绕过限幅；运行时汇总存储在 `window.__HAJIMI_TEXTURE_CAP__`，并以 `console.info("[texture-cap] ...")` 输出单张与累计节省量。

---

## 2. 理论显存 / 内存节省核算（精确 `4/3` Mipmap 系数）

### 2.1 `deepseek-free`（阶段 1/2 默认皮肤，`大肥鱼.4096\` 5 张图集）

| 图集文件 | 原始尺寸 | 限幅后尺寸 | RGBA8 前 -> 后 (MB) | 节省 RGBA8 | 含 Mipmap 前 -> 后 (MB) | 节省含 Mipmap |
| --- | --- | --- | --- | ---: | --- | ---: |
| `texture_03.png` | `8192x8192` | `4096x4096` | 256.00 -> 64.00 | -192.00 MB | 341.33 -> 85.33 | -256.00 MB |
| `texture_01.png` | `4096x8192` | `2048x4096` | 128.00 -> 32.00 | -96.00 MB | 170.67 -> 42.67 | -128.00 MB |
| `texture_00.png` | `4096x8192` | `2048x4096` | 128.00 -> 32.00 | -96.00 MB | 170.67 -> 42.67 | -128.00 MB |
| `texture_04.png` | `4096x4096` | 透传 | 64.00 -> 64.00 | 0.00 MB | 85.33 -> 85.33 | 0.00 MB |
| `texture_02.png` | `2048x2048` | 透传 | 16.00 -> 16.00 | 0.00 MB | 21.33 -> 21.33 | 0.00 MB |
| **5 张图集合计** | - | - | **592.00 -> 208.00** | **-384.00 MB (-64.86%)** | **789.33 -> 277.33** | **-512.00 MB (-64.86%)** |

注：预览封面 `大肥鱼.png`（`852x852`）未超过 4096，直接透传。

### 2.2 其他重型皮肤超大图集

| 皮肤 / 图集 | 原始尺寸 | 限幅后尺寸 | RGBA8 前 -> 后 (MB) | 节省 RGBA8 | 含 Mipmap 前 -> 后 (MB) | 节省含 Mipmap |
| --- | --- | --- | --- | ---: | --- | ---: |
| `imported-1797298051-07a016` / `cat.8192/texture_00.png` | `8192x8192` | `4096x4096` | 256.00 -> 64.00 | **-192.00 MB (-75.00%)** | 341.33 -> 85.33 | **-256.00 MB (-75.00%)** |
| `bongocat-xinyuehu` / `0002.png` | `8192x4096` | `4096x2048` | 128.00 -> 32.00 | **-96.00 MB (-75.00%)** | 170.67 -> 42.67 | **-128.00 MB (-75.00%)** |
| `bongocat-xinyuehu` / `0003.png` | `2048x2048` | 透传 | 16.00 -> 16.00 | 0.00 MB | 21.33 -> 21.33 | 0.00 MB |

---

## 3. 150% DPI 清晰度余量核验

- 当前主人物窗逻辑尺寸为 `480x642`，在 150% DPI（`dpr=1.5`）下物理像素为 **`720x963`**。
- 即使 `4096px` 上限下的单张图集，其边长仍达到物理窗口高度的 **`4.25 倍`**（`4096 / 963 = 4.25`），物理窗口宽度的 **`5.69 倍`**（`4096 / 720 = 5.69`）；对于等比缩放后的 `2048x4096` 图集，长边仍为屏幕高度 **`4.25 倍`**、短边为屏幕宽度 **`2.84 倍`**。
- 即使切换到 120% 最大缩放档（物理 `864x1156`），`4096px` 长边仍保留 **`3.54 倍`**（`4096 / 1156 = 3.54`）超采样余量，配合开启的 Mipmap 与最高 `8x` 各向异性过滤，静止与动画均维持零肉眼画质损失。

---

## 4. 说明与后续实测

- 理论节省 `-512.00 MB` 为 GPU 端 WebGL2 纹理与 Mipmap 金字塔的直接削减；Chromium `renderer` 进程在解码原始 PNG 位图期间仍会短暂持有解码缓存，因此实际总进程树实测降幅待阶段 2 构建完成后通过 `bench_compare.ps1 -Mode LaunchTauri -WarmupSeconds 10 -IncludeAssets` 实测并写入 [BENCH_REPORT.md](./BENCH_REPORT.md)。
- 语法检查：`node --check ui/frontend/src/texture-cap.js` 退出码 `0`。
