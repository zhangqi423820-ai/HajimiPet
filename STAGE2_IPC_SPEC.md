# HajimiPet-Tauri 阶段 2 IPC 迁移与对齐规范

本文档基于对现役 Electron 前端（`preload.js`、`main.js` 及全部 16 个 HTML 窗口与 `renderer.js`）和当前 Tauri v2 阶段 1 实现（`src-tauri/src/main.rs`、`ui/frontend/src/tauri-shim.js`）的只读全量审计生成。

> 安全边界：本次审计未读取或输出任何敏感配置与记忆数据文件（`user_prefs.json`、`ayu.json`、`companion_memory.db`、`workspace_memory/`、`apiKey`、`customHeaders`）。

---

## 1. 全量审计总览

- **Electron `window.hajimiAPI` 暴露成员总数**：**141 个**
  - `ipcRenderer.send`（单向命令）：**85 个**（`main.js` 中 `ipcMain.on` 唯一通道 84 个，外加 `submit-screenshot-region` 由 `ipcMain.once` 监听）
  - `ipcRenderer.invoke`（请求/响应）：**14 个**（与 `main.js` 中 `ipcMain.handle` 14 个完全对齐）
  - `ipcRenderer.on`（主进程推事件）：**41 个**（与 `main.js` 中 `webContents.send` 41 个完全对齐）
  - `webUtils`（本地文件拖入路径解析）：**1 个**（`getPathForFile`）
