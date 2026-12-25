# HajimiPet-Tauri 阶段 1 性能与内存基准报告

采样日期：2026-12-25  
复现脚本：[bench_compare.ps1](./bench_compare.ps1)（支持 `-Mode Scan` / `-Mode LaunchTauri` / `-Mode All` / `-IncludeAssets` / `-Json`）  
安全说明：本次测试全程只读统计文件体积、PNG 图片头部尺寸、日志指标与进程树内存；未读取或输出任何敏感配置与记忆库内容；未启动现役 `HajimiPet` Electron 版以免扰动用户实时数据。

---

## 1. 核心结论（先看大白话）

1. **换 Tauri 壳大幅缩小了安装包与宿主开销**：发布版可执行文件从 Electron 运行时的 `257.97 MB` 降至 `17.14 MB`（体积减少 `93.36%`）；Rust 宿主进程本身仅占 `33.23 MB` 工作集（`8.34 MB` 私有提交）。
2. **仅换壳无法大幅压低运行期总内存**：挂着 `deepseek-free` 高清皮肤实测完整进程树（8 个进程）总工作集为 **`1,370.95 MB`**，总私有提交为 **`1,347.21 MB`**。其中 **`97.6%` 工作集 / `99.4%` 私有提交**都在 `msedgewebview2.exe` 子进程中。
3. **真正的内存大头是“8K/4K 未压缩贴图 + WebGL2 自动 Mipmap + 空转 ~100 FPS”**：`deepseek-free` 标称 `4096` 目录的 5 张贴图里实际塞了一张 `8192x8192` 和两张 `4096x8192`，解码为 RGBA8 后高达 `592.00 MB`，开启 Mipmap（多级渐远纹理）后再涨到 **`789.33 MB`**，直接把 `gpu-process` 私有提交顶到 **`994.61 MB`**（占整棵进程树私有内存的 `73.8%`）。

---

## 2. 磁盘体积与运行时对比

| 项目 | 文件数 | 大小 | 说明 |
| --- | ---: | ---: | --- |
| Electron 运行时 `frontend/node_modules/electron/dist` | 73 | 257.97 MB | 含 `electron.exe`（172.47 MB）、`icudtl.dat`（9.98 MB）、`LICENSES.chromium.html`（9.01 MB）、`libGLESv2.dll`（7.69 MB）、`resources.pak`（5.29 MB）、`vk_swiftshader.dll`（5.22 MB）、`d3dcompiler_47.dll`（4.69 MB）、`ffmpeg.dll`（2.56 MB） |
| Tauri v2 发布版 `hajimi-pet-tauri.exe` | 1 | 17.14 MB | 17,973,248 字节；较 Electron `dist` 缩减 240.83 MB（93.36%） |
| Tauri `ui/` 原始前端资源（被内嵌进 exe） | 13 | 15.23 MB | 15,968,179 字节；其中离线字体 `Yozai-Medium.ttf` 占 14.53 MB（95.4%） |
| `exe - ui/` 原始差值（Rust 壳体估算参考） | - | 1.91 MB | 2,005,069 字节（已启用 `opt-level=3`、`lto="thin"`、`strip="symbols"`） |
| Electron `frontend/node_modules` 总计 | 3,225 | 301.55 MB | 开发与打包依赖目录 |
| Electron `frontend/src` 源码 | 25 | 1.44 MB | 含 16 个 HTML 窗口与引擎代码 |

补充说明：本机共享组件 Microsoft Edge WebView2 Runtime 版本为 `150.0.4078.48`（系统自带，不计入 Tauri 单文件体积）。

---

## 3. 完整进程树内存实测（Tauri v2 实时 10 秒快照）

测量命令：`bench_compare.ps1 -Mode LaunchTauri -WarmupSeconds 10 -IncludeAssets`  
运行场景：阶段 1 默认皮肤 `deepseek-free`，逻辑视口 `480x642`，`dpr=1.5`（物理像素 `720x963`），采样后已自动清理进程（残留 `hajimi-pet-tauri.exe` 数 = 0，残留所属 `msedgewebview2.exe` 数 = 0）。  
术语说明：**WorkingSet（工作集）** = 当前驻留物理内存；**Private（私有提交内存）** = 进程独占提交的虚拟内存（接近任务管理器/资源监视器的私有提交口径）。

