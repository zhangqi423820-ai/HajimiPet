"""
HajimiPet 本地桥接服务（FastAPI + WebSocket）
支持：
1. /assets 与 /packs 静态资源服务（社区皮肤包 + 人设卡自动发现）
2. /api/skins 与 /api/personas 列表接口
3. /api/brain/* 本机 Antigravity (AGY) 大脑状态、权限/模型配置、新话题、一键切 AGY 窗口
4. /ws 双向通信通道，连接前端多引擎渲染器与本机 AGY 大脑
"""
import asyncio
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agy_brain import HajimiBrain
from agy_metrics import AgyMetricsScanner
from persona_manager import PersonaManager
from memory_store import MemoryStore, VALID_CATEGORIES
from living_memory import LivingMemoryManager, test_ollama_connection
from workspace_memory_sync import WorkspaceMemorySync
from input_watcher import run_input_watcher
from media_parser import media_registry
from voice_gateway import voice_gateway, TMP_TTS_DIR
from multimodal_input import (
    PINYIN_CLOUD_PRESETS,
    STT_API_PRESETS,
    capture_screen_fast,
    cleanup_old_tmp_uploads,
    crop_cached_capture,
    get_local_stt_status,
    list_visible_window_rects,
    query_pinyin_candidates,
    register_local_paths,
    save_uploaded_bytes,
    test_stt_connection,
    transcribe_audio,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
PACKS_DIR = PROJECT_ROOT / "packs"
SKINS_DIR = PACKS_DIR / "skins"
PERSONAS_DIR = PACKS_DIR / "personas"
BASE_URL = "http://127.0.0.1:8765"

AGY_APP_EXE = (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    / "Programs"
    / "Antigravity"
    / "Antigravity.exe"
)

app = FastAPI(title="HajimiPet Bridge", version="0.3.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if ASSETS_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")
if PACKS_DIR.exists():
    app.mount("/packs", StaticFiles(directory=str(PACKS_DIR)), name="packs")

persona_mgr = PersonaManager()
memory_store = MemoryStore()
brain = HajimiBrain(persona_mgr=persona_mgr, memory_store=memory_store)
metrics_scanner = AgyMetricsScanner()
living_memory_mgr = LivingMemoryManager(
    memory_store=memory_store,
    persona_mgr=persona_mgr,
    brain=brain,
    metrics_scanner=metrics_scanner,
)
workspace_memory_sync = WorkspaceMemorySync(
    memory_store=memory_store,
    persona_mgr=persona_mgr,
)
living_memory_mgr._workspace_sync_cb = workspace_memory_sync.sync_all
try:
    workspace_memory_sync.sync_all()
except Exception:
    pass


async def _broadcast_journal_badge_sync(character_id: str = "") -> None:
    """无气泡静默刷新前端立绘手账小徽章状态（用于审批/删除/标记已读/切换勿扰后即时同步）。"""
    try:
        cid = (character_id or brain.active_character_id or "hajimi").strip()
        summary = memory_store.get_journal_unread_summary(cid)
        await _broadcast_ws({
            "type": "journal_alert",
            "event_kind": "badge_sync",
            "character_id": cid,
            "flash_bubble": False,
            "summary": summary,
        })
    except Exception:
        pass


@app.middleware("http")
async def _sync_workspace_md_after_write(request: Request, call_next):
    resp = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and resp.status_code < 400:
        path = request.url.path or ""
        if path.startswith(("/api/memories", "/api/task-notes", "/api/journal", "/api/characters")):
            try:
                await asyncio.to_thread(workspace_memory_sync.sync_all)
            except Exception as exc:
                print(f"[WorkspaceSync][WARN] {path}: {exc}")
        if path.startswith(("/api/journal", "/api/memories/settings")):
            asyncio.create_task(_broadcast_journal_badge_sync())
    return resp


@app.get("/api/memories/workspace-files")
async def api_workspace_memory_files():
    report = workspace_memory_sync.last_sync_report or await asyncio.to_thread(workspace_memory_sync.sync_all)
    return report


@app.post("/api/memories/sync-workspace")
async def api_sync_workspace_memory():
    return await asyncio.to_thread(workspace_memory_sync.sync_all)


class BrainConfigPayload(BaseModel):
    permission_mode: Optional[str] = None
    model_tier: Optional[str] = None


class SwitchCharacterPayload(BaseModel):
    character_id: str


class SwitchPersonaPayload(BaseModel):
    persona_id: str


class CharacterSavePayload(BaseModel):
    id: Optional[str] = None
    name: str
    tagline: Optional[str] = ""
    nickname_for_user: Optional[str] = "主人"
    system_prompt: Optional[str] = ""
    default_permission: Optional[str] = "full"
    agy_project_id: Optional[str] = None
    project_scope: Optional[str] = "single"
    allowed_project_ids: Optional[List[str]] = None
    base_agent: Optional[str] = None
    bound_skin_id: Optional[str] = None
    disabled_global_skills: Optional[List[str]] = None
    disabled_project_skills: Optional[List[str]] = None
    agents_md_content: Optional[str] = None


class AgyAgentSavePayload(BaseModel):
    description: Optional[str] = None
    system_prompt: Optional[str] = None
    meta_patch: Optional[Dict[str, Any]] = None


class SkillSavePayload(BaseModel):
    scope: str = "project"  # project | global
    project_id: Optional[str] = ""
    id: Optional[str] = ""
    name: str
    description: Optional[str] = ""
    body: Optional[str] = ""


class ProjectAgentsMdPayload(BaseModel):
    project_id: str
    content: str = ""


class ProjectAgentsProfileSwitchPayload(BaseModel):
    project_id: str
    profile_id: str


class ProjectAgentsProfileSavePayload(BaseModel):
    project_id: str
    profile_id: Optional[str] = ""
    name: str
    content: Optional[str] = None
    description: Optional[str] = ""
    activate: bool = True


class ProjectAgentsProfileDeletePayload(BaseModel):
    project_id: str
    profile_id: str


class RuleSavePayload(BaseModel):
    scope: str = "project"  # project | global
    project_id: Optional[str] = ""
    id: Optional[str] = ""
    name: str
    trigger: str = "always_on"  # always_on | model_decision | glob | manual
    description: Optional[str] = ""
    globs: Optional[str] = ""
    body: Optional[str] = ""


class RuleTogglePayload(BaseModel):
    scope: str = "project"  # project | global
    project_id: Optional[str] = ""
    rule_id: str
    enabled: bool


class BackupRestorePayload(BaseModel):
    category: str  # character | agy_agent | project_agents_md | rule_global | rule_project | skill_global | skill_project
    item_id: str
    backup_id: Optional[str] = None
    backup_ids: Optional[List[str]] = None
    project_id: Optional[str] = ""


class MemorySavePayload(BaseModel):
    content: str
    category: Optional[str] = "事实"
    scope: Optional[str] = "global"
    pinned: Optional[bool] = False


class MemoryUpdatePayload(BaseModel):
    content: Optional[str] = None
    category: Optional[str] = None
    scope: Optional[str] = None
    pinned: Optional[bool] = None


class SessionAttachPayload(BaseModel):
    conversation_id: str


class SessionRenamePayload(BaseModel):
    conversation_id: str
    title: str


class SessionConfigPayload(BaseModel):
    cross_project_persona: Optional[bool] = None
    agy_task_notify: Optional[bool] = None


class SessionBatchArchivePayload(BaseModel):
    conversation_ids: List[str]
    archived: bool = True


class SessionBatchDeletePayload(BaseModel):
    conversation_ids: List[str]


def _resolve_pack_url(skin_id: str, rel_or_url: Optional[str]) -> Optional[str]:
    if not rel_or_url:
        return None
    if rel_or_url.startswith("http://") or rel_or_url.startswith("https://"):
        return rel_or_url
    import urllib.parse
    encoded = urllib.parse.quote(rel_or_url.lstrip("/"), safe="/")
    return f"{BASE_URL}/packs/skins/{skin_id}/{encoded}"


def load_skins() -> List[Dict[str, Any]]:
    skins: List[Dict[str, Any]] = []
    if not SKINS_DIR.exists():
        return skins
    for skin_json in sorted(SKINS_DIR.glob("*/skin.json")):
        try:
            data = json.loads(skin_json.read_text(encoding="utf-8"))
            skin_id = data.get("id") or skin_json.parent.name
            data["id"] = skin_id
            data["tray_icon_url"] = _resolve_pack_url(skin_id, data.get("tray_icon"))
            slots = data.get("slots", {})
            for _slot_name, slot_cfg in slots.items():
                if slot_cfg.get("engine") == "media":
                    states = slot_cfg.get("states", {})
                    slot_cfg["state_urls"] = {
                        k: _resolve_pack_url(skin_id, v) for k, v in states.items()
                    }
                elif slot_cfg.get("engine") in ("live2d", "vrm"):
                    for url_key in (
                        "model_url",
                        "config_url",
                        "hand_base_url",
                        "idle_hand_url",
                        "bg_url",
                        "left_keys_base_url",
                        "idle_motion_url",
                        "vtube_url",
                    ):
                        if slot_cfg.get(url_key):
                            slot_cfg[url_key] = _resolve_pack_url(skin_id, slot_cfg[url_key])
                    if isinstance(slot_cfg.get("extra_expressions"), list):
                        slot_cfg["extra_expressions"] = [
                            {
                                "name": item.get("name", ""),
                                "file_name": Path(str(item.get("file") or item.get("url") or "")).name,
                                "url": _resolve_pack_url(skin_id, item.get("url") or item.get("file")),
                            }
                            for item in slot_cfg["extra_expressions"]
                            if isinstance(item, dict) and (item.get("url") or item.get("file"))
                        ]
                    # 兼容历史 skin.json：自动补扫 *.vtube.json 与全部 *.motion3.json（供 VTS Hotkeys TriggerAnimation 与脱捕待机使用）
                    skin_dir = skin_json.parent
                    if not slot_cfg.get("vtube_url"):
                        vts_files = sorted(skin_dir.rglob("*.vtube.json"))
                        if vts_files:
                            slot_cfg["vtube_url"] = _resolve_pack_url(
                                skin_id, vts_files[0].relative_to(skin_dir).as_posix()
                            )
                    raw_motions = slot_cfg.get("extra_motions")
                    if isinstance(raw_motions, list) and raw_motions:
                        slot_cfg["extra_motions"] = [
                            {
                                "name": item.get("name", ""),
                                "file_name": item.get("file_name") or Path(str(item.get("file") or item.get("url") or "")).name,
                                "url": _resolve_pack_url(skin_id, item.get("url") or item.get("file")),
                            }
                            for item in raw_motions
                            if isinstance(item, dict) and (item.get("url") or item.get("file"))
                        ]
                    else:
                        scanned_motions = []
                        for mot_file in sorted(skin_dir.rglob("*.motion3.json")):
                            rel_mot = mot_file.relative_to(skin_dir).as_posix()
                            scanned_motions.append({
                                "name": mot_file.name[:-len(".motion3.json")],
                                "file_name": mot_file.name,
                                "url": _resolve_pack_url(skin_id, rel_mot),
                            })
                        if scanned_motions:
                            slot_cfg["extra_motions"] = scanned_motions
            skins.append(data)
        except Exception:
            continue
    return skins


def load_personas() -> List[Dict[str, Any]]:
    personas: List[Dict[str, Any]] = []
    if not PERSONAS_DIR.exists():
        return personas
    for p_json in sorted(PERSONAS_DIR.glob("*.json")):
        try:
            data = json.loads(p_json.read_text(encoding="utf-8"))
            data["id"] = data.get("id") or p_json.stem
            personas.append(data)
        except Exception:
            continue
    return personas


def _focus_or_launch_agy() -> Dict[str, Any]:
    """将已打开的 Antigravity 主窗口唤起到前台；若未运行则尝试启动"""
    if os.name == "nt":
        ps_script = r"""
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinFocus {
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
}
"@
$p = Get-Process -Name "Antigravity" -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if ($p) {
    if ([WinFocus]::IsIconic($p.MainWindowHandle)) {
        [WinFocus]::ShowWindowAsync($p.MainWindowHandle, 9) | Out-Null
    } else {
        [WinFocus]::ShowWindowAsync($p.MainWindowHandle, 5) | Out-Null
    }
    [WinFocus]::SetForegroundWindow($p.MainWindowHandle) | Out-Null
    Write-Output "FOCUSED"
} else {
    Write-Output "NOT_FOUND"
}
"""
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=creationflags,
            )
            if "FOCUSED" in (res.stdout or ""):
                return {"ok": True, "action": "focused"}
        except Exception:
            pass

        if AGY_APP_EXE.exists():
            try:
                subprocess.Popen([str(AGY_APP_EXE)], creationflags=creationflags)
                return {"ok": True, "action": "launched"}
            except Exception as e:
                return {"ok": False, "error": str(e)}
    return {"ok": False, "error": "未找到 Antigravity 客户端"}


