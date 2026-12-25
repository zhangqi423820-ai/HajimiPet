# HajimiPet-Tauri 工程避坑规则（从真实故障沉淀）

本文件记录阶段 1 验证中真实踩过并已用数据证伪/定位的问题。后续改代码、接剩余窗口（阶段 2）或排查问题前必须逐条遵守，并执行 `check_stage1.ps1` 自动校验。

---

## 规则 1：鼠标穿透与窗口进出必须坚持「单一状态源」

- **曾犯错误**：在 Tauri v2 里同时叠加了三套状态机——`renderer.js` 的 `90 ms` 防抖、`tauri-shim.js` 的 `160 ms` 防抖、Rust `set_ignore_mouse` 的 `120 ms` 静默丢弃，又放任 WebView2 原生 `WM_MOUSELEAVE` 直接进入 `renderer.js`。结果 `tao` 切换 `WS_EX_TRANSPARENT` 时 Windows 连发 30+ 条虚假 `mouseleave`，造成光标与部位标签在人物身上来回乒乓闪烁；Rust 静默丢弃还导致前后端穿透状态失步。
- **硬性约束**：
  1. **窗口进出判定唯一归属 Rust**：由 `spawn_cursor_bridge`（Win32 `GetCursorPos + GetWindowRect`）独占跟踪 `last_in_main` / `last_in_dock`，仅在真正跨出窗口边界时发送一次 `win32-cursor-leave`。
  2. **拦截全部原生虚假 `mouseleave`**：`tauri-shim.js` 必须在捕获阶段拦截 `e.isTrusted === true` 且目标为 `window`/`document`/`documentElement` 的原生 `mouseleave`。
  3. **全链路只留唯一一套防抖**：只保留 `renderer.js` 现有的 `90 ms` 恢复穿透防抖；禁止在 `tauri-shim.js` 再叠第二套定时器，也禁止在 `main.rs` 静默丢弃 `set_ignore_mouse` 请求。
  4. 仅在 `main_ignore_mouse == true` 时合成转发 `win32-cursor`，并加 `e.isTrusted` 保护避免与真实 WebView2 指针事件双发。

## 规则 2：先拿可证伪证据，禁止盲猜连编

- **曾犯错误**：未先查 `stage1.log` 的坐标与事件轨迹，就凭猜测连续改了两次防抖/拦截并重编（每次约 90 秒），结果漏掉了真正的 `mouseleave` 风暴根因。
- **硬性约束**：
  1. 遇到闪烁、偏移、穿透失效时，第一步必须核验硬数据：`viewport × dpr` 是否等于 Win32 `GetWindowRect × sf`、连续光标步长与透明掩码格子/检测核尺寸对比、`TRACE_IGNORE` 与 `mouseleave` 时序。
  2. 结论必须能被日志数字证伪，确认唯一根因后再改码编译。

## 规则 3：Windows `.bat` 启动脚本必须校验括号与实跑退出码

- **曾犯错误**：`启动Tauri验证版.bat` 虽通过了 `CRLF` 和无 `UTF-8 BOM` 校验，但 `if (...)` 代码块内的 `echo` 文案里含未转义英文右括号 `(127.0.0.1:8765)`，被 `cmd.exe` 提前闭合代码块，用户双击直接报 `... was unexpected at this time.`（退出码 `255`）闪退。
- **硬性约束**：
  1. 统一 `chcp 65001 >nul`、`%~dp0` 相对路径、`CRLF`（`\r\n`）、无 UTF-8 BOM。
  2. 条件分支优先改用 `goto` 扁平标签；任何 `if (...)` 块内的 `echo` 严禁出现未转义的 `(` 或 `)`。
  3. 每次修改 `.bat` 后除字节检查外，必须做真实 `cmd.exe` 语法/启动验证。

## 规则 4：内存与性能报告必须统计完整进程树

- **曾犯错误**：早期理论估算把桌面壳预期说得过低；实测发现 Rust 宿主本身确实只有约 `33 MB`，但 `deepseek-free` 挂着 4K 贴图（压缩后 41.6 MB PNG + 15.7 MB `.moc3`）和 ~100 FPS 全速渲染时，其名下 7 个 `msedgewebview2.exe` 子进程工作集高达约 `1.44 GB`。
- **硬性约束**：
  1. 汇报 Tauri v2 内存时必须同时列出 `hajimi-pet-tauri.exe` 宿主 + 全部所属 `msedgewebview2.exe`（`browser` / `gpu-process` / `renderer` / `utility`）的总工作集与私有提交。
  2. 明确区分“安装包/壳体积优化”（`258 MB → 17.13 MB`，纯壳仅 `~1.9 MB`）与“模型贴图/渲染内存开销”，不混为一谈。

## 规则 5：并行隔离与隐私边界

- 严禁修改、覆盖或写入现役 `HajimiPet` 目录及其 `data/companion_memory.db`、`data/workspace_memory/`、`data/user_prefs.json`、`packs/personas/ayu.json`。
- `main.rs` 仅允许只读白名单提取视觉参数（皮肤、缩放、视线、置顶、字号锐度），严禁引用 `apiKey` / `customHeaders` 等敏感字段；阶段 1 改动仅保存于本目录 `data/stage1_prefs.json`。

## 规则 6：Windows Tauri v2 无边框透明窗与懒建窗铁律

- **禁用同步建窗**：所有调用 `WebviewWindowBuilder::build()` 的 `#[tauri::command]` 必须声明为 `pub async fn ... -> Result<(), String>`（`dock`/托盘入口须 `thread::spawn` 异步派发），否则会与 WebView2 主线程回调死锁，导致窗口卡在 `Visible=False` 与系统默认级联坐标 `(228,228)`。
- **禁用 `tao` 动态改窗口样式**：`tao 0.38.0` 在顶层无边框窗口上保留了 `WS_CAPTION | WS_SYSMENU`（`0x00C80000`），且每次调用 `set_ignore_cursor_events` / `set_always_on_top` 都会重新套用 `to_window_styles()`，导致 Windows DWM 在透明气泡/悬浮窗上画出蓝色原生标题栏和叉号。
  - **唯一允许做法**：建窗后立即调用 `win32_ops::strip_native_frame(&win)` 彻底剥离 `WS_CAPTION | WS_SYSMENU | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX`；运行时一律使用 `win32_ops::set_click_through` 与 `win32_ops::set_topmost`（仅改 `GWL_EXSTYLE` / `SetWindowPos`，永不碰 `GWL_STYLE`）。
- **懒加载首帧事件回放**：首次创建窗口时通过 `PageLoadEvent::Finished` + `emit_to_lazy` 队列回放首条数据，避免冷启动消息丢失。