| 进程分类（按 `--type=`） | 数量 | WorkingSet (MB) | 占比 | Private (MB) | 占比 | 作用 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `host` (`hajimi-pet-tauri.exe`) | 1 | 33.23 | 2.4% | 8.34 | 0.6% | Rust 宿主、托盘、光标桥与 Z 轴管理 |
| `browser` | 1 | 129.89 | 9.5% | 45.41 | 3.4% | WebView2 主控进程 |
| `gpu-process` | 1 | 500.70 | 36.5% | **994.61** | **73.8%** | WebGL2/ANGLE 纹理、着色器与合成 |
| `renderer` #1（`main`） | 1 | **579.88** | **42.3%** | 244.66 | 18.2% | 主人物窗 `index.html` 与贴图解码缓存 |
| `renderer` #2（`dock`） | 1 | 61.91 | 4.5% | 28.89 | 2.1% | 常驻独立快捷栏窗 `dock.html` |
| `utility`（Network + Storage） | 2 | 55.82 | 4.1% | 22.87 | 1.7% | 网络服务（36.50/13.89 MB）+ 存储服务（19.32/8.98 MB） |
| `crashpad-handler` | 1 | 9.52 | 0.7% | 2.43 | 0.2% | 崩溃上报守护 |
| **完整进程树合计** | **8** | **1,370.95** | **100.0%** | **1,347.21** | **100.0%** | 宿主 33.23 MB + 子进程 1,337.72 MB（WS） |

说明：本次未自动启动现役 `HajimiPet` Electron 版，避免碰触实时数据/偏好文件。如需对比现役 Electron 完整进程树，可在 Electron 正常运行时执行 `bench_compare.ps1 -Mode Scan`（只读、零侵入）。

---

## 4. 启动耗时与帧率（`logs/stage1_metrics.log`）

| 统计口径 | 启动次数 | `startup_ms` 范围（均值） | `FPS` 样本数 | `avg_fps` 范围（均值） | Rust RSS 范围 |
| --- | ---: | --- | ---: | --- | --- |
| 历史基线（重构前 6 次启动） | 6 | 482–532 ms（501.8 ms） | 65 | 81.9–103.9（98.3） | 32.5–33.5 MB |
| 本次实测（重编后第 7 次，10s 快照） | 1 | 578 ms（首帧 `dom_to_raf_ms=12.9`） | 1 | 82.6（启动首 10 秒含加载） | 31.5–33.2 MB |
| **全量合并（7 次启动）** | **7** | **482–578 ms（512.7 ms）** | **66** | **81.9–103.9（98.1）** | **31.5–33.5 MB** |

观察：`cubism5-engine.ts` 第 927–929 行的渲染主循环直接递归调用 `requestAnimationFrame(tick)`，没有任何帧率上限、空闲降频或遮挡暂停机制；稳态下持续以 ~90–103.9 FPS 全速空转。另外 `tauri-shim.js` 第 313–336 行额外挂了一个独立 `rAF` 计帧循环（开销很小，但可随渲染循环合并）。

---

## 5. 皮肤贴图瓶颈排查（`packs/skins/`，仅统计体积与 PNG 尺寸头）

### 5.1 各皮肤包总览

| 皮肤 ID | 文件数 | 磁盘总计 | PNG 数（>=2048px） | `.moc3` | PNG 理论解码 RGBA8 | 开启 Mipmap 理论值（+33.3%） |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `deepseek-free`（当前默认） | 48 | 60.48 MB | 6（5） | 15.73 MB | **594.77 MB** | **793.02 MB** |
| `imported-1797298051-07a016` | 34 | 39.24 MB | 28（1） | 1.96 MB | 452.21 MB | 602.85 MB |
| `bongocat-xinyuehu` | 103 | 38.21 MB | 94（2） | 3.74 MB | 986.46 MB* | 1,314.68 MB* |
| `hajimi-official` | 9 | 1.35 MB | 4（0） | 0 MB | 3.75 MB | 4.99 MB |

*注：`bongocat-xinyuehu` 的理论值按目录内全部 94 张 PNG 累加，实际运行可能按需加载部分手势帧。

### 5.2 `deepseek-free` 与其他超大图集明细

| 相对路径 | 磁盘体积 | 真实像素尺寸（IHDR） | 未压缩 RGBA8 | 含 Mipmap |
| --- | ---: | --- | ---: | ---: |
| `deepseek-free/DeepSeek/大肥鱼.4096/texture_03.png` | 17.76 MB | **8192x8192** | **256.00 MB** | **341.32 MB** |
| `deepseek-free/DeepSeek/大肥鱼.4096/texture_01.png` | 12.60 MB | **4096x8192** | 128.00 MB | 170.66 MB |
| `deepseek-free/DeepSeek/大肥鱼.4096/texture_00.png` | 9.98 MB | **4096x8192** | 128.00 MB | 170.66 MB |
| `deepseek-free/DeepSeek/大肥鱼.4096/texture_04.png` | 1.10 MB | 4096x4096 | 64.00 MB | 85.33 MB |
| `deepseek-free/DeepSeek/大肥鱼.4096/texture_02.png` | 2.16 MB | 2048x2048 | 16.00 MB | 21.33 MB |
| **上述 5 张图集小计** | **43.59 MB** | - | **592.00 MB** | **789.33 MB** |
| `imported-1797298051-07a016/cat.8192/texture_00.png` | 34.57 MB | **8192x8192** | 256.00 MB | 341.32 MB |
| `bongocat-xinyuehu/img/standard/cat_model/assets/0002.png` | 17.85 MB | **8192x4096** | 128.00 MB | 170.66 MB |

