"""
哈基米大脑模块（阶段二：接入本机 Antigravity / AGY 原生大脑）
特性：
1. 自动扫描本机 ~/.gemini/antigravity/daemon/hub_*.json，校验 PID 存活，重启 AGY 换端口也能自动重连。
2. 三档权限自由切换（companion 纯陪伴 / readonly 只读助手 / full 完全体 AGY），映射对应 AGY 专属角色档。
3. 模型档位支持 auto（跟随 AGY 当前设置）以及手动切换 flash_lite / flash / pro。
4. 自动复用同一条带 hajimi-pet 标签的专属会话实现多轮连贯对话，也支持一键开启新话题。
5. 严格解析 [happy]/[haqi]/[shy]/[caring]/[curious]/[sleepy] 情绪标签；长回复自动提炼首段重点送气泡，并标记 has_full_reply 供一键跳转 AGY 看全文。
"""
import asyncio
import ctypes
import hashlib
import json
import logging
import os
import re
import socket
import subprocess
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, AsyncGenerator, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("hajimi.agy_brain")

from persona_manager import PersonaManager
from memory_store import MemoryStore
from media_parser import extract_pet_control_sequence, parse_rich_message, strip_pet_control_tags
from multimodal_input import build_agy_media_payload


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
PERSONAS_DIR = PROJECT_ROOT / "packs" / "personas"
SESSION_STATE_PATH = DATA_DIR / "agy_session.json"

USER_HOME = Path.home()
AGY_DAEMON_DIR = USER_HOME / ".gemini" / "antigravity" / "daemon"
AGY_BRAIN_DIR = USER_HOME / ".gemini" / "antigravity" / "brain"
AGY_AGENTS_DIR = USER_HOME / ".gemini" / "config" / "agents"
AGY_LS_EXE = (
    Path(os.environ.get("LOCALAPPDATA", str(USER_HOME / "AppData" / "Local")))
    / "Programs"
    / "Antigravity"
    / "resources"
    / "bin"
    / "language_server.exe"
)

PERMISSION_PROFILES: Dict[str, Dict[str, str]] = {
    "companion": {
        "profile": "hajimi-companion",
        "label": "纯陪伴",
        "title": "哈基米桌宠 · 纯陪伴",
    },
    "readonly": {
        "profile": "hajimi-readonly",
        "label": "只读助手",
        "title": "哈基米桌宠 · 只读助手",
    },
    "full": {
        "profile": "hajimi-full",
        "label": "完全体 AGY",
        "title": "哈基米桌宠 · 完全体",
    },
}

LEGACY_FAKE_MODELS = {"flash_lite", "flash", "pro"}
VALID_EMOTIONS = {"happy", "haqi", "shy", "caring", "curious", "sleepy"}
EMOTION_RE = re.compile(r"^\s*\[([a-zA-Z_]+)\]\s*")


def _normalize_model_id(model_id: Optional[str]) -> str:
    raw = (model_id or "").strip()
    if not raw or raw in LEGACY_FAKE_MODELS:
        return "auto"
    return raw


def fetch_agy_models(hub: Optional[Dict[str, Any]] = None, timeout: float = 4.0) -> List[Dict[str, Any]]:
    """实时从本机 Antigravity 拉取真实模型清单、解锁状态与剩余额度"""
    active = hub or _discover_active_hub()
    if not active or not active.get("httpPort"):
        return []
    url = f"http://127.0.0.1:{active['httpPort']}/exa.language_server_pb.LanguageServerService/GetUserStatus"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
    }
    csrf = active.get("csrfToken") or ""
    if csrf:
        headers["X-Codeium-Csrf-Token"] = csrf
    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return []

    us = data.get("userStatus") or {}
    user_tier = str(((us.get("planStatus") or {}).get("planInfo") or {}).get("teamsTier") or "")
    configs = ((us.get("cascadeModelConfigData") or {}).get("clientModelConfigs")) or []
    out: List[Dict[str, Any]] = []
    for m in configs:
        if not isinstance(m, dict):
            continue
        moa = m.get("modelOrAlias") or {}
        mid = str(moa.get("model") or moa.get("alias") or "").strip()
        label = str(m.get("label") or mid).strip()
        if not mid:
            continue
        allowed = m.get("allowedTiers") or []
        tier_ok = (not allowed) or (not user_tier) or (user_tier in allowed)
        disabled = bool(m.get("disabled"))
        unlocked = (not disabled) and tier_ok
        quota = m.get("quotaInfo") or {}
        rem = quota.get("remainingFraction")
        quota_pct = int(round(float(rem) * 100)) if isinstance(rem, (int, float)) else None
        out.append({
            "id": mid,
            "label": label,
            "unlocked": unlocked,
            "lock_reason": "" if unlocked else "未解锁",
            "quota_pct": quota_pct,
            "tag": str(m.get("tagTitle") or ""),
        })
    return out

STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            handle = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid)
            )
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok and code.value == STILL_ACTIVE)
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _is_port_open(port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _discover_active_hub() -> Optional[Dict[str, Any]]:
    """查找当前正在运行的 Antigravity language_server 对应的 hub_*.json"""
    if not AGY_DAEMON_DIR.exists():
        return None
    candidates = sorted(
        AGY_DAEMON_DIR.glob("hub_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for f in candidates:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            pid = int(data.get("pid", 0))
            port = int(data.get("httpPort", 0))
            token = str(data.get("csrfToken", ""))
            if port > 0 and token and _is_pid_alive(pid) and _is_port_open(port):
                return {
                    "pid": pid,
                    "httpPort": port,
                    "httpsPort": int(data.get("httpsPort", 0)),
                    "lsVersion": str(data.get("lsVersion", "")),
                    "csrfToken": token,
                }
        except Exception:
            continue
    return None


def _call_language_server_service(
    hub: Dict[str, Any], method: str, payload: Dict[str, Any], timeout: float = 15.0
) -> Dict[str, Any]:
    url = f"http://127.0.0.1:{hub['httpPort']}/exa.language_server_pb.LanguageServerService/{method}"
    headers = {
        "Content-Type": "application/json",
        "Connect-Protocol-Version": "1",
    }
    csrf = hub.get("csrfToken") or ""
    if csrf:
        headers["X-Codeium-Csrf-Token"] = csrf
        headers["x-antigravity-csrf-token"] = csrf
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _find_agent_script_item(hub: Dict[str, Any], agent_name: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """从本机 AGY 拉取指定主 Agent 的完整 AgentScriptItem 与 file:// 路径 URI"""
    target = (agent_name or "").strip()
    if not target:
        return None, ""
    try:
        gs = _call_language_server_service(hub, "GetAgentScripts", {}, 8.0)
        for item in gs.get("agentCustomizations") or []:
            if not isinstance(item, dict):
                continue
            ag = item.get("agent")
            if isinstance(ag, dict) and str(ag.get("name") or "").strip() == target:
                return ag, str(item.get("path") or "").strip()
        for ag in gs.get("agentScripts") or []:
            if isinstance(ag, dict) and str(ag.get("name") or "").strip() == target:
                md_path = AGY_AGENTS_DIR / f"{target}.md"
                uri = md_path.resolve().as_uri() if md_path.exists() else ""
                return ag, uri
    except Exception:
        pass
    md_path = AGY_AGENTS_DIR / f"{target}.md"
    return None, (md_path.resolve().as_uri() if md_path.exists() else "")


def _resolve_plan_model(hub: Dict[str, Any], model: str = "auto") -> str:
    """将 'auto' 解析为本机 AGY 当前默认解锁模型 ID（SendUserCascadeMessage 必填 planModel）"""
    m = (model or "").strip()
    if m and m != "auto":
        return m
    try:
        raw = _call_language_server_service(hub, "GetCascadeModelConfigData", {}, 5.0)
        dom = ((raw.get("defaultOverrideModelConfig") or {}).get("modelOrAlias") or {}).get("model")
        if dom:
            return str(dom).strip()
    except Exception:
        pass
    try:
        for item in fetch_agy_models(hub):
            if item.get("unlocked") and item.get("id"):
                return str(item["id"]).strip()
    except Exception:
        pass
    return ""


def _build_cascade_config(hub: Dict[str, Any], perm_mode: str, model: str = "auto") -> Dict[str, Any]:
    """构造 AGY CascadeConfig，确保右下角权限模式（完全体 -> 自动放行 EAGER）与模型档位生效"""
    policy = (
        "CASCADE_COMMANDS_AUTO_EXECUTION_EAGER"
        if perm_mode == "full"
        else "CASCADE_COMMANDS_AUTO_EXECUTION_OFF"
    )
    planner_cfg: Dict[str, Any] = {
        "toolConfig": {
            "runCommand": {
                "autoCommandConfig": {
                    "autoExecutionPolicy": policy,
                }
            }
        }
    }
    resolved_model = _resolve_plan_model(hub, model)
    if resolved_model:
        planner_cfg["planModel"] = resolved_model
    return {
        "plannerConfig": planner_cfg,
        "executorConfig": {"useCoreDirect": True},
    }


def _sync_project_permission_preset(
    hub: Dict[str, Any], project_id: str, perm_mode: str
) -> bool:
    """将桌宠权限档位同步写入 AGY 项目的 permissionPreset / autoExecutionPolicy / artifactReviewMode"""
    pid = (project_id or "").strip()
    if not hub or not pid:
        return False
    try:
        res = _call_language_server_service(hub, "ReadProject", {"id": pid}, 5.0)
        proj = res.get("project")
        if not isinstance(proj, dict) or not proj.get("id"):
            return False
        settings = dict(proj.get("settings") or {})
        if perm_mode == "full":
            settings["permissionPreset"] = "AGENT_PERMISSION_PRESET_TURBO"
            settings["autoExecutionPolicy"] = "CASCADE_COMMANDS_AUTO_EXECUTION_EAGER"
            settings["artifactReviewMode"] = "ARTIFACT_REVIEW_MODE_TURBO"
        else:
            settings["permissionPreset"] = "AGENT_PERMISSION_PRESET_REQUEST_REVIEW"
            settings["autoExecutionPolicy"] = "CASCADE_COMMANDS_AUTO_EXECUTION_OFF"
            settings["artifactReviewMode"] = "ARTIFACT_REVIEW_MODE_ALWAYS"
        proj["settings"] = settings
        _call_language_server_service(hub, "UpdateProject", {"project": proj}, 5.0)
        return True
    except Exception:
        return False


def _sync_conversation_permission_preset(
    hub: Dict[str, Any], conv_id: str, perm_mode: str
) -> bool:
    """将桌宠权限档位同步写入 AGY 会话的 annotations.permissionPreset（真正控制右下角 Request Review / Turbo 放行门）"""
    cid = (conv_id or "").strip()
    if not hub or not cid:
        return False
    preset = (
        "AGENT_PERMISSION_PRESET_TURBO"
        if perm_mode == "full"
        else "AGENT_PERMISSION_PRESET_REQUEST_REVIEW"
    )
    try:
        _call_language_server_service(
            hub,
            "UpdateConversationAnnotations",
            {
                "cascadeId": cid,
                "annotations": {"permissionPreset": preset},
                "mergeAnnotations": True,
            },
            5.0,
        )
        return True
    except Exception:
        return False


def _call_conversation_service(
    hub: Dict[str, Any], method: str, payload: Dict[str, Any], timeout: float = 8.0
) -> Dict[str, Any]:
    url = f"http://127.0.0.1:{hub['httpPort']}/product.v1.ConversationService/{method}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": hub["csrfToken"],
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _run_agentapi(hub: Dict[str, Any], args: List[str], timeout: float = 25.0) -> Dict[str, Any]:
    if not AGY_LS_EXE.exists():
        raise FileNotFoundError(f"未找到 Antigravity 核心程序：{AGY_LS_EXE}")
    env = os.environ.copy()
    env["ANTIGRAVITY_LS_ADDRESS"] = f"127.0.0.1:{hub['httpPort']}"
    env["ANTIGRAVITY_CSRF_TOKEN"] = hub["csrfToken"]

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    res = subprocess.run(
        [str(AGY_LS_EXE), "agentapi", *args],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=creationflags,
    )
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        raise RuntimeError(f"agentapi 调用失败（code={res.returncode}）：{err[:240]}")
    out = (res.stdout or "").strip()
    return json.loads(out) if out.startswith("{") else {"raw": out}


def _read_transcript_rows(conv_id: str) -> List[Dict[str, Any]]:
    logs_dir = AGY_BRAIN_DIR / conv_id / ".system_generated" / "logs"
    for name in ("transcript_full.jsonl", "transcript.jsonl"):
        p = logs_dir / name
        if p.exists():
            rows: List[Dict[str, Any]] = []
            try:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        continue
                return rows
            except Exception:
                continue
    return []


ACT_TAG_RE = re.compile(r"^\s*\[(?:act|action)\s*:\s*([^\]]+)\]\s*", re.IGNORECASE)
MOOD_TAG_RE = re.compile(r"^\s*\[(?:emotion|mood)\s*:\s*([a-zA-Z0-9_-]+)\]\s*", re.IGNORECASE)


# 丰富表情与中英文情绪别名 -> (基础情绪6选1, 精确立绘表情提示词)
EXPRESSION_ALIAS_MAP: Dict[str, Tuple[str, str]] = {
    # 直接对应模型表情名
    "脸红": ("shy", "脸红"),
    "害羞": ("shy", "脸红"),
    "羞": ("shy", "脸红"),
    "blush": ("shy", "脸红"),
    "embarrassed": ("shy", "脸红"),
    "爱心眼": ("happy", "爱心"),
    "爱心": ("happy", "爱心"),
    "心动": ("happy", "爱心"),
    "花痴": ("happy", "爱心"),
    "love": ("happy", "爱心"),
    "heart": ("happy", "爱心"),
    "兔牙": ("happy", "兔牙"),
    "得意": ("happy", "兔牙"),
    "坏笑": ("happy", "兔牙"),
    "开心": ("happy", "＞＜"),
    "高兴": ("happy", "＞＜"),
    "大笑": ("happy", "＞＜"),
    "兴奋": ("happy", "＞＜"),
    "＞＜": ("happy", "＞＜"),
    "><": ("happy", "＞＜"),
    "laugh": ("happy", "＞＜"),
    "excited": ("happy", "＞＜"),
    "proud": ("happy", "兔牙"),
    "黑脸": ("haqi", "黑脸"),
    "生气": ("haqi", "黑脸"),
    "发火": ("haqi", "黑脸"),
    "炸毛": ("haqi", "黑脸"),
    "angry": ("haqi", "黑脸"),
    "mad": ("haqi", "黑脸"),
    "pout": ("haqi", "黑脸"),
    "屑屑眼": ("haqi", "屑"),
    "屑": ("haqi", "屑"),
    "嫌弃": ("haqi", "屑"),
    "无语": ("haqi", "屑"),
    "傲娇": ("haqi", "屑"),
    "调侃": ("haqi", "屑"),
    "smug": ("haqi", "屑"),
    "tease": ("haqi", "屑"),
    "speechless": ("haqi", "屑"),
    "圈圈眼": ("curious", "圈圈"),
    "圈圈": ("curious", "圈圈"),
    "惊讶": ("curious", "圈圈"),
    "吃惊": ("curious", "圈圈"),
    "懵": ("curious", "圈圈"),
    "晕": ("curious", "圈圈"),
    "加载": ("curious", "加载"),
    "思考": ("curious", "加载"),
    "shock": ("curious", "圈圈"),
    "confused": ("curious", "圈圈"),
    "thinking": ("curious", "加载"),
    "流泪": ("sleepy", "流泪"),
    "落泪": ("sleepy", "流泪"),
    "哭": ("sleepy", "流泪"),
    "委屈": ("sleepy", "流泪"),
    "难过": ("sleepy", "流泪"),
    "伤心": ("sleepy", "流泪"),
    "sad": ("sleepy", "流泪"),
    "cry": ("sleepy", "流泪"),
    "流冷汗": ("sleepy", "冷汗"),
    "冷汗": ("sleepy", "冷汗"),
    "汗": ("sleepy", "冷汗"),
    "尴尬": ("sleepy", "冷汗"),
    "心虚": ("sleepy", "冷汗"),
    "慌": ("sleepy", "冷汗"),
    "sweat": ("sleepy", "冷汗"),
    "awkward": ("sleepy", "冷汗"),
    "温柔": ("caring", "兔牙"),
    "安慰": ("caring", "兔牙"),
    "心疼": ("caring", "流泪"),
    "撒娇": ("caring", "＞＜"),
    "困": ("sleepy", "冷汗"),
    "晚安": ("caring", "＞＜"),
}


def _infer_emotion_from_text(text: str) -> str:
    """当回复未显式附带 [mood:xxx] 标签时，根据中文语境自动推断情绪，避免单一情绪垄断。"""
    t = (text or "").strip()
    if not t:
        return "happy"
    if any(k in t for k in ("生气", "哼！", "过分", "欺负", "坏蛋", "罚你", "不理你", "气死", "讨厌", "滚", "无语")):
        return "haqi"
    if any(k in t for k in ("困", "好累", "打哈欠", "晚安", "睡着", "迷糊", "冷汗", "尴尬", "委屈", "难过")):
        return "sleepy"
    if any(k in t for k in ("害羞", "脸红", "讨厌啦", "别这样", "不好意思", "羞死")):
        return "shy"
    if any(k in t for k in ("辛苦", "早点睡", "注意休息", "抱抱", "摸摸头", "心疼", "陪着你", "别累")):
        return "caring"
    if any(k in t for k in ("？", "?", "怎么", "好奇", "查一下", "看看", "原来如此", "居然")):
        return "curious"
    return "happy"


def _normalize_emotion_and_hint(raw_emotion: str, clean_text: str) -> Tuple[str, str]:
    """将任意中英文 [mood:xxx] 归一化为 (基础情绪, 精确表情提示词)，不再丢弃具体表情指令。"""
    raw = (raw_emotion or "").strip().lower()
    if raw in VALID_EMOTIONS:
        return raw, ""
    if raw in EXPRESSION_ALIAS_MAP:
        return EXPRESSION_ALIAS_MAP[raw]
    # 模糊包含匹配（例如 [mood:大黑脸]、[mood:有点无语]、[mood:害羞脸红]）
    for alias, mapped in EXPRESSION_ALIAS_MAP.items():
        if alias and alias in raw:
            return mapped
    return _infer_emotion_from_text(clean_text), ""


def _build_expression_queue(
    raw_emotions: List[Dict[str, Any]],
    clean_text: str,
) -> List[Dict[str, Any]]:
    """将单轮回复中解析出的所有表情标签按顺序归一化为前端可依次播放的表情队列。"""
    queue: List[Dict[str, Any]] = []
    for item in raw_emotions or []:
        raw = str((item or {}).get("raw") or "").strip()
        if not raw:
            continue
        emo, hint = _normalize_emotion_and_hint(raw, clean_text)
        # 相邻完全一致的表情去重，避免无意义重复触发
        if queue and queue[-1]["expression"] == emo and queue[-1]["expr_hint"] == (hint or ""):
            continue
        queue.append(
            {
                "expression": emo,
                "expr_hint": hint or "",
                "raw": raw,
                "char_offset": int((item or {}).get("char_offset") or 0),
                "ratio": float((item or {}).get("ratio") or 0.0),
                "explicit": True,
                "intensity": "full",
            }
        )
        if len(queue) >= 6:
            break

    if not queue:
        emo, hint = _normalize_emotion_and_hint("", clean_text)
        queue.append(
            {
                "expression": emo,
                "expr_hint": hint or "",
                "raw": "",
                "char_offset": 0,
                "ratio": 0.0,
                "explicit": False,
                "intensity": "light",
            }
        )
    return queue


def _parse_emotion(text: str) -> Tuple[str, str, str]:
    """统一剥离所有隐形 [mood:xxx]/[emotion:xxx] 与 [act:xxx] 演出标签，返回 (emotion, action, clean_body)。"""
    raw_emotion, action, cleaned = strip_pet_control_tags(text)
    emotion, _hint = _normalize_emotion_and_hint(raw_emotion, cleaned)
    return emotion, action, cleaned


def _summarize_for_bubble(
    full_text: str,
    display_who: str = "桌宠",
    has_images: bool = False,
    has_audios: bool = False,
) -> Tuple[str, bool]:
    """
    全文直出气泡（不再截断成摘要、不再强弹“去 AGY 看全文”文字按钮）：
    - 仅做轻量 Markdown 视觉清洗，完整保留全文，超高度上限后由气泡内滚动条承载；
    - 纯语音条返回空文本，由前端头顶浮窗直接渲染独立语音条（绝不误报“发来图片啦”）；
    - 纯图片回复保留简短提示文案。
    """
    text = (full_text or "").strip()
    if not text:
        if has_audios and not has_images:
            return "", False
        if has_images:
            return "发来图片啦，点下面缩略图可以看大图~", False
        return f"（{display_who}歪了歪头，好像在发呆……）", False

    pretty = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    return pretty, False


_TOPIC_FILLER_PREFIX_RE = re.compile(
    r"^(?:请(?:你)?|麻烦(?:你)?|帮我|给我|能不能|可以|想要|我想|我要|哈基米|大肥鱼|喂|嗨|你好|哈喽|嗯|呃|那个|就是)[，,、\s]*",
    re.IGNORECASE,
)
_PET_TOPIC_PREFIX_RE = re.compile(
    r"^(桌宠\s*·\s*[^·]+?\s*·\s*\d{2}-\d{2}\s+\d{2}:\d{2}\s*·\s*)(.+)$"
)


def _extract_initial_topic_tag(user_text: str, interaction: str = "chat") -> str:
    """方案 A：建新话题时直接从用户首句提炼 8~12 字内容标签，零延迟生效。"""
    if interaction == "poke":
        return "桌面互动"
    s = re.sub(r"[\r\n\t]+", " ", str(user_text or "")).strip()
    if not s:
        return "日常聊天"
    for _ in range(3):
        nxt = _TOPIC_FILLER_PREFIX_RE.sub("", s).strip()
        if nxt == s or not nxt:
            break
        s = nxt
    s = re.sub(r"[。！？!?~～，,、；;：:\"'`（）()\[\]【】<>《》]+", " ", s).strip()
    s = re.sub(r"\s+", " ", s)
    if not s:
        return "日常聊天"
    return s[:12].strip() or "日常聊天"


def _build_pet_topic_title(char_name: str, tag: str, ts_str: str = "") -> str:
    """统一话题命名规范：桌宠 · {角色名} · {MM-DD HH:mm} · {内容标签}"""
    who = (char_name or "桌宠").strip() or "桌宠"
    stamp = (ts_str or time.strftime("%m-%d %H:%M")).strip()
    clean_tag = re.sub(r"[\r\n\t]+", " ", str(tag or "")).strip(" ·-—:：")[:16] or "日常聊天"
    return f"桌宠 · {who} · {stamp} · {clean_tag}"


def _has_pending_async_bg_task(rows: List[Dict[str, Any]], baseline_si: int) -> bool:
    """检测本轮是否有已派发但尚未回调结束的 AGY 异步后台任务（如 ComfyUI 生图），
    用于让后台工作呼吸徽章在 ComfyUI 渲染几十秒期间持续亮着不中断。
    """
    launched = 0
    finished = 0
    for r in rows:
        si = int(r.get("step_index", -1))
        if si <= baseline_si:
            continue
        content = str(r.get("content") or "")
        if "Tool is running as a background task" in content:
            launched += 1
        elif re.search(
            r'Task\s+id\s+["“][^"”]+["”]\s+(?:finished|was\s+canceled|canceled|cancelled|failed|errored|timed\s+out|stopped|completed)\b',
            content,
            re.IGNORECASE,
        ):
            finished += 1
    return launched > finished


class HajimiBrain:
    def __init__(
        self,
        persona_mgr: Optional[PersonaManager] = None,
        memory_store: Optional[MemoryStore] = None,
    ) -> None:
        self.mode = "agy_native_phase3"
        self.persona_mgr = persona_mgr or PersonaManager()
        self.memory_store = memory_store or MemoryStore()
        self.permission_mode = "full"
        self.model_tier = "auto"
        self.active_character_id = "hajimi"
        self.active_persona_id = "hajimi"
        self._persona_hot_swapped = False
        self.cross_project_persona = False
        self.agy_task_notify = True
        self._pet_turn_in_progress = False
        self._pet_active_conv_ids: set = set()
        self._pet_recent_finish: Dict[str, float] = {}
        self._last_pet_finish_ts = 0.0
        self._active_watchers: Dict[str, Dict[str, Any]] = {}
        self._conv_last_emitted_si: Dict[str, int] = {}
        self._conv_last_traj_count: Dict[str, int] = {}
        self._conv_emitted_hashes: Dict[str, set] = {}
        self._bg_task_first_seen: Dict[str, float] = {}
        self._conv_title_cache: Dict[str, str] = {}
        self._annotations_dir: Path = Path(
            os.environ.get("ANTIGRAVITY_ANNOTATIONS_DIR")
            or (Path.home() / ".gemini" / "antigravity" / "annotations")
        )
        self.sessions: Dict[str, str] = {}  # key: session_key -> conversation_id
        self.archived_conversations: set = set()  # 仅桌宠侧隐藏归档的会话 ID（AGY 原记录完全保留）
        self._lock = asyncio.Lock()
        self._load_state()

    def _session_key(self, char_id: Optional[str] = None, perm: Optional[str] = None) -> str:
        cid = char_id or self.active_character_id or "hajimi"
        p = perm if perm in PERMISSION_PROFILES else self.permission_mode
        if cid.startswith("agy:"):
            return cid
        return f"{cid}:{p}"

    def _load_state(self) -> None:
        try:
            if SESSION_STATE_PATH.exists():
                data = json.loads(SESSION_STATE_PATH.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    pm = data.get("permission_mode")
                    if pm in PERMISSION_PROFILES:
                        self.permission_mode = pm
                    mt = data.get("model_tier")
                    if isinstance(mt, str) and mt.strip():
                        self.model_tier = _normalize_model_id(mt)
                    ac = data.get("active_character_id")
                    if ac == "agy:my-custom-agent":
                        ac = "hajimi"
                    if isinstance(ac, str) and ac and self.persona_mgr.get_character(ac):
                        self.active_character_id = ac
                    ap = data.get("active_persona_id")
                    if ap == "agy:my-custom-agent":
                        ap = "hajimi"
                    if isinstance(ap, str) and ap and self.persona_mgr.get_character(ap):
                        self.active_persona_id = ap
                    else:
                        self.active_persona_id = self.active_character_id
                    if isinstance(data.get("cross_project_persona"), bool):
                        self.cross_project_persona = bool(data.get("cross_project_persona"))
                    if isinstance(data.get("agy_task_notify"), bool):
                        self.agy_task_notify = bool(data.get("agy_task_notify"))
                    sess = data.get("sessions")
                    if isinstance(sess, dict):
                        migrated: Dict[str, str] = {}
                        for k, v in sess.items():
                            if not v:
                                continue
                            if k == "agy:my-custom-agent":
                                migrated[f"hajimi:{self.permission_mode}"] = str(v)
                            elif k in PERMISSION_PROFILES:
                                migrated[f"hajimi:{k}"] = str(v)
                            else:
                                migrated[str(k)] = str(v)
                        self.sessions = migrated
                    arch = data.get("archived_conversations")
                    if isinstance(arch, list):
                        self.archived_conversations = {str(x).strip() for x in arch if str(x or "").strip()}
        except Exception:
            pass

    def _save_state(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            SESSION_STATE_PATH.write_text(
                json.dumps(
                    {
                        "permission_mode": self.permission_mode,
                        "model_tier": self.model_tier,
                        "active_character_id": self.active_character_id,
                        "active_persona_id": self.active_persona_id,
                        "cross_project_persona": self.cross_project_persona,
                        "agy_task_notify": self.agy_task_notify,
                        "sessions": self.sessions,
                        "archived_conversations": sorted(self.archived_conversations),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _get_active_character(self) -> Dict[str, Any]:
        return (
            self.persona_mgr.get_character(self.active_character_id)
            or self.persona_mgr.get_character("hajimi")
            or {"id": "hajimi", "name": "哈基米", "source": "builtin", "system_prompt": "", "nickname_for_user": "主人"}
        )

    def _get_active_persona(self) -> Dict[str, Any]:
        return (
            self.persona_mgr.get_character(self.active_persona_id)
            or self._get_active_character()
        )

    def _resolve_conversation_title(self, conv_id: str) -> str:
        """解析会话实时标题：优先内存缓存，其次读取 AGY annotation pbtxt"""
        cid = (conv_id or "").strip()
        if not cid:
            return ""
        cached = self._conv_title_cache.get(cid)
        if cached:
            return cached
        ann_path = self._annotations_dir / f"{cid}.pbtxt"
        try:
            if ann_path.is_file():
                raw = ann_path.read_text(encoding="utf-8", errors="replace")
                m = re.search(r'(?:^|\n)\s*title\s*:\s*"((?:\\.|[^"\\])*)"', raw)
                if m:
                    decoded = (
                        m.group(1)
                        .replace('\\"', '"')
                        .replace("\\n", " ")
                        .replace("\\r", " ")
                        .replace("\\t", " ")
                        .replace("\\\\", "\\")
                    )
                    cleaned = " ".join(decoded.split()).strip()
                    if cleaned:
                        self._conv_title_cache[cid] = cleaned
                        return cleaned
        except OSError:
            pass
        return ""

    def get_status(self) -> Dict[str, Any]:
        hub = _discover_active_hub()
        char = self._get_active_character()
        pers = self._get_active_persona()
        skey = self._session_key(char["id"], self.permission_mode)
        active_conv_id = self.sessions.get(skey, "")
        watcher = self._active_watchers.get(active_conv_id) if active_conv_id else None
        active_task_info = None
        if watcher and watcher.get("active"):
            active_task_info = {
                "active": True,
                "conversation_id": active_conv_id,
                "waiting_user": bool(watcher.get("waiting_user")),
                "elapsed_sec": max(0, int(time.time() - float(watcher.get("started_ts") or time.time()))),
                "stage_hint": str(watcher.get("stage_hint") or "后台工作中"),
                "display_who": str(watcher.get("display_who") or char["name"] or "哈基米"),
            }
        return {
            "online": hub is not None,
            "ls_version": hub.get("lsVersion", "") if hub else "",
            "http_port": hub.get("httpPort", 0) if hub else 0,
            "permission_mode": self.permission_mode,
            "permission_label": PERMISSION_PROFILES[self.permission_mode]["label"],
            "model_tier": self.model_tier,
            "active_character_id": char["id"],
            "active_character_name": char["name"],
            "active_character_source": char.get("source", "builtin"),
            "active_persona_id": pers["id"],
            "active_persona_name": pers["name"],
            "persona_overridden": pers["id"] != char["id"],
            "conversation_id": active_conv_id,
            "conversation_title": self._resolve_conversation_title(active_conv_id) if active_conv_id else "",
            "cross_project_persona": self.cross_project_persona,
            "agy_task_notify": self.agy_task_notify,
            "turn_in_progress": bool(active_task_info) or bool(self._pet_turn_in_progress),
            "active_task": active_task_info,
            "mode": self.mode,
        }

    def get_context_usage(self, conv_id: Optional[str] = None) -> Dict[str, Any]:
        """读取当前激活 AGY 会话的实时上下文窗口占用（estimatedTokensUsed / maxContextTokens）"""
        hub = _discover_active_hub()
        char = self._get_active_character()
        skey = self._session_key(char["id"], self.permission_mode)
        target_cid = (conv_id or self.sessions.get(skey, "") or "").strip()
        if not hub or not target_cid:
            return {
                "ok": True,
                "has_session": False,
                "conversation_id": target_cid,
                "used_tokens": 0,
                "max_tokens": 0,
                "percent": 0.0,
                "cache_hit_rate": None,
                "avg_cache_hit_rate": None,
                "latest_cache_read_tokens": 0,
                "latest_input_tokens": 0,
                "has_cache_data": False,
                "checkpoint_index": -1,
                "step_count": 0,
            }
        try:
            res = _call_language_server_service(
                hub, "GetCascadeTrajectory", {"cascadeId": target_cid}, 5.0
            ) or {}
            traj = res.get("trajectory") or {}
            steps = traj.get("steps") or []
            gen_list = traj.get("generatorMetadata") or []

            used_tokens = 0
            max_tokens = 0
            checkpoint_index = -1
            model_name = ""

            for gm in reversed(gen_list):
                cm = (gm or {}).get("chatModel") or {}
                csm = cm.get("chatStartMetadata") or {}
                cwm = csm.get("contextWindowMetadata") or {}
                if cwm and (cwm.get("maxContextTokens") or cwm.get("estimatedTokensUsed")):
                    used_tokens = int(cwm.get("estimatedTokensUsed") or 0)
                    max_tokens = int(cwm.get("maxContextTokens") or 0)
                    if "checkpointIndex" in csm:
                        checkpoint_index = int(csm.get("checkpointIndex") or -1)
                    usage = cm.get("usage") or {}
                    model_name = str(usage.get("model") or "")
                    break

            # 统计实时缓存命中率（优先使用 steps.metadata.modelUsage，无数据时回退 generatorMetadata.chatModel.usage）
            latest_in = 0
            latest_cache = 0
            total_in = 0
            total_cache = 0

            for st in steps:
                mu = ((st or {}).get("metadata") or {}).get("modelUsage") or {}
                if not mu:
                    continue
                in_tok = int(mu.get("inputTokens") or 0)
                cache_tok = int(mu.get("cacheReadTokens") or 0)
                if in_tok + cache_tok > 0:
                    latest_in = in_tok
                    latest_cache = cache_tok
                    total_in += in_tok
                    total_cache += cache_tok

            if total_in + total_cache == 0:
                for gm in gen_list:
                    usage = ((gm or {}).get("chatModel") or {}).get("usage") or {}
                    if not usage:
                        continue
                    in_tok = int(usage.get("inputTokens") or 0)
                    cache_tok = int(usage.get("cacheReadTokens") or 0)
                    if in_tok + cache_tok > 0:
                        latest_in = in_tok
                        latest_cache = cache_tok
                        total_in += in_tok
                        total_cache += cache_tok

            has_cache_data = (latest_in + latest_cache) > 0
            cache_hit_rate = (
                round((latest_cache / (latest_in + latest_cache)) * 100.0, 1)
                if has_cache_data
                else None
            )
            avg_cache_hit_rate = (
                round((total_cache / (total_in + total_cache)) * 100.0, 1)
                if (total_in + total_cache) > 0
                else None
            )

            # 兜底：若刚发起尚未生成 contextWindowMetadata，则从最新 step 的 modelUsage 估算
            if used_tokens == 0:
                for st in reversed(steps):
                    mu = ((st or {}).get("metadata") or {}).get("modelUsage") or {}
                    if mu:
                        used_tokens = (
                            int(mu.get("inputTokens") or 0)
                            + int(mu.get("cacheReadTokens") or 0)
                            + int(mu.get("outputTokens") or 0)
                        )
                        model_name = str(mu.get("model") or model_name)
                        break

            percent = 0.0
            if max_tokens > 0 and used_tokens >= 0:
                percent = round(min(100.0, max(0.0, (used_tokens / max_tokens) * 100.0)), 1)

            return {
                "ok": True,
                "has_session": True,
                "conversation_id": target_cid,
                "conversation_title": self._resolve_conversation_title(target_cid),
                "used_tokens": used_tokens,
                "max_tokens": max_tokens,
                "percent": percent,
                "cache_hit_rate": cache_hit_rate,
                "avg_cache_hit_rate": avg_cache_hit_rate,
                "latest_cache_read_tokens": latest_cache,
                "latest_input_tokens": latest_in,
                "has_cache_data": has_cache_data,
                "checkpoint_index": checkpoint_index,
                "step_count": len(steps),
                "model": model_name,
            }
        except Exception as exc:
            return {
                "ok": False,
                "has_session": bool(target_cid),
                "conversation_id": target_cid,
                "used_tokens": 0,
                "max_tokens": 0,
                "percent": 0.0,
                "cache_hit_rate": None,
                "avg_cache_hit_rate": None,
                "latest_cache_read_tokens": 0,
                "latest_input_tokens": 0,
                "has_cache_data": False,
                "checkpoint_index": -1,
                "step_count": 0,
                "error": str(exc)[:120],
            }

    def compact_context(self, instruction: str = "") -> Dict[str, Any]:
        """向当前激活的 AGY 会话原生发送 /compact 指令，压缩上下文并等待完成"""
        hub = _discover_active_hub()
        if not hub:
            return {"ok": False, "error": "未连接到本机 Antigravity，请先确认 AGY 已启动"}
        char = self._get_active_character()
        skey = self._session_key(char["id"], self.permission_mode)
        conv_id = (self.sessions.get(skey, "") or "").strip()
        if not conv_id:
            return {"ok": False, "error": "当前还没有进行中的对话，无需压缩"}

        before = self.get_context_usage(conv_id)
        before_steps = int(before.get("step_count") or 0)
        before_cp = int(before.get("checkpoint_index") or -1)
        clean_ins = (instruction or "").strip()
        cmd = f"/compact {clean_ins}" if clean_ins else "/compact"

        try:
            cascade_cfg = _build_cascade_config(hub, self.permission_mode, self.model_tier)
            # Antigravity 原生系统斜杠命令必须封装为 SlashCommandScopeItem，
            # 直接发纯文本 {"text": "/compact"} 会被当成普通聊天消息而无法触发压缩
            slash_items: List[Dict[str, Any]] = [
                {
                    "item": {
                        "slashCommand": {
                            "info": {
                                "name": "compact",
                                "type": "SLASH_COMMAND_TYPE_SYSTEM",
                            }
                        }
                    }
                }
            ]
            if clean_ins:
                slash_items.append({"text": f" {clean_ins}"})
            _call_language_server_service(
                hub,
                "SendUserCascadeMessage",
                {
                    "cascadeId": conv_id,
                    "items": slash_items,
                    "cascadeConfig": cascade_cfg,
                },
                25.0,
            )
        except Exception as exc:
            return {"ok": False, "error": f"发送压缩指令失败：{str(exc)[:100]}"}

        # 温和轮询等待 AGY 完成检查点压缩（最长 20 秒）
        deadline = time.time() + 20.0
        time.sleep(1.0)
        while time.time() < deadline:
            try:
                res = _call_language_server_service(
                    hub, "GetCascadeTrajectory", {"cascadeId": conv_id}, 5.0
                ) or {}
                status = str(res.get("status") or "")
                traj = res.get("trajectory") or {}
                cur_steps = len(traj.get("steps") or [])
                if status == "CASCADE_RUN_STATUS_IDLE" and cur_steps >= before_steps:
                    break
            except Exception:
                break
            time.sleep(0.75)

        after = self.get_context_usage(conv_id)
        compacted = (
            int(after.get("checkpoint_index") or -1) > before_cp
            or (before.get("used_tokens", 0) > 0 and after.get("used_tokens", 0) < before.get("used_tokens", 0))
            or int(after.get("step_count") or 0) > before_steps
        )
        return {
            "ok": True,
            "conversation_id": conv_id,
            "command": cmd,
            "compacted": compacted,
            "before": before,
            "after": after,
        }

    def cancel_active_turn(self, conv_id: Optional[str] = None) -> Dict[str, Any]:
        """打断当前激活 AGY 会话的正在生成/执行中的轮次，并同步停止本地轮询监控"""
        hub = _discover_active_hub()
        char = self._get_active_character()
        skey = self._session_key(char["id"], self.permission_mode)
        target_cid = (conv_id or self.sessions.get(skey, "") or "").strip()

        # 先立刻停止本地 watcher 与进行中标记，保证 UI 瞬时响应
        self._pet_turn_in_progress = False
        if target_cid and target_cid in self._active_watchers:
            watcher = self._active_watchers.get(target_cid)
            if isinstance(watcher, dict):
                watcher["active"] = False
                watcher["cancelled"] = True

        if not hub or not target_cid:
            return {"ok": True, "conversation_id": target_cid, "cancelled": False, "note": "当前无活跃远端会话"}

        rpc_ok = False
        last_err = ""
        for method in ("CancelCascadeInvocation", "CancelCascadeSteps"):
            try:
                _call_language_server_service(hub, method, {"cascadeId": target_cid}, 5.0)
                rpc_ok = True
                break
            except Exception as exc:
                last_err = str(exc)[:100]
                continue

        return {
            "ok": True,
            "conversation_id": target_cid,
            "cancelled": rpc_ok,
            "error": "" if rpc_ok else last_err,
        }

    def list_agy_models(self) -> List[Dict[str, Any]]:
        return fetch_agy_models()

    def update_config(
        self,
        permission_mode: Optional[str] = None,
        model_tier: Optional[str] = None,
    ) -> Dict[str, Any]:
        old_perm = self.permission_mode
        char = self._get_active_character()
        old_skey = self._session_key(char["id"], old_perm)
        prev_conv_id = self.sessions.get(old_skey, "")

        if permission_mode in PERMISSION_PROFILES:
            self.permission_mode = permission_mode
        if isinstance(model_tier, str) and model_tier.strip():
            self.model_tier = _normalize_model_id(model_tier)

        new_skey = self._session_key(char["id"], self.permission_mode)
        # 切换自动放行/需确认时，保留当前正在聊的会话，直接把该会话同步切到新权限档位
        if prev_conv_id and new_skey != old_skey:
            self.sessions[new_skey] = prev_conv_id
        active_conv_id = self.sessions.get(new_skey, "") or prev_conv_id
        self._save_state()

        # 同步更新当前角色绑定 AGY 项目 + 当前活跃会话的权限预设（Turbo 自动放行 / Request Review 需确认）
        try:
            pid = str(char.get("agy_project_id") or "").strip()
            hub = _discover_active_hub()
            if hub:
                if pid:
                    _sync_project_permission_preset(hub, pid, self.permission_mode)
                if active_conv_id:
                    _sync_conversation_permission_preset(hub, active_conv_id, self.permission_mode)
        except Exception:
            pass
        return self.get_status()

    def switch_character(self, character_id: str) -> Dict[str, Any]:
        """切换角色：整套分工、工作区、AGY 主脑与独立短期会话一起切走"""
        char = self.persona_mgr.get_character(character_id)
        if not char:
            raise ValueError(f"未找到角色：{character_id}")
        self.active_character_id = char["id"]
        self.active_persona_id = char["id"]
        self._persona_hot_swapped = False
        def_perm = char.get("default_permission")
        if def_perm in PERMISSION_PROFILES:
            self.permission_mode = def_perm
        self._save_state()
        return self.get_status()

    def switch_persona(self, persona_id: str) -> Dict[str, Any]:
        """切换人格：保留当前角色与聊天上下文，仅热切换人设和说话风格"""
        pers = self.persona_mgr.get_character(persona_id)
        if not pers:
            raise ValueError(f"未找到人格：{persona_id}")
        self.active_persona_id = pers["id"]
        self._persona_hot_swapped = True
        self._save_state()
        return self.get_status()

    def reset_session(self, permission_mode: Optional[str] = None) -> Dict[str, Any]:
        target_perm = permission_mode if permission_mode in PERMISSION_PROFILES else self.permission_mode
        skey = self._session_key(self.active_character_id, target_perm)
        self.sessions.pop(skey, None)
        self._persona_hot_swapped = False
        self._save_state()
        return self.get_status()

    def notify_persona_updated(
        self, char_id: Optional[str] = None, agent_name: Optional[str] = None
    ) -> bool:
        """当当前生效角色卡或其绑定的 AGY 主 Agent 被修改/恢复时，自动触发热更新，让当前已打开的会话下一句立刻按新版生效"""
        try:
            active_char = self._get_active_character()
            active_pers = self._get_active_persona()
            active_ids = {str(active_char.get("id") or ""), str(active_pers.get("id") or "")}
            active_agents = {
                str(active_char.get("base_agent") or "").strip(),
                str(active_pers.get("base_agent") or "").strip(),
            }
            matched = False
            if char_id and str(char_id).strip() in active_ids:
                matched = True
            if agent_name and str(agent_name).strip() in active_agents:
                matched = True
            if matched:
                self._persona_hot_swapped = True
                return True
        except Exception:
            pass
        return False

    def invalidate_character_sessions(self, char_id: str) -> int:
        """当角色卡的主 Agent 或绑定 AGY 项目变更时，清除该角色的旧会话缓存，确保下次对话用新配置建会话"""
        prefix = f"{char_id}:"
        removed = 0
        for k in list(self.sessions.keys()):
            if k == char_id or k.startswith(prefix):
                self.sessions.pop(k, None)
                removed += 1
        if removed > 0:
            self._persona_hot_swapped = False
            self._save_state()
        return removed

    def set_cross_project_persona(self, enabled: bool) -> Dict[str, Any]:
        self.cross_project_persona = bool(enabled)
        self._save_state()
        return self.get_status()

    def set_agy_task_notify(self, enabled: bool) -> Dict[str, Any]:
        self.agy_task_notify = bool(enabled)
        self._save_state()
        return self.get_status()

    def is_pet_chat_suppressing(self, conv_id: str) -> bool:
        """防重复打扰：凡是桌宠当前绑定会话、正在跟踪的会话、或刚结束的桌宠对话，一律不触发外部任务完成提醒"""
        now = time.time()
        if conv_id and (conv_id in self.sessions.values() or conv_id in self._active_watchers):
            return True
        if self._pet_turn_in_progress:
            return True
        if conv_id in self._pet_active_conv_ids:
            return True
        if now - self._pet_recent_finish.get(conv_id, 0.0) < 30.0:
            return True
        return False

    def get_active_conversation_id(self) -> str:
        skey = self._session_key(self.active_character_id, self.permission_mode)
        return str(self.sessions.get(skey, "") or "").strip()

    @staticmethod
    def _format_short_bg_label(title: str, project_name: str = "", source: str = "agy_external") -> str:
        raw = (title or "").strip()
        # 解析统一格式：桌宠 · 角色名 · 12-15 23:10 · 内容标签 -> 角色名·内容标签
        m = _PET_TOPIC_PREFIX_RE.match(raw)
        if m:
            parts = [p.strip() for p in raw.split("·") if p.strip()]
            if len(parts) >= 4:
                return f"{parts[1]}·{parts[-1]}"[:12]
        if raw.startswith("桌宠"):
            parts = [p.strip() for p in raw.split("·") if p.strip()]
            if len(parts) >= 2:
                return parts[-1][:12]
        if project_name and raw and not raw.startswith(project_name):
            return f"{project_name[:4]}·{raw}"[:12]
        return (raw or project_name or "后台任务")[:12]

    def poll_background_tasks(
        self, prev_running: Dict[str, Dict[str, Any]], initialized: bool
    ) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
        """双轨后台任务池扫描：汇总所有「非当前活跃会话」的运行中任务（含切走的桌宠旧话题 + 外部 AGY 任务），
        并精准捕捉从 RUNNING 变为完成的新结束任务。
        """
        active_cid = self.get_active_conversation_id()
        now = time.time()
        cur_running: Dict[str, Dict[str, Any]] = {}
        seen_ids: set = set()

        # 1. 先收编桌宠内部仍在跑的非当前会话 Watcher（即使 ComfyUI 异步渲染期 AGY 暂时 IDLE 也保持在列）
        for cid, w in list(self._active_watchers.items()):
            if not cid or not w.get("active") or cid == active_cid:
                continue
            seen_ids.add(cid)
            started_ts = float(w.get("started_ts") or self._bg_task_first_seen.setdefault(cid, now))
            self._bg_task_first_seen[cid] = started_ts
            who = str(w.get("display_who") or (w.get("char") or {}).get("name") or "哈基米")
            title = self._conv_title_cache.get(cid) or f"桌宠 · {who} · 后台话题"
            cur_running[cid] = {
                "id": cid,
                "source": "pet_topic",
                "title": title,
                "short_label": self._format_short_bg_label(title, "", "pet_topic"),
                "project_name": who,
                "waiting_user": bool(w.get("waiting_user")),
                "started_ts": started_ts,
                "elapsed_sec": max(0, int(now - started_ts)),
            }

        # 2. 再扫本机 AGY 会话列表，补齐所有外部项目任务与未被 Watcher 覆盖的后台运行中会话
        hub = _discover_active_hub()
        if hub:
            try:
                res = _call_conversation_service(hub, "ListConversations", {"pageSize": 30}, 6.0)
                convs = res.get("conversations") or []
            except Exception:
                convs = []
            proj_by_id = {p["id"]: p["name"] for p in self.persona_mgr.list_agy_projects()}
            for c in convs:
                cid = str(c.get("id") or "").strip()
                if not cid:
                    continue
                seen_ids.add(cid)
                meta = c.get("metadata") or {}
                ann = c.get("annotations") or {}
                title = str(ann.get("title") or meta.get("title") or "").strip() or f"会话 {cid[:8]}"
                self._conv_title_cache[cid] = title
                if cid == active_cid:
                    continue
                run_state = str((c.get("state") or {}).get("runState") or "")
                if run_state == "RUN_STATE_RUNNING":
                    tags = ann.get("tags") or meta.get("tags") or []
                    is_pet = isinstance(tags, list) and "hajimi-pet" in tags
                    source = "pet_topic" if is_pet else "agy_external"
                    pid = str(meta.get("projectId") or "").strip()
                    proj_name = proj_by_id.get(pid, "")
                    started_ts = self._bg_task_first_seen.setdefault(cid, now)
                    if cid in cur_running:
                        cur_running[cid]["title"] = title
                        cur_running[cid]["short_label"] = self._format_short_bg_label(title, proj_name, source)
                    else:
                        cur_running[cid] = {
                            "id": cid,
                            "source": source,
                            "title": title,
                            "short_label": self._format_short_bg_label(title, proj_name, source),
                            "project_name": proj_name,
                            "waiting_user": False,
                            "started_ts": started_ts,
                            "elapsed_sec": max(0, int(now - started_ts)),
                        }

        # 清理已不再运行的起始时间缓存
        for stale in list(self._bg_task_first_seen.keys()):
            if stale not in cur_running and stale != active_cid:
                self._bg_task_first_seen.pop(stale, None)

        finished: List[Dict[str, Any]] = []
        if initialized:
            for cid, info in prev_running.items():
                if cid == active_cid:
                    continue
                if cid not in cur_running and cid in seen_ids:
                    if info.get("source") == "agy_external" and not self.agy_task_notify:
                        continue
                    # 若桌宠内部 Watcher 刚在 _run_conversation_watcher 里自己播报过完成，防重复
                    if now - self._pet_recent_finish.get(cid, 0.0) < 8.0 and info.get("source") == "pet_topic":
                        continue
                    finished.append(info)

        bg_list = sorted(cur_running.values(), key=lambda x: float(x.get("started_ts") or 0.0))
        return cur_running, bg_list, finished

    def poll_finished_external_tasks(
        self, prev_running: Dict[str, Dict[str, str]], initialized: bool
    ) -> Tuple[Dict[str, Dict[str, str]], List[Dict[str, str]]]:
        """轮询本机 AGY 会话状态，仅捕获从 RUNNING 变为完成且非桌宠自身对话的外部后台任务"""
        hub = _discover_active_hub()
        if not hub:
            return prev_running, []
        try:
            res = _call_conversation_service(hub, "ListConversations", {"pageSize": 25}, 6.0)
            convs = res.get("conversations") or []
        except Exception:
            return prev_running, []

        proj_by_id = {p["id"]: p["name"] for p in self.persona_mgr.list_agy_projects()}
        cur_running: Dict[str, Dict[str, str]] = {}
        seen_ids: set = set()
        for c in convs:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            seen_ids.add(cid)
            run_state = str((c.get("state") or {}).get("runState") or "")
            if run_state == "RUN_STATE_RUNNING":
                meta = c.get("metadata") or {}
                ann = c.get("annotations") or {}
                tags = ann.get("tags") or []
                if isinstance(tags, list) and "hajimi-pet" in tags:
                    continue
                pid = str(meta.get("projectId") or "").strip()
                title = str(ann.get("title") or meta.get("title") or "").strip() or f"会话 {cid[:8]}"
                cur_running[cid] = {
                    "id": cid,
                    "title": title,
                    "project_name": proj_by_id.get(pid, ""),
                }

        finished: List[Dict[str, str]] = []
        if initialized:
            for cid, info in prev_running.items():
                if cid not in cur_running and cid in seen_ids:
                    if self.is_pet_chat_suppressing(cid):
                        continue
                    finished.append(info)
        return cur_running, finished

    def list_sessions(self, scope: str = "role", limit: int = 30, archived: str = "exclude") -> Dict[str, Any]:
        """列出本机 AGY 会话：scope='role' 仅看当前角色专属项目(+当前已接入会话)；scope='all' 看全部 AGY 会话；archived='exclude'|'only'|'all'"""
        char = self._get_active_character()
        skey = self._session_key(char["id"], self.permission_mode)
        active_conv_id = self.sessions.get(skey, "")
        bound_pid = str(char.get("agy_project_id") or "").strip()
        proj_by_id = {p["id"]: p for p in self.persona_mgr.list_agy_projects()}
        bound_proj = proj_by_id.get(bound_pid)
        bound_proj_name = bound_proj["name"] if bound_proj else (char.get("agy_project_name") or "未绑定")

        hub = _discover_active_hub()
        if not hub:
            return {
                "ok": False,
                "online": False,
                "active_character_id": char["id"],
                "active_character_name": char["name"],
                "bound_project_id": bound_pid,
                "bound_project_name": bound_proj_name,
                "active_conversation_id": active_conv_id,
                "cross_project_persona": self.cross_project_persona,
                "archived_count": 0,
                "sessions": [],
            }

        try:
            page_size = max(40, min(100, int(limit or 30) + len(self.archived_conversations) + 10))
            res = _call_conversation_service(hub, "ListConversations", {"pageSize": page_size}, 10.0)
            raw_list = res.get("conversations") or []
        except Exception:
            raw_list = []

        arch_mode = str(archived or "exclude").strip().lower()
        archived_count = 0
        items: List[Dict[str, Any]] = []
        for c in raw_list:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            meta = c.get("metadata") or {}
            ann = c.get("annotations") or {}
            pid = str(meta.get("projectId") or "").strip()
            title = str(ann.get("title") or meta.get("title") or "").strip() or f"会话 {cid[:8]}"
            tags = list(meta.get("tags") or [])
            updated_at = str(meta.get("updatedTime") or meta.get("createdTime") or "")
            is_own_project = bool(bound_pid and pid == bound_pid)
            is_active = bool(active_conv_id and cid == active_conv_id)
            proj_obj = proj_by_id.get(pid)
            proj_name = proj_obj["name"] if proj_obj else ("未归属项目" if not pid else pid[:8])

            if scope == "role" and not (is_own_project or is_active):
                continue

            is_archived = cid in self.archived_conversations
            if is_archived:
                archived_count += 1
            if arch_mode == "exclude" and is_archived:
                continue
            if arch_mode == "only" and not is_archived:
                continue

            items.append({
                "id": cid,
                "title": title,
                "project_id": pid,
                "project_name": proj_name,
                "is_own_project": is_own_project,
                "is_cross_project": not is_own_project,
                "is_active": is_active,
                "is_archived": is_archived,
                "updated_at": updated_at,
                "tags": tags,
            })

        # 若当前角色已接入跨项目会话，把它置顶方便一眼辨识
        items.sort(key=lambda x: (0 if x["is_active"] else 1))

        return {
            "ok": True,
            "online": True,
            "active_character_id": char["id"],
            "active_character_name": char["name"],
            "bound_project_id": bound_pid,
            "bound_project_name": bound_proj_name,
            "active_conversation_id": active_conv_id,
            "cross_project_persona": self.cross_project_persona,
            "archived_count": archived_count,
            "sessions": items[:limit],
        }

    def attach_conversation(self, conversation_id: str) -> Dict[str, Any]:
        cid = str(conversation_id or "").strip()
        if not cid:
            raise ValueError("会话 ID 不能为空")
        hub = _discover_active_hub()
        if not hub:
            raise RuntimeError("Antigravity 未运行，无法接入会话")
        info = _call_conversation_service(hub, "GetConversation", {"conversationId": cid}, 10.0)
        conv = info.get("conversation") or info
        meta = conv.get("metadata") or {}
        ann = conv.get("annotations") or {}
        pid = str(meta.get("projectId") or "").strip()
        title = str(ann.get("title") or meta.get("title") or "").strip() or f"会话 {cid[:8]}"

        char = self._get_active_character()
        bound_pid = str(char.get("agy_project_id") or "").strip()
        skey = self._session_key(char["id"], self.permission_mode)
        self.sessions[skey] = cid
        self._conv_last_emitted_si.pop(cid, None)
        self._conv_last_traj_count.pop(cid, None)
        self._persona_hot_swapped = False
        self._save_state()

        is_cross = bool(bound_pid and pid != bound_pid)
        return {
            "ok": True,
            "conversation_id": cid,
            "title": title,
            "project_id": pid,
            "is_cross_project": is_cross,
            "cross_project_persona": self.cross_project_persona,
            "status": self.get_status(),
        }

    def rename_conversation(self, conversation_id: str, title: str) -> Dict[str, Any]:
        cid = str(conversation_id or "").strip()
        clean = str(title or "").strip()
        if not cid or not clean:
            raise ValueError("会话 ID 和新标题不能为空")
        hub = _discover_active_hub()
        if not hub:
            raise RuntimeError("Antigravity 未运行，无法重命名")
        _call_conversation_service(
            hub,
            "UpdateConversation",
            {"conversationId": cid, "annotations": {"title": clean}},
            10.0,
        )
        return {"ok": True, "conversation_id": cid, "title": clean}

    def archive_conversations(self, conversation_ids: List[str], archived: bool = True) -> Dict[str, Any]:
        """桌宠侧隐藏归档 / 取消归档会话（不删除 Antigravity 原记录，可随时恢复）"""
        clean_ids = [str(x or "").strip() for x in (conversation_ids or []) if str(x or "").strip()]
        if not clean_ids:
            raise ValueError("请至少选择一条会话")
        char = self._get_active_character()
        skey = self._session_key(char["id"], self.permission_mode)
        active_cleared = False
        for cid in clean_ids:
            if archived:
                self.archived_conversations.add(cid)
                if self.sessions.get(skey) == cid:
                    self.sessions.pop(skey, None)
                    active_cleared = True
            else:
                self.archived_conversations.discard(cid)
        self._save_state()
        return {
            "ok": True,
            "archived": bool(archived),
            "conversation_ids": clean_ids,
            "active_cleared": active_cleared,
            "archived_count": len(self.archived_conversations),
        }

    def delete_conversations(self, conversation_ids: List[str]) -> Dict[str, Any]:
        """真删除：直接调用 Antigravity 原生 DeleteConversation 永久删除会话与历史记录"""
        clean_ids = [str(x or "").strip() for x in (conversation_ids or []) if str(x or "").strip()]
        if not clean_ids:
            raise ValueError("请至少选择一条会话")
        hub = _discover_active_hub()
        if not hub:
            raise RuntimeError("Antigravity 未运行，无法执行真删除")

        char = self._get_active_character()
        cur_skey = self._session_key(char["id"], self.permission_mode)
        deleted_ids: List[str] = []
        failed: List[Dict[str, str]] = []
        active_cleared = False

        for cid in clean_ids:
            try:
                _call_conversation_service(hub, "DeleteConversation", {"conversationId": cid}, 10.0)
                deleted_ids.append(cid)
                self.archived_conversations.discard(cid)
                self._conv_last_emitted_si.pop(cid, None)
                self._conv_last_traj_count.pop(cid, None)
                self._conv_emitted_hashes.pop(cid, None)
                self._conv_title_cache.pop(cid, None)
                for k in list(self.sessions.keys()):
                    if self.sessions.get(k) == cid:
                        self.sessions.pop(k, None)
                        if k == cur_skey:
                            active_cleared = True
            except Exception as exc:
                failed.append({"id": cid, "error": str(exc)})

        if deleted_ids:
            self._save_state()

        return {
            "ok": len(deleted_ids) > 0 and len(failed) == 0,
            "partial": len(deleted_ids) > 0 and len(failed) > 0,
            "deleted_ids": deleted_ids,
            "failed": failed,
            "active_cleared": active_cleared,
        }

    def _update_conversation_topic_tag(self, hub: Dict[str, Any], conv_id: str, new_tag: str, char_name: str = "") -> bool:
        """AI 仅改写统一话题标题末尾的「内容标签」，严格锁死「桌宠 · 角色名 · 时间 · 」前缀"""
        cid = str(conv_id or "").strip()
        clean_tag = re.sub(r"[\r\n\t]+", " ", str(new_tag or "")).strip(" ·-—:：/\\|")[:16]
        if not cid or not clean_tag:
            return False
        hub_use = _discover_active_hub() or hub
        if not hub_use:
            return False
        try:
            info = _call_conversation_service(hub_use, "GetConversation", {"conversationId": cid}, 6.0)
            conv = info.get("conversation") or info
            ann = conv.get("annotations") or {}
            meta = conv.get("metadata") or {}
            cur_title = str(ann.get("title") or meta.get("title") or "").strip()
            m = _PET_TOPIC_PREFIX_RE.match(cur_title)
            if m:
                next_title = f"{m.group(1)}{clean_tag}"
            else:
                who = char_name or (self._get_active_character().get("name") or "桌宠")
                next_title = _build_pet_topic_title(who, clean_tag)
            if next_title == cur_title:
                return True
            _call_conversation_service(
                hub_use,
                "UpdateConversation",
                {"conversationId": cid, "annotations": {"title": next_title}},
                8.0,
            )
            return True
        except Exception:
            return False

    def _build_initial_prompt(
        self, user_text: str, interaction: str, char: Dict[str, Any], pers: Dict[str, Any], perm_mode: str
    ) -> str:
        # AGY 原生斜杠命令（/compact、/plan、/goal、/btw 等）必须位于消息最开头才能触发原生解析
        if interaction != "poke" and str(user_text or "").strip().startswith("/"):
            return str(user_text).strip()
        is_native_agy = char.get("source") == "agy_agent"
        is_overridden = pers["id"] != char["id"]
        user_nick = pers.get("nickname_for_user") or "主人"
        if interaction == "poke":
            fact = str(user_text or "").strip() or "轻轻碰了碰你"
            actual_input = f"[触碰感知] {user_nick}刚刚{fact}"
        else:
            actual_input = user_text

        desktop_rules = (
            "桌面气泡约定：\n"
            "1. 日常闲聊保持 1~3 句自然口语；长内容气泡支持直接完整展示与上下滚动，正常清晰表达即可。\n"
            "2. 每次回复开头必须附一个隐形表情标签，如 [mood:happy/shy/curious/caring/haqi/sleepy] 或具体表情 [mood:黑脸/屑屑眼/＞＜/爱心眼/圈圈眼/流冷汗/流泪/脸红]（按需配动作 [act:举手/竖手指/狗尾草]），桌宠会自动隐藏标签并立刻切换对应立绘表情。\n"
            "3. 记忆、手账、印象与常驻任务均保存在本项目 memory/ 目录下（公共文件为硬链接单一原件），按需读写即可，不要混用 Hindsight 编程记忆。"
        )
        # 不再向新话题硬塞记忆全文；仅当存在已开启的常驻任务时附 1 行极简提醒
        enabled_tasks = self.memory_store.get_active_task_notes_for_character(char["id"]) or []
        if enabled_tasks:
            task_titles = "、".join(
                (str(t.get("title") or t.get("content") or "").strip()[:24]) for t in enabled_tasks[:5]
            )
            mem_section = (
                f"\n\n【常驻任务提醒】当前有 {len(enabled_tasks)} 条已开启常驻任务（{task_titles}），"
                "请按本项目 memory/tasks.md 与 memory/shared_tasks.md 持续跟进。"
            )
        else:
            mem_section = ""

        # 若角色已绑定本机 AGY 主 Agent，AGY 项目内已原生加载该 Agent，不再把 .md 全文重复塞进首条消息
        base_agent_name = (char.get("base_agent") or "").strip()

        # 2. 项目边界权限（单项目隔离 / 多项目白名单 / 全局可见，与操作能力权限正交配合）
        proj_by_id = {p["id"]: p for p in self.persona_mgr.list_agy_projects()}
        primary_pid = str(char.get("agy_project_id") or "").strip()
        primary_proj = proj_by_id.get(primary_pid)
        scope = str(char.get("project_scope") or "single")
        if scope == "global":
            scope_note = "项目可见范围：全局可见（允许跨项目查看本机 AGY 所有项目）。"
        elif scope == "multi":
            extra_names = [
                f"{proj_by_id[p]['name']}({proj_by_id[p].get('folder_path', '')})"
                for p in (char.get("allowed_project_ids") or [])
                if p in proj_by_id
            ]
            primary_desc = f"{primary_proj['name']}({primary_proj.get('folder_path', '')})" if primary_proj else "专属工作区"
            scope_note = (
                f"项目可见范围：仅限专属项目「{primary_desc}」及授权项目白名单"
                f"{'：' + '、'.join(extra_names) if extra_names else '（暂未额外勾选）'}，不得越权访问未授权项目。"
            )
        else:
            primary_desc = f"{primary_proj['name']}({primary_proj.get('folder_path', '')})" if primary_proj else "专属工作区"
            scope_note = f"项目可见范围：仅限当前专属项目「{primary_desc}」，禁止越权访问其他未授权项目。"

        # 3. 双层技能库（项目专属技能 + 公共全局技能，按角色勾选状态过滤）
        dis_proj = set(char.get("disabled_project_skills") or [])
        dis_glob = set(char.get("disabled_global_skills") or [])
        proj_skills = [s["name"] for s in (char.get("project_skills") or []) if s["id"] not in dis_proj]
        glob_skills = [s["name"] for s in self.persona_mgr.list_skills() if s["id"] not in dis_glob]
        skills_parts = []
        if proj_skills:
            skills_parts.append(f"项目专属技能：{', '.join(proj_skills)}")
        if glob_skills:
            skills_parts.append(f"公共全局技能：{', '.join(glob_skills)}")
        skills_note = ("\n" + "；".join(skills_parts)) if skills_parts else ""

        sys_prompt = (pers.get("system_prompt") or "").strip()
        perm_label = PERMISSION_PROFILES[perm_mode]["label"]
        ws_path = char.get("agy_project_path") or str(self.persona_mgr.ensure_workspace(char["id"]))

        # 当角色绑定了原生 AGY 主 Agent 或项目已有 AGENTS.md 且未临时切换其他人格时，由 AGY 原生加载，避免重复粘贴整段人设长文
        if (base_agent_name or char.get("agents_md_exists")) and not is_overridden:
            return (
                f"【桌面模式｜角色：{char['name']}｜权限：{perm_label}】\n"
                f"{scope_note}{skills_note}\n"
                f"{desktop_rules}{mem_section}\n\n"
                f"{actual_input}"
            )

        return (
            f"【桌面运行约定｜角色：{char['name']}｜当前人格：{pers['name']}｜能力权限：{perm_label}】\n"
            f"专属项目目录：{ws_path}\n"
            f"{scope_note}{skills_note}\n"
            f"【当前角色人格设定】\n{sys_prompt}\n"
            f"{desktop_rules}{mem_section}\n\n"
            f"{actual_input}"
        )

    def _build_followup_prompt(
        self,
        user_text: str,
        interaction: str,
        char: Dict[str, Any],
        pers: Dict[str, Any],
        is_cross_project: bool = False,
        conv_id: str = "",
    ) -> str:
        # AGY 原生斜杠命令（/compact、/plan、/goal、/btw 等）必须位于消息最开头才能触发原生解析
        if interaction != "poke" and str(user_text or "").strip().startswith("/"):
            return str(user_text).strip()

        # 跨项目接入 AGY 会话且未开启「跨项目套用角色人设」时，纯净转发原话，绝不污染工作会话
        if is_cross_project and not self.cross_project_persona:
            if interaction == "poke":
                return "你好，请简短回应一下（1 句话即可）。"
            return user_text

        user_nick = pers.get("nickname_for_user") or "主人"
        prefix = ""
        if self._persona_hot_swapped:
            sys_prompt = (pers.get("system_prompt") or "").strip()
            prefix = (
                f"【人格热切换指令】请完整保留上面的聊天上下文记忆，但从这一轮回复起，立刻切换为「{pers['name']}」的人设与说话风格：\n"
                f"{sys_prompt}\n"
                "（请自然顺着上文聊，不要生硬解释系统切换）\n\n"
            )
            self._persona_hot_swapped = False

        if interaction == "poke":
            fact = str(user_text or "").strip() or "轻轻碰了碰你"
            return f"{prefix}[触碰感知] {user_nick}刚刚{fact}"

        # 记忆与手账统一通过项目内 memory/ 目录按需读取，续聊不再硬塞旧记忆片段，也不加多余的“主人说：”前缀
        if prefix:
            return f"{prefix}{user_text}"
        return user_text

    async def _emit_text_stream(
        self,
        text: str,
        emotion: str = "happy",
        has_full_reply: bool = False,
        conversation_id: str = "",
        full_text: str = "",
        action: str = "",
        blocks: Optional[List[Dict[str, Any]]] = None,
        images: Optional[List[Dict[str, Any]]] = None,
        message_id: str = "",
        turn_done: bool = True,
        expr_hint: str = "",
        expression_queue: Optional[List[Dict[str, Any]]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        msg_id = message_id or f"msg_{uuid.uuid4().hex[:8]}"
        queue = list(expression_queue or [])
        if not queue and (emotion or expr_hint):
            queue = [
                {
                    "expression": emotion or "happy",
                    "expr_hint": expr_hint or "",
                    "raw": expr_hint or emotion or "",
                    "char_offset": 0,
                    "ratio": 0.0,
                    "explicit": bool(expr_hint),
                }
            ]
        first_emo = queue[0]["expression"] if queue else (emotion or "happy")
        first_hint = queue[0]["expr_hint"] if queue else (expr_hint or "")
        queue_summary = " -> ".join(
            f"{q.get('expression')}:{q.get('expr_hint') or '-'}" for q in queue
        )
        logger.info(
            "[expr] emit avatar_command: count=%d, queue=[%s], action=%s, conv=%s",
            len(queue),
            queue_summary,
            action or "",
            (conversation_id or "")[:8],
        )
        yield {
            "type": "avatar_command",
            "expression": first_emo,
            "expr_hint": first_hint,
            "expression_queue": queue,
            "motion": "Tap",
            "mood": first_emo,
            "action": action,
        }
        # 优雅平滑打字机流速（短句稍慢有呼吸感，长句略快不拖沓）
        delay = 0.024 if len(text) <= 60 else 0.012
        step = 1 if len(text) <= 90 else 3
        for i in range(0, len(text), step):
            yield {
                "type": "assistant_stream",
                "message_id": msg_id,
                "delta": text[i : i + step],
                "is_end": False,
                "conversation_id": conversation_id,
            }
            await asyncio.sleep(delay)

        yield {
            "type": "assistant_stream",
            "message_id": msg_id,
            "delta": "",
            "is_end": True,
            "turn_done": bool(turn_done),
            "has_full_reply": has_full_reply,
            "conversation_id": conversation_id,
            "full_text": full_text or text,
            "full_length": len(full_text or text),
            "blocks": blocks or ([{"type": "text", "text": full_text or text}] if (full_text or text) else []),
            "images": images or [],
        }

    async def dispatch_user_message(
        self,
        text: str,
        emit_cb: Callable[[Dict[str, Any]], Awaitable[None]],
        on_turn_finished: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
        interaction: str = "chat",
        persona_id: str = "hajimi",
        permission_mode: Optional[str] = None,
        model_tier: Optional[str] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """解耦发送与长任务监听：
        1. 立刻把消息投递给 AGY（同话题正在跑长任务时照常透传，与 AGY 原生逻辑 100% 统一）；
        2. 启动/复用独立后台 Watcher，取消 180 秒硬超时，按活跃态保活并分批推送每段阶段回复；
        3. 立刻返回释放 WebSocket 接收循环，绝不阻塞切话题、改配置或并发对话。
        """
        perm = permission_mode if permission_mode in PERMISSION_PROFILES else self.permission_mode
        model = _normalize_model_id(model_tier) if (isinstance(model_tier, str) and model_tier.strip()) else self.model_tier
        if perm != self.permission_mode or model != self.model_tier:
            self.permission_mode = perm
            self.model_tier = model
            self._save_state()

        char = self._get_active_character()
        pers = self._get_active_persona()
        skey = self._session_key(char["id"], perm)
        display_who = pers["name"] or char["name"] or "哈基米"

        hub = _discover_active_hub()
        if not hub:
            async for ev in self._emit_text_stream(
                f"Antigravity 大脑还没醒呢~ 先打开桌面上的 Antigravity，{display_who}就能立刻连上陪你啦！",
                emotion="sleepy",
            ):
                await emit_cb(ev)
            return

        # 发送阶段短持锁，避免并发创建重复会话；发完立刻释放锁
        async with self._lock:
            conv_id = self.sessions.get(skey, "")
            conv_project_id = ""
            if conv_id:
                try:
                    conv_info = await asyncio.to_thread(
                        _call_conversation_service,
                        hub,
                        "GetConversation",
                        {"conversationId": conv_id},
                    )
                    conv_obj = conv_info.get("conversation") or conv_info
                    conv_project_id = str(
                        (conv_obj.get("metadata") or {}).get("projectId") or ""
                    ).strip()
                except Exception:
                    conv_id = ""
                    conv_project_id = ""
                    self.sessions.pop(skey, None)
                    self._save_state()

            existing_watcher = self._active_watchers.get(conv_id) if conv_id else None
            prev_step_index = -1
            prev_traj_step_count = 0
            if conv_id and not (existing_watcher and existing_watcher.get("active")):
                old_rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
                for r in old_rows:
                    if r.get("type") == "PLANNER_RESPONSE" and r.get("content"):
                        si = int(r.get("step_index", -1))
                        if si > prev_step_index:
                            prev_step_index = si
                try:
                    old_tr = await asyncio.to_thread(
                        _call_language_server_service,
                        hub,
                        "GetCascadeTrajectory",
                        {"cascadeId": conv_id},
                        6.0,
                    )
                    prev_traj_step_count = len((old_tr.get("trajectory") or {}).get("steps") or [])
                except Exception:
                    prev_traj_step_count = 0

            cascade_cfg = await asyncio.to_thread(_build_cascade_config, hub, perm, model)

            # 解析多模态附件：图片/音频/PDF 走 AGY 原生 media 字段，同时附带去重后的本地文件链接供工具读取
            media_items: List[Dict[str, Any]] = []
            file_ref_lines: List[str] = []
            if attachments:
                media_items, file_ref_lines = await asyncio.to_thread(
                    build_agy_media_payload, attachments
                )
            effective_text = (text or "").strip()
            if not effective_text and attachments:
                effective_text = "请查看我发来的附带文件。"
            if file_ref_lines:
                extra_refs = [
                    ln for ln in file_ref_lines
                    if ln not in effective_text
                ]
                if extra_refs:
                    effective_text = f"{effective_text}\n\n[附带文件]\n" + "\n".join(extra_refs)

            try:
                if not conv_id:
                    is_native_agy = char.get("source") == "agy_agent"
                    bound_project_id = (char.get("agy_project_id") or "").strip()
                    base_agent = (char.get("base_agent") or "").strip()

                    if is_native_agy:
                        target_profile = char.get("agy_profile") or base_agent or "my-custom-agent"
                    else:
                        profile_cfg = PERMISSION_PROFILES[perm]
                        target_profile = base_agent or profile_cfg["profile"]

                    prompt = self._build_initial_prompt(effective_text, interaction, char, pers, perm)
                    tags = ["hajimi-pet", char["id"], perm]
                    initial_sent = False

                    try:
                        cascade_payload: Dict[str, Any] = {
                            "source": "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT",
                            "trajectoryType": "CORTEX_TRAJECTORY_TYPE_CASCADE",
                            "interactionMode": "INTERACTION_MODE_INTERACTIVE",
                            "tags": tags,
                        }
                        if bound_project_id:
                            await asyncio.to_thread(
                                _sync_project_permission_preset, hub, bound_project_id, perm
                            )
                            cascade_payload["projectEnvConfig"] = {
                                "projectId": bound_project_id,
                                "defaultProjectEnvironment": {},
                            }
                        agent_to_bind = base_agent or (target_profile if is_native_agy else "")
                        if agent_to_bind:
                            script_item, agent_uri = await asyncio.to_thread(
                                _find_agent_script_item, hub, agent_to_bind
                            )
                            if script_item:
                                cascade_payload["agentScriptItem"] = script_item
                            if agent_uri:
                                cascade_payload["agentPath"] = agent_uri
                            cascade_payload["activeProfile"] = agent_to_bind

                        sc = await asyncio.to_thread(
                            _call_language_server_service,
                            hub,
                            "StartCascade",
                            cascade_payload,
                            20.0,
                        )
                        conv_id = str(sc.get("cascadeId") or sc.get("cascade_id") or "").strip()
                        if conv_id:
                            try:
                                await asyncio.to_thread(
                                    _call_conversation_service,
                                    hub,
                                    "UpdateConversation",
                                    {
                                        "conversationId": conv_id,
                                        "annotations": {"tags": tags},
                                    },
                                )
                            except Exception:
                                pass
                            await asyncio.to_thread(
                                _sync_conversation_permission_preset, hub, conv_id, perm
                            )
                            send_body: Dict[str, Any] = {
                                "cascadeId": conv_id,
                                "items": [{"text": prompt}],
                                "cascadeConfig": cascade_cfg,
                            }
                            if media_items:
                                send_body["media"] = media_items
                            await asyncio.to_thread(
                                _call_language_server_service,
                                hub,
                                "SendUserCascadeMessage",
                                send_body,
                                25.0,
                            )
                            initial_sent = True
                    except Exception:
                        conv_id = ""
                        initial_sent = False

                    if not conv_id:
                        args = [
                            "new-conversation",
                            f"--profile={target_profile}",
                        ]
                        if model != "auto":
                            args.append(f"--model={model}")
                        args.append(prompt)

                        res = await asyncio.to_thread(_run_agentapi, hub, args)
                        conv_id = (
                            res.get("response", {})
                            .get("newConversation", {})
                            .get("conversationId", "")
                        )
                    if not conv_id:
                        raise RuntimeError("未能从 Antigravity 获取新会话 ID")

                    self.sessions[skey] = conv_id
                    self._persona_hot_swapped = False
                    self._save_state()

                    if not initial_sent:
                        try:
                            await asyncio.to_thread(
                                _call_conversation_service,
                                hub,
                                "UpdateConversation",
                                {
                                    "conversationId": conv_id,
                                    "annotations": {"tags": tags},
                                },
                            )
                        except Exception:
                            pass
                        await asyncio.to_thread(
                            _sync_conversation_permission_preset, hub, conv_id, perm
                        )
                else:
                    bound_pid = str(char.get("agy_project_id") or "").strip()
                    is_cross_project = bool(bound_pid and conv_project_id != bound_pid)
                    prompt = self._build_followup_prompt(
                        effective_text, interaction, char, pers, is_cross_project=is_cross_project, conv_id=conv_id
                    )
                    await asyncio.to_thread(
                        _sync_conversation_permission_preset, hub, conv_id, perm
                    )
                    try:
                        send_body = {
                            "cascadeId": conv_id,
                            "items": [{"text": prompt}],
                            "cascadeConfig": cascade_cfg,
                        }
                        if media_items:
                            send_body["media"] = media_items
                        await asyncio.to_thread(
                            _call_language_server_service,
                            hub,
                            "SendUserCascadeMessage",
                            send_body,
                            25.0,
                        )
                    except Exception:
                        args = ["send-message", conv_id, prompt]
                        await asyncio.to_thread(_run_agentapi, hub, args)
            except Exception as exc:
                err_msg = str(exc).strip()[:120]
                async for ev in self._emit_text_stream(
                    f"哎呀，刚才和 Antigravity 大脑信号晃了一下（{err_msg}），主人再试一次好不好？",
                    emotion="shy",
                    conversation_id=conv_id,
                ):
                    await emit_cb(ev)
                return

            # 若该会话已有活跃 Watcher（例如后台长任务进行中用户在同话题插话），直接续期复用，不重复建监听
            existing_watcher = self._active_watchers.get(conv_id)
            if existing_watcher and existing_watcher.get("active"):
                existing_watcher["last_user_ts"] = time.time()
                if interaction == "chat" and text:
                    existing_watcher["user_text"] = text
                existing_watcher["emit_cb"] = emit_cb
                existing_watcher["on_turn_finished"] = on_turn_finished
                await emit_cb(
                    {
                        "type": "task_status",
                        "active": True,
                        "busy": True,
                        "waiting_user": bool(existing_watcher.get("waiting_user")),
                        "elapsed_sec": max(0, int(time.time() - existing_watcher["started_ts"])),
                        "stage_hint": existing_watcher.get("stage_hint") or "后台工作中",
                        "conversation_id": conv_id,
                        "display_who": display_who,
                    }
                )
                return

            self._conv_last_emitted_si[conv_id] = max(
                self._conv_last_emitted_si.get(conv_id, -1), prev_step_index
            )
            self._conv_last_traj_count[conv_id] = max(
                self._conv_last_traj_count.get(conv_id, 0), prev_traj_step_count
            )
            shared_hashes = self._conv_emitted_hashes.setdefault(conv_id, set())

            watcher_state: Dict[str, Any] = {
                "active": True,
                "conv_id": conv_id,
                "hub": hub,
                "char": dict(char),
                "display_who": display_who,
                "user_text": text if interaction == "chat" else "",
                "interaction": interaction,
                "baseline_step_index": prev_step_index,
                "baseline_traj_count": prev_traj_step_count,
                "emitted_steps": set(),
                "emitted_hashes": shared_hashes,
                "is_tail_wakeup": False,
                "started_ts": time.time(),
                "last_user_ts": time.time(),
                "waiting_user": False,
                "stage_hint": "正在思考",
                "emit_cb": emit_cb,
                "on_turn_finished": on_turn_finished,
            }
            self._active_watchers[conv_id] = watcher_state
            self._pet_active_conv_ids.add(conv_id)
            self._pet_turn_in_progress = True

            # 立刻推轻量运行态徽章（不再用霸屏大气泡死等），并在首次回复前给出轻柔手机屏占位
            await emit_cb(
                {
                    "type": "task_status",
                    "active": True,
                    "busy": True,
                    "waiting_user": False,
                    "elapsed_sec": 0,
                    "stage_hint": "正在思考",
                    "conversation_id": conv_id,
                    "display_who": display_who,
                    "is_initial": True,
                }
            )

            task = asyncio.create_task(self._run_conversation_watcher(watcher_state))
            watcher_state["task"] = task

    async def _run_conversation_watcher(self, st: Dict[str, Any]) -> None:
        """独立长任务追踪器：无 180 秒硬超时，按 AGY 实时运行态保活 + 增量分批推送。"""
        conv_id: str = st["conv_id"]
        hub = st["hub"]
        display_who: str = st["display_who"]
        emitted_steps: set = st["emitted_steps"]
        emitted_hashes: set = st["emitted_hashes"]
        baseline_si: int = st["baseline_step_index"]
        baseline_traj: int = st["baseline_traj_count"]

        seen_running = False
        idle_since = 0.0
        end_reason = ""
        last_heartbeat_ts = time.time()
        last_stage_hint = st.get("stage_hint") or "正在思考"
        last_waiting = False
        hub_fail_streak = 0
        emitted_count = 0
        last_emitted_body = ""
        is_tail_wakeup = bool(st.get("is_tail_wakeup"))
        latest_seen_traj_len = baseline_traj
        # 仅设 4 小时防御上限，防止僵尸协程泄漏，日常长任务绝不硬截断
        max_guard_deadline = st["started_ts"] + 4 * 3600.0

        async def _emit(ev: Dict[str, Any]) -> None:
            cb = st.get("emit_cb")
            if cb:
                try:
                    await cb(ev)
                except Exception:
                    pass

        async def _push_batch_reply(raw_text: str, turn_done: bool) -> None:
            nonlocal emitted_count, last_emitted_body
            h = hashlib.sha1((raw_text or "").strip().encode("utf-8")).hexdigest()
            if h in emitted_hashes:
                return
            emitted_hashes.add(h)
            parsed = parse_rich_message(raw_text, strip_tags=True)
            expr_queue = _build_expression_queue(parsed.get("emotions") or [], parsed["text"])
            emotion = expr_queue[0]["expression"]
            expr_hint = expr_queue[0]["expr_hint"]
            action = parsed["action"]
            clean_body = parsed["text"]
            images = parsed["images"]
            audios = parsed.get("audios") or []
            blocks = parsed["blocks"]
            if not clean_body and not images and not audios:
                return

            bubble_text, has_full = _summarize_for_bubble(
                clean_body, display_who=display_who, has_images=bool(images), has_audios=bool(audios)
            )
            emitted_count += 1
            last_emitted_body = clean_body or (f"[语音 x{len(audios)}]" if audios else f"[图片 x{len(images)}]")
            # 防串台：若用户已切去其他话题，本话题留在后台静默收尾，绝不把正文灌进当前新话题的气泡/手机屏
            if conv_id != self.get_active_conversation_id():
                return
            msg_id = f"msg_{uuid.uuid4().hex[:8]}"

            async for ev in self._emit_text_stream(
                bubble_text,
                emotion=emotion,
                has_full_reply=has_full,
                conversation_id=conv_id,
                full_text=clean_body,
                action=action,
                blocks=blocks,
                images=images,
                message_id=msg_id,
                turn_done=turn_done,
                expr_hint=expr_hint,
                expression_queue=expr_queue,
            ):
                await _emit(ev)

        try:
            await asyncio.sleep(0.1 if is_tail_wakeup else 0.6)
            while time.time() < max_guard_deadline:
                hub_now = _discover_active_hub() or hub
                run_state = ""
                cascade_status = ""
                all_steps: List[Dict[str, Any]] = []
                new_steps: List[Dict[str, Any]] = []

                try:
                    tr_info = await asyncio.to_thread(
                        _call_language_server_service,
                        hub_now,
                        "GetCascadeTrajectory",
                        {"cascadeId": conv_id},
                        8.0,
                    )
                    cascade_status = str(tr_info.get("status") or "")
                    all_steps = (tr_info.get("trajectory") or {}).get("steps") or []
                    if len(all_steps) > latest_seen_traj_len:
                        latest_seen_traj_len = len(all_steps)
                    if len(all_steps) > baseline_traj:
                        new_steps = all_steps[baseline_traj:]
                    hub_fail_streak = 0
                except Exception:
                    hub_fail_streak += 1

                if not cascade_status:
                    try:
                        conv_st = await asyncio.to_thread(
                            _call_conversation_service,
                            hub_now,
                            "GetConversation",
                            {"conversationId": conv_id},
                        )
                        st_obj = conv_st.get("conversation") or conv_st
                        run_state = str((st_obj.get("state") or {}).get("runState") or "")
                        if run_state:
                            hub_fail_streak = 0
                    except Exception:
                        hub_fail_streak += 1

                if hub_fail_streak >= 12:
                    end_reason = "hub_lost"
                    break

                has_waiting_step = any(
                    "WAITING" in str(s.get("status") or "") for s in new_steps
                )
                has_canceled_step = any(
                    str(s.get("status") or "") == "CORTEX_STEP_STATUS_CANCELED"
                    for s in new_steps
                )
                has_error_step = any(
                    str(s.get("type") or "") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
                    or str(s.get("status") or "") == "CORTEX_STEP_STATUS_ERROR"
                    for s in new_steps
                )
                has_active_tool = any(
                    str(s.get("type") or "") not in ("CORTEX_STEP_TYPE_USER_INPUT", "CORTEX_STEP_TYPE_PLANNER_RESPONSE")
                    and str(s.get("status") or "") in ("CORTEX_STEP_STATUS_RUNNING", "CORTEX_STEP_STATUS_PENDING", "CORTEX_STEP_STATUS_WAITING")
                    for s in new_steps
                )

                # 1. 先读 transcript.jsonl，顺手检测是否有尚未回调结束的异步后台任务（如 ComfyUI 渲染中）
                rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
                has_pending_bg_task = _has_pending_async_bg_task(rows, baseline_si)

                is_waiting = (
                    cascade_status == "CASCADE_RUN_STATUS_WAITING_FOR_USER"
                    or has_waiting_step
                )
                is_running = (
                    cascade_status == "CASCADE_RUN_STATUS_RUNNING"
                    or run_state == "RUN_STATE_RUNNING"
                )
                still_working = is_running or is_waiting or has_pending_bg_task

                if still_working:
                    seen_running = True
                    idle_since = 0.0

                stage_hint = (
                    "等待你在 AGY 确认"
                    if is_waiting
                    else ("后台任务执行中" if (has_pending_bg_task and not is_running) else ("后台执行工具中" if has_active_tool else "后台工作中"))
                )
                st["waiting_user"] = is_waiting
                st["stage_hint"] = stage_hint

                # 2. 从 transcript.jsonl 按步骤游标检查可分批推送的 PLANNER_RESPONSE
                max_row_si = baseline_si
                planner_rows: List[Tuple[int, Dict[str, Any]]] = []
                for r in rows:
                    si = int(r.get("step_index", -1))
                    if si > max_row_si:
                        max_row_si = si
                    if r.get("type") == "PLANNER_RESPONSE" and si > baseline_si:
                        planner_rows.append((si, r))

                planner_rows.sort(key=lambda item: item[0])
                pushed_this_tick = False
                for si, r in planner_rows:
                    if si in emitted_steps:
                        continue
                    content = (r.get("content") or "").strip()
                    if not content:
                        continue
                    # 判断该条阶段回复是否已经说完：
                    # 1) 整个任务已停止；2) 该步带 tool_calls；3) 已有更新的 step；4) Trajectory 中该步已是 DONE
                    step_done_in_traj = False
                    if 0 <= si < len(all_steps):
                        step_done_in_traj = str(all_steps[si].get("status") or "") == "CORTEX_STEP_STATUS_DONE"
                    ready_to_emit = (
                        (not still_working)
                        or bool(r.get("tool_calls"))
                        or (si < max_row_si)
                        or step_done_in_traj
                    )
                    if ready_to_emit:
                        emitted_steps.add(si)
                        if si > self._conv_last_emitted_si.get(conv_id, -1):
                            self._conv_last_emitted_si[conv_id] = si
                        await _push_batch_reply(content, turn_done=(not still_working))
                        pushed_this_tick = True

                # 2. 兜底：若磁盘 transcript 延迟未刷盘，直接从 GetCascadeTrajectory 提取已 DONE 的回复
                if new_steps:
                    for offset, s in enumerate(new_steps):
                        if str(s.get("type") or "") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                            continue
                        s_status = str(s.get("status") or "")
                        if still_working and s_status != "CORTEX_STEP_STATUS_DONE":
                            continue
                        pr = s.get("plannerResponse") or {}
                        cand = (pr.get("modifiedResponse") or pr.get("response") or "").strip()
                        if not cand:
                            continue
                        abs_idx = baseline_traj + offset
                        if abs_idx in emitted_steps:
                            continue
                        emitted_steps.add(abs_idx)
                        if abs_idx + 1 > self._conv_last_traj_count.get(conv_id, 0):
                            self._conv_last_traj_count[conv_id] = abs_idx + 1
                        await _push_batch_reply(cand, turn_done=(not still_working))
                        pushed_this_tick = True

                now_ts = time.time()
                elapsed = max(0, int(now_ts - st["started_ts"]))

                # 推送完过渡话后若 AGY 还在继续干活，或状态变化/心跳周期到，仅对当前活跃会话发前景思考态心跳
                if still_working and conv_id == self.get_active_conversation_id() and (
                    pushed_this_tick
                    or is_waiting != last_waiting
                    or stage_hint != last_stage_hint
                    or (now_ts - last_heartbeat_ts >= 12.0)
                ):
                    last_waiting = is_waiting
                    last_stage_hint = stage_hint
                    last_heartbeat_ts = now_ts
                    await _emit(
                        {
                            "type": "task_status",
                            "active": True,
                            "busy": True,
                            "waiting_user": is_waiting,
                            "elapsed_sec": elapsed,
                            "stage_hint": stage_hint,
                            "conversation_id": conv_id,
                            "display_who": display_who,
                        }
                    )

                # 3. 结束判定：不再运行也不在等待确认
                if not still_working:
                    if has_canceled_step and emitted_count == 0:
                        end_reason = "canceled"
                        break
                    if has_error_step and emitted_count == 0:
                        end_reason = "error"
                        break
                    if emitted_count > 0:
                        # 已经推过回复且 AGY 已空闲：再等 1.2 秒防极短尾步后干净收尾
                        if idle_since <= 0.0:
                            idle_since = now_ts
                        elif now_ts - idle_since >= 1.2:
                            break
                    else:
                        if seen_running or (now_ts - st["last_user_ts"] >= 6.0):
                            if idle_since <= 0.0:
                                idle_since = now_ts
                            elif now_ts - idle_since >= 2.5:
                                end_reason = "idle_empty"
                                break

                # 自适应轮询：前 15 秒 0.5s 保证闲聊秒回，长任务自动降到 1.5s 减轻 AGY 压力
                poll_interval = 0.5 if (now_ts - st["last_user_ts"]) < 15.0 else 1.5
                await asyncio.sleep(poll_interval)

            if emitted_count == 0:
                if not is_tail_wakeup:
                    if end_reason == "canceled":
                        fallback_msg = f"这轮对话在 Antigravity 里已经中止了，需要的话再跟{display_who}说一声就行。"
                        fallback_emo = "curious"
                    elif end_reason == "error":
                        fallback_msg = "Antigravity 执行这一步时遇到异常停下来了，主人可以切过去看下报错详情哦。"
                        fallback_emo = "shy"
                    elif end_reason == "hub_lost":
                        fallback_msg = "和本机 Antigravity 进程的连接暂时断开了，确认它还在运行后再试一下吧。"
                        fallback_emo = "sleepy"
                    else:
                        fallback_msg = "这轮操作已经停下来了，但没有返回新的文字回复，主人可以去 Antigravity 窗口看看现场结果。"
                        fallback_emo = "curious"
                    async for ev in self._emit_text_stream(
                        fallback_msg,
                        emotion=fallback_emo,
                        has_full_reply=True,
                        conversation_id=conv_id,
                        turn_done=True,
                    ):
                        await _emit(ev)
            else:
                turn_info = {
                    "conv_id": conv_id,
                    "project_id": str(st["char"].get("agy_project_id") or "__pet__"),
                    "project_name": f"桌宠 · {st['char'].get('name') or display_who}",
                    "user_text": st.get("user_text") or "",
                    "assistant_text": last_emitted_body,
                    "character": st["char"],
                    "ts": time.time(),
                }
                self.last_completed_turn = turn_info
                fin_cb = st.get("on_turn_finished")
                if fin_cb and st.get("interaction") == "chat" and turn_info["user_text"]:
                    try:
                        await fin_cb(turn_info)
                    except Exception:
                        pass
        finally:
            now_ts = time.time()
            if latest_seen_traj_len > self._conv_last_traj_count.get(conv_id, 0):
                self._conv_last_traj_count[conv_id] = latest_seen_traj_len
            st["active"] = False
            if self._active_watchers.get(conv_id) is st:
                self._active_watchers.pop(conv_id, None)
            self._pet_active_conv_ids.discard(conv_id)
            self._pet_recent_finish[conv_id] = now_ts
            self._last_pet_finish_ts = now_ts
            self._pet_turn_in_progress = bool(self._active_watchers)
            if conv_id == self.get_active_conversation_id():
                await _emit(
                    {
                        "type": "task_status",
                        "active": False,
                        "busy": False,
                        "waiting_user": False,
                        "elapsed_sec": max(0, int(now_ts - st["started_ts"])),
                        "stage_hint": "",
                        "conversation_id": conv_id,
                        "display_who": display_who,
                    }
                )
            elif emitted_count > 0:
                title = self._conv_title_cache.get(conv_id) or f"桌宠 · {display_who}"
                short_lbl = self._format_short_bg_label(title, "", "pet_topic")
                await _emit(
                    {
                        "type": "agy_task_done",
                        "source": "pet_topic",
                        "conversation_id": conv_id,
                        "title": title,
                        "project_name": display_who,
                        "text": f"「{short_lbl}」已经跑完啦，点右上角图标就能直接切回去看结果~",
                    }
                )

    async def check_and_attach_active_session_wakeup(
        self,
        emit_cb: Callable[[Dict[str, Any]], Awaitable[None]],
        on_turn_finished: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> bool:
        """活跃会话尾随监听：捕获异步后台任务（如 ComfyUI 后台生图）完成后唤醒 AGY 产出的后续回复。
        首次看到某会话时仅初始化游标不重放历史；之后一旦检测到 AGY 重新进入运行态或出现新的 PLANNER_RESPONSE，
        立即拉起 _run_conversation_watcher 自动点亮工作徽章并把最终图文消息推到桌宠气泡与手机屏。
        """
        char = self._get_active_character()
        pers = self._get_active_persona()
        skey = self._session_key(char["id"], self.permission_mode)
        conv_id = self.sessions.get(skey, "")
        if not conv_id or conv_id in self._active_watchers:
            return False

        hub = _discover_active_hub()
        if not hub:
            return False

        # 读当前运行态与 transcript 尾步
        cascade_status = ""
        all_steps: List[Dict[str, Any]] = []
        try:
            tr_info = await asyncio.to_thread(
                _call_language_server_service,
                hub,
                "GetCascadeTrajectory",
                {"cascadeId": conv_id},
                5.0,
            )
            cascade_status = str(tr_info.get("status") or "")
            all_steps = (tr_info.get("trajectory") or {}).get("steps") or []
        except Exception:
            pass

        rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
        planner_rows: List[Tuple[int, str]] = []
        max_si = -1
        for r in rows:
            if r.get("type") == "PLANNER_RESPONSE":
                content = (r.get("content") or "").strip()
                if content:
                    si = int(r.get("step_index", -1))
                    planner_rows.append((si, content))
                    if si > max_si:
                        max_si = si

        is_waiting = cascade_status == "CASCADE_RUN_STATUS_WAITING_FOR_USER" or any(
            "WAITING" in str(s.get("status") or "") for s in all_steps[-6:]
        )
        is_running = cascade_status == "CASCADE_RUN_STATUS_RUNNING"
        still_working = is_running or is_waiting

        # 首次观察到该会话：先种下当前游标与近期消息哈希，绝不重放旧历史
        if conv_id not in self._conv_last_emitted_si:
            self._conv_last_emitted_si[conv_id] = max_si
            self._conv_last_traj_count[conv_id] = len(all_steps)
            hset = self._conv_emitted_hashes.setdefault(conv_id, set())
            for _si, content in planner_rows[-8:]:
                hset.add(hashlib.sha1(content.encode("utf-8")).hexdigest())
            if not still_working:
                return False

        last_si = self._conv_last_emitted_si.get(conv_id, -1)
        last_traj = self._conv_last_traj_count.get(conv_id, 0)
        hset = self._conv_emitted_hashes.setdefault(conv_id, set())

        has_new_planner = any(
            si > last_si and hashlib.sha1(content.encode("utf-8")).hexdigest() not in hset
            for si, content in planner_rows
        )
        has_new_traj_planner = False
        if not has_new_planner and len(all_steps) > last_traj:
            for s in all_steps[last_traj:]:
                if str(s.get("type") or "") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                    pr = s.get("plannerResponse") or {}
                    cand = (pr.get("modifiedResponse") or pr.get("response") or "").strip()
                    if cand and hashlib.sha1(cand.encode("utf-8")).hexdigest() not in hset:
                        has_new_traj_planner = True
                        break

        if not (still_working or has_new_planner or has_new_traj_planner):
            return False

        async with self._lock:
            if conv_id in self._active_watchers:
                return False
            display_who = pers["name"] or char["name"] or "哈基米"
            stage_hint = "等待你在 AGY 确认" if is_waiting else "后台任务更新中"
            watcher_state: Dict[str, Any] = {
                "active": True,
                "conv_id": conv_id,
                "hub": hub,
                "char": dict(char),
                "display_who": display_who,
                "user_text": "",
                "interaction": "chat",
                "baseline_step_index": last_si,
                "baseline_traj_count": last_traj,
                "emitted_steps": set(),
                "emitted_hashes": hset,
                "is_tail_wakeup": True,
                "started_ts": time.time(),
                "last_user_ts": time.time(),
                "waiting_user": is_waiting,
                "stage_hint": stage_hint,
                "emit_cb": emit_cb,
                "on_turn_finished": on_turn_finished,
            }
            self._active_watchers[conv_id] = watcher_state
            self._pet_active_conv_ids.add(conv_id)
            self._pet_turn_in_progress = True

            if still_working:
                await emit_cb(
                    {
                        "type": "task_status",
                        "active": True,
                        "busy": True,
                        "waiting_user": is_waiting,
                        "elapsed_sec": 0,
                        "stage_hint": stage_hint,
                        "conversation_id": conv_id,
                        "display_who": display_who,
                    }
                )

            task = asyncio.create_task(self._run_conversation_watcher(watcher_state))
            watcher_state["task"] = task
            return True

    async def stream_reply(
        self,
        text: str,
        interaction: str = "chat",
        persona_id: str = "hajimi",
        permission_mode: Optional[str] = None,
        model_tier: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        perm = permission_mode if permission_mode in PERMISSION_PROFILES else self.permission_mode
        model = _normalize_model_id(model_tier) if (isinstance(model_tier, str) and model_tier.strip()) else self.model_tier
        if perm != self.permission_mode or model != self.model_tier:
            self.permission_mode = perm
            self.model_tier = model
            self._save_state()

        char = self._get_active_character()
        pers = self._get_active_persona()
        skey = self._session_key(char["id"], perm)
        display_who = pers["name"] or char["name"] or "哈基米"

        hub = _discover_active_hub()
        if not hub:
            async for ev in self._emit_text_stream(
                f"Antigravity 大脑还没醒呢~ 先打开桌面上的 Antigravity，{display_who}就能立刻连上陪你啦！",
                emotion="sleepy",
            ):
                yield ev
            return

        async with self._lock:
            self._pet_turn_in_progress = True
            tracked_conv_id = ""
            # 回复全过程统一使用单一进行态提示（带 busy=True 联动桌宠同步进入思考/加载姿态）
            unified_busy_text = f"{display_who}正在回复中……" if interaction != "poke" else "唔……"
            yield {
                "type": "status_hint",
                "text": unified_busy_text,
                "busy": True,
                "waiting_user": False,
            }

            try:
                conv_id = self.sessions.get(skey, "")
                if conv_id:
                    tracked_conv_id = conv_id
                    self._pet_active_conv_ids.add(conv_id)
                conv_project_id = ""
                # 校验已保存会话是否仍然存在于本机 AGY，并读取其所属项目 ID
                if conv_id:
                    try:
                        conv_info = await asyncio.to_thread(
                            _call_conversation_service,
                            hub,
                            "GetConversation",
                            {"conversationId": conv_id},
                        )
                        conv_obj = conv_info.get("conversation") or conv_info
                        conv_project_id = str(
                            (conv_obj.get("metadata") or {}).get("projectId") or ""
                        ).strip()
                    except Exception:
                        conv_id = ""
                        conv_project_id = ""
                        self.sessions.pop(skey, None)
                        self._save_state()

                prev_step_index = -1
                prev_traj_step_count = 0
                if conv_id:
                    old_rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
                    for r in old_rows:
                        if r.get("type") == "PLANNER_RESPONSE" and r.get("content"):
                            si = int(r.get("step_index", -1))
                            if si > prev_step_index:
                                prev_step_index = si
                    try:
                        old_tr = await asyncio.to_thread(
                            _call_language_server_service,
                            hub,
                            "GetCascadeTrajectory",
                            {"cascadeId": conv_id},
                            6.0,
                        )
                        prev_traj_step_count = len((old_tr.get("trajectory") or {}).get("steps") or [])
                    except Exception:
                        prev_traj_step_count = 0

                cascade_cfg = await asyncio.to_thread(_build_cascade_config, hub, perm, model)

                if not conv_id:
                    is_native_agy = char.get("source") == "agy_agent"
                    bound_project_id = (char.get("agy_project_id") or "").strip()
                    base_agent = (char.get("base_agent") or "").strip()

                    if is_native_agy:
                        target_profile = char.get("agy_profile") or base_agent or "my-custom-agent"
                    else:
                        profile_cfg = PERMISSION_PROFILES[perm]
                        target_profile = base_agent or profile_cfg["profile"]

                    prompt = self._build_initial_prompt(text, interaction, char, pers, perm)
                    tags = ["hajimi-pet", char["id"], perm]
                    initial_sent = False

                    # 1. 主路径：通过 StartCascade + UpdateConversation + UpdateConversationAnnotations + SendUserCascadeMessage
                    #    一次完整挂载：所属项目（projectEnvConfig）、主 Agent、以及真正控制右下角放行门的会话权限预设（permissionPreset）
                    try:
                        cascade_payload: Dict[str, Any] = {
                            "source": "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT",
                            "trajectoryType": "CORTEX_TRAJECTORY_TYPE_CASCADE",
                            "interactionMode": "INTERACTION_MODE_INTERACTIVE",
                            "tags": tags,
                        }
                        if bound_project_id:
                            await asyncio.to_thread(
                                _sync_project_permission_preset, hub, bound_project_id, perm
                            )
                            cascade_payload["projectEnvConfig"] = {
                                "projectId": bound_project_id,
                                "defaultProjectEnvironment": {},
                            }
                        agent_to_bind = base_agent or (target_profile if is_native_agy else "")
                        if agent_to_bind:
                            script_item, agent_uri = await asyncio.to_thread(
                                _find_agent_script_item, hub, agent_to_bind
                            )
                            if script_item:
                                cascade_payload["agentScriptItem"] = script_item
                            if agent_uri:
                                cascade_payload["agentPath"] = agent_uri
                            cascade_payload["activeProfile"] = agent_to_bind

                        sc = await asyncio.to_thread(
                            _call_language_server_service,
                            hub,
                            "StartCascade",
                            cascade_payload,
                            20.0,
                        )
                        conv_id = str(sc.get("cascadeId") or sc.get("cascade_id") or "").strip()
                        if conv_id:
                            try:
                                await asyncio.to_thread(
                                    _call_conversation_service,
                                    hub,
                                    "UpdateConversation",
                                    {
                                        "conversationId": conv_id,
                                        "annotations": {"tags": tags},
                                    },
                                )
                            except Exception:
                                pass
                            await asyncio.to_thread(
                                _sync_conversation_permission_preset, hub, conv_id, perm
                            )
                            await asyncio.to_thread(
                                _call_language_server_service,
                                hub,
                                "SendUserCascadeMessage",
                                {
                                    "cascadeId": conv_id,
                                    "items": [{"text": prompt}],
                                    "cascadeConfig": cascade_cfg,
                                },
                                25.0,
                            )
                            initial_sent = True
                    except Exception:
                        conv_id = ""
                        initial_sent = False

                    # 2. 兜底：若 StartCascade 不可用，退回 agentapi new-conversation
                    if not conv_id:
                        args = [
                            "new-conversation",
                            f"--profile={target_profile}",
                        ]
                        if model != "auto":
                            args.append(f"--model={model}")
                        args.append(prompt)

                        res = await asyncio.to_thread(_run_agentapi, hub, args)
                        conv_id = (
                            res.get("response", {})
                            .get("newConversation", {})
                            .get("conversationId", "")
                        )
                    if not conv_id:
                        raise RuntimeError("未能从 Antigravity 获取新会话 ID")

                    self.sessions[skey] = conv_id
                    tracked_conv_id = conv_id
                    self._pet_active_conv_ids.add(conv_id)
                    self._persona_hot_swapped = False
                    self._save_state()

                    if not initial_sent:
                        try:
                            await asyncio.to_thread(
                                _call_conversation_service,
                                hub,
                                "UpdateConversation",
                                {
                                    "conversationId": conv_id,
                                    "annotations": {"tags": tags},
                                },
                            )
                        except Exception:
                            pass
                        await asyncio.to_thread(
                            _sync_conversation_permission_preset, hub, conv_id, perm
                        )
                else:
                    bound_pid = str(char.get("agy_project_id") or "").strip()
                    is_cross_project = bool(bound_pid and conv_project_id != bound_pid)
                    prompt = self._build_followup_prompt(
                        text, interaction, char, pers, is_cross_project=is_cross_project, conv_id=conv_id
                    )
                    # 续聊前也同步一次当前会话的权限预设，确保切换自动放行/需确认立即生效
                    await asyncio.to_thread(
                        _sync_conversation_permission_preset, hub, conv_id, perm
                    )
                    try:
                        await asyncio.to_thread(
                            _call_language_server_service,
                            hub,
                            "SendUserCascadeMessage",
                            {
                                "cascadeId": conv_id,
                                "items": [{"text": prompt}],
                                "cascadeConfig": cascade_cfg,
                            },
                            25.0,
                        )
                    except Exception:
                        args = ["send-message", conv_id, prompt]
                        await asyncio.to_thread(_run_agentapi, hub, args)

                # 等待本机 AGY 完成本轮回复，实时感知工具执行 / 等待确认 / 中途中止 / 报错 / 提前结束
                reply_text = ""
                end_reason = ""
                tool_notified = False
                waiting_notified = False
                seen_running = False
                idle_since = 0.0
                start_ts = time.time()
                deadline = start_ts + 180.0
                await asyncio.sleep(0.8)

                while time.time() < deadline:
                    hub_now = _discover_active_hub() or hub
                    run_state = ""
                    cascade_status = ""
                    new_steps: List[Dict[str, Any]] = []
                    try:
                        tr_info = await asyncio.to_thread(
                            _call_language_server_service,
                            hub_now,
                            "GetCascadeTrajectory",
                            {"cascadeId": conv_id},
                            6.0,
                        )
                        cascade_status = str(tr_info.get("status") or "")
                        all_steps = (tr_info.get("trajectory") or {}).get("steps") or []
                        if len(all_steps) > prev_traj_step_count:
                            new_steps = all_steps[prev_traj_step_count:]
                    except Exception:
                        pass

                    if not cascade_status:
                        try:
                            st = await asyncio.to_thread(
                                _call_conversation_service,
                                hub_now,
                                "GetConversation",
                                {"conversationId": conv_id},
                            )
                            st_obj = st.get("conversation") or st
                            run_state = str((st_obj.get("state") or {}).get("runState") or "")
                        except Exception:
                            pass

                    rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
                    new_tool_step = False
                    latest_content = ""
                    latest_step = prev_step_index

                    for r in rows:
                        if r.get("type") != "PLANNER_RESPONSE":
                            continue
                        si = int(r.get("step_index", -1))
                        if si <= prev_step_index:
                            continue
                        if r.get("tool_calls"):
                            new_tool_step = True
                        content = (r.get("content") or "").strip()
                        if content and si >= latest_step:
                            latest_step = si
                            latest_content = content

                    # 兜底：若磁盘 transcript.jsonl 延迟未刷盘，直接从 GetCascadeTrajectory 内存步态提取回复
                    if not latest_content and new_steps:
                        for s in reversed(new_steps):
                            if str(s.get("type") or "") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                                pr = s.get("plannerResponse") or {}
                                cand = (pr.get("modifiedResponse") or pr.get("response") or "").strip()
                                if cand:
                                    latest_content = cand
                                    break

                    has_waiting_step = any(
                        "WAITING" in str(s.get("status") or "") for s in new_steps
                    )
                    has_canceled_step = any(
                        str(s.get("status") or "") == "CORTEX_STEP_STATUS_CANCELED"
                        for s in new_steps
                    )
                    has_error_step = any(
                        str(s.get("type") or "") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
                        or str(s.get("status") or "") == "CORTEX_STEP_STATUS_ERROR"
                        for s in new_steps
                    )
                    has_running_tool = any(
                        str(s.get("type") or "") not in ("CORTEX_STEP_TYPE_USER_INPUT", "CORTEX_STEP_TYPE_PLANNER_RESPONSE")
                        for s in new_steps
                    )

                    is_waiting = (
                        cascade_status == "CASCADE_RUN_STATUS_WAITING_FOR_USER"
                        or has_waiting_step
                    )
                    is_running = (
                        cascade_status == "CASCADE_RUN_STATUS_RUNNING"
                        or run_state == "RUN_STATE_RUNNING"
                    )

                    if is_running:
                        seen_running = True
                        idle_since = 0.0
                        if waiting_notified and not is_waiting:
                            waiting_notified = False
                            yield {
                                "type": "status_hint",
                                "text": unified_busy_text,
                                "busy": True,
                                "waiting_user": False,
                                "conversation_id": conv_id,
                            }

                    if is_waiting and not waiting_notified:
                        waiting_notified = True
                        idle_since = 0.0
                        yield {
                            "type": "status_hint",
                            "text": f"{display_who}正在等你在 Antigravity 里点允许，确认后就会继续……",
                            "busy": True,
                            "waiting_user": True,
                            "conversation_id": conv_id,
                        }

                    if latest_content and not is_running and not is_waiting:
                        reply_text = latest_content
                        break

                    # 如果已经不再运行也不在等待确认，检测是否中途中止/报错/空结束，避免卡死 180 秒
                    if not is_running and not is_waiting:
                        now_poll = time.time()
                        if has_canceled_step:
                            end_reason = "canceled"
                            break
                        if has_error_step:
                            end_reason = "error"
                            break
                        if seen_running or (now_poll - start_ts >= 6.0):
                            if idle_since <= 0.0:
                                idle_since = now_poll
                            elif now_poll - idle_since >= 2.5:
                                end_reason = "idle_empty"
                                break

                    await asyncio.sleep(0.5)

                if not reply_text:
                    if end_reason == "canceled":
                        fallback_msg = f"这轮对话在 Antigravity 里已经中止了，需要的话再跟{display_who}说一声就行。"
                        fallback_emo = "curious"
                    elif end_reason == "error":
                        fallback_msg = f"Antigravity 执行这一步时遇到异常停下来了，主人可以切过去看下报错详情哦。"
                        fallback_emo = "shy"
                    elif end_reason == "idle_empty":
                        fallback_msg = f"这轮操作已经停下来了，但没有返回新的文字回复，主人可以去 Antigravity 窗口看看现场结果。"
                        fallback_emo = "curious"
                    else:
                        fallback_msg = "唔……这次任务好像跑得有点久，主人可以直接切去 Antigravity 窗口看看进度哦！"
                        fallback_emo = "curious"
                    async for ev in self._emit_text_stream(
                        fallback_msg,
                        emotion=fallback_emo,
                        has_full_reply=True,
                        conversation_id=conv_id,
                    ):
                        yield ev
                    return

                seq = extract_pet_control_sequence(reply_text)
                clean_body = seq["text"]
                action = seq["action"]
                expr_queue = _build_expression_queue(seq.get("emotions") or [], clean_body)
                emotion = expr_queue[0]["expression"]
                expr_hint = expr_queue[0]["expr_hint"]
                bubble_text, has_full = _summarize_for_bubble(clean_body, display_who=display_who)
                self.last_completed_turn = {
                    "conv_id": conv_id,
                    "project_id": str(char.get("agy_project_id") or "__pet__"),
                    "project_name": f"桌宠 · {char.get('name') or display_who}",
                    "user_text": text if interaction == "chat" else "",
                    "assistant_text": clean_body,
                    "character": char,
                    "ts": time.time(),
                }

                async for ev in self._emit_text_stream(
                    bubble_text,
                    emotion=emotion,
                    has_full_reply=has_full,
                    conversation_id=conv_id,
                    full_text=clean_body,
                    action=action,
                    expr_hint=expr_hint,
                    expression_queue=expr_queue,
                ):
                    yield ev

            except Exception as exc:
                err_msg = str(exc).strip()[:120]
                async for ev in self._emit_text_stream(
                    f"哎呀，刚才和 Antigravity 大脑信号晃了一下（{err_msg}），主人再试一次好不好？",
                    emotion="shy",
                ):
                    yield ev
            finally:
                now_ts = time.time()
                self._pet_turn_in_progress = False
                self._last_pet_finish_ts = now_ts
                if tracked_conv_id:
                    self._pet_active_conv_ids.discard(tracked_conv_id)
                    self._pet_recent_finish[tracked_conv_id] = now_ts
