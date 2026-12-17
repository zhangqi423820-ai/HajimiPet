# HajimiPet 立绘模型自接入规范（Avatar Self-Onboarding Spec）

本文档面向开源社区用户与 AI 助手，说明如何让任意 Live2D / VTube Studio 皮套 / BongoCat 模型以**模型为基准（Model-First）**快速接入 HajimiPet，并生成标准能力清单 `avatar_manifest.json`。

## 1. 三类统一驱动接口（Plugin Driver Architecture）

HajimiPet 前端在 `frontend/src/avatar-profile.js` 中把不同来源的模型统一抽象为三类驱动，对外暴露同一套接口：

| 驱动类型 (`driver_type`) | 识别特征 | 适用模型 | 核心能力 |
|---|---|---|---|
| `vts_avatar` | 皮肤目录包含 `*.vtube.json` | VTube Studio 皮套（如 `DeepSeek·大肥鱼`） | 完整 VTS 参数映射、配对进退动作、独立 `Exp3/*.exp3.json` 表情、视线方向归一化、脸红参数自动反查 |
| `live2d_standard` | 包含 `*.model3.json` 且无 `.vtube.json`、非 BongoCat | 官方/通用 Cubism 3/4/5 模型（如 Hiyori、Wanko） | 标准 `ParamAngleX/Y/Z`、`ParamEyeBallX/Y`、`ParamMouthOpenY`、`ParamCheek`、标准动作组与表情 |
| `bongocat` | 包含 `left-keys/` 或 `CatParamLeftHandDown` / `ParamMouseX` | BongoCat 键鼠联动桌宠 | 键盘按键与鼠标轨迹同步、基础表情与待机律动 |

## 2. AI 自接入标准流程（AI-Native Self-Onboarding SOP）

当开源用户把自己的模型文件夹放进 `packs/skins/<your-skin-id>/`（或通过 ZIP 一键导入）后，AI 助手只需按以下 3 步完成自适配：

1. **执行资产自省（Asset Introspection）**
   调用 MCP 工具 `avatar_onboard_skin(skin_id="<your-skin-id>")`（或 HTTP `POST /api/avatar/onboard-skin`）。
   系统会自动扫描：
   - `.model3.json`（动作组与基础引用）
   - `.cdi3.json`（全部真实参数 ID/中文名、全部可触碰 Mesh 部位）
   - `.vtube.json`（输入输出映射区间、热键配对进退动作、平滑度）
   - `*.exp3.json`（受控参数清单，并自动过滤与配对 `.motion3.json` 冲突的静态开关表情）
   - `*.motion3.json`（进退配对关系与 `StopsOnLastFrame` 状态）
2. **读取能力清单（Capability Manifest）**
   调用 `avatar_get_capabilities(skin_id="<your-skin-id>")`，获取生成的 `avatar_manifest.json`。
   检查 `quirks` 与 `diagnostics` 字段：
   - `blush_param`：是否自动找到了脸红参数（如 `ParamCheek` 或大肥鱼的 `key7`）
   - `eye_ball_x_inverted`：VTS 眼球 X 轴是否反向（前端会自动翻转修正）
   - `mouth_smile_conflict_targets`：是否检测到嘴角与眼笑共用 `MouthSmile` 导致互相覆盖（前端会自动解耦）
   - `filtered_conflict_expressions`：被自动屏蔽的冲突静态开关表情
3. **端到端验证（Self-Check）**
   调用 `avatar_trigger(expression="...", action="...")` 实测 1 个表情和 1 个配对动作，随后调用 `avatar_reset()` 确认模型平滑归位。

## 3. 双轨运行机制

- **日常聊天轨（零延迟）**：模型在回复文本中直接输出内联标签 `[mood:开心][act:举手]`，前端根据进度队列实时调度，不增加任何工具调用延迟。
- **能力查询与调试轨（MCP）**：通过 `scripts/avatar_mcp.py` 暴露 `avatar_get_capabilities`、`avatar_trigger`、`avatar_reset`、`avatar_onboard_skin` 四个标准工具，供 AI 随时自查当前皮肤真实能力或接入新皮肤。

## 4. `avatar_manifest.json` 核心结构示例

```json
{
  "schema_version": "1.0.0",
  "skin_id": "deepseek-free",
  "driver_type": "vts_avatar",
  "capabilities": {
    "expressions": ["脸红", "爱心眼", "黑脸"],
    "actions": [
      {
        "id": "竖手指",
        "aliases": ["竖手指", "竖食指", "指人"],
        "type": "paired_motion",
        "enter": { "name": "竖手指打开", "stops_on_last_frame": true },
        "exit": { "name": "竖手指关闭", "stops_on_last_frame": false }
      }
    ],
    "props": ["hand", "feather", "wand", "whip"]
  },
  "quirks": {
    "blush_param": { "param_id": "key7", "min": 0.0, "max": 1.0 },
    "eye_ball_x_inverted": true,
    "mouth_smile_conflict_targets": ["EyeSmile", "ParamMouthForm"]
  }
}
```
