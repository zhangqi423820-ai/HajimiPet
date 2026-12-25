# HajimiPet-Tauri（阶段 1 验证版）

这是与现役 `HajimiPet`（Electron 版）**完全隔离的并行验证工程**。

## 安全边界
- **零修改**现役 `HajimiPet` 源码、记忆库（`companion_memory.db` / `workspace_memory/`）与敏感配置。
- 启动时只读白名单提取视觉显示参数（皮肤 ID、缩放比例、视线模式、置顶、字号锐度），绝不读取或复制 `apiKey`、`customHeaders` 等任何敏感字段。
- 阶段 1 的窗口位置与缩放改动只保存在本目录 `data/stage1_prefs.json`。

## 阶段 1 包含范围
- `main` 透明无边框主人物窗（原版 `index.html` + `renderer.js` + Cubism 5-r.5 原生 WebGL2，一像素未重画）
- `dock` 独立悬浮快捷栏窗（原版 `dock.html`，并已用 Rust Win32 `SetWindowPos` 锁死在主人物窗之上）
- Rust 侧 60Hz Win32 `GetCursorPos` 光标坐标桥（补齐 Tauri v2 缺失的 `{ forward: true }` 穿透转发能力，保留眼神跟随、星光光标和 Alpha 穿透解锁）
- Win32 `SetWindowPos` 锁宽高拖拽（杜绝高 DPI 越拖越大）
- 原生系统托盘（置顶切换、重置位置、80%/100%/120% 缩放、视线模式、内存快照、刷新画布、退出）
- 自动日志与性能记录：`logs/stage1.log`、`logs/stage1_metrics.log`（记录启动耗时、Rust 内存、首帧时间、每 10 秒平均 FPS）

## 使用方式
1. 双击本目录 `启动Tauri验证版.bat`（如果 `127.0.0.1:8765` 后端未运行，脚本会自动静默拉起现役后端，然后启动 Tauri 验证版）。
2. 与现役 Electron 版同屏对比以下 6 项：
   - 人物发丝与半透明边缘有无暗边、白边、闪烁
   - 眼神跟随与划过人物切换星光光标是否灵敏
   - 点击/拖拽是否丝滑、高 DPI 下窗口大小是否锁死
   - 悬停 `dock` 快捷栏是否稳居人物之上、点击是否响应
   - 摸一摸动作与保姿反馈是否一致
   - 查看 `logs/stage1_metrics.log` 中的 `rust_rss`、`FIRST_FRAME` 与 `FPS`
3. 双击 `sync_ui.ps1`（PowerShell 执行）可随时从现役 `HajimiPet` 只读同步最新 UI 文件（`renderer.js` / `style.css` / `dock.html`）。

## 工程规则与自动校验（每次改动必跑）
- 踩坑原因与硬性约束见 [ENGINEERING_RULES.md](./ENGINEERING_RULES.md)（单一状态源、先证据后改码、`.bat` 括号规范、完整进程树内存统计、隔离与隐私红线）。
- 每次改动脚本/Rust/`tauri-shim.js` 后执行：
  ```powershell
  powershell -NoProfile -ExecutionPolicy Bypass -File .\check_stage1.ps1
  ```

## 已实测基准（阶段 1，挂 `deepseek-free` 4K 皮肤，150% DPI）
- **安装包/程序体积**：`hajimi-pet-tauri.exe` 共 `17.13 MB`（含内嵌 `14.5 MB` 离线字体 + Cubism 5 Core + 前端文件；纯 Rust 桌面壳约 `1.9 MB`），对比现役 Electron `dist` 运行时 `258 MB`。
- **启动与帧率**：启动约 `480–510 ms`，渲染稳定 `90–103 FPS`，`viewport=480x642 dpr=1.5` 与 Win32 `720x963 sf=1.50` 严格一致。
- **完整进程树内存（工作集）**：Rust 宿主约 `33 MB` + 名下 7 个 `msedgewebview2.exe` 子进程约 `1.44 GB`（大头为 `deepseek-free` 4K 贴图及 `gpu-process` 私有提交约 `1 GB`）。**仅换壳无法大幅压低 4K Live2D 贴图显存/内存。**

## 后续阶段
- 阶段 1 真机对比达标后，再进入阶段 2：用薄兼容层接回其余 14 个 HTML 窗口 + 统一 Z 轴 + 非核心窗懒加载 + Rust 原生截屏。