@app.get("/api/health")
async def health():
    st = brain.get_status()
    return {
        "ok": True,
        "phase": "2",
        "brain_mode": brain.mode,
        "agy_online": st["online"],
        "permission_mode": st["permission_mode"],
        "model_tier": st["model_tier"],
    }


@app.get("/api/brain/status")
async def api_brain_status():
    return brain.get_status()


@app.get("/api/brain/context-usage")
async def api_brain_context_usage(conversation_id: str = ""):
    return await asyncio.to_thread(brain.get_context_usage, conversation_id or None)


class CompactContextPayload(BaseModel):
    instruction: Optional[str] = ""


@app.post("/api/brain/compact")
async def api_brain_compact(payload: Optional[CompactContextPayload] = None):
    ins = (payload.instruction if payload else "") or ""
    return await asyncio.to_thread(brain.compact_context, ins)


@app.post("/api/brain/stop")
async def api_brain_stop():
    return await asyncio.to_thread(brain.cancel_active_turn)


AGY_SLASH_COMMANDS: List[Dict[str, Any]] = [
    # 上下文与会话
    {"cmd": "/compact", "alias": "", "args": "[保留要点]", "category": "上下文", "desc": "将当前对话压缩为检查点，释放上下文空间", "local": True},
    {"cmd": "/context", "alias": "", "args": "", "category": "上下文", "desc": "查看当前会话上下文占比与 Token 详情", "local": True},
    {"cmd": "/new", "alias": "/clear", "args": "", "category": "上下文", "desc": "清空当前上下文并开启全新空白话题", "local": True},
    {"cmd": "/clear", "alias": "/new", "args": "", "category": "上下文", "desc": "同 /new，开启全新空白对话", "local": True},
    {"cmd": "/btw", "alias": "", "args": "<问题>", "category": "上下文", "desc": "旁路快问，不进入主对话历史", "local": False},
    {"cmd": "/fork", "alias": "/branch", "args": "[项目ID]", "category": "上下文", "desc": "从当前节点分叉出一条并行新会话", "local": False},
    {"cmd": "/rewind", "alias": "", "args": "", "category": "上下文", "desc": "回退撤销上一轮或更早的对话节点", "local": False},
    {"cmd": "/resume", "alias": "", "args": "", "category": "上下文", "desc": "打开话题列表，恢复或切换历史对话", "local": True},
    # 规划与深度执行
    {"cmd": "/plan", "alias": "", "args": "[任务描述]", "category": "规划执行", "desc": "先调研工作区并输出可审核的实现方案", "local": False},
    {"cmd": "/goal", "alias": "", "args": "<目标>", "category": "规划执行", "desc": "持续自主执行直到目标验证完成", "local": False},
    {"cmd": "/grill-me", "alias": "", "args": "[任务]", "category": "规划执行", "desc": "逐题追问厘清需求并给出推荐选项", "local": False},
    {"cmd": "/boost", "alias": "", "args": "<难题>", "category": "规划执行", "desc": "启动多智能体深度推理攻克复杂问题", "local": False},
    {"cmd": "/swarm", "alias": "", "args": "<任务>", "category": "规划执行", "desc": "拆分任务给多角色智能体协作并核验", "local": False},
    {"cmd": "/teamwork", "alias": "", "args": "<项目目标>", "category": "规划执行", "desc": "组建智能体团队推进长周期迁移或研究", "local": False},
    {"cmd": "/run-workflow", "alias": "", "args": "[说明]", "category": "规划执行", "desc": "编排并运行并行/串行多阶段工作流", "local": False},
    {"cmd": "/browser", "alias": "", "args": "<网页任务>", "category": "规划执行", "desc": "交由浏览器子 Agent 进行网页检查或操作", "local": False},
    {"cmd": "/automation", "alias": "", "args": "[任务]", "category": "规划执行", "desc": "创建可定期自动运行的后台任务", "local": False},
    {"cmd": "/schedule", "alias": "", "args": "[时间与任务]", "category": "规划执行", "desc": "在当前会话中设置单次或循环定时唤醒", "local": False},
    {"cmd": "/generative_ui", "alias": "", "args": "[需求]", "category": "规划执行", "desc": "生成交互式图表、流程图或可视化小组件", "local": False},
    # 定制与扩展
    {"cmd": "/learn", "alias": "", "args": "[说明]", "category": "定制扩展", "desc": "将本轮纠正沉淀为常驻规则或技能提案", "local": False},
    {"cmd": "/agy-customizations", "alias": "", "args": "[需求]", "category": "定制扩展", "desc": "创建、修复或说明规则/技能/插件/钩子/MCP", "local": False},
    {"cmd": "/mcp-app-development", "alias": "", "args": "[需求]", "category": "定制扩展", "desc": "加载 MCP App 开发指南并构建调试插件", "local": False},
    {"cmd": "/antigravity-guide", "alias": "", "args": "[问题]", "category": "定制扩展", "desc": "查询 Antigravity 官方使用与配置文档", "local": False},
    {"cmd": "/agents", "alias": "", "args": "", "category": "定制扩展", "desc": "打开角色管理，切换自定义 Agent 或子 Agent", "local": True},
    {"cmd": "/plugin", "alias": "", "args": "", "category": "定制扩展", "desc": "管理已安装插件与扩展市场", "local": False},
    {"cmd": "/mcp", "alias": "", "args": "", "category": "定制扩展", "desc": "查看或管理 MCP 工具服务", "local": False},
    {"cmd": "/hooks", "alias": "", "args": "", "category": "定制扩展", "desc": "查看已配置的脚本钩子（Hooks）", "local": False},
    {"cmd": "/migrate-agent-settings", "alias": "", "args": "", "category": "定制扩展", "desc": "迁移其他客户端的规则、技能与 MCP 配置", "local": False},
    # 模型、权限与实用工具
    {"cmd": "/model", "alias": "", "args": "[模型名 提示词]", "category": "模型工具", "desc": "查看或指定本次对话使用的底层模型", "local": False},
    {"cmd": "/effort", "alias": "", "args": "[low|medium|high|max]", "category": "模型工具", "desc": "调节当前模型的推理深度与思考力度", "local": False},
    {"cmd": "/permissions", "alias": "", "args": "", "category": "模型工具", "desc": "查看或管理 AGY 工具放行权限规则", "local": False},
    {"cmd": "/diff", "alias": "", "args": "", "category": "模型工具", "desc": "查看工作区文件改动与提交差异", "local": False},
    {"cmd": "/artifact", "alias": "", "args": "", "category": "模型工具", "desc": "查看当前会话的产物评审面板", "local": False},
    {"cmd": "/copy", "alias": "", "args": "", "category": "模型工具", "desc": "一键复制最新一条助手回复到剪贴板", "local": True},
    {"cmd": "/add-dir", "alias": "", "args": "<目录路径>", "category": "模型工具", "desc": "将额外目录添加到当前活动工作区", "local": False},
    {"cmd": "/open", "alias": "", "args": "<文件路径>", "category": "模型工具", "desc": "用系统默认编辑器打开指定文件", "local": False},
    {"cmd": "/usage", "alias": "", "args": "", "category": "模型工具", "desc": "查看当前模型配额与用量状态", "local": False},
    {"cmd": "/credits", "alias": "", "args": "", "category": "模型工具", "desc": "查看剩余 AI 额度信息", "local": False},
    {"cmd": "/config", "alias": "/settings", "args": "", "category": "模型工具", "desc": "查看或调整 AGY 配置项", "local": False},
    {"cmd": "/changelog", "alias": "", "args": "", "category": "模型工具", "desc": "查看 Antigravity 版本更新日志", "local": False},
    {"cmd": "/help", "alias": "", "args": "", "category": "模型工具", "desc": "展开全部 AGY 斜杠指令列表", "local": True},
]


@app.get("/api/agy/commands")
async def api_list_agy_commands():
    commands = list(AGY_SLASH_COMMANDS)
    seen = {c["cmd"].lower() for c in commands}
    try:
        st = brain.get_status()
        char = persona_mgr.get_character(st.get("active_character_id") or "")
        proj_path = Path(char["agy_project_path"]) if (char and char.get("agy_project_path")) else None
        wf_dirs = []
        if proj_path and (proj_path / ".agents" / "workflows").exists():
            wf_dirs.append((proj_path / ".agents" / "workflows", "项目工作流"))
        global_wf = Path.home() / ".gemini" / "config" / "workflows"
        if global_wf.exists():
            wf_dirs.append((global_wf, "全局工作流"))
        for d, cat in wf_dirs:
            for md in sorted(d.glob("*.md")):
                cmd_name = f"/{md.stem}"
                if cmd_name.lower() in seen:
                    continue
                seen.add(cmd_name.lower())
                commands.append({
                    "cmd": cmd_name,
                    "alias": "",
                    "args": "",
                    "category": cat,
                    "desc": f"执行自定义工作流 {md.name}",
                    "local": False,
                })
    except Exception:
        pass
    return {"commands": commands}


