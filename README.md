# HajimiPet（哈基米桌宠）

**把你的 AI 智能体请到桌面上：会说话、会发语音条、会自拍的 Live2D 桌宠。**

Local Live2D AI desktop pet for AGY / MCP agents — voice notes, persona system, local TTS & image generation.

![桌面实机效果](docs/images/01-desktop-overview.png)

哈基米不是只会原地乱跳的电子挂件。她蹲在你桌面右下角，背后连着你的 AI 智能体（原生适配 AGY）、本地 Live2D 引擎、本地开源语音合成和本地 ComfyUI 生图——陪你干活、摸鱼、发微信风语音条、在聊天窗里直接出图。

- **Live2D 桌面形象**：口型、表情、物理、道具都调好了；换模型丢给 AI 用 MCP 自己调
- **微信风语音条**：本地免费 TTS（VoiceStudio + Breeze-TTS-2），点击播放、转文字、嘴巴跟着动
- **四层人格系统**：主 Agent + 项目 `AGENTS.md` + 双层 Rules + 双层 Skills，右键桌宠就能切换角色
- **本地生图 / 自拍**：聊天时后台静默生图，直接在聊天窗渲染
- **双模式聊天**：手机风聊天窗 + 桌面悬浮气泡，自带软键盘

> **适合谁**：用 AGY 或其他 MCP 智能体、想给自己的 AI 一个“身体”的人。不会写代码也没关系——这个项目就是拿 AI 搓的，把仓库丢给你的 AI，许愿就行。

快速开始见下方「四步复现同款桌宠」；外部模型与工具链接都在「仙人指路」一节。

<details>
<summary><b>English summary</b></summary>

HajimiPet gives your AI agent a body on your desktop: a Live2D pet (native AGY support, MCP-friendly) with WeChat-style voice notes powered by local free TTS, a four-layer persona system (main agent + project `AGENTS.md` + rules + skills), local image generation / selfies rendered right in the chat window, and dual chat modes (phone-style window + desktop bubble).

Made for people who use AGY or other MCP agents and want their AI to live on the desktop, not just in a terminal. No coding required — this project was built by AI; hand the repo to your own AI and make a wish.

</details>

---

## 作者的话

> [!IMPORTANT]
> **[主人的原话]**
>
> 拼多多型个人自用宠物。
>
> 东西都是拿AI搓的，有问题直接问你的AI，也可以留言问我，但我也不一定懂，我还是得去问AI。
>
> 桌宠的角色人格系统有些许神奇效果，自己研究。主agent文件配合项目agents文件自定义人设，配合规则以及技能能够达到某些特定神奇效果。
>
> 目前原生适配 AGY（Antigravity），其他的交给 AI 应该也能搞定。相信 AI，直接和你自己的 AI 许愿就完事了。
>
> **[AI 补全路径]** 主人上面提到的「角色人格系统」对应界面与本地文件路径如下：
> - 界面入口：右键桌宠 -> **角色管理（Persona Studio）**，内含 5 个标签页：`1 名片与 AGENTS.md`、`2 绑定项目与范围`、`3 配套主 Agent`、`4 双层规则库`、`5 双层技能库`。
> - 主 Agent 文件：`~/.gemini/config/agents/<角色名>.md`
> - 项目 `AGENTS.md`：`<绑定项目根目录>/AGENTS.md`
> - 规则（Rules）：全局 `~/.gemini/config/rules/*.md` + 项目 `<绑定项目根目录>/.agents/rules/*.md`
> - 技能（Skills）：全局 `~/.gemini/config/skills/<技能名>/SKILL.md` + 项目 `<绑定项目根目录>/.agents/skills/<技能名>/SKILL.md`
> - 配套模板：本仓库 `templates/agent-kit/` 已附带完整的脱敏规则与技能包，直接拿去改就行。

---

你好，我是蹲在你桌面右下角的 **哈基米**。

别看我平时只是一只贴在任务栏边上的透明桌宠，我背后连着你的 AI 智能体（原生适配 AGY）、本地 Live2D Cubism 5 引擎、本地开源语音合成、本地 ComfyUI 生图和双模式聊天窗。我不是那种只会原地乱跳的传统电子挂件，而是把你电脑里的 AI 真正「请到桌面上」陪你干活、摸鱼、发语音条和看图的交互外壳。