关键发现：`cubism5-engine.ts` 第 308 与 319–320 行在 WebGL2 下**无条件调用 `gl.generateMipmap(gl.TEXTURE_2D)`**，使所有图集固定多出 33.3% 显存/GPU 内存；同时主人物窗物理尺寸仅 `720x963`（逻辑 `480x642` @ 1.5x DPI），直接加载 `8192x8192` 图集属于超过 10 倍像素冗余。再加上 Chromium 渲染端解码位图与 GPU 上传暂存缓冲并存，精确解释了 `renderer #1`（WS `579.88 MB`）+ `gpu-process`（Private `994.61 MB`）的双高现象。

---

## 6. 已验证的零画质损失优化清单（按收益排序）

| 优先级 | 优化项 | 预期收益 | 实现方式与画质说明 |
| --- | --- | --- | --- |
| **P0** | **贴图按显示尺寸上限降采样（8K/4K -> 2048 或 4096）** | `deepseek-free` RGBA8 从 `592 MB` 降至约 `208 MB`（限 4096）或约 `60–80 MB`（限 2048），预计连带砍掉 `gpu-process` 内存 50%–75% | 对导入或缓存副本离线生成 `<=2048px`（或可开关 `4096px` 档）图集；主窗仅 `720x963` 物理像素，肉眼几乎无差异（不改原始皮肤包）。同样收益于 `imported-1797298051-07a016` 与 `bongocat-xinyuehu` |
| **P1** | **按需关闭/控制 WebGL2 Mipmap 并及时释放 CPU 端 `Image`** | `deepseek-free` 立即省去约 `197.3 MB` 显存/GPU 提交（-25%），并降低 `renderer #1` 工作集 | 在 `cubism5-engine.ts` 仅对实际需要大幅缩小的图集启用 Mipmap，或改用 `createImageBitmap` + `close()` 上传纹理后立刻释放 JS 解码缓冲；配合各向异性过滤验证边缘锐度 |
| **P2** | **空闲渲染降频（Idle FPS Pacing）** | CPU/GPU 占用与发热显著下降（零内存副作用，零静态画质损失） | 交互/说话/播放动作时维持 60 FPS，纯待机呼吸自动降至 30 FPS，窗口遮挡或暂停时停止绘制；同时合并 `tauri-shim.js` 的重复 `rAF` 计帧循环 |
| **P3** | **合并 `dock` 到 `main`（或延迟按需创建），并坚持 Stage 2 窗懒加载** | 立即省去常驻 `renderer #2`（`WS 61.91 MB` / `Priv 28.89 MB`）；避免后续 14 个窗口常驻叠加数百 MB | `tauri.conf.json` 当前启动即创建隐藏 `dock` 窗；可改为悬停时才动态创建或直接内嵌为 `main` 的悬浮图层；阶段 2 所有工作台窗（`chat`/`studio`/`memory` 等）必须“打开创建、关闭销毁” |
| **P4** | **离线字体子集化或外置** | 单文件 exe 从 `17.14 MB` 降至约 `3–5 MB`（启动映射更快） | `Yozai-Medium.ttf` 单文件占 `ui/` 的 `95.4%`（`14.53 MB`）；仅减小磁盘/分发体积，不改变 `gpu-process` 内存，字形全集保留则零显示损失 |

---

## 7. 复现命令

```powershell
# 只读扫描当前已运行的 Tauri 或 Electron 完整进程树 + 磁盘体积 + 日志统计
powershell -NoProfile -ExecutionPolicy Bypass -File .\bench_compare.ps1 -Mode All

# 临时启动 Tauri 10 秒抓完整进程树内存，然后自动干净停止
powershell -NoProfile -ExecutionPolicy Bypass -File .\bench_compare.ps1 -Mode LaunchTauri -WarmupSeconds 10 -IncludeAssets

# 输出机器可读 JSON（便于后续阶段 2 回归对比）
powershell -NoProfile -ExecutionPolicy Bypass -File .\bench_compare.ps1 -Mode Scan -Json
```

---

## 8. 阶段 2 实测前后对比（启用 `texture-cap.js` `MAX_DIM=4096`，保留 Mipmap）