@app.get("/api/agy/mentions")
async def api_list_agy_mentions():
    """返回当前激活角色与项目的 @ 引用候选项（项目文件、规则、技能、主 Agent）"""
    items: List[Dict[str, Any]] = []
    try:
        st = brain.get_status()
        char = persona_mgr.get_character(st.get("active_character_id") or "") or {}
        pid = str(char.get("agy_project_id") or "").strip()
        proj_path_str = str(char.get("agy_project_path") or "").strip()
        proj_path = Path(proj_path_str) if proj_path_str else None

        # 1. 项目规则与全局规则（手动/常驻规则均可 @提及）
        for rl in (char.get("project_rules") or []):
            items.append({
                "value": f"@{rl['id']}",
                "label": f"@{rl['id']}",
                "category": "项目规则",
                "desc": rl.get("description") or f"{rl['id']}.md ({rl.get('trigger', 'always_on')})",
            })
        for rl in persona_mgr.list_global_rules():
            items.append({
                "value": f"@{rl['id']}",
                "label": f"@{rl['id']}",
                "category": "全局规则",
                "desc": rl.get("description") or f"{rl['id']}.md ({rl.get('trigger', 'always_on')})",
            })

        # 2. 项目技能与全局技能
        for sk in (char.get("project_skills") or []):
            items.append({
                "value": f"@{sk['id']}",
                "label": f"@{sk['id']}",
                "category": "项目技能",
                "desc": sk.get("description") or sk.get("name") or sk["id"],
            })
        for sk in persona_mgr.list_skills():
            items.append({
                "value": f"@{sk['id']}",
                "label": f"@{sk['id']}",
                "category": "全局技能",
                "desc": sk.get("description") or sk.get("name") or sk["id"],
            })

        # 3. 本机自定义 AGY 主 Agent
        for ag in persona_mgr.list_agy_main_agents():
            items.append({
                "value": f"@{ag['id']}",
                "label": f"@{ag['id']}",
                "category": "Agent",
                "desc": ag.get("tagline") or ag.get("name") or ag["id"],
            })

        # 4. 当前项目工作区文件（最多 80 个，跳过大目录）
        if proj_path and proj_path.exists():
            skip_dirs = {".git", "node_modules", ".venv", "__pycache__", "dist", "build", ".idea", ".vscode"}
            file_items: List[Dict[str, Any]] = []
            max_files = 80
            for root, dirs, files in os.walk(proj_path):
                rel_root = Path(root).relative_to(proj_path)
                depth = len(rel_root.parts)
                dirs[:] = sorted([d for d in dirs if d not in skip_dirs and depth < 3])
                for fn in sorted(files):
                    if len(file_items) >= max_files:
                        break
                    rel = (rel_root / fn).as_posix() if depth > 0 else fn
                    file_items.append({
                        "value": f"@{rel}",
                        "label": f"@{rel}",
                        "category": "项目文件",
                        "desc": f"{char.get('agy_project_name') or proj_path.name} / {rel}",
                    })
                if len(file_items) >= max_files:
                    break
            # 把 AGENTS.md / INDEX.md 置顶
            file_items.sort(key=lambda x: (0 if x["value"] in ("@AGENTS.md", "@INDEX.md") else 1, x["value"].lower()))
            items = file_items[:12] + items + file_items[12:]
    except Exception:
        pass
    return {"mentions": items}


@app.post("/api/brain/config")
async def api_brain_config(payload: BrainConfigPayload):
    return brain.update_config(
        permission_mode=payload.permission_mode,
        model_tier=payload.model_tier,
    )


@app.post("/api/brain/new-session")
async def api_brain_new_session():
    st = brain.reset_session()
    asyncio.create_task(_sync_active_and_bg_task_states())
    return st


@app.get("/api/sessions")
async def api_list_sessions(scope: str = "role", limit: int = 30, archived: str = "exclude"):
    return await asyncio.to_thread(brain.list_sessions, scope, limit, archived)


@app.post("/api/sessions/archive")
async def api_archive_sessions(payload: SessionBatchArchivePayload):
    try:
        res = await asyncio.to_thread(brain.archive_conversations, payload.conversation_ids, payload.archived)
        asyncio.create_task(_sync_active_and_bg_task_states())
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/sessions/delete")
async def api_delete_sessions(payload: SessionBatchDeletePayload):
    try:
        res = await asyncio.to_thread(brain.delete_conversations, payload.conversation_ids)
        asyncio.create_task(_sync_active_and_bg_task_states())
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/sessions/attach")
async def api_attach_session(payload: SessionAttachPayload):
    try:
        res = await asyncio.to_thread(brain.attach_conversation, payload.conversation_id)
        asyncio.create_task(_sync_active_and_bg_task_states())
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/sessions/new")
async def api_new_session():
    st = brain.reset_session()
    asyncio.create_task(_sync_active_and_bg_task_states())
    return {"ok": True, "status": st}


@app.post("/api/sessions/rename")
async def api_rename_session(payload: SessionRenamePayload):
    try:
        return await asyncio.to_thread(brain.rename_conversation, payload.conversation_id, payload.title)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/sessions/config")
async def api_session_config(payload: SessionConfigPayload):
    st = brain.get_status()
    if payload.cross_project_persona is not None:
        st = brain.set_cross_project_persona(payload.cross_project_persona)
    if payload.agy_task_notify is not None:
        st = brain.set_agy_task_notify(payload.agy_task_notify)
    return {"ok": True, "status": st}


@app.post("/api/brain/open-agy")
async def api_brain_open_agy():
    return await asyncio.to_thread(_focus_or_launch_agy)


@app.get("/api/characters")
async def api_list_characters():
    st = brain.get_status()
    global_skills = persona_mgr.list_skills()
    global_rules = persona_mgr.list_global_rules()
    return {
        "characters": persona_mgr.list_characters(),
        "skins": load_skins(),
        "agy_main_agents": persona_mgr.list_agy_main_agents(),
        "global_skills": global_skills,
        "skills": global_skills,
        "global_rules": global_rules,
        "agy_projects": persona_mgr.list_agy_projects(),
        "active_character_id": st["active_character_id"],
        "active_character_name": st["active_character_name"],
        "active_persona_id": st["active_persona_id"],
        "active_persona_name": st["active_persona_name"],
        "persona_overridden": st["persona_overridden"],
    }


@app.post("/api/project-agents-md")
async def api_save_project_agents_md(payload: ProjectAgentsMdPayload):
    try:
        saved = persona_mgr.save_project_agents_md(
            project_id=payload.project_id,
            content=payload.content or "",
        )
        return {"ok": True, "agents_md": saved}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/project-agents-md/profiles")
async def api_list_project_agents_profiles(project_id: str):
    try:
        data = persona_mgr.list_agents_md_profiles(project_id)
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/project-agents-md/profiles/switch")
async def api_switch_project_agents_profile(payload: ProjectAgentsProfileSwitchPayload):
    try:
        data = persona_mgr.switch_agents_md_profile(
            project_id=payload.project_id,
            profile_id=payload.profile_id,
        )
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/project-agents-md/profiles/save")
async def api_save_project_agents_profile(payload: ProjectAgentsProfileSavePayload):
    try:
        data = persona_mgr.save_agents_md_profile(
            project_id=payload.project_id,
            profile_id=payload.profile_id or "",
            name=payload.name,
            content=payload.content,
            description=payload.description or "",
            activate=payload.activate,
        )
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/project-agents-md/profiles")
async def api_delete_project_agents_profile(payload: ProjectAgentsProfileDeletePayload):
    try:
        data = persona_mgr.delete_agents_md_profile(
            project_id=payload.project_id,
            profile_id=payload.profile_id,
        )
        return {"ok": True, **data}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/rules")
async def api_save_rule(payload: RuleSavePayload):
    try:
        saved = persona_mgr.save_rule(
            scope=payload.scope,
            rule_id=payload.id or payload.name,
            name=payload.name,
            trigger=payload.trigger or "always_on",
            description=payload.description or "",
            globs=payload.globs or "",
            body=payload.body or "",
            project_id=payload.project_id or "",
        )
        return {"ok": True, "rule": saved}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/rules/toggle")
async def api_toggle_rule(payload: RuleTogglePayload):
    try:
        rule = persona_mgr.set_rule_enabled(
            scope=payload.scope,
            rule_id=payload.rule_id,
            enabled=payload.enabled,
            project_id=payload.project_id or "",
        )
        return {"ok": True, "rule": rule}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/rules")
async def api_delete_rule(scope: str = "project", rule_id: str = "", project_id: str = ""):
    ok = persona_mgr.delete_rule(scope=scope, rule_id=rule_id, project_id=project_id)
    return {"ok": ok}


@app.post("/api/agy-agents/{agent_name}")
async def api_save_agy_agent(agent_name: str, payload: AgyAgentSavePayload):
    try:
        saved = persona_mgr.save_agy_agent(
            agent_name=agent_name,
            description=payload.description,
            system_prompt=payload.system_prompt,
            meta_patch=payload.meta_patch,
        )
        brain.notify_persona_updated(agent_name=agent_name)
        return {"ok": True, "agent": saved}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/skills")
async def api_save_skill(payload: SkillSavePayload):
    try:
        saved = persona_mgr.save_skill(
            scope=payload.scope,
            skill_id=payload.id or payload.name,
            name=payload.name,
            description=payload.description or "",
            body=payload.body or "",
            project_id=payload.project_id or "",
        )
        return {"ok": True, "skill": saved}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/skills")
async def api_delete_skill(scope: str = "project", skill_id: str = "", project_id: str = ""):
    ok = persona_mgr.delete_skill(scope=scope, skill_id=skill_id, project_id=project_id)
    return {"ok": ok}


@app.get("/api/backups")
async def api_list_backups(category: str = "character", item_id: str = ""):
    return persona_mgr.list_item_backups(category=category, item_id=item_id)