- **双向同名通道（既 `send` 又 `on`）**：12 条（`toggle-model-expression`、`reset-model-expressions`、`soft-keyboard-action`、`voice-speak-text`、`voice-play-url`、`voice-stop-speaking`、`voice-playback-state`、`voice-settings-changed`、`pet-life-signal`、`chat-stream-event`、`memory-recorded`、`journal-alert`）。
- **HTML 窗口总数**：**16 个**（完整参数与 Z 序见 [ui_sync_manifest.json](file:///D:/ai/AGY/projects/HajimiPet-Tauri/ui_sync_manifest.json)）。注：`preload.js` 注释仍写“12 个窗口”，已过时。
- **迁移分组汇总（合计 = 141）**：
  - 1A. 阶段 1 已完整闭环（Rust + Shim 双向连通）：**16 个**（11 命令 + 5 事件）
  - 1B. 阶段 1 仅在 `tauri-shim.js` 挂监听（待阶段 2 补 Rust 发射端）：**15 个**（全为事件）
  - 2. 阶段 2 直接映射为 Rust 命令 / Tauri 事件：**101 个**
  - 3. Electron 独占 API（需 Rust 原生能力或 Tauri 插件替代）：**9 个**

### 阶段 1 内部新增命令/事件（不属于 `hajimiAPI`）

- Rust 命令：`log_frontend_metric`、`stage1_noop_log`（共 13 个注册命令 = 11 业务 + 2 诊断）
- Rust 内部事件：`stage1-toast`、`win32-cursor`、`win32-cursor-leave`（共 8 个 `emit_to` 事件 = 5 业务 + 3 内部）

---

## 2. 硬性架构约束（继承 `ENGINEERING_RULES.md` 规则 1）

阶段 2 迁入 `bubble`、`bg-tasks`、`chat`、`soft-keyboard`、`menu` 等透明/穿透浮窗时，必须严守**单一状态源**：

1. **窗口进出判定唯一归属 Rust**：仅由 `spawn_cursor_bridge`（Win32 `GetCursorPos` + `GetWindowRect`）独占维护各可穿透窗口的进出状态（如 `last_in_main`、`last_in_dock`，阶段 2 按需扩展 `last_in_bubble`、`last_in_bg_tasks`），仅在物理光标真正跨出窗口边界时派发一次 `win32-cursor-leave`。
2. **拦截全部原生虚假 `mouseleave`**：`tauri-shim.js` 在捕获阶段继续拦截 `e.isTrusted === true` 且目标为 `window` / `document` / `documentElement` 的原生 `mouseleave`，禁止 `tao` 切换 `WS_EX_TRANSPARENT` 引发的风暴进入前端。
3. **全链路只保留唯一一套防抖**：仅保留 `renderer.js` 既有的 `90 ms` 恢复穿透防抖；禁止在 `tauri-shim.js` 叠加第二套定时器，禁止在 Rust 侧静默丢弃 `set_ignore_mouse` / `set_*_interactive` 请求。
4. **合成光标转发条件**：仅在目标窗口处于穿透态（`ignore_mouse == true`）且光标在窗口矩形内时转发 `win32-cursor`，并保留 `e.isTrusted` 与节流保护避免与真实 WebView2 指针事件双发。
5. **Z 序硬约束**：`enforce_z_order` 必须以统一有序切片执行，保证 `main (10) < bg-tasks (20) < bubble (30) < dock (40) < chat (60) < soft-keyboard (70) < menu (80) < screenshot (100)`，跳过未创建或隐藏的窗口，彻底杜绝 `main` 遮挡 `bubble` / `bg-tasks` 或 `chat` 压住右键菜单/软键盘。（注：阶段 1 过渡示例曾写 `menu < chat`，阶段 2 必须按本规范恢复 `chat < soft-keyboard < menu`。）
6. **全局 Comic Tooltip 引擎**：`preload.js` 尾部的 `#hajimi-comic-tooltip` 已在阶段 1 合入 `tauri-shim.js`，阶段 2 所有 16 个窗口只需统一加载 `tauri-shim.js` 即可自动接管原生 `title`。

---

## 3. 分组 1A：阶段 1 已完整闭环（16 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | Rust 实现 / 事件 |
| --- | --- | --- | --- | --- |
| invoke | `getInitialState` | `get-initial-state` | index(renderer), chat, input-settings, prompts, soft-keyboard | `get_initial_state` |
| send | `setIgnoreMouse` | `set-ignore-mouse` | index(renderer) | `set_ignore_mouse`（禁止静默丢弃） |
| send | `setDockInteractive` | `dock-interactive` | dock | `set_dock_interactive` |
| send | `dragStart` | `drag-start` | index(renderer) | `drag_start` |
| send | `dragMove` | `drag-move` | index(renderer) | `drag_move` |
| send | `dragEnd` | `drag-end` | index(renderer) | `drag_end` |
| send | `syncActionDock` | `sync-action-dock` | index(renderer) | `sync_action_dock` |
| send | `dockHoverState` | `dock-hover-state` | dock | `dock_hover_state` |
| send | `dockTriggerAction` | `dock-trigger-action` | dock | `dock_trigger_action`（阶段 1 仅 toast，阶段 2 接真实窗口切换） |
| send | `setTouchProp` | `set-touch-prop` | dock | `set_touch_prop` |
| send | `syncSkins` | `sync-skins` | index(renderer) | `sync_skins`（阶段 2 补充缓存列表并推给 `tray-menu` / `studio`） |
| event | `onSettingsUpdated` | `settings-updated` | 14 个窗口（除 image-viewer、screenshot-overlay） | `emit_to(..., "settings-updated")`（阶段 2 改为全可见窗口广播） |
| event | `onActionDockState` | `action-dock-state` | dock | `emit_to("dock", "action-dock-state")` |
| event | `onTouchPropChanged` | `touch-prop-changed` | dock, index(renderer) | `emit_to("main"|"dock", "touch-prop-changed")` |
| event | `onDockVisibilityChanged` | `dock-visibility-changed` | index(renderer) | `emit_to("main", "dock-visibility-changed")` |
| event | `onDockHoverChanged` | `dock-hover-changed` | index(renderer) | `emit_to("main", "dock-hover-changed")` |

---

## 4. 分组 1B：阶段 1 已在 `tauri-shim.js` 挂监听，待阶段 2 补 Rust 发射端（15 个）

全部为 `event`，`tauri-shim.js` 已绑定 `listen(...)`：

| `hajimiAPI` 事件 | 原 IPC 通道 | 监听窗口 | 阶段 2 触发源 |
| --- | --- | --- | --- |
| `onModeChanged` | `mode-changed` | index(renderer) | 模式切换命令（当前前端未主动调 `switchMode`，保留兜底） |
| `onSkinChanged` | `skin-changed` | index(renderer) | `request_switch_skin` / `import_skin_pack` |
| `onSkinsReloaded` | `skins-reloaded` | index(renderer) | 皮肤导入/重载完成时（注意 shim 需拆包 `{ skins, activeSkinId }`） |
| `onWindowBlurred` | `window-blurred` | index(renderer) | 主窗失焦回调（`WindowEvent::Focused(false)`） |
| `onIncomingChatSend` | `incoming-chat-send` | index(renderer) | `send_chat_message` 转发至主窗 WS 客户端 |
| `onChatWindowState` | `chat-window-state` | index(renderer) | `toggle_chat_window` 开关时 |
| `onPromptsWindowState` | `prompts-window-state` | index(renderer) | `toggle_prompts_window` 开关时 |
| `onBubbleVisibility` | `bubble-visibility` | index(renderer) | `show_bubble` / `close_bubble` 显隐变化时 |
| `onToggleModelExpression` | `toggle-model-expression` | index(renderer) | `toggle_model_expression` 转发 |
| `onResetModelExpressions` | `reset-model-expressions` | index(renderer) | `reset_model_expressions` 转发 |
| `onLifeSignal` | `pet-life-signal` | index(renderer) | `pet_life_signal` 与 `request_new_session` |
| `onVoiceSpeak` | `voice-speak-text` | index(renderer) | `voice_speak_text` 转发（当前前端无调用方，保留兼容） |
| `onVoicePlayUrl` | `voice-play-url` | index(renderer) | `voice_play_url` 转发 |
| `onVoiceStop` | `voice-stop-speaking` | index(renderer) | `voice_stop_speaking` 转发 |
| `onVoiceSettingsChanged` | `voice-settings-changed` | index(renderer) | `voice_settings_changed` 转发 |

---

## 5. 分组 2：阶段 2 直接映射为 Rust 命令 / Tauri 事件（101 个）

> 命名约定：Electron kebab-case IPC 通道直接映射为 Rust snake_case 命令名或同名 Tauri 事件。所有 `tauri-shim.js` 中现有 stub（16 个中的 15 个，除 `openAgyWindow` 走本地 HTTP）在此组全部转正。

### 5.1 角色、偏好、缩放与系统控制（17 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `reportCharRect` | `report-char-rect` | index(renderer) | 写入共享状态供 `bubble` / `bg-tasks` 锚定定位 |
| send | `openContextMenu` | `open-context-menu` | index(renderer) | 定位并弹出 `menu`（`tray-menu.html`），推送 `tray-menu-state` |
| send | `closeTrayMenu` | `close-tray-menu` | index(renderer), tray-menu | 隐藏 `menu` 窗 |
| send | `switchMode` | `request-switch-mode` | unused（全仓零调用） | 保留空实现或可选迁移，不阻塞阶段 2 |
| send | `switchSkin` | `request-switch-skin` | studio, tray-menu | 更新 `prefs.skinId`、落盘并广播 `skin-changed` / `settings-updated` |
| send | `previewScale` | `request-preview-scale` | input-settings, tray-menu | 临时缩放主窗画布（不写盘） |
| send | `setScale` | `request-set-scale` | input-settings, tray-menu | 复用阶段 1 `apply_scale`（底部居中锚定 + 落盘） |
| send | `setGazeMode` | `request-set-gaze-mode` | input-settings, tray-menu | 复用托盘菜单偏好更新逻辑 + 广播 |
| send | `setIdleExprMode` | `request-set-idle-expr-mode` | input-settings, tray-menu | 更新 `prefs.idleExprMode` + 落盘 + 广播 |
| send | `setTouchNotifyAI` | `request-set-touch-notify-ai` | input-settings, tray-menu | 更新 `prefs.touchNotifyAI` + 落盘 + 广播 |
| send | `setVoiceDockIcon` | `request-set-voice-dock-icon` | input-settings | 更新 `prefs.showVoiceDockIcon` 并刷新 `dock` |
| send | `setTouchComboGapMs` | `request-set-touch-combo-gap` | input-settings, tray-menu | 更新 `prefs.touchComboGapMs` + 落盘 + 广播 |
| send | `setAlwaysOnTop` | `request-set-always-on-top` | input-settings, tray-menu | 切换全部叠加窗置顶并执行 `enforce_z_order` |
| send | `setFont` | `request-set-font` | tray-menu | 更新 `prefs.font` + 落盘 + 广播 |
| send | `resetPosition` | `request-reset-position` | tray-menu | 复用阶段 1 右下角复位逻辑 |
| send | `quitApp` | `request-quit` | tray-menu | 调用 `app.exit(0)` |
| event | `onTrayMenuState` | `tray-menu-state` | tray-menu | 打开右键菜单时推皮肤、表达式与大脑状态 |

### 5.2 模型表情（3 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `syncModelExpressions` | `sync-model-expressions` | index(renderer) | 缓存表情清单供 `tray-menu-state` |
| send | `toggleModelExpression` | `toggle-model-expression` | tray-menu | `emit_to("main", "toggle-model-expression", idx)` |
| send | `resetModelExpressions` | `reset-model-expressions` | tray-menu | `emit_to("main", "reset-model-expressions")` |

### 5.3 大脑会话、通信与后端代理（8 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `setBrainConfig` | `request-set-brain` | chat, tray-menu | 转发 `127.0.0.1:8765` 并同步 `prefs.brain`（不读写密钥） |
| invoke | `newBrainSession` | `request-new-session` | tray-menu | Rust `POST http://127.0.0.1:8765/api/brain/new-session` + 推 `pet-life-signal` + 弹气泡 |
| invoke | `openAgyWindow` | `request-open-agy` | bubble, chat, monitor, index(renderer) | Rust `POST http://127.0.0.1:8765/api/brain/open-agy` |
| send | `sendLifeSignal` | `pet-life-signal` | chat | 转发 `emit_to("main", "pet-life-signal", signal)` |
| send | `forwardChatStream` | `chat-stream-event` | index(renderer) | 转发 `emit_to("chat", "chat-stream-event", payload)` |
| event | `onChatStreamEvent` | `chat-stream-event` | chat | 接收流式回复事件 |
| send | `reportWsStatus` | `report-ws-status` | index(renderer) | 缓存并转发 `ws-status` 给 `chat` |
| event | `onWsStatus` | `ws-status` | chat | 接收 WebSocket 在线状态 |

### 5.4 聊天窗与软键盘（17 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `toggleChatWindow` | `toggle-chat-window` | index(renderer), tray-menu | 懒创建/显隐 `chat`，按 `enforce_z_order` 置顶并推 `chat-window-state` |
| send | `closeChatWindow` | `close-chat-window` | chat, index(renderer) | 隐藏 `chat` 与联动 `soft-keyboard` |
| send | `notifyChatReady` | `chat-ui-ready` | chat | 标记就绪并触发 `focus-chat-input` |
| event | `onFocusChatInput` | `focus-chat-input` | chat | 聚焦输入框 |
| send | `setChatDrawer` | `set-chat-drawer` | chat | 动态调整 `chat` 高度（+284px） |
| send | `setChatMode` | `set-chat-mode` | chat | 切换普通 / phone 模式（高 500px） |
| send | `setChatExtraHeight` | `set-chat-extra-height` | chat | 动态叠加附件/预览额外高度 |
| send | `sendChatMessage` | `send-chat-message` | chat | 转发 `incoming-chat-send` 给 `main` |
| send | `setInputHubPrefs` | `set-input-hub-prefs` | chat, input-settings | 合并更新 `prefs.inputHub` + 广播 |
| send | `toggleSoftKeyboard` | `toggle-soft-keyboard` | chat | 显隐 `soft-keyboard`（`focusable: false`，必须在 `chat` 之上） |
| send | `closeSoftKeyboard` | `close-soft-keyboard` | soft-keyboard | 隐藏 `soft-keyboard` |
| send | `sendSoftKeyboardAction` | `soft-keyboard-action` | soft-keyboard | 转发至 `chat` |
| event | `onSoftKeyboardAction` | `soft-keyboard-action` | chat | 执行按键/短语动作 |
| event | `onSoftKeyboardState` | `soft-keyboard-state` | chat | 同步软键盘开关态 |
| send | `softKeyboardDragStart` | `soft-keyboard-drag-start` | soft-keyboard | 复用 Win32 `GetCursorPos` + `SetWindowPos` 拖动 |
| send | `softKeyboardDragMove` | `soft-keyboard-drag-move` | soft-keyboard | 同上 |
| send | `softKeyboardDragEnd` | `soft-keyboard-drag-end` | soft-keyboard | 清除拖动锚点并校验 Z 序 |

### 5.5 气泡、后台任务浮窗、图片查看器与截图遮罩桥（15 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `showBubble` | `show-bubble` | chat, monitor, index(renderer) | 懒创建/定位 `bubble`（严格在 `main` 之上），推 `bubble-update` 与 `bubble-visibility` |
| send | `closeBubble` | `close-bubble` | bubble | 隐藏 `bubble` 并复位穿透 |
| send | `setBubbleHover` | `bubble-hover` | bubble | 悬停期间暂停自动关闭计时器 |
| send | `setBubbleInteractive` | `bubble-interactive` | bubble | 动态切换 `set_ignore_cursor_events(!interactive)`，遵循规则 1 |
| event | `onBubbleUpdate` | `bubble-update` | bubble | 更新气泡文本与操作项 |
| event | `onBubbleDock` | `bubble-dock` | bubble | 更新气泡锚定方向 |
| send | `updateBackgroundTasks` | `update-background-tasks` | index(renderer) | 更新并显隐 `bg-tasks`（严格在 `main` 之上） |
| event | `onBackgroundTasksUpdate` | `background-tasks-update` | bg-tasks | 推送任务列表与停靠边 |
| send | `setBgTasksInteractive` | `bg-tasks-interactive` | bg-tasks | 动态切换 `set_ignore_cursor_events(!interactive)`，遵循规则 1 |
| send | `activateBackgroundTask` | `activate-background-task` | bg-tasks, bubble | 聚焦/打开对应任务视图或 `monitor` |
| send | `openImageViewer` | `open-image-viewer` | bubble, chat | 懒创建 `image-viewer` 并推 `image-viewer-data` |
| send | `closeImageViewer` | `close-image-viewer` | image-viewer | 隐藏/关闭 `image-viewer` |
| event | `onImageViewerData` | `image-viewer-data` | image-viewer | 推送图片数组与当前下标 |
| send | `submitScreenshotRegion` | `submit-screenshot-region` | screenshot-overlay | 回传选区/取消给 `start_region_screenshot` 的 oneshot 通道（替换 Electron `ipcMain.once`） |
| event | `onScreenshotInit` | `screenshot-init` | screenshot-overlay | 下发截屏图与窗口矩形嗅探结果 |

### 5.6 工作台懒加载窗口群（34 个）

全部 7 个工作台窗口均采用**按需懒创建**（关闭时隐藏或销毁回收 WebView2 内存，见基准报告）：

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `toggleMonitorWindow` | `toggle-monitor-window` | bg-tasks, chat, input-settings, tray-menu | 开关 `monitor`（支持 `initialTab`） |
| send | `closeMonitorWindow` | `close-monitor-window` | monitor | 隐藏/销毁 `monitor` |
| send | `setMonitorPinned` | `set-monitor-pinned` | monitor | 切换置顶并持久化 |
| send | `setMonitorPrefs` | `set-monitor-prefs` | monitor | 更新 `prefs.monitor` |
| event | `onMonitorState` | `monitor-state` | monitor | 推送状态与初始页签 |
| send | `togglePromptsWindow` | `toggle-prompts-window` | index(renderer), tray-menu | 开关 `prompts` 并同步 `prompts-window-state` |
| send | `closePromptsWindow` | `close-prompts-window` | prompts | 隐藏/销毁 `prompts` |
| send | `setPromptsPinned` | `set-prompts-pinned` | prompts | 切换置顶并持久化 |
| invoke | `getQuickPrompts` | `get-quick-prompts` | prompts | 读写隔离目录 `data/quick_prompts.json` |
| invoke | `saveQuickPrompts` | `save-quick-prompts` | prompts | 原子写入（`.tmp` -> rename） |
| event | `onPromptsState` | `prompts-state` | prompts | 推送状态 |
| send | `toggleStudioWindow` | `toggle-studio-window` | chat, input-settings, tray-menu | 开关 `studio`（可缩放并记忆宽高位置） |
| send | `closeStudioWindow` | `close-studio-window` | studio | 隐藏/销毁 `studio` |
| send | `setStudioPinned` | `set-studio-pinned` | studio | 切换置顶并持久化 |
| event | `onStudioState` | `studio-state` | studio | 推送状态 |
| send | `toggleMemoryWindow` | `toggle-memory-window` | input-settings, tray-menu | 开关 `memory` |
| send | `closeMemoryWindow` | `close-memory-window` | memory | 隐藏/销毁 `memory` |
| send | `setMemoryPinned` | `set-memory-pinned` | unused（见第 7 节 Bug） | 切换置顶并持久化；`tauri-shim.js` 可兼容别名 `setMemoryPin` |
| event | `onMemoryState` | `memory-state` | memory | 推送状态 |
| send | `notifyMemoryRecorded` | `memory-recorded` | index(renderer) | 广播给 `bubble` 与 `memory` |
| event | `onMemoryRecorded` | `memory-recorded` | bubble, memory | 接收新记忆提示 |
| send | `toggleTasksWindow` | `toggle-tasks-window` | tray-menu | 开关 `tasks` |
| send | `closeTasksWindow` | `close-tasks-window` | tasks | 隐藏/销毁 `tasks` |
| send | `setTasksPinned` | `set-tasks-pinned` | tasks | 切换置顶并持久化 |
| event | `onTasksState` | `tasks-state` | tasks | 推送状态 |
| send | `toggleJournalWindow` | `toggle-journal-window` | input-settings, index(renderer), tray-menu | 开关 `journal`（支持 `initialTab`） |
| send | `closeJournalWindow` | `close-journal-window` | journal | 隐藏/销毁 `journal` |
| send | `setJournalPinned` | `set-journal-pinned` | journal | 切换置顶并持久化 |
| event | `onJournalState` | `journal-state` | journal | 推送状态与初始页签 |
| send | `notifyJournalAlert` | `journal-alert` | index(renderer) | 广播给 `input-settings` 与 `journal` |
| event | `onJournalAlert` | `journal-alert` | input-settings, journal | 接收手账提醒 |
| send | `toggleInputSettingsWindow` | `toggle-input-settings-window` | chat, tray-menu | 开关 `input-settings`（支持 `initialTab`） |
| event | `onInputSettingsTab` | `input-settings-tab` | input-settings | 切换目标页签 |
| send | `closeInputSettingsWindow` | `close-input-settings-window` | input-settings | 隐藏/销毁 `input-settings` |

### 5.7 语音广播与 URL 字体（7 个）

| 类型 | `hajimiAPI` 成员 | 原 IPC 通道 | 调用窗口 | 迁移说明 |
| --- | --- | --- | --- | --- |
| send | `speakText` | `voice-speak-text` | unused（全仓零调用） | 转发 `emit_to("main", "voice-speak-text", payload)`，保留兼容 |
| send | `playVoiceUrl` | `voice-play-url` | bubble, chat, input-settings | 转发 `emit_to("main", "voice-play-url", payload)` |
| send | `stopSpeaking` | `voice-stop-speaking` | bubble, input-settings | 转发 `emit_to("main", "voice-stop-speaking")` |
| send | `notifyVoicePlaybackState` | `voice-playback-state` | index(renderer) | 广播给 `bubble` 与 `chat` |
| event | `onVoicePlaybackState` | `voice-playback-state` | bubble, chat | 同步播放动画与按钮态 |
| send | `notifyVoiceSettingsChanged` | `voice-settings-changed` | input-settings | 转发 `emit_to("main", "voice-settings-changed")` |
| invoke | `saveUrlFont` | `save-url-font` | tray-menu | 解析 `@import` / URL 校验并写入 `prefs.font.savedFonts` |

> 分组 2 校验：17（5.1）+ 3（5.2）+ 8（5.3）+ 17（5.4）+ 15（5.5）+ 34（5.6）+ 7（5.7）= **101 个**，与审计脚本完全一致。

---

## 6. 分组 3：Electron 独占 API（9 个 `hajimiAPI` 成员 + 4 项主进程能力）

### 6.1 涉及 `hajimiAPI` 的 9 个成员

| 类型 | `hajimiAPI` 成员 | 原 Electron API | 调用窗口 | Tauri v2 / Rust 替代方案 |
| --- | --- | --- | --- | --- |
| invoke | `startRegionScreenshot` | `desktopCapturer.getSources`（降级路径）+ 后端 Win32 GDI | chat | 主路径直走 Win32 DXGI Desktop Duplication / GDI `BitBlt`（`windows-sys`）；无需 Chromium `desktopCapturer`；返回区图经 `oneshot` 接收 `submit-screenshot-region` |
| invoke | `copyToClipboard` | `clipboard.writeText` | chat, prompts | `arboard` crate（或 `tauri-plugin-clipboard-manager`） |
| invoke | `readFromClipboard` | `clipboard.readText` / `clipboard.readImage` | chat | `arboard` 读取文本与位图，无文本时编码 PNG DataURL 返回 |
| invoke | `exportBackupFile` | `dialog.showSaveDialog` | studio | `tauri-plugin-dialog` 保存对话框 + `std::fs::write` |
| invoke | `pickLocalFiles` | `dialog.showOpenDialog`（多选） | chat | `tauri-plugin-dialog` 多选文件 |
| invoke | `pickLocalFont` | `dialog.showOpenDialog`（`ttf/otf/woff/woff2`） | tray-menu | `tauri-plugin-dialog` 选文件后拷入 `data/fonts` 并注册字体 |
| invoke | `importSkinPack` | `dialog.showOpenDialog`（`.zip`） | tray-menu | `tauri-plugin-dialog` 选包后交后端/本地解压校验并触发 `skins-reloaded` |
| invoke | `openLogsFolder` | `shell.openPath` | monitor | `tauri-plugin-opener` 或 `explorer.exe <logs_dir>`（仅限受控日志目录） |
| webUtils | `getPathForFile` | `webUtils.getPathForFile` | chat (`chat.html:4814`) | 改接 Tauri 窗口原生 `drag-drop` 事件（`tauri://drag-drop`）拿到真实绝对路径数组，`tauri-shim.js` 将路径映射回 `chat.html` 拖入流程 |

### 6.2 仅位于 `main.js` 的 Electron 主进程独占能力

| 原 Electron API | 用途 | Tauri v2 状态 / 替代方案 |
| --- | --- | --- |
| `app.requestSingleInstanceLock` | 防重复启动双分身 | **阶段 1 已完成**（`tauri-plugin-single-instance`） |
| `session.defaultSession.webRequest.onBeforeRequest` | 拦截外部 CDN 样式/脚本防白屏（放行 `127.0.0.1` / `localhost` 与用户已保存 URL 字体） | **CSP + 自定义协议替代**：`tauri.conf.json` 已配严格 `csp`（阶段 2 如需动态放行用户 URL 字体，改用本地自定义协议代理或动态缓存到本地 `data/fonts/`） |
| `globalShortcut.register("Alt+Q")` | 全局硬入口直达聊天窗 | 阶段 2 引入 `tauri-plugin-global-shortcut`（退出时自动注销） |
| `Tray` / `screen` / `nativeImage` | 系统托盘、多屏工作区计算、托盘图标 | `Tray` 与主屏信息阶段 1 已实现（`tauri::tray`）；多屏矩形与 DPI 计算在阶段 2 扩展 `available_monitors()` / Win32 `MonitorFromPoint` |

---

## 7. 审计顺带发现的现役源码问题（供阶段 2 顺手修复）

1. **命名不匹配 Bug**：`memory.html:2657` 调用了 `window.hajimiAPI.setMemoryPin(isPinned)`，但 `preload.js` 暴露的是 `setMemoryPinned`。阶段 2 可在不改现役 Electron 的前提下，由 `tauri-shim.js` 同时兼容导出 `setMemoryPinned` 与别名 `setMemoryPin`（均指向 `set_memory_pinned`）。
2. **全仓零调用成员（3 个）**：`switchMode`、`setMemoryPinned`（因上述拼写错误未命中）、`speakText`。迁移时保留最小兼容接口即可，不必优先投入。
3. **过期注释**：`preload.js:160` 注释写“全项目 12 个窗口”，实际 `frontend/src/` 下共有 **16 个** HTML 窗口。
4. **Z 序现役隐患对齐**：Electron 中 `mainWindow` 在某些路径下未统一调用 `enforceOverlayZOrder`，会导致 `main` 覆盖 `bubble` / `bg-tasks`；阶段 2 一律收口到 Rust `enforce_z_order` 统一有序切片，并在 `ui_sync_manifest.json` 中固定 `zOrderRank`。