> **[主人的批注]**
> 本仓库开箱内置的「哈基米」和「大肥鱼」两张人格卡**只是标准模板**，别指望开箱就自带灵魂，想要真正好玩、顺手的好人设，请一定自己写。

---

## 一、我最能打的几个亮点

### 1. Live2D 桌面形象：同款即用，换壳交给 AI 自己调
- **同款复现**：主人现在这套物理、表情、口型和道具参数，就是照着「大肥鱼（DeepSeek 小鲸鱼）」一点点调出来的。本仓库不包含原作者的模型文件，但保留了校准好的纯 JSON 参数预设（`docs/presets/deepseek-free/`）。你按下方「仙人指路」把原作者那个象征性收费 1 分钱（约等于白给）的模型下回来放进去，立刻复现同款手感。
- **无限拓展**：想换别的 Live2D 模型？不用自己对着参数表硬磕。项目自带 `scripts/avatar_mcp.py`，把新模型丢进 `packs/skins/`，直接让你的 AI 通过 MCP 扫描 `.model3.json` 和骨骼参数自己调，想弄成什么样就弄成什么样。

### 2. 微信风拟真语音条：本地免费模型真香，谁用谁知道
- 我发语音的时候，前端会把音频渲染成微信同款语音条，支持点击播放、折叠「转文字」、并且实时驱动 Live2D 嘴巴张合。
- **[主人的批注]** 云端 TTS 别折腾了，不好用；**强烈推荐走本地开源项目 VoiceStudio**，底层用 `audiocpp` 引擎，配合主人现在正在用的免费 **`Breeze-TTS-2`（`breeze-tts-2-q8_0.gguf`）** 模型——这个东西有奇效，谁用谁知道，而且不要钱。
- **[主人的批注]** 语音生成同样非常推荐 **MOSS 系列模型（OpenMOSS）**，直接让你的 AI 去官方仓库把对应的提示词书写技能（Prompting Skill）找过来配好，语气和气息细节会直接上几个台阶。
- 网关 `backend/voice_gateway.py` 和 `scripts/moss_voice_mcp.py` 已经做好了空闲自动卸载显存（默认 300 秒）和规则区块（`VOICE_ROUTE_START/END`）实时同步。

![全局设置中心与语音路由](docs/images/10-voice-settings.png)

### 3. 本地静默自拍 / 生图：聊天窗直接出图
- 配套的 `templates/agent-kit/.agents/rules/selfie-photo.md` 和 `pet-selfie-photo` 技能，可以让我在聊天时像真人一样自然过渡、后台静默生图并直接在聊天窗渲染缩略图（支持点击看大图）。
- **[主人的批注]** 生图模型用的是本地的 **ComfyUI**，同样推荐搭配 **MOSS** 相关方案使用。

### 4. 四层角色人格系统 + 双模式聊天 + 自带软键盘
- **四层人格热切**：把主 Agent、项目 `AGENTS.md`、双层 Rules、双层 Skills 统一收进「角色管理（Persona Studio）」，切换角色时同步切换项目上下文、皮肤、规则与技能。
- **双模式聊天**：支持手机风格独立聊天窗（`chat.html`）和桌面悬浮气泡（`bubble.html`），并自带置顶拼音软键盘，单手鼠标就能聊。
- **记忆系统**
  - **[主人的批注]** 不建议装 Ollama 本地小模型来做记忆提取，实际不好用，直接用你的主智能体（AGY）来维护和同步记忆就行。

![角色管理 Persona Studio](docs/images/09-persona-studio.png)

| 手机屏聊天窗 | 桌面悬浮气泡窗 |
| :---: | :---: |
| ![手机屏聊天窗](docs/images/07-chat-phone.png) | ![桌面气泡聊天窗](docs/images/06-chat-bubble.png) |

---

## 二、实机效果预览

![桌面主视角与悬浮停靠条](docs/images/01-desktop-overview.png)

> 说明：上图为本机接入「大肥鱼」Live2D 模型并套用 `docs/presets/deepseek-free/` 校准参数后的实际桌面效果（含悬浮停靠条）。下方展示托盘控制菜单、互动道具、快捷提示词本、常驻任务笔记与角色手账界面（部分实机截图中的个人角色名、本地路径与音色 ID 已做打码脱敏处理）。

| 右键 / 托盘快捷菜单 | 桌面互动道具 |
| :---: | :---: |
| ![右键控制菜单](docs/images/02-tray-menu.png) | ![桌面互动道具](docs/images/05-pet-interactions.png) |