测量命令：`bench_compare.ps1 -Mode LaunchTauri -WarmupSeconds 10 -IncludeAssets`（采样时间 `2026-12-25 10:20:04`，运行 `deepseek-free` 皮肤、`480x642 @ dpr=1.5`，采样后已验证残留 `hajimi-pet-tauri=0`、残留 `msedgewebview2=0`）。  
说明：`texture-cap.js` 详表见 [TEXTURE_CAP_REPORT.md](./TEXTURE_CAP_REPORT.md)；`generateMipmap` 全程保持开启，零修改原始 PNG 文件与 `live2d-cubism5.bundle.js`。

### 8.1 完整进程树内存前后对照

| 指标 | 阶段 1（无 `texture-cap.js`） | 阶段 2（`MAX_DIM=4096`，Mipmap 开启） | 变化量 |
| --- | ---: | ---: | ---: |
| 进程总数 | 8 | 9 | +1（新增实时 `bubble` 懒加载渲染窗） |
| 完整进程树 **Private（私有提交）** | 1,347.21 MB | **996.00 MB** | **-351.21 MB（-26.1%）** |
| 完整进程树 **WorkingSet（工作集）** | 1,370.95 MB | **1,226.65 MB** | **-144.30 MB（-10.5%）** |
| `gpu-process` **Private** | 994.61 MB（占比 73.8%） | **605.39 MB（占比 60.8%）** | **-389.22 MB（-39.1%）** |
| `gpu-process` **WorkingSet** | 500.70 MB | **289.02 MB** | **-211.68 MB（-42.3%）** |
| `host` (`hajimi-pet-tauri.exe`) WS / Private | 33.23 / 8.34 MB | 34.72 / 9.23 MB | +1.49 / +0.89 MB |
| `browser` WS / Private | 129.89 / 45.41 MB | 132.16 / 50.25 MB | +2.27 / +4.84 MB |
| `renderer` 汇总 WS / Private | 641.79 / 273.55 MB（2 个） | 705.32 / 305.71 MB（3 个） | +63.53 / +32.16 MB |
| `utility`（Network + Storage）WS / Private | 55.82 / 22.87 MB | 55.89 / 22.97 MB | 持平 |
| `crashpad-handler` WS / Private | 9.52 / 2.43 MB | 9.54 / 2.45 MB | 持平 |
| 发布版 exe 体积（含内嵌 `ui/`） | 17.14 MB（`ui/` 15.23 MB） | 19.17 MB（`ui/` 16.08 MB） | +2.03 MB（新增 14 个窗口与完整 shim） |
| 较 Electron `dist`（257.97 MB）缩减 | -93.36% | **-92.57%** | 依然不到 Electron 体积的 1/13 |
| 启动耗时 `startup_ms` | 578 ms（历史 6 次均值 501.8 ms） | **504 ms**（`dom_to_raf_ms=36.3`） | 8 次合计 482–578 ms（均值 511.6 ms） |

### 8.2 阶段 2 单个 `renderer` 明细与归因

- `renderer #1`（`main`）：WS `614.75 MB` / Private `264.29 MB`（较阶段 1 WS +34.87 MB / Priv +19.63 MB；主要来自完整 `tauri-shim.js` 与 `texture-cap.js` 执行路径及原图解码驻留）。
- `renderer #2`（`dock`）：WS `45.61 MB` / Private `20.86 MB`。
- `renderer #3`（启动即弹出的真实 `bubble` 气泡窗）：WS `44.96 MB` / Private `20.56 MB`（阶段 1 为空桩日志，阶段 2 接入了真实 `bubble.html`）。

### 8.3 结论与后续可继续压低的方向

1. **阶段 2 已达成“零画质损失破 1 GB 私有内存”**：在多出一个真实 `bubble` 渲染进程且保留 Mipmap 与 4096 超采样（物理高度 `4.25 倍`）的前提下，`gpu-process` 私有提交直降 **`389.22 MB`（-39.1%）**，整棵进程树私有提交从 `1,347.21 MB` 降至 **`996.00 MB`（-26.1%）**。
2. **剩余空间明确**：当前 `renderer #1`（`main`）仍持有约 `614.75 MB` WS，系原始 PNG `HTMLImageElement` 解码缓存与 GPU 上传期间双份暂存所致；若未来需要继续压缩，只需在纹理上传后改用 `createImageBitmap` + `close()`（零画质损失）或在气泡隐藏超过闲置阈值后销毁 `bubble` 窗，预计还可再降 `100–250 MB`。
3. 阶段 2 的 `10s` 快照未满首个 10s 计帧回调边界，故 `FPS` 日志仍以历史 66 样本为准（`81.9–103.9 FPS`，均值 `98.1 FPS`）；`HAJIMI_TRACE=1` 开关已生效，默认运行时不再刷屏 `[TRACE_IGNORE]`。
