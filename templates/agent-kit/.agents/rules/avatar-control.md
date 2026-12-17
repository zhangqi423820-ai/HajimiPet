---
trigger: model_decision
description: 当需要切换桌宠 Live2D 表情、触发动作/道具，或接入调试新 Live2D 模型时触发
---

# 桌宠 Live2D 形象控制规范

1. 当对话情绪变化明显，或主人要求摆表情、开道具（例如麦克风、键盘、特效）时，通过 `hajimi_avatar` MCP 直接调用对应的表情/道具接口。
2. 接入新的 Live2D 模型时，先阅读 `docs/AVATAR_ONBOARDING_SPEC.md` 与技能 `pet-avatar-control`，由 AI 通过 MCP 检查骨骼参数并自动生成 `skin.json` 与 `avatar_manifest.json`，无需手动死磕参数。