@app.post("/api/backups/restore-default")
async def api_restore_default(payload: BackupRestorePayload):
    try:
        res = persona_mgr.restore_item_default(
            category=payload.category,
            item_id=payload.item_id,
            project_id=payload.project_id or "",
        )
        if payload.category == "character":
            brain.notify_persona_updated(char_id=payload.item_id)
        elif payload.category == "agy_agent":
            brain.notify_persona_updated(agent_name=payload.item_id)
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/backups/restore")
async def api_restore_backup(payload: BackupRestorePayload):
    try:
        res = persona_mgr.restore_item_backup(
            category=payload.category,
            item_id=payload.item_id,
            backup_id=payload.backup_id or "",
            project_id=payload.project_id or "",
        )
        if payload.category == "character":
            brain.notify_persona_updated(char_id=payload.item_id)
        elif payload.category == "agy_agent":
            brain.notify_persona_updated(agent_name=payload.item_id)
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/backups/set-default")
async def api_set_backup_default(payload: BackupRestorePayload):
    try:
        return persona_mgr.set_item_default(
            category=payload.category,
            item_id=payload.item_id,
            backup_id=payload.backup_id or None,
            project_id=payload.project_id or "",
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/backups/create")
async def api_create_manual_backup(payload: BackupRestorePayload):
    try:
        return persona_mgr.create_manual_backup(
            category=payload.category,
            item_id=payload.item_id,
            project_id=payload.project_id or "",
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/backups/delete")
async def api_delete_backups(payload: BackupRestorePayload):
    try:
        return persona_mgr.delete_item_backups(
            category=payload.category,
            item_id=payload.item_id,
            backup_ids=payload.backup_ids or [],
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/backups/export")
async def api_export_backup(payload: BackupRestorePayload):
    try:
        return persona_mgr.read_export_payload(
            category=payload.category,
            item_id=payload.item_id,
            backup_id=payload.backup_id or None,
            project_id=payload.project_id or "",
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class MemorySettingsPayload(BaseModel):
    auto_memory_enabled: Optional[bool] = None
    auto_memory_scope: Optional[str] = None
    authorized_project_ids: Optional[List[str]] = None
    require_approval: Optional[bool] = None
    auto_trigger_turns: Optional[int] = None
    extractor_engine: Optional[str] = None
    agy_model: Optional[str] = None
    ollama_base_url: Optional[str] = None
    ollama_model: Optional[str] = None
    ollama_embed_model: Optional[str] = None
    micro_feedback: Optional[bool] = None
    impression_dynamic_enabled: Optional[bool] = None
    impression_require_approval: Optional[bool] = None
    journal_enabled: Optional[bool] = None
    journal_badge_in_dnd: Optional[bool] = None
    journal_freq_preset: Optional[str] = None
    todo_enabled: Optional[bool] = None
    todo_require_approval: Optional[bool] = None
    todo_trigger_turns: Optional[int] = None
    proactive_enabled: Optional[bool] = None
    proactive_dnd: Optional[bool] = None
    proactive_interval_min: Optional[int] = None
    diary_enabled: Optional[bool] = None
    diary_trigger_turns: Optional[int] = None
    growth_enabled: Optional[bool] = None
    growth_require_approval: Optional[bool] = None
    growth_trigger_turns: Optional[int] = None


class MemoryDraftApprovePayload(BaseModel):
    content: Optional[str] = None
    category: Optional[str] = None
    scope: Optional[str] = None


class MemoryImportPayload(BaseModel):
    project_ids: List[str] = []
    max_convs_per_project: int = 8
    character_id: Optional[str] = ""
    index_only: bool = False


class OllamaTestPayload(BaseModel):
    base_url: Optional[str] = "http://127.0.0.1:11434"


class MemoryBackupRestorePayload(BaseModel):
    backup_id: str


class CharacterImpressionPayload(BaseModel):
    summary: str = ""
    tags: List[str] = []
    relationship_tone: str = ""


class CharacterImpressionGeneratePayload(BaseModel):
    user_hint: str = ""


class CharacterQuirkPayload(BaseModel):
    content: str
    category: Optional[str] = "小怪癖"
    reason: Optional[str] = ""


class QuirkBatchDeletePayload(BaseModel):
    ids: List[str] = []


class QuirkCategoryPayload(BaseModel):
    name: str


class TaskNoteCreatePayload(BaseModel):
    title: str = ""
    content: str
    scope: str = "global"
    enabled: bool = True


class TaskNoteUpdatePayload(BaseModel):
    title: Optional[str] = None
    content: Optional[str] = None
    scope: Optional[str] = None
    enabled: Optional[bool] = None


class CharTodoCreatePayload(BaseModel):
    character_id: str = ""
    content: str
    note: str = ""
    approved: bool = True


class CharTodoUpdatePayload(BaseModel):
    content: Optional[str] = None
    status: Optional[str] = None
    note: Optional[str] = None
    approved: Optional[bool] = None


class CharDiaryUpdatePayload(BaseModel):
    user_note: Optional[str] = None
    title: Optional[str] = None
    mood: Optional[str] = None
    content: Optional[str] = None


class CharGrowthUpdatePayload(BaseModel):
    status: Optional[str] = None
    enabled: Optional[bool] = None
    title: Optional[str] = None
    content: Optional[str] = None


class JournalCharActionPayload(BaseModel):
    character_id: str = ""


@app.get("/api/agy/models")
async def api_list_agy_models():
    models = await asyncio.to_thread(brain.list_agy_models)
    return {"ok": True, "agy_online": bool(models), "models": models}


@app.get("/api/memories")
async def api_list_memories(scope: str = "all", source: str = "all"):
    agy_models = await asyncio.to_thread(brain.list_agy_models)
    return {
        "memories": memory_store.list_memories(scope, source),
        "drafts": memory_store.list_drafts(),
        "impressions": memory_store.list_character_impressions(),
        "quirks": memory_store.list_character_quirks(),
        "quirk_categories": memory_store.get_quirk_categories(),
        "impression_drafts": memory_store.list_impression_drafts(),
        "settings": memory_store.get_settings(),
        "index_stats": memory_store.get_index_stats(),
        "categories": list(VALID_CATEGORIES),
        "active_character_id": brain.active_character_id,
        "characters": [{"id": c["id"], "name": c["name"], "source": c["source"]} for c in persona_mgr.list_characters()],
        "agy_models": agy_models,
        "task_notes": memory_store.list_task_notes(),
    }


@app.post("/api/memories/impressions/{character_id}")
async def api_save_character_impression(character_id: str, payload: CharacterImpressionPayload):
    try:
        saved = memory_store.save_character_impression(
            character_id=character_id,
            summary=payload.summary,
            tags=payload.tags,
            relationship_tone=payload.relationship_tone,
            create_snapshot=True,
        )
        return {"ok": True, "impression": saved}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/memories/impressions/{character_id}/generate")
async def api_generate_character_impression(
    character_id: str,
    payload: Optional[CharacterImpressionGeneratePayload] = Body(default=None),
):
    try:
        hint = (payload.user_hint or "").strip() if payload else ""
        return await living_memory_mgr.generate_character_impression(character_id, user_hint=hint)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/memories/quirks/batch-delete")
async def api_batch_delete_quirks(payload: QuirkBatchDeletePayload):
    removed = memory_store.batch_delete_character_quirks(payload.ids or [])
    return {"ok": True, "removed": removed}


@app.post("/api/memories/quirk-categories")
async def api_add_quirk_category(payload: QuirkCategoryPayload):
    try:
        cats = memory_store.add_quirk_category(payload.name)
        return {"ok": True, "quirk_categories": cats}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/task-notes")
async def api_list_task_notes(scope: str = "all", enabled_only: bool = False):
    return {"ok": True, "task_notes": memory_store.list_task_notes(scope=scope, enabled_only=enabled_only)}


@app.post("/api/task-notes")
async def api_create_task_note(payload: TaskNoteCreatePayload):
    try:
        item = memory_store.add_task_note(
            content=payload.content,
            title=payload.title,
            scope=payload.scope,
            enabled=payload.enabled,
        )
        return {"ok": True, "task_note": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.patch("/api/task-notes/{note_id}")
async def api_update_task_note(note_id: str, payload: TaskNoteUpdatePayload):
    try:
        item = memory_store.update_task_note(
            note_id=note_id,
            content=payload.content,
            title=payload.title,
            scope=payload.scope,
            enabled=payload.enabled,
        )
        if not item:
            return {"ok": False, "error": "任务笔记不存在"}
        return {"ok": True, "task_note": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/task-notes/{note_id}")
async def api_delete_task_note(note_id: str):
    ok = memory_store.delete_task_note(note_id)
    return {"ok": ok}


# -------------------- 她的手账 API（角色待办 / 角色日记 / 角色成长 / 主动冒泡） --------------------

@app.get("/api/journal")
async def api_get_journal(character_id: str = ""):
    cid = (character_id or brain.active_character_id or "hajimi").strip()
    from memory_store import JOURNAL_FREQ_PRESETS
    return {
        "ok": True,
        "character_id": cid,
        "active_character_id": brain.active_character_id,
        "characters": [{"id": c["id"], "name": c["name"], "source": c["source"]} for c in persona_mgr.list_characters()],
        "settings": memory_store.get_settings(),
        "freq_presets": JOURNAL_FREQ_PRESETS,
        "todos": memory_store.list_character_todos(cid),
        "diaries": memory_store.list_character_diaries(cid),
        "growth": memory_store.list_character_growth(cid),
        "unread_summary": memory_store.get_journal_unread_summary(cid),
        "last_status": living_memory_mgr.last_journal_status,
    }


@app.get("/api/journal/badge")
async def api_get_journal_badge(character_id: str = ""):
    cid = (character_id or brain.active_character_id or "hajimi").strip()
    return {
        "ok": True,
        "summary": memory_store.get_journal_unread_summary(cid),
        "last_status": living_memory_mgr.last_journal_status,
    }


@app.post("/api/journal/mark-diaries-read")
async def api_mark_journal_diaries_read(payload: Optional[JournalCharActionPayload] = Body(default=None)):
    cid = (payload.character_id if payload else "") or brain.active_character_id
    summary = memory_store.mark_diaries_read(cid)
    return {"ok": True, "summary": summary}


@app.post("/api/debug/test-expression")
async def api_debug_test_expression(payload: Dict[str, Any] = Body(...)):
    """本机表情链路端到端自检：复用真实标签解析与 WebSocket 广播，验证前端立绘切换与多表情队列。"""
    from agy_brain import _build_expression_queue
    from media_parser import parse_rich_message

    raw_text = str(payload.get("raw_text") or "")
    parsed = parse_rich_message(raw_text, strip_tags=True)
    expr_queue = _build_expression_queue(parsed.get("emotions") or [], parsed["text"])
    emotion = expr_queue[0]["expression"]
    expr_hint = expr_queue[0]["expr_hint"]
    action = parsed["action"]
    cmd = {
        "type": "avatar_command",
        "expression": emotion,
        "expr_hint": expr_hint or "",
        "expression_queue": expr_queue,
        "motion": "Tap",
        "mood": emotion,
        "action": action,
        "speech_duration_ms": int(payload.get("speech_duration_ms") or 0),
    }
    await _broadcast_ws(cmd)
    return {"ok": True, "ws_clients": len(_active_ws_clients), "command": cmd}


# ============================================================
# Avatar Capability Registry / Self-Onboarding / MCP Bridge APIs
# ============================================================
_active_avatar_skin_id: str = "deepseek-free"


@app.post("/api/avatar/active-skin")
async def api_avatar_set_active_skin(payload: Dict[str, Any] = Body(...)):
    global _active_avatar_skin_id
    from avatar_registry import get_skin_manifest

    sid = str(payload.get("skin_id") or "").strip()
    if sid:
        _active_avatar_skin_id = sid
    manifest = get_skin_manifest(SKINS_DIR, _active_avatar_skin_id, auto_generate=True)
    return {
        "ok": True,
        "skin_id": _active_avatar_skin_id,
        "manifest": manifest,
    }


@app.get("/api/avatar/capabilities")
async def api_avatar_capabilities(skin_id: str = ""):
    from avatar_registry import get_skin_manifest, list_all_skin_manifests

    sid = (skin_id or _active_avatar_skin_id or "deepseek-free").strip()
    manifest = get_skin_manifest(SKINS_DIR, sid, auto_generate=True)
    if not manifest:
        all_manifests = list_all_skin_manifests(SKINS_DIR)
        return {
            "ok": False,
            "error": f"未找到皮肤: {sid}",
            "available_skins": [m.get("skin_id") for m in all_manifests],
        }
    return {
        "ok": True,
        "active_skin_id": _active_avatar_skin_id,
        "ws_clients": len(_active_ws_clients),
        "manifest": manifest,
    }


@app.post("/api/avatar/onboard-skin")
async def api_avatar_onboard_skin(payload: Optional[Dict[str, Any]] = Body(default=None)):
    from avatar_registry import list_all_skin_manifests, onboard_skin

    body = payload or {}
    sid = str(body.get("skin_id") or "").strip()
    skin_path = str(body.get("skin_path") or "").strip()
    write_manifest = body.get("write_manifest", True) is not False

    if not sid and not skin_path:
        manifests = list_all_skin_manifests(SKINS_DIR)
        return {
            "ok": True,
            "count": len(manifests),
            "skins": [
                {
                    "skin_id": m.get("skin_id"),
                    "name": m.get("name"),
                    "driver_type": m.get("driver_type"),
                    "counts": m.get("counts"),
                    "diagnostics": m.get("diagnostics"),
                }
                for m in manifests
            ],
        }

    res = onboard_skin(
        SKINS_DIR,
        skin_id=sid or None,
        skin_path=skin_path or None,
        write_manifest=write_manifest,
    )
    return res


@app.post("/api/avatar/trigger")
async def api_avatar_trigger(payload: Dict[str, Any] = Body(...)):
    """供 MCP 或外部工具按当前立绘能力清单安全触发表情/配对动作。"""
    from avatar_registry import get_skin_manifest

    sid = str(payload.get("skin_id") or _active_avatar_skin_id or "deepseek-free").strip()
    manifest = get_skin_manifest(SKINS_DIR, sid, auto_generate=True) or {}
    caps = manifest.get("capabilities") or {}
    valid_exprs = set(caps.get("expressions") or [])
    valid_actions = set(caps.get("action_names") or [])
    for a in caps.get("actions") or []:
        for al in a.get("aliases") or []:
            valid_actions.add(al)

    expression = str(payload.get("expression") or "").strip()
    mood = str(payload.get("mood") or expression or "happy").strip()
    action = str(payload.get("action") or "").strip()
    duration_ms = int(payload.get("duration_ms") or 0)

    warnings: List[str] = []
    expr_hint = expression
    if expression and valid_exprs and expression not in valid_exprs:
        # 允许语义 mood（如 happy/shy/angry）通过前端映射，仅提示非精确文件名
        if expression.lower() not in {"happy", "shy", "angry", "sad", "surprised", "excited", "sleepy", "proud", "thinking", "idle", "love", "curious", "playful"}:
            warnings.append(f"表情 '{expression}' 不在当前皮肤 {sid} 的精确清单中，将尝试模糊匹配")

    if action and valid_actions and action not in valid_actions:
        warnings.append(f"动作 '{action}' 不在当前皮肤 {sid} 的配对动作清单中，已忽略")
        action = ""

    cmd = {
        "type": "avatar_command",
        "expression": mood,
        "expr_hint": expr_hint,
        "mood": mood,
        "action": action,
        "duration_ms": duration_ms,
        "source": "avatar_api",
    }
    await _broadcast_ws(cmd)
    return {
        "ok": True,
        "skin_id": sid,
        "ws_clients": len(_active_ws_clients),
        "warnings": warnings,
        "command": cmd,
    }


@app.post("/api/avatar/reset")
async def api_avatar_reset():
    cmd = {
        "type": "avatar_command",
        "reset": True,
        "expression": "idle",
        "expr_hint": "",
        "action": "",
        "source": "avatar_api",
    }
    await _broadcast_ws(cmd)
    return {"ok": True, "ws_clients": len(_active_ws_clients), "command": cmd}


@app.post("/api/journal/todos")
async def api_add_char_todo(payload: CharTodoCreatePayload):
    try:
        cid = (payload.character_id or brain.active_character_id or "hajimi").strip()
        item = memory_store.add_character_todo(
            character_id=cid,
            content=payload.content,
            note=payload.note,
            source="manual",
            approved=payload.approved,
        )
        return {"ok": True, "todo": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.patch("/api/journal/todos/{todo_id}")
async def api_update_char_todo(todo_id: str, payload: CharTodoUpdatePayload):
    try:
        item = memory_store.update_character_todo(
            todo_id=todo_id,
            content=payload.content,
            status=payload.status,
            note=payload.note,
            approved=payload.approved,
        )
        if not item:
            return {"ok": False, "error": "待办不存在"}
        return {"ok": True, "todo": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/journal/todos/{todo_id}")
async def api_delete_char_todo(todo_id: str):
    return {"ok": memory_store.delete_character_todo(todo_id)}


@app.post("/api/journal/todos/generate")
async def api_generate_char_todos(payload: Optional[JournalCharActionPayload] = Body(default=None)):
    cid = (payload.character_id if payload else "") or brain.active_character_id
    return await living_memory_mgr.reflect_character_todos(cid, manual=True, notify_cb=_broadcast_ws)


@app.post("/api/journal/diaries/generate")
async def api_generate_char_diary(payload: Optional[JournalCharActionPayload] = Body(default=None)):
    cid = (payload.character_id if payload else "") or brain.active_character_id
    return await living_memory_mgr.write_or_append_diary(cid, manual=True, notify_cb=_broadcast_ws)


@app.patch("/api/journal/diaries/{diary_id}")
async def api_update_char_diary(diary_id: str, payload: CharDiaryUpdatePayload):
    try:
        item = memory_store.update_character_diary(
            diary_id=diary_id,
            user_note=payload.user_note,
            title=payload.title,
            mood=payload.mood,
            content=payload.content,
        )
        if not item:
            return {"ok": False, "error": "日记不存在"}
        return {"ok": True, "diary": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/journal/diaries/{diary_id}")
async def api_delete_char_diary(diary_id: str):
    return {"ok": memory_store.delete_character_diary(diary_id)}


@app.post("/api/journal/growth/generate")
async def api_generate_char_growth(payload: Optional[JournalCharActionPayload] = Body(default=None)):
    cid = (payload.character_id if payload else "") or brain.active_character_id
    return await living_memory_mgr.reflect_character_growth(cid, manual=True, notify_cb=_broadcast_ws)


@app.patch("/api/journal/growth/{growth_id}")
async def api_update_char_growth(growth_id: str, payload: CharGrowthUpdatePayload):
    try:
        item = memory_store.update_character_growth(
            growth_id=growth_id,
            status=payload.status,
            enabled=payload.enabled,
            title=payload.title,
            content=payload.content,
        )
        if not item:
            return {"ok": False, "error": "成长记录不存在"}
        return {"ok": True, "growth": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/journal/growth/{growth_id}")
async def api_delete_char_growth(growth_id: str):
    return {"ok": memory_store.delete_character_growth(growth_id)}


@app.post("/api/journal/proactive-ping")
async def api_trigger_proactive_ping(payload: Optional[JournalCharActionPayload] = Body(default=None)):
    cid = (payload.character_id if payload else "") or brain.active_character_id
    res = await living_memory_mgr.generate_proactive_todo_ping(cid, force=True)
    if res.get("ok") and res.get("text"):
        await _broadcast_ws({
            "type": "proactive_trigger",
            "reason": "character_todo",
            "expression": "happy",
            "motion": "Tap",
            "text": res["text"],
        })
    return res


@app.delete("/api/memories/quirk-categories/{name}")
async def api_remove_quirk_category(name: str):
    cats = memory_store.remove_quirk_category(name)
    return {"ok": True, "quirk_categories": cats}


@app.post("/api/memories/quirks/{character_id}")
async def api_add_character_quirk(character_id: str, payload: CharacterQuirkPayload):
    try:
        added = memory_store.add_character_quirk(
            character_id=character_id,
            content=payload.content,
            category=payload.category or "小怪癖",
            reason=payload.reason or "",
            source="manual",
            create_snapshot=True,
        )
        return {"ok": True, "quirk": added}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.put("/api/memories/quirks/{quirk_id}")
async def api_update_character_quirk(quirk_id: str, payload: CharacterQuirkPayload):
    try:
        updated = memory_store.update_character_quirk(
            quirk_id=quirk_id,
            content=payload.content,
            category=payload.category,
            reason=payload.reason,
            create_snapshot=True,
        )
        if not updated:
            return {"ok": False, "error": "条目不存在"}
        return {"ok": True, "quirk": updated}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/memories/quirks/{quirk_id}")
async def api_delete_character_quirk(quirk_id: str):
    ok = memory_store.delete_character_quirk(quirk_id)
    return {"ok": ok}


@app.post("/api/memories/impression-drafts/{draft_id}/approve")
async def api_approve_impression_draft(draft_id: str):
    return memory_store.approve_impression_draft(draft_id)


@app.post("/api/memories/impression-drafts/{draft_id}/reject")
async def api_reject_impression_draft(draft_id: str):
    ok = memory_store.reject_impression_draft(draft_id)
    return {"ok": ok}


@app.get("/api/memories/settings")
async def api_get_memory_settings():
    return {
        "ok": True,
        "settings": memory_store.get_settings(),
        "index_stats": memory_store.get_index_stats(),
    }


@app.post("/api/memories/settings")
async def api_update_memory_settings(payload: MemorySettingsPayload):
    try:
        updated = memory_store.update_settings(payload.model_dump(exclude_none=True))
        return {"ok": True, "settings": updated}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/memories/test-ollama")
async def api_test_ollama(payload: OllamaTestPayload):
    return await asyncio.to_thread(test_ollama_connection, payload.base_url or "http://127.0.0.1:11434")


@app.get("/api/memories/drafts")
async def api_list_memory_drafts():
    return {"ok": True, "drafts": memory_store.list_drafts()}


@app.post("/api/memories/drafts/{draft_id}/approve")
async def api_approve_memory_draft(draft_id: str, payload: Optional[MemoryDraftApprovePayload] = None):
    try:
        edits = payload.model_dump(exclude_none=True) if payload else None
        return memory_store.approve_draft(draft_id, edits=edits)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/memories/drafts/{draft_id}")
async def api_reject_memory_draft(draft_id: str):
    return {"ok": memory_store.reject_draft(draft_id)}


@app.post("/api/memories/drafts/approve-all")
async def api_approve_all_memory_drafts():
    return memory_store.approve_all_drafts()


@app.post("/api/memories/drafts/clear")
async def api_clear_memory_drafts():
    return {"ok": True, "removed": memory_store.clear_drafts()}


@app.get("/api/memories/backups")
async def api_list_memory_backups():
    return {"ok": True, **memory_store.list_snapshots()}


@app.post("/api/memories/backups/snapshot")
async def api_create_memory_snapshot():
    snap = memory_store.create_snapshot(reason="manual")
    return {"ok": bool(snap), "snapshot": snap}


@app.post("/api/memories/backups/restore")
async def api_restore_memory_snapshot(payload: MemoryBackupRestorePayload):
    return memory_store.restore_snapshot(payload.backup_id)


@app.get("/api/memories/import/projects")
async def api_import_projects():
    return await asyncio.to_thread(living_memory_mgr.list_importable_projects)


@app.post("/api/memories/import/estimate")
async def api_import_estimate(payload: MemoryImportPayload):
    return await asyncio.to_thread(
        living_memory_mgr.estimate_history_import,
        payload.project_ids,
        payload.max_convs_per_project,
    )


@app.post("/api/memories/import/start")
async def api_import_start(payload: MemoryImportPayload):
    return await living_memory_mgr.start_history_import(
        project_ids=payload.project_ids,
        max_convs_per_project=payload.max_convs_per_project,
        character_id=payload.character_id or "",
        index_only=bool(payload.index_only),
    )


@app.get("/api/memories/import/status")
async def api_import_status():
    return {"ok": True, **living_memory_mgr.get_import_status()}


@app.post("/api/memories/import/cancel")
async def api_import_cancel():
    return living_memory_mgr.cancel_history_import()


@app.post("/api/memories/import/resume")
async def api_import_resume():
    return await living_memory_mgr.resume_history_import()


@app.post("/api/memories/import/discard-checkpoint")
async def api_import_discard_checkpoint():
    return living_memory_mgr.discard_import_checkpoint()


@app.get("/api/memories/search")
async def api_search_memories(q: str = "", character_id: str = ""):
    cid = character_id or brain.active_character_id
    core, recalled = memory_store.get_relevant_memories(cid, query_text=q, core_limit=0, recall_limit=8)
    cfg = memory_store.get_settings()
    archive_hits = memory_store.search_archive(
        q, limit=5, allowed_project_ids=cfg.get("authorized_project_ids") or [], min_score=0.18
    )
    return {"ok": True, "recalled": recalled, "archive_hits": archive_hits}


@app.post("/api/memories")
async def api_add_memory(payload: MemorySavePayload):
    try:
        item = memory_store.add_memory(
            content=payload.content,
            category=payload.category or "事实",
            scope=payload.scope or "global",
            pinned=bool(payload.pinned),
        )
        return {"ok": True, "memory": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.put("/api/memories/{mem_id}")
async def api_update_memory(mem_id: str, payload: MemoryUpdatePayload):
    try:
        item = memory_store.update_memory(
            mem_id=mem_id,
            content=payload.content,
            category=payload.category,
            scope=payload.scope,
            pinned=payload.pinned,
        )
        if not item:
            return {"ok": False, "error": "未找到该记忆"}
        return {"ok": True, "memory": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class MemoryBatchDeletePayload(BaseModel):
    ids: List[str] = []


@app.delete("/api/memories/{mem_id}")
async def api_delete_memory(mem_id: str):
    return {"ok": memory_store.delete_memory(mem_id)}


@app.post("/api/memories/batch-delete")
async def api_batch_delete_memories(payload: MemoryBatchDeletePayload):
    removed = memory_store.batch_delete_memories(payload.ids or [])
    return {"ok": True, "removed": removed}


@app.post("/api/characters")
async def api_save_character(payload: CharacterSavePayload):
    try:
        old_char = persona_mgr.get_character(payload.id) if payload.id else None
        old_base_agent = str((old_char or {}).get("base_agent") or "").strip()
        old_project_id = str((old_char or {}).get("agy_project_id") or "").strip()

        saved = persona_mgr.save_character(payload.model_dump())

        new_base_agent = str(saved.get("base_agent") or "").strip()
        new_project_id = str(saved.get("agy_project_id") or "").strip()
        session_reset = False
        if old_char and (old_base_agent != new_base_agent or old_project_id != new_project_id):
            removed = brain.invalidate_character_sessions(saved["id"])
            session_reset = removed > 0
        else:
            brain.notify_persona_updated(char_id=saved["id"], agent_name=new_base_agent)
        return {"ok": True, "character": saved, "session_reset": session_reset}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.delete("/api/characters/{char_id}")
async def api_delete_character(char_id: str):
    ok = persona_mgr.delete_character(char_id)
    if ok and brain.active_character_id == char_id:
        brain.switch_character("hajimi")
    elif ok and brain.active_persona_id == char_id:
        brain.switch_persona(brain.active_character_id)
    return {"ok": ok, "status": brain.get_status()}


@app.post("/api/brain/switch-character")
async def api_switch_character(payload: SwitchCharacterPayload):
    try:
        st = brain.switch_character(payload.character_id)
        return {"ok": True, "status": st}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/brain/switch-persona")
async def api_switch_persona(payload: SwitchPersonaPayload):
    try:
        st = brain.switch_persona(payload.persona_id)
        return {"ok": True, "status": st}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/metrics/overview")
async def api_metrics_overview():
    data = await asyncio.to_thread(
        metrics_scanner.get_overview, 15, dict(brain.sessions)
    )
    data["active_hajimi_conv_id"] = brain.get_status().get("conversation_id", "")
    return data


@app.get("/api/metrics/conversation/{conv_id}")
async def api_metrics_conversation(conv_id: str):
    # 防止路径穿越，仅允许常规会话 ID 字符
    safe_id = "".join(c for c in conv_id if c.isalnum() or c in ("-", "_"))
    if not safe_id:
        return {"ok": False, "messages": [], "steps": []}
    return await asyncio.to_thread(metrics_scanner.get_conversation_detail, safe_id)


@app.get("/api/media/{token}")
async def api_get_media(token: str, w: int = 0):
    """安全代理白名单登记过的本机图片/音频资源（支持 ?w=480 缩略图缓存）。"""
    result = await asyncio.to_thread(media_registry.read_media_bytes, token, w)
    if result is None:
        raise HTTPException(status_code=404, detail="媒体资源不存在或未登记")
    data, mime = result
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.post("/api/media/{token}/reveal")
async def api_reveal_media(token: str):
    """在 Windows 资源管理器中定位并选中原文件（仅限已登记的白名单媒体）。"""
    p = media_registry.resolve_token(token)
    if p is None:
        return {"ok": False, "error": "媒体资源不存在或未登记"}
    try:
        subprocess.Popen(["explorer", "/select,", str(p)])
        return {"ok": True, "path": str(p)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


class InputUploadBytesPayload(BaseModel):
    data_base64: str
    filename: str = ""
    mime_type: str = ""
    prefix: str = "upload"


class InputRegisterPathsPayload(BaseModel):
    paths: List[str]


class InputTranscribePayload(BaseModel):
    audio_base64: str
    filename: str = "voice.wav"
    mime_type: str = "audio/wav"
    engine: str = "agy"
    config: Dict[str, Any] = {}


class InputSttTestPayload(BaseModel):
    engine: str = "agy"
    config: Dict[str, Any] = {}


@app.post("/api/input/upload-bytes")
async def api_input_upload_bytes(payload: InputUploadBytesPayload):
    """接收前端上传的剪贴板图片、框选截图或录音二进制，落盘到临时目录并登记返回。"""
    import base64 as _b64

    raw_b64 = (payload.data_base64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        data = _b64.b64decode(raw_b64)
    except Exception as exc:
        return {"ok": False, "error": f"Base64 解码失败：{exc}"}
    try:
        item = await asyncio.to_thread(
            save_uploaded_bytes,
            data,
            payload.filename,
            payload.mime_type,
            payload.prefix,
            BASE_URL,
        )
        return {"ok": True, "item": item}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


@app.post("/api/input/register-paths")
async def api_input_register_paths(payload: InputRegisterPathsPayload):
    """批量校验并登记拖入或选择的本地文件路径。"""
    items = await asyncio.to_thread(register_local_paths, payload.paths, BASE_URL)
    return {"ok": True, "items": items}


@app.post("/api/input/transcribe")
async def api_input_transcribe(payload: InputTranscribePayload):
    """统一语音转文字 / AGY 音频通道入口。"""
    import base64 as _b64

    raw_b64 = (payload.audio_base64 or "").strip()
    if "," in raw_b64 and raw_b64.startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        audio_bytes = _b64.b64decode(raw_b64)
    except Exception as exc:
        return {"ok": False, "error": f"音频解码失败：{exc}"}
    return await asyncio.to_thread(
        transcribe_audio,
        audio_bytes,
        payload.filename,
        payload.mime_type,
        payload.engine,
        payload.config or {},
        BASE_URL,
    )


@app.post("/api/input/stt/test")
async def api_input_stt_test(payload: InputSttTestPayload):
    """测试当前语音引擎连通性或本地模型就绪状态。"""
    return await asyncio.to_thread(test_stt_connection, payload.engine, payload.config or {})


@app.get("/api/input/stt/status")
async def api_input_stt_status(local_model_dir: str = ""):
    """返回语音与云拼音预设清单、本地模型检测状态。"""
    local_st = await asyncio.to_thread(get_local_stt_status, local_model_dir)
    return {
        "ok": True,
        "stt_presets": STT_API_PRESETS,
        "pinyin_presets": PINYIN_CLOUD_PRESETS,
        "local_stt": local_st,
    }


# ==================== 统一语音网关（MOSS TTS + 无上限多 Key 轮换池 + 本地显存防爆） ====================

@app.get("/api/voice/status")
async def api_voice_status():
    return await asyncio.to_thread(voice_gateway.get_public_status)


@app.post("/api/voice/settings")
async def api_voice_settings(payload: Dict[str, Any] = Body(...)):
    return await asyncio.to_thread(voice_gateway.update_settings, payload)


@app.post("/api/voice/keys/add")
async def api_voice_keys_add(payload: Dict[str, Any] = Body(...)):
    raw_keys = payload.get("keys")
    if isinstance(raw_keys, str):
        raw_keys = [raw_keys]
    elif not isinstance(raw_keys, list):
        raw_keys = [str(payload.get("key") or "")]
    label_prefix = str(payload.get("label_prefix") or "MOSS Key").strip() or "MOSS Key"
    return await asyncio.to_thread(voice_gateway.add_api_keys, raw_keys, label_prefix)


@app.post("/api/voice/keys/delete")
async def api_voice_keys_delete(payload: Dict[str, Any] = Body(...)):
    return await asyncio.to_thread(voice_gateway.delete_api_key, str(payload.get("id") or ""))


@app.post("/api/voice/keys/toggle")
async def api_voice_keys_toggle(payload: Dict[str, Any] = Body(...)):
    return await asyncio.to_thread(
        voice_gateway.toggle_api_key,
        str(payload.get("id") or ""),
        bool(payload.get("enabled", True)),
    )


@app.post("/api/voice/keys/update")
async def api_voice_keys_update(payload: Dict[str, Any] = Body(...)):
    return await asyncio.to_thread(
        voice_gateway.update_api_key,
        str(payload.get("id") or ""),
        payload.get("voice_id"),
        payload.get("label"),
    )


@app.post("/api/voice/keys/reset")
async def api_voice_keys_reset():
    return await asyncio.to_thread(voice_gateway.reset_all_keys_health)


@app.post("/api/voice/synthesize")
async def api_voice_synthesize(payload: Dict[str, Any] = Body(...)):
    text = str(payload.get("text") or "")
    character_id = str(payload.get("character_id") or "")
    voice_id = str(payload.get("voice_id") or "")
    force_full = bool(payload.get("force_full", False))
    instruct = str(payload.get("instruct") or "")
    profile_id = str(payload.get("profile_id") or "")
    guidance_scale = str(payload.get("guidance_scale") or "")
    force_route = str(payload.get("force_route") or "")
    return await asyncio.to_thread(
        voice_gateway.synthesize_speech,
        text,
        character_id,
        voice_id,
        force_full,
        BASE_URL,
        instruct,
        profile_id,
        guidance_scale,
        force_route,
    )


@app.get("/api/voice/audio/{filename}")
async def api_voice_audio(filename: str):
    safe = Path(filename).name
    if not safe.startswith("tts_") or ".." in safe:
        raise HTTPException(status_code=400, detail="非法音频文件名")
    fp = TMP_TTS_DIR / safe
    if not fp.exists() or not fp.is_file():
        raise HTTPException(status_code=404, detail="音频缓存不存在")
    ext = fp.suffix.lower()
    ctype = "audio/wav" if ext == ".wav" else ("audio/ogg" if ext == ".ogg" else "audio/mpeg")
    return Response(content=fp.read_bytes(), media_type=ctype, headers={"Cache-Control": "no-store"})


@app.post("/api/voice/voicestudio/start")
async def api_voicestudio_start():
    return await asyncio.to_thread(voice_gateway.start_voicestudio_silent)


@app.post("/api/voice/voicestudio/stop")
async def api_voicestudio_stop():
    return await asyncio.to_thread(voice_gateway.stop_voicestudio)


@app.post("/api/voice/voicestudio/unload")
async def api_voicestudio_unload():
    return await asyncio.to_thread(voice_gateway.unload_voicestudio_models, "手动卸载")


@app.post("/api/voice/cache/cleanup")
async def api_voice_cache_cleanup():
    return await asyncio.to_thread(voice_gateway.cleanup_audio_caches)


@app.get("/api/input/pinyin")
async def api_input_pinyin(
    q: str = "",
    cloud: bool = False,
    preset: str = "google_cn",
    url: str = "",
    mode: str = "both",
):
    """自绘软键盘中文拼音候选词查询（本地 0 延迟秒出 + 国内直连云端异步补全）。"""
    return await asyncio.to_thread(query_pinyin_candidates, q, cloud, preset, url, mode)


@app.get("/api/input/windows")
async def api_input_windows():
    """返回当前桌面可见顶层窗口矩形清单（供截图工具自动识别窗口边界）。"""
    rects = await asyncio.to_thread(list_visible_window_rects)
    return {"ok": True, "windows": rects}


class CaptureScreenPayload(BaseModel):
    x: int = 0
    y: int = 0
    width: int = 1920
    height: int = 1080


@app.post("/api/input/capture-screen")
async def api_input_capture_screen(req: CaptureScreenPayload):
    """高速 Win32 GDI 截屏 + 顶层可见窗口嗅探（~60ms），消除 Electron desktopCapturer 卡顿。"""
    try:
        return await asyncio.to_thread(capture_screen_fast, req.x, req.y, req.width, req.height)
    except Exception as exc:
        return {"ok": False, "error": f"截屏失败：{exc}"}


class CropCapturePayload(BaseModel):
    token: str = ""
    x: int
    y: int
    width: int
    height: int


@app.post("/api/input/crop-capture")
async def api_input_crop_capture(req: CropCapturePayload):
    """从高速截屏内存原图无损裁剪 PNG。"""
    try:
        return await asyncio.to_thread(crop_cached_capture, req.token, req.x, req.y, req.width, req.height)
    except Exception as exc:
        return {"ok": False, "error": f"裁剪失败：{exc}"}


class SkinImportPayload(BaseModel):
    zip_path: str
    name: Optional[str] = None


def _decode_zip_member_name(info) -> str:
    """兼容 Windows 中文 GBK、日文 Shift-JIS 与 UTF-8 压缩包文件名。"""
    if info.flag_bits & 0x800:
        return info.filename
    raw = info.filename.encode("cp437")
    for enc in ("utf-8", "gbk", "shift_jis"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return info.filename


def _build_live2d_skin_manifest(target_dir: Path, skin_id: str, display_name: str) -> Optional[Dict[str, Any]]:
    """自动识别三类 Live2D 生态并生成统一 skin.json：
    1. BongoCat Mver (config.json + hand/0.png)
    2. ayangweb/BongoCat (resources/background.png + resources/left-keys/*.png)
    3. VTube Studio / 通用 Live2D (自动扫描 Exp3/*.exp3.json 与 Animation/*.motion3.json)
    """
    model_files = sorted(target_dir.rglob("*.model3.json"))
    if not model_files:
        return None

    def _model_rank(p: Path) -> tuple:
        s = str(p.relative_to(target_dir)).lower()
        return (
            0 if "standard" in s else 1,
            0 if "cat_model" in s else 1,
            len(p.parts),
        )

    model_files.sort(key=_model_rank)
    model_file = model_files[0]
    rel_model = model_file.relative_to(target_dir).as_posix()

    # 1. 检测 BongoCat Mver 特征
    config_files = sorted(target_dir.rglob("config.json"), key=lambda p: len(p.parts))
    rel_config = config_files[0].relative_to(target_dir).as_posix() if config_files else None

    hand_dirs = [
        p.parent for p in sorted(target_dir.rglob("0.png"), key=lambda x: len(x.parts))
        if "hand" in p.parent.name.lower() or "hand" in str(p.parent.relative_to(target_dir)).lower()
    ]
    rel_hand = hand_dirs[0].relative_to(target_dir).as_posix() if hand_dirs else None

    up_files = [
        p for p in sorted(target_dir.rglob("up.png"), key=lambda x: len(x.parts))
        if "standard" in str(p.relative_to(target_dir)).lower() or len(p.relative_to(target_dir).parts) <= 3
    ]
    rel_idle_hand = up_files[0].relative_to(target_dir).as_posix() if up_files else None

    # 2. 检测 ayangweb/BongoCat 特征（resources/background.png + resources/left-keys/*.png）
    bg_files = [
        p for p in sorted(target_dir.rglob("background.png"), key=lambda x: len(x.parts))
    ]
    rel_bg = bg_files[0].relative_to(target_dir).as_posix() if bg_files else None

    left_key_dirs = [
        p for p in sorted(target_dir.rglob("left-keys"), key=lambda x: len(x.parts))
        if p.is_dir() and any(p.glob("*.png"))
    ]
    rel_left_keys_dir = left_key_dirs[0].relative_to(target_dir).as_posix() if left_key_dirs else None
    left_keys_files = sorted(f.name for f in left_key_dirs[0].glob("*.png")) if left_key_dirs else []

    # 3. 判定是否为 BongoCat 模型
    is_bongocat = bool(rel_config or rel_hand or rel_left_keys_dir)
    if not is_bongocat:
        for probe in (model_file, *list(model_file.parent.glob("*.cdi3.json"))):
            try:
                txt = probe.read_text(encoding="utf-8", errors="ignore")
                if "BongoCat" in txt or "CatParamLeftHandDown" in txt or "ParamMouseX" in txt:
                    is_bongocat = True
                    break
            except Exception:
                pass

    # 4. 扫描独立 .exp3.json 表情文件（兼容 VTube Studio Exp3/ 目录未写入 model3.json 的情况）
    extra_expressions: List[Dict[str, str]] = []
    for exp_file in sorted(target_dir.rglob("*.exp3.json")):
        exp_name = exp_file.name[:-len(".exp3.json")]
        extra_expressions.append({
            "name": exp_name,
            "file": exp_file.relative_to(target_dir).as_posix(),
        })

    # 5. 扫描独立动作（IDLE.motion3.json + 全部 *.motion3.json）与 VTube Studio 参数映射（*.vtube.json）
    idle_motion_rel: Optional[str] = None
    extra_motions: List[Dict[str, str]] = []
    for mot_file in sorted(target_dir.rglob("*.motion3.json")):
        rel_mot = mot_file.relative_to(target_dir).as_posix()
        extra_motions.append({
            "name": mot_file.name[:-len(".motion3.json")],
            "file_name": mot_file.name,
            "file": rel_mot,
        })
        if not idle_motion_rel and "idle" in mot_file.name.lower():
            idle_motion_rel = rel_mot

    vtube_rel: Optional[str] = None
    for vts_file in sorted(target_dir.rglob("*.vtube.json")):
        vtube_rel = vts_file.relative_to(target_dir).as_posix()
        break

    bongocat_type = "ayangweb" if rel_left_keys_dir else ("mver" if is_bongocat else "none")
    slot_cfg: Dict[str, Any] = {
        "engine": "live2d",
        "scale": 1.0,
        "model_url": rel_model,
        "bongocat": is_bongocat,
        "bongocat_type": bongocat_type,
    }
    if rel_config:
        slot_cfg["config_url"] = rel_config
    if rel_hand:
        slot_cfg["hand_base_url"] = rel_hand
    if rel_idle_hand:
        slot_cfg["idle_hand_url"] = rel_idle_hand
    if rel_bg:
        slot_cfg["bg_url"] = rel_bg
    if rel_left_keys_dir:
        slot_cfg["left_keys_base_url"] = rel_left_keys_dir
        slot_cfg["left_keys_files"] = left_keys_files
    if extra_expressions:
        slot_cfg["extra_expressions"] = extra_expressions
    if extra_motions:
        slot_cfg["extra_motions"] = extra_motions
    if idle_motion_rel:
        slot_cfg["idle_motion_url"] = idle_motion_rel
    if vtube_rel:
        slot_cfg["vtube_url"] = vtube_rel

    return {
        "id": skin_id,
        "name": display_name,
        "author": "本地导入",
        "version": "1.0.0",
        "description": "一键导入的 Live2D 模型",
        "default_mode": "full",
        "slots": {
            "full": slot_cfg,
        },
    }


def _import_live2d_skin_zip(zip_path_str: str, custom_name: Optional[str] = None, forced_skin_id: Optional[str] = None) -> Dict[str, Any]:
    import shutil
    import time
    import zipfile

    zip_path = Path(zip_path_str).expanduser()
    if not zip_path.exists() or not zip_path.is_file():
        return {"ok": False, "error": "找不到指定的压缩包文件"}
    if zip_path.suffix.lower() != ".zip":
        return {"ok": False, "error": "目前仅支持导入 .zip 格式的模型压缩包"}

    display_name = (custom_name or zip_path.stem).strip() or "导入的 Live2D 模型"
    skin_id = forced_skin_id or f"imported-{int(time.time())}-{uuid.uuid4().hex[:6]}"
    target_dir = SKINS_DIR / skin_id
    if target_dir.exists() and forced_skin_id:
        shutil.rmtree(target_dir, ignore_errors=True)
    target_dir.mkdir(parents=True, exist_ok=True)

    skip_exts = {".psd", ".cmo3", ".can3", ".bak"}

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = []
            for info in zf.infolist():
                decoded = _decode_zip_member_name(info).replace("\\", "/").lstrip("/")
                if not decoded or decoded.startswith("__MACOSX/") or "/__MACOSX/" in decoded:
                    continue
                parts = [p for p in decoded.split("/") if p not in ("", ".")]
                if any(p == ".." for p in parts):
                    continue
                if not info.is_dir() and Path(parts[-1]).suffix.lower() in skip_exts:
                    continue
                members.append((info, parts))

            if not members:
                shutil.rmtree(target_dir, ignore_errors=True)
                return {"ok": False, "error": "压缩包是空的"}

            top_dirs = {parts[0] for _info, parts in members if len(parts) > 1}
            has_root_file = any(len(parts) == 1 and not info.is_dir() for info, parts in members)
            strip_prefix = next(iter(top_dirs)) if (len(top_dirs) == 1 and not has_root_file) else None

            for info, parts in members:
                rel_parts = parts[1:] if (strip_prefix and parts[0] == strip_prefix) else parts
                if not rel_parts:
                    continue
                dest = target_dir.joinpath(*rel_parts)
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)

        skin_manifest = _build_live2d_skin_manifest(target_dir, skin_id, display_name)
        if not skin_manifest:
            shutil.rmtree(target_dir, ignore_errors=True)
            return {
                "ok": False,
                "error": "压缩包里没找到 .model3.json，可能是加密包或非标准 Live2D 模型",
            }

        (target_dir / "skin.json").write_text(
            json.dumps(skin_manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        try:
            from avatar_registry import onboard_skin
            onboard_skin(SKINS_DIR, skin_id=skin_id, write_manifest=True)
        except Exception:
            pass
        skins = load_skins()
        created = next((s for s in skins if s.get("id") == skin_id), skin_manifest)
        return {"ok": True, "skin": created, "skins": skins}
    except zipfile.BadZipFile:
        shutil.rmtree(target_dir, ignore_errors=True)
        return {"ok": False, "error": "压缩包损坏或不是有效的 ZIP 文件"}
    except Exception as e:
        shutil.rmtree(target_dir, ignore_errors=True)
        return {"ok": False, "error": f"导入失败：{e}"}


@app.get("/api/skins")
async def api_skins():
    return {
        "core_url": f"{BASE_URL}/assets/core/live2dcubismcore.min.js",
        "default_skin": "hajimi-official",
        "skins": load_skins(),
    }


@app.post("/api/skins/import")
async def api_import_skin(payload: SkinImportPayload):
    return await asyncio.to_thread(_import_live2d_skin_zip, payload.zip_path, payload.name)


@app.get("/api/personas")
async def api_personas():
    return {
        "default_persona": "hajimi",
        "personas": load_personas(),
    }


ALLOWED_LOG_FILES = {
    "backend": PROJECT_ROOT / "logs" / "backend.log",
    "frontend": PROJECT_ROOT / "logs" / "frontend.log",
    "launcher": PROJECT_ROOT / "logs" / "launcher.log",
}


@app.get("/api/logs")
async def get_runtime_logs(name: str = "backend", lines: int = 200):
    target = ALLOWED_LOG_FILES.get(name, ALLOWED_LOG_FILES["backend"])
    lines = max(20, min(1000, int(lines)))
    if not target.exists():
        return {"name": name, "path": str(target), "content": "", "total_lines": 0}
    try:
        raw = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {"name": name, "path": str(target), "content": "", "total_lines": 0}
    tail = raw[-lines:]
    return {
        "name": name,
        "path": str(target),
        "content": "\n".join(tail),
        "total_lines": len(raw),
    }


@app.post("/api/logs/clear")
async def clear_runtime_logs(name: str = "backend"):
    target = ALLOWED_LOG_FILES.get(name)
    if not target:
        return {"ok": False}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("", encoding="utf-8")
        return {"ok": True}
    except OSError:
        return {"ok": False}


@app.post("/api/shutdown")
async def shutdown_server():
    """供桌面端点击退出时，优雅关闭无黑框后台服务，避免残留隐藏进程。"""
    async def _delayed_exit():
        await asyncio.sleep(0.25)
        os._exit(0)

    asyncio.create_task(_delayed_exit())
    return {"ok": True}


_active_ws_clients: set = set()
_watcher_task: Optional[asyncio.Task] = None
_proactive_task: Optional[asyncio.Task] = None


async def _journal_proactive_watcher() -> None:
    """按用户设定的节律，后台检查角色是否有手账待办想主动冒泡搭话（开启勿扰或刚聊过天时静默）"""
    while True:
        try:
            await asyncio.sleep(60.0)
            if not _active_ws_clients:
                continue
            res = await living_memory_mgr.generate_proactive_todo_ping(brain.active_character_id, force=False)
            if res.get("ok") and res.get("text"):
                await _broadcast_ws({
                    "type": "proactive_trigger",
                    "reason": "character_todo",
                    "expression": "happy",
                    "motion": "Tap",
                    "text": res["text"],
                })
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(60.0)


async def _broadcast_ws(payload: Dict[str, Any]) -> None:
    dead = []
    for client in list(_active_ws_clients):
        try:
            await client.send_json(payload)
        except Exception:
            dead.append(client)
    for d in dead:
        _active_ws_clients.discard(d)


async def _sync_active_and_bg_task_states() -> None:
    """切话题或新建话题后，立刻把新活跃会话的前景思考态 + 其他后台任务栈同步给前端"""
    if not _active_ws_clients:
        return
    try:
        st = brain.get_status()
        active_task = st.get("active_task")
        if active_task:
            await _broadcast_ws({"type": "task_status", **active_task, "busy": True})
        else:
            await _broadcast_ws({
                "type": "task_status",
                "active": False,
                "busy": False,
                "waiting_user": False,
                "elapsed_sec": 0,
                "stage_hint": "",
                "conversation_id": st.get("active_conversation_id") or "",
                "display_who": st.get("active_character_name") or "哈基米",
            })
        _, bg_list, _ = await asyncio.to_thread(brain.poll_background_tasks, {}, False)
        await _broadcast_ws({"type": "background_tasks", "tasks": bg_list})
    except Exception:
        pass


async def _agy_background_task_watcher() -> None:
    """后台监听除当前会话外的所有运行中任务（多任务工作气泡栈 + 完成提醒气泡）"""
    prev_running: Dict[str, Dict[str, Any]] = {}
    initialized = False
    last_sig = ""
    last_push_ts = 0.0
    while True:
        try:
            await asyncio.sleep(2.0)
            if not _active_ws_clients:
                initialized = False
                prev_running = {}
                last_sig = ""
                continue
            prev_running, bg_list, finished = await asyncio.to_thread(
                brain.poll_background_tasks, prev_running, initialized
            )
            initialized = True
            sig = json.dumps(
                [(t["id"], t["short_label"], t.get("waiting_user", False)) for t in bg_list],
                ensure_ascii=False,
            )
            now_ts = time.time()
            if sig != last_sig or (bg_list and now_ts - last_push_ts >= 12.0):
                last_sig = sig
                last_push_ts = now_ts
                await _broadcast_ws({"type": "background_tasks", "tasks": bg_list})

            for info in finished:
                source = info.get("source") or "agy_external"
                title = info.get("title") or "后台任务"
                short_lbl = info.get("short_label") or title
                proj = info.get("project_name") or ""
                if source == "pet_topic":
                    msg_text = f"「{short_lbl}」已经跑完啦，点右上角图标就能直接切回去看结果~"
                else:
                    prefix = f"【{proj}】" if proj else ""
                    msg_text = f"AGY 里的{prefix}「{title}」已经跑完啦，点右上角图标就能直接去看结果~"
                await _broadcast_ws({
                    "type": "agy_task_done",
                    "source": source,
                    "conversation_id": info.get("id") or "",
                    "title": title,
                    "project_name": proj,
                    "text": msg_text,
                })
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(2.5)


_input_watcher_task: Optional[asyncio.Task] = None
_input_watcher_mode: str = "cursor_only"
_tail_watcher_task: Optional[asyncio.Task] = None


async def _on_pet_turn_finished_global(turn_info: Dict[str, Any]) -> None:
    if turn_info and turn_info.get("user_text") and turn_info.get("assistant_text"):
        asyncio.create_task(
            living_memory_mgr.on_pet_turn_finished(
                conv_id=turn_info["conv_id"],
                project_id=turn_info["project_id"],
                project_name=turn_info["project_name"],
                user_text=turn_info["user_text"],
                assistant_text=turn_info["assistant_text"],
                character=turn_info["character"],
                notify_cb=_broadcast_ws,
            )
        )


async def _active_session_tail_watcher() -> None:
    """后台尾随监听当前桌宠活跃会话：捕获异步后台任务（如 ComfyUI 生图）完成后唤醒 AGY 产出的最终图文回复"""
    while True:
        try:
            await asyncio.sleep(1.8)
            if not _active_ws_clients:
                continue
            await brain.check_and_attach_active_session_wakeup(
                emit_cb=_broadcast_ws,
                on_turn_finished=_on_pet_turn_finished_global,
            )
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(2.5)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    global _watcher_task, _proactive_task, _input_watcher_task, _input_watcher_mode, _tail_watcher_task
    await ws.accept()
    _active_ws_clients.add(ws)
    if _watcher_task is None or _watcher_task.done():
        _watcher_task = asyncio.create_task(_agy_background_task_watcher())
    if _proactive_task is None or _proactive_task.done():
        _proactive_task = asyncio.create_task(_journal_proactive_watcher())
    if _tail_watcher_task is None or _tail_watcher_task.done():
        _tail_watcher_task = asyncio.create_task(_active_session_tail_watcher())
    if _input_watcher_task is None or _input_watcher_task.done():
        _input_watcher_task = asyncio.create_task(
            run_input_watcher(
                lambda: len(_active_ws_clients) > 0,
                _broadcast_ws,
                lambda: _input_watcher_mode,
            )
        )
    status = brain.get_status()
    active_who = (status.get("active_character_name") or "哈基米").strip()
    if status["online"]:
        greeting = (
            f"{active_who}已接通本机 Antigravity 大脑啦！（当前：{status['permission_label']}模式）"
        )
    else:
        greeting = (
            f"{active_who}上线啦！打开 Antigravity 桌面端就能立刻唤醒大脑哦~"
        )
    await ws.send_json(
        {
            "type": "proactive_trigger",
            "reason": "connected",
            "expression": "happy",
            "motion": "Tap",
            "text": greeting,
        }
    )
    # 断线重连状态重水合：若当前活跃会话仍有后台长任务在跑，立刻把实时工作态同步给前端
    if status.get("active_task"):
        await ws.send_json({"type": "task_status", **status["active_task"], "busy": True})
    try:
        _, init_bg_list, _ = await asyncio.to_thread(brain.poll_background_tasks, {}, False)
        await ws.send_json({"type": "background_tasks", "tasks": init_bg_list})
    except Exception:
        pass

    async def _on_turn_finished(turn_info: Dict[str, Any]) -> None:
        if turn_info and turn_info.get("user_text") and turn_info.get("assistant_text"):
            asyncio.create_task(
                living_memory_mgr.on_pet_turn_finished(
                    conv_id=turn_info["conv_id"],
                    project_id=turn_info["project_id"],
                    project_name=turn_info["project_name"],
                    user_text=turn_info["user_text"],
                    assistant_text=turn_info["assistant_text"],
                    character=turn_info["character"],
                    notify_cb=_broadcast_ws,
                )
            )

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = msg.get("type")
            if msg_type == "input_mode":
                req_mode = str(msg.get("mode") or "").strip().lower()
                if req_mode in ("full", "cursor_only"):
                    _input_watcher_mode = req_mode
                continue
            if msg_type == "brain_config":
                updated = brain.update_config(
                    permission_mode=msg.get("permission_mode"),
                    model_tier=msg.get("model_tier"),
                )
                await ws.send_json({"type": "brain_status", **updated})
            elif msg_type == "new_session":
                updated = brain.reset_session()
                await ws.send_json({"type": "brain_status", **updated})
                asyncio.create_task(_sync_active_and_bg_task_states())
            elif msg_type == "user_message":
                text = msg.get("text", "")
                interaction = msg.get("interaction", "chat")
                persona_id = msg.get("persona_id", "hajimi")
                perm_mode = msg.get("permission_mode")
                model_tier = msg.get("model_tier")
                attachments = msg.get("attachments") or []

                brain.last_completed_turn = None
                asyncio.create_task(
                    brain.dispatch_user_message(
                        text=text,
                        emit_cb=_broadcast_ws,
                        on_turn_finished=_on_turn_finished,
                        interaction=interaction,
                        persona_id=persona_id,
                        permission_mode=perm_mode,
                        model_tier=model_tier,
                        attachments=attachments,
                    )
                )
    except WebSocketDisconnect:
        return
    finally:
        _active_ws_clients.discard(ws)
