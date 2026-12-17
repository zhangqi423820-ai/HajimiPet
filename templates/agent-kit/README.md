# 角色人格配套包（Agent + AGENTS.md + Rules + Skills）

本目录提供与桌宠「角色管理（Persona Studio）」四层架构完全对齐的标准模板，包含：

- `agents/pet-agent.example.md`：主 Agent 模板，可放到 `~/.gemini/config/agents/<角色名>.md`
- `AGENTS.hajimi.example.md` / `AGENTS.dafeiyu.example.md`：项目级 `AGENTS.md` 模板，放到你为桌宠绑定的项目根目录
- `.agents/rules/voice-note.md`：拟真语音条路由规则（含 `VOICE_ROUTE_START/END` 自动同步标记）
- `.agents/rules/selfie-photo.md`：本地 ComfyUI 静默自拍/生图规则
- `.agents/rules/avatar-control.md`：Live2D 形象表情与动作控制规则
- `.agents/skills/pet-voice-note/SKILL.md`：语音条发送技能
- `.agents/skills/pet-selfie-photo/SKILL.md`：本地 ComfyUI 生图与质检技能
- `.agents/skills/pet-avatar-control/SKILL.md`：Live2D 新模型接入与参数微调技能

以上均以标准模板角色（哈基米 / 大肥鱼）编写，建议直接在桌宠的「角色管理」里按自己的喜好改写成专属人设。