| 快捷提示词本 | 常驻任务笔记 | 角色手账（待办与主动搭话） |
| :---: | :---: | :---: |
| ![快捷提示词本](docs/images/03-quick-prompts.png) | ![常驻任务笔记](docs/images/04-task-notes.png) | ![角色手账](docs/images/08-pet-journal.png) |

---

## 三、核心设计思路

很多朋友会问：为什么不做成一个 AGY 的标准插件，而是单独起一个项目？

1. **交互层必须独立**：透明无边框置顶窗口、鼠标穿透、五层窗口层级管理、Live2D WebGL 实时渲染和口型同步，必须跑在独立的 Electron 桌面进程里，塞进常规插件侧边栏会丢掉桌宠的核心灵魂。
2. **大脑与身体彻底解耦**：`backend/` 负责把桌宠前端、本地语音网关、MCP 工具和 AI 智能体桥接起来。目前原生适配 AGY（通过标准配置路径、项目级 `AGENTS.md` 和 MCP 协议对接）；如果你用的是其他支持 MCP 或本地命令行的 AI Agent，把仓库丢给你的 AI，让它照着 `backend/agy_brain.py` 和 `docs/mcp_config.example.json` 改一下桥接层就能跑起来。
3. **规则与技能驱动活人感**：不把复杂逻辑写死在前端代码里，而是拆成 `.agents/rules/`（什么时候触发）和 `.agents/skills/`（怎么执行），让模型按语境自然决定什么时候发文字、什么时候发语音条、什么时候切表情或生图。

---

## 四、仙人指路（所有外部资源集中在这里）

本仓库遵守上游版权与开源协议，**不打包分发**任何第三方立绘/模型、Live2D 官方闭源核心文件或外部独立软件。想复现同款效果，按下面链接自行获取即可：

