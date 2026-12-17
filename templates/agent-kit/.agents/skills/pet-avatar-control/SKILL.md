---
name: pet-avatar-control
description: Live2D 模型接入、参数扫描、表情/道具映射与实时控制技能。配合 scripts/avatar_mcp.py 使用。
---

# Live2D 形象接入与控制技能

1. 导入新模型前，先阅读项目内的 `docs/AVATAR_ONBOARDING_SPEC.md`。
2. 将下载好的 Live2D 模型文件夹放入 `packs/skins/<你的皮肤名>/`。
3. 通过 `hajimi_avatar` MCP 扫描模型的 `.model3.json`、表情列表、物理参数与口型参数，自动生成或微调 `skin.json` 和 `avatar_manifest.json`。
4. 如果想复现本项目作者同款的「大肥鱼」调教手感，可直接参考 `docs/presets/deepseek-free/` 中的预设 JSON 参数。