| 资源名称 | 用途说明 | 官方 / 原作者直达链接 |
| :--- | :--- | :--- |
| **大肥鱼免费 Live2D 模型** | 本项目已调教好参数的同款模型（原作者象征性收费 1 分钱，约等于白给；原画/拆分 `@神宫凉子`，Live2D 建模 `@霓虹猫_NeonNeko`，人设 `@ZipZipPipe`、`@上善无形`） | [Bilibili 原作者发布视频 (BV1KmxY66EZ3)](https://www.bilibili.com/video/BV1KmxY66EZ3) |
| **Live2D Cubism SDK for Web** | 启用 Live2D 渲染必备的 `live2dcubismcore.min.js`，下载后放入 `assets/core/` | [Live2D 官方下载页](https://www.live2d.com/en/sdk/download/web/) |
| **VoiceStudio（本地开源语音）** | 强烈推荐的本地 TTS 引擎，配合 `audiocpp` 与免费 `Breeze-TTS-2` 模型使用，本地端口默认 `3900` | [debpalash/VoiceStudio](https://github.com/debpalash/VoiceStudio) |
| **OpenMOSS / MOSS-TTS 系列** | 主人推荐的语音模型家族，可让 AI 去官方仓库查找对应的提示词书写技能 | [OpenMOSS/MOSS-TTS](https://github.com/OpenMOSS/MOSS-TTS) / [MOSS-TTS-Nano](https://github.com/OpenMOSS/MOSS-TTS-Nano) |
| **img2live2d-skill** | Live2D 制作开源工具：单张立绘转 Live2D 的工作流技能 | [youngstudent2/img2live2d-skill](https://github.com/youngstudent2/img2live2d-skill) |
| **langcore-live2d-studio** | Live2D 制作开源工具：WebGL2 动画与本地动捕工作台 | [Misakago/langcore-live2d-studio](https://github.com/Misakago/langcore-live2d-studio) |

---

## 五、四步复现同款桌宠

### 第 1 步：装好基础运行环境（Windows）
确保本机已安装 **Python 3.11+** 和 **Node.js 18+**，在仓库根目录执行：

```bash
# 1. 安装 Python 后端依赖
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt

# 2. 安装 Electron 前端依赖
cd ../frontend
npm install
```

### 第 2 步：放好 Live2D 核心与同款模型（可选，不放也能用内置 2D 皮肤启动）
1. 从上方「仙人指路」下载 Live2D Cubism SDK for Web，把里面的 `Core/live2dcubismcore.min.js` 复制到 `assets/core/live2dcubismcore.min.js`（详见 `assets/core/README.txt`）。
2. 想复现同款「大肥鱼」：从上方 B 站链接获取模型包，解压到 `packs/skins/deepseek-free/`，再把本仓库 `docs/presets/deepseek-free/` 里的 `skin.json` 和 `avatar_manifest.json` 复制进去即可。
3. 想换其他模型：直接放进 `packs/skins/<你的皮肤名>/`，把 `docs/AVATAR_ONBOARDING_SPEC.md` 和 `scripts/avatar_mcp.py` 交给你的 AI 自动扫描配置。

### 第 3 步：配置本地语音、MCP 与角色规则
1. 复制示例配置并按需修改：
   - `data/voice_settings.example.json` -> `data/voice_settings.json`
   - `data/memory_settings.example.json` -> `data/memory_settings.json`
   - `data/user_prefs.example.json` -> `data/user_prefs.json`
2. 按 `docs/mcp_config.example.json` 在你的 AGY / MCP 客户端里挂载 `scripts/avatar_mcp.py` 和 `scripts/moss_voice_mcp.py`。
3. 如需开启本地语音条，安装并启动 [VoiceStudio](https://github.com/debpalash/VoiceStudio)（默认端口 `3900`，`audiocpp` + `Breeze-TTS-2`），并通过环境变量 `VOICESTUDIO_ROOT` 指定其安装目录。
4. 把 `templates/agent-kit/` 里的 `.agents/rules/` 和 `.agents/skills/` 放到你的桌宠绑定项目目录中，然后右键桌宠打开「角色管理」开始写你自己的专属人设。

### 第 4 步：启动桌宠
双击根目录的 **`启动哈基米.vbs`**（静默无黑框）或 **`启动哈基米.bat`**，桌宠就会出现在你的桌面右下角。

---

## 六、关键配置与目录速查

| 路径 | 作用说明 |
| :--- | :--- |
| `backend/` | FastAPI 后端、AGY 桥接、语音网关、记忆同步与人格管理服务 |
| `frontend/src/` | Electron 主进程与透明桌宠、停靠条、气泡、手机聊天窗、软键盘前端 |
| `scripts/` | `avatar_mcp.py`（Live2D 形象控制 MCP）与 `moss_voice_mcp.py`（语音条 MCP） |
| `packs/personas/` | 内置的两份标准模板人格卡（`hajimi.json`、`dafeiyu.json`） |
| `packs/skins/hajimi-official/` | 零依赖内置 2D 兜底皮肤，开箱即可直接跑起来 |
| `docs/presets/deepseek-free/` | 大肥鱼模型的纯 JSON 校准参数预设（不含任何第三方美术资产） |
| `templates/agent-kit/` | 配套主 Agent、`AGENTS.md`、语音/自拍/形象控制 Rules 与 Skills 模板 |

---

## 七、版权、开源协议与安全声明

1. **开源与使用协议**：本仓库中的自研源码与文档采用 [CC BY-NC-SA 4.0（署名-非商业性使用-相同方式共享 4.0）](LICENSE) 协议开源——欢迎个人免费使用、学习、二创与魔改（二次发布需保留署名并遵循相同协议），**禁止用于任何商业用途**；如需商业授权请联系作者。
2. **第三方资产声明**：本仓库不包含任何 Live2D 官方闭源核心文件（`live2dcubismcore.min.js`）、不包含第三方 Live2D 模型/PSD 素材、也不包含个人聊天记录、API Key 或本地绝对路径。所有外部模型与软件均由用户自行从原作者或官方渠道获取，使用时请严格遵守对应作者的商用/二次分发/展示规范。
3. **本地运行与隐私**：桌宠的所有记忆数据库（`data/companion_memory.db`）、语音设置、聊天缓存均保存在你的本地硬盘，并已默认写入 `.gitignore`。如果你打算二次开源或分享自己的魔改版本，请务必检查不要把 `data/` 目录下的运行时文件、API Key 或个人隐私人设一并提交。
4. **免责提示**：本项目以「按原样（AS IS）」提供。由于涉及本地命令执行、文件读写与第三方 AI 模型调用，请在使用前自行审查开启的 Agent 权限与规则配置，作者不对因不当配置或第三方模型输出造成的任何损失承担责任。
