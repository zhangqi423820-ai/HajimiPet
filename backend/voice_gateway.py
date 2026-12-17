"""HajimiPet 极简语音网关（MOSS 云端多 Key 无限轮换 + 硬件显存监控 + 哈基米规则实时热同步）。

职责纯粹、零冗余：
1. 管理无上限 MOSS API Key 轮换池（支持单 Key 绑定各自账号的专属 voice_id，MOSS ASR 与 TTS 共用）。
2. 提供云端 MOSS TTS 合成落盘，自动生成 .meta.json 供前端拟真语音条「转文字」按钮读取。
3. 提供实时 NVIDIA 显存（VRAM）与系统内存（RAM）监控。
4. 通过设置开关实时热更新桌宠绑定项目规则文件（<绑定项目目录>/.agents/rules/voice-note.md）中的路由策略区块。
"""

from __future__ import annotations

import base64
import copy
import ctypes
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("hajimi.voice_gateway")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
VOICE_SETTINGS_PATH = DATA_DIR / "voice_settings.json"
TMP_TTS_DIR = DATA_DIR / "tmp_tts"
DEFAULT_VOICE_RULE_PATH = (
    Path(os.environ["HAJIMIPET_VOICE_RULE_PATH"])
    if os.environ.get("HAJIMIPET_VOICE_RULE_PATH")
    else (PROJECT_ROOT / "data" / "voice-note.md")
)
VOICESTUDIO_ROOT = Path(os.environ.get("VOICESTUDIO_ROOT", str(PROJECT_ROOT.parent / "VoiceStudio")))
VOICESTUDIO_BACKEND_DIR = VOICESTUDIO_ROOT / "app" / "resources" / "backend"
VOICESTUDIO_PYTHONW = VOICESTUDIO_ROOT / ".venv" / "Scripts" / "pythonw.exe"
VOICESTUDIO_PYTHON = VOICESTUDIO_ROOT / ".venv" / "Scripts" / "python.exe"
VOICESTUDIO_MCP_OUTPUT_DIR = VOICESTUDIO_ROOT / "data" / "mcp_output"

DEFAULT_USER_VOICE_ID = ""

MOSS_TTS_MODELS = [
    {"id": "moss-tts-2.0-flash-preview", "name": "MOSS-TTS 2.0 Flash（超低延迟，推荐）", "cost": "约 ¥0.20 / 万字"},
    {"id": "moss-tts-1.5-flash", "name": "MOSS-TTS 1.5 Flash（高表现力）", "cost": "约 ¥2.00 / 万字"},
    {"id": "moss-tts-1.0-pro", "name": "MOSS-TTS 1.0 Pro（旗舰细腻）", "cost": "约 ¥2.00 / 万字"},
]

ROUTE_START_MARKER = "<!-- VOICE_ROUTE_START -->"
ROUTE_END_MARKER = "<!-- VOICE_ROUTE_END -->"

ROUTE_MODE_LABELS = {
    "off": "已关闭语音（仅文字回复）",
    "cloud": "云端 MOSS 模式（默认，0 显存占用）",
    "hybrid": "混合模式（日常云端 MOSS + 高演技按需本地 VoiceStudio）",
    "local": "本地 VoiceStudio 模式（高演技 / 气息副语言）",
}


def _default_settings() -> Dict[str, Any]:
    return {
        "route_mode": "cloud",  # cloud | hybrid | local
        "rule_file_path": str(DEFAULT_VOICE_RULE_PATH),
        "api_keys": [],
        "cloud": {
            "base_url": "https://api.mosi.cn/v1/audio/speech",
            "model": "moss-tts-2.0-flash-preview",
            "default_voice_id": DEFAULT_USER_VOICE_ID,
            "response_format": "mp3",
        },
        "voicestudio": {
            "port": 3900,
            "auto_unload_enabled": True,
            "idle_unload_sec": 300,
            "cache_max_files": 60,
            "cache_max_age_days": 3,
        },
        "playback": {
            "enabled": True,
            "auto_play_voice_note": False,
            "task_done_chime": True,
            "volume": 0.85,
        },
    }


def mask_api_key(key: str) -> str:
    s = (key or "").strip()
    if len(s) <= 8:
        return "*" * len(s) if s else ""
    return f"{s[:4]}...{s[-4:]}"


def _build_route_rule_block(enabled: bool, route_mode: str) -> str:
    if not enabled:
        return (
            f"{ROUTE_START_MARKER}\n"
            f"- **当前生效模式**：{ROUTE_MODE_LABELS['off']}\n"
            "- **调用要求**：主人当前关闭了语音功能，请**只用文字回复**，不要主动生成或发送语音条（除非主人明确在消息里开口要求）。\n"
            f"{ROUTE_END_MARKER}"
        )
    if route_mode == "hybrid":
        return (
            f"{ROUTE_START_MARKER}\n"
            f"- **当前生效模式**：{ROUTE_MODE_LABELS['hybrid']}\n"
            "- **统一工具调用（严禁写脚本、严禁调用 write_file 或 run_command）**：发语音时一律直接一步调用 `moss_voice` MCP 的 `send_voice` 工具——日常撒娇、关心、吐槽只传 `text=\"纯净口语台词\"`（自动走 0 显存云端 MOSS）；需要高演技、贴耳气声或中括号声乐事件标签时，参考 `breeze-tts-2-prompting` 技能一并传入 `instruct` 与 `guidance_scale`（网关自动走本地 VoiceStudio）。拿到返回的 `![voice:...](...)` 原样输出即可。\n"
            f"{ROUTE_END_MARKER}"
        )
    if route_mode == "local":
        return (
            f"{ROUTE_START_MARKER}\n"
            f"- **当前生效模式**：{ROUTE_MODE_LABELS['local']}\n"
            "- **统一工具调用（严禁写脚本、严禁调用 write_file 或 run_command）**：需要发语音时，参考 `breeze-tts-2-prompting` 技能写好口语台词（可含中括号气息/声乐标签）与中文语气导演词，**直接一步调用 `moss_voice` MCP 的 `send_voice(text=\"台词\", instruct=\"中文导演指令\", guidance_scale=\"2.8\")`**。网关会自动复用或静默拉起本地 VoiceStudio 并自动管理显存，拿到返回的 `![voice:...](...)` 原样输出即可。\n"
            f"{ROUTE_END_MARKER}"
        )
    return (
        f"{ROUTE_START_MARKER}\n"
        f"- **当前生效模式**：{ROUTE_MODE_LABELS['cloud']}\n"
        "- **统一工具调用（严禁写脚本、严禁调用 write_file 或 run_command）**：需要发语音时，直接一步调用 `moss_voice` MCP 的 `send_voice(text=\"纯净口语台词\")`（0 显存低延迟、自动多 Key 轮换），拿到返回的 `![voice:...](...)` 原样输出即可；"
        "**当前模式下禁止主动调用本地 VoiceStudio 占用显存**。\n"
        f"{ROUTE_END_MARKER}"
    )


_VOCAL_TAG_PAIR_RE = re.compile(
    r"\[(?:[\u4e00-\u9fff]{1,8}|[a-zA-Z][a-zA-Z0-9_\-\s]{0,16})\]"
)
_BROKEN_VOCAL_TAG_RE = re.compile(
    r"\[(?:耳语|轻声|低语|吸气|呼气|叹气|轻笑|笑声|偷笑|窃笑|咯咯笑|闷笑|冷笑|苦笑|嗤笑|停顿|喘息|哽咽|抽泣|咳嗽|清嗓|哈欠|鼻息|气声|撒娇|嘟囔|嗯哼|呜咽|吮吸|吞咽|啧|哼|sigh|laugh|laughter|whisper|gasp|pause|chuckle|giggle|breath|cough|yawn)\s*",
    re.IGNORECASE,
)


def strip_vocal_tags_for_display(text: str) -> str:
    """清理展示用转文字中的声乐控制标签与残缺括号，不影响送往引擎的原始台词。"""
    s = str(text or "")
    s = _VOCAL_TAG_PAIR_RE.sub("", s)
    s = _BROKEN_VOCAL_TAG_RE.sub("", s)
    s = s.replace("[", "").replace("]", "")
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"^\s*[，,、；;：:]+\s*", "", s)
    return s.strip()


class VoiceGateway:
    """纯净的 MOSS 云端多 Key 语音网关 + 显存监控 + 哈基米规则实时热同步。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._vs_gen_lock = threading.Lock()
        self._rr_cursor = 0
        self._settings = self._load_settings()
        self._telemetry_cache: Tuple[float, Dict[str, Any]] = (0.0, {})
        self._last_latency_ms = 0
        self._last_engine_used = ""
        self._last_rule_sync: Dict[str, Any] = {"synced": False, "path": "", "mode_key": "", "error": ""}
        self._vs_proc: Optional[subprocess.Popen] = None
        self._vs_last_activity_ts: float = 0.0
        self._vs_last_loaded_seen_ts: float = 0.0
        self._vs_last_unload_at: int = 0
        self._vs_last_unload_msg: str = ""
        self._last_cache_cleanup_ts: float = 0.0
        self.sync_voice_rule()
        self._start_watchdog()

    def _load_settings(self) -> Dict[str, Any]:
        base = _default_settings()
        if VOICE_SETTINGS_PATH.exists():
            try:
                raw = json.loads(VOICE_SETTINGS_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    rm = raw.get("route_mode") or raw.get("mode") or "cloud"
                    if rm in ("cloud", "hybrid", "local"):
                        base["route_mode"] = rm
                    if raw.get("rule_file_path"):
                        base["rule_file_path"] = str(raw["rule_file_path"]).strip()
                    if isinstance(raw.get("api_keys"), list):
                        base["api_keys"] = raw["api_keys"]
                    if isinstance(raw.get("cloud"), dict):
                        for k in ("base_url", "model", "default_voice_id", "response_format"):
                            if raw["cloud"].get(k):
                                base["cloud"][k] = str(raw["cloud"][k]).strip()
                    if isinstance(raw.get("voicestudio"), dict):
                        vs = raw["voicestudio"]
                        if "port" in vs:
                            try:
                                base["voicestudio"]["port"] = max(1024, min(65535, int(vs["port"])))
                            except Exception:
                                pass
                        if "auto_unload_enabled" in vs:
                            base["voicestudio"]["auto_unload_enabled"] = bool(vs["auto_unload_enabled"])
                        if "idle_unload_sec" in vs:
                            try:
                                base["voicestudio"]["idle_unload_sec"] = max(30, min(7200, int(vs["idle_unload_sec"])))
                            except Exception:
                                pass
                        if "cache_max_files" in vs:
                            try:
                                base["voicestudio"]["cache_max_files"] = max(10, min(500, int(vs["cache_max_files"])))
                            except Exception:
                                pass
                        if "cache_max_age_days" in vs:
                            try:
                                base["voicestudio"]["cache_max_age_days"] = max(1, min(90, int(vs["cache_max_age_days"])))
                            except Exception:
                                pass
                    if isinstance(raw.get("playback"), dict):
                        pb = raw["playback"]
                        if "enabled" in pb:
                            base["playback"]["enabled"] = bool(pb["enabled"])
                        if "auto_play_voice_note" in pb:
                            base["playback"]["auto_play_voice_note"] = bool(pb["auto_play_voice_note"])
                        if "task_done_chime" in pb:
                            base["playback"]["task_done_chime"] = bool(pb["task_done_chime"])
                        if "volume" in pb:
                            try:
                                base["playback"]["volume"] = max(0.0, min(1.0, float(pb["volume"])))
                            except Exception:
                                pass
            except Exception as exc:
                logger.warning("读取 voice_settings.json 失败，使用默认配置: %s", exc)
        return base

    def _save_settings(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = VOICE_SETTINGS_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._settings, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(VOICE_SETTINGS_PATH)

    def sync_voice_rule(self) -> Dict[str, Any]:
        """根据当前开关实时替换哈基米项目规则文件内的 VOICE_ROUTE 区块。"""
        with self._lock:
            enabled = bool(self._settings.get("playback", {}).get("enabled", True))
            route_mode = str(self._settings.get("route_mode") or "cloud")
            if route_mode not in ("cloud", "hybrid", "local"):
                route_mode = "cloud"
            rule_path = Path(self._settings.get("rule_file_path") or str(DEFAULT_VOICE_RULE_PATH))
            mode_key = "off" if not enabled else route_mode
            new_block = _build_route_rule_block(enabled, route_mode)

        try:
            rule_path.parent.mkdir(parents=True, exist_ok=True)
            if rule_path.exists():
                content = rule_path.read_text(encoding="utf-8")
                if ROUTE_START_MARKER in content and ROUTE_END_MARKER in content:
                    pattern = re.compile(
                        re.escape(ROUTE_START_MARKER) + r".*?" + re.escape(ROUTE_END_MARKER),
                        re.DOTALL,
                    )
                    updated = pattern.sub(lambda _m: new_block, content, count=1)
                else:
                    updated = content.rstrip() + "\n\n" + new_block + "\n"
            else:
                updated = (
                    "---\ntrigger: always_on\n---\n\n"
                    "# 哈基米拟真语音条规范（由桌宠开关实时同步）\n\n"
                    + new_block
                    + "\n"
                )
            tmp = rule_path.with_suffix(".md.tmp")
            tmp.write_text(updated, encoding="utf-8")
            tmp.replace(rule_path)
            info = {
                "synced": True,
                "path": str(rule_path),
                "mode_key": mode_key,
                "mode_label": ROUTE_MODE_LABELS.get(mode_key, mode_key),
                "updated_at": int(time.time()),
                "error": "",
            }
        except Exception as exc:
            logger.error("同步哈基米语音规则文件失败: %s", exc)
            info = {
                "synced": False,
                "path": str(rule_path),
                "mode_key": mode_key,
                "mode_label": ROUTE_MODE_LABELS.get(mode_key, mode_key),
                "updated_at": int(time.time()),
                "error": str(exc),
            }
        with self._lock:
            self._last_rule_sync = info
        return info

    def get_hardware_telemetry(self, force: bool = False) -> Dict[str, Any]:
        now = time.time()
        if not force and (now - self._telemetry_cache[0]) < 2.5 and self._telemetry_cache[1]:
            return copy.deepcopy(self._telemetry_cache[1])

        info: Dict[str, Any] = {
            "has_gpu": False,
            "gpu_name": "未检测到 NVIDIA 独立显卡",
            "vram_total_mb": 0,
            "vram_used_mb": 0,
            "vram_free_mb": 0,
            "vram_percent": 0.0,
            "ram_total_mb": 0,
            "ram_used_mb": 0,
            "ram_percent": 0.0,
        }
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            ms = MEMORYSTATUSEX()
            ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
                total_mb = int(ms.ullTotalPhys // (1024 * 1024))
                avail_mb = int(ms.ullAvailPhys // (1024 * 1024))
                info["ram_total_mb"] = total_mb
                info["ram_used_mb"] = max(0, total_mb - avail_mb)
                info["ram_percent"] = float(ms.dwMemoryLoad)
        except Exception:
            pass

        try:
            cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"],
                stderr=subprocess.DEVNULL,
                timeout=2.5,
                creationflags=cf,
            ).decode("utf-8", errors="ignore").strip()
            if out:
                parts = [x.strip() for x in out.splitlines()[0].split(",")]
                if len(parts) >= 4:
                    v_total = int(float(parts[1]))
                    v_used = int(float(parts[2]))
                    v_free = int(float(parts[3]))
                    info["has_gpu"] = True
                    info["gpu_name"] = parts[0]
                    info["vram_total_mb"] = v_total
                    info["vram_used_mb"] = v_used
                    info["vram_free_mb"] = v_free
                    info["vram_percent"] = round((v_used / max(1, v_total)) * 100.0, 1)
        except Exception:
            pass

        self._telemetry_cache = (now, info)
        return copy.deepcopy(info)

    def get_public_status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            safe_keys = []
            active_count = 0
            for item in self._settings.get("api_keys", []):
                st = item.get("status", "ok")
                cd = float(item.get("cooldown_until", 0) or 0)
                if st == "cooldown" and cd <= now:
                    st = "ok"
                    item["status"] = "ok"
                    item["cooldown_until"] = 0
                enabled = bool(item.get("enabled", True))
                if enabled and st == "ok":
                    active_count += 1
                safe_keys.append({
                    "id": item.get("id", ""),
                    "label": item.get("label", ""),
                    "masked_key": mask_api_key(item.get("key", "")),
                    "voice_id": str(item.get("voice_id") or "").strip(),
                    "enabled": enabled,
                    "status": st,
                    "cooldown_left_sec": max(0, int(cd - now)) if st == "cooldown" else 0,
                    "use_count": int(item.get("use_count", 0) or 0),
                    "fail_count": int(item.get("fail_count", 0) or 0),
                    "last_error": item.get("last_error", ""),
                })
            return {
                "ok": True,
                "route_mode": self._settings.get("route_mode", "cloud"),
                "cloud": copy.deepcopy(self._settings.get("cloud", {})),
                "voicestudio": {
                    **copy.deepcopy(self._settings.get("voicestudio", {})),
                    **self.get_voicestudio_status(),
                },
                "playback": copy.deepcopy(self._settings.get("playback", {})),
                "api_keys": safe_keys,
                "active_key_count": active_count,
                "total_key_count": len(safe_keys),
                "cloud_models": MOSS_TTS_MODELS,
                "hardware": self.get_hardware_telemetry(),
                "rule_sync": copy.deepcopy(self._last_rule_sync),
                "last_latency_ms": self._last_latency_ms,
                "last_engine_used": self._last_engine_used,
            }

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        need_rule_sync = False
        with self._lock:
            if "route_mode" in patch and patch["route_mode"] in ("cloud", "hybrid", "local"):
                self._settings["route_mode"] = patch["route_mode"]
                need_rule_sync = True
            if isinstance(patch.get("cloud"), dict):
                c = self._settings["cloud"]
                for k in ("base_url", "model", "default_voice_id", "response_format"):
                    if k in patch["cloud"]:
                        c[k] = str(patch["cloud"][k] or "").strip()
            if isinstance(patch.get("voicestudio"), dict):
                vs = self._settings.setdefault("voicestudio", _default_settings()["voicestudio"])
                pvs = patch["voicestudio"]
                if "auto_unload_enabled" in pvs:
                    vs["auto_unload_enabled"] = bool(pvs["auto_unload_enabled"])
                if "idle_unload_sec" in pvs:
                    try:
                        vs["idle_unload_sec"] = max(30, min(7200, int(pvs["idle_unload_sec"])))
                    except Exception:
                        pass
                if "cache_max_files" in pvs:
                    try:
                        vs["cache_max_files"] = max(10, min(500, int(pvs["cache_max_files"])))
                    except Exception:
                        pass
                if "cache_max_age_days" in pvs:
                    try:
                        vs["cache_max_age_days"] = max(1, min(90, int(pvs["cache_max_age_days"])))
                    except Exception:
                        pass
            if isinstance(patch.get("playback"), dict):
                pb = self._settings["playback"]
                if "enabled" in patch["playback"]:
                    pb["enabled"] = bool(patch["playback"]["enabled"])
                    need_rule_sync = True
                for k in ("auto_play_voice_note", "task_done_chime"):
                    if k in patch["playback"]:
                        pb[k] = bool(patch["playback"][k])
                if "volume" in patch["playback"]:
                    try:
                        pb["volume"] = max(0.0, min(1.0, float(patch["playback"]["volume"])))
                    except Exception:
                        pass
            self._save_settings()
        if need_rule_sync:
            self.sync_voice_rule()
        return self.get_public_status()

    def add_api_keys(self, raw_keys: List[str], label_prefix: str = "MOSS Key") -> Dict[str, Any]:
        with self._lock:
            existing_set = {item.get("key", "").strip() for item in self._settings["api_keys"]}
            added = 0
            skipped = 0
            for raw in raw_keys:
                for piece in re.split(r"[\r\n,;]+", str(raw or "")):
                    k = piece.strip()
                    if not k or len(k) < 6:
                        continue
                    if k in existing_set:
                        skipped += 1
                        continue
                    idx = len(self._settings["api_keys"]) + 1
                    self._settings["api_keys"].append({
                        "id": f"k_{uuid.uuid4().hex[:10]}",
                        "label": f"{label_prefix} #{idx}",
                        "key": k,
                        "voice_id": "",
                        "enabled": True,
                        "status": "ok",
                        "cooldown_until": 0,
                        "fail_count": 0,
                        "use_count": 0,
                        "last_error": "",
                        "last_used_at": 0,
                    })
                    existing_set.add(k)
                    added += 1
            if added > 0:
                self._save_settings()
            st = self.get_public_status()
            st["added"] = added
            st["skipped"] = skipped
            return st

    def delete_api_key(self, key_id: str) -> Dict[str, Any]:
        with self._lock:
            before = len(self._settings["api_keys"])
            self._settings["api_keys"] = [x for x in self._settings["api_keys"] if x.get("id") != key_id]
            if len(self._settings["api_keys"]) != before:
                self._save_settings()
            return self.get_public_status()

    def toggle_api_key(self, key_id: str, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            for item in self._settings["api_keys"]:
                if item.get("id") == key_id:
                    item["enabled"] = bool(enabled)
                    if enabled and item.get("status") == "disabled":
                        item["status"] = "ok"
                        item["fail_count"] = 0
                        item["last_error"] = ""
                    break
            self._save_settings()
            return self.get_public_status()

    def update_api_key(self, key_id: str, voice_id: Optional[str] = None, label: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            for item in self._settings["api_keys"]:
                if item.get("id") == key_id:
                    if voice_id is not None:
                        item["voice_id"] = str(voice_id).strip()
                    if label is not None and str(label).strip():
                        item["label"] = str(label).strip()
                    break
            self._save_settings()
            return self.get_public_status()

    def reset_all_keys_health(self) -> Dict[str, Any]:
        with self._lock:
            for item in self._settings["api_keys"]:
                item["status"] = "ok"
                item["cooldown_until"] = 0
                item["fail_count"] = 0
                item["last_error"] = ""
            self._save_settings()
            return self.get_public_status()

    def _get_candidate_keys(self, fallback_single_key: str = "") -> List[Dict[str, Any]]:
        with self._lock:
            now = time.time()
            ready = []
            for item in self._settings.get("api_keys", []):
                if not item.get("enabled", True):
                    continue
                st = item.get("status", "ok")
                cd = float(item.get("cooldown_until", 0) or 0)
                if st == "cooldown" and cd <= now:
                    item["status"] = "ok"
                    item["cooldown_until"] = 0
                    st = "ok"
                if st == "ok" and item.get("key"):
                    ready.append(item)
            if ready:
                n = len(ready)
                start = self._rr_cursor % n
                self._rr_cursor = (self._rr_cursor + 1) % max(1, n)
                ordered = ready[start:] + ready[:start]
                return [{"id": x["id"], "label": x["label"], "key": x["key"]} for x in ordered]
            if fallback_single_key and fallback_single_key.strip():
                return [{"id": "__single__", "label": "单 Key 回退", "key": fallback_single_key.strip()}]
            return []

    def _get_key_voice_id(self, api_key: str) -> str:
        with self._lock:
            for item in self._settings.get("api_keys", []):
                if item.get("key") == api_key:
                    return str(item.get("voice_id") or "").strip()
        return ""

    def report_key_success(self, key_id: str) -> None:
        if not key_id or key_id == "__single__":
            return
        with self._lock:
            for item in self._settings["api_keys"]:
                if item.get("id") == key_id:
                    item["status"] = "ok"
                    item["cooldown_until"] = 0
                    item["fail_count"] = 0
                    item["last_error"] = ""
                    item["use_count"] = int(item.get("use_count", 0) or 0) + 1
                    item["last_used_at"] = time.time()
                    break
            self._save_settings()

    def report_key_error(self, key_id: str, http_code: int, message: str) -> bool:
        if not key_id or key_id == "__single__":
            return False
        is_voice_mismatch = http_code == 400 and "voice_id" in (message or "").lower()
        should_retry = http_code in (401, 402, 403, 429, 500, 502, 503, 504, 0) or is_voice_mismatch
        with self._lock:
            now = time.time()
            for item in self._settings["api_keys"]:
                if item.get("id") != key_id:
                    continue
                item["fail_count"] = int(item.get("fail_count", 0) or 0) + 1
                item["last_error"] = (message or f"HTTP {http_code}")[:160]
                if http_code == 429:
                    item["status"] = "cooldown"
                    item["cooldown_until"] = now + 60
                elif http_code in (401, 402, 403):
                    item["status"] = "disabled"
                    item["cooldown_until"] = 0
                elif http_code >= 500 or http_code == 0:
                    item["status"] = "cooldown"
                    item["cooldown_until"] = now + 15
                break
            self._save_settings()
        return should_retry

    def execute_with_key_rotation(
        self,
        fn: Callable[[str], Tuple[bool, int, Any, str]],
        fallback_single_key: str = "",
    ) -> Tuple[bool, Any, str, str]:
        candidates = self._get_candidate_keys(fallback_single_key=fallback_single_key)
        if not candidates:
            return False, None, "", "还没有可用的 MOSS API Key，请先在「语音与输入设置」里添加至少一把 Key。"
        last_err = ""
        for cand in candidates:
            ok, code, res, err = fn(cand["key"])
            if ok:
                self.report_key_success(cand["id"])
                return True, res, cand["label"], ""
            last_err = f"[{cand['label']}] {err}"
            if not self.report_key_error(cand["id"], code, err):
                break
        return False, None, "", last_err or "所有 MOSS Key 均调用失败，请检查 Key 与对应音色 ID。"

    def _call_moss_cloud_tts(
        self, text: str, voice_id: str, model: str, fmt: str, base_url: str, override_explicit: bool = False
    ) -> Tuple[bool, Optional[bytes], str, str]:
        def _attempt(api_key: str) -> Tuple[bool, int, Any, str]:
            per_key_vid = "" if override_explicit else self._get_key_voice_id(api_key)
            used_vid = per_key_vid or voice_id
            payload = {
                "model": model,
                "input": text,
                "voice_id": used_vid,
                "response_format": fmt,
            }
            req = urllib.request.Request(
                base_url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                method="POST",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "User-Agent": "HajimiPet/1.0",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    raw = resp.read()
                    if "audio" in ctype or "octet-stream" in ctype:
                        return True, resp.status, raw, ""
                    data = json.loads(raw.decode("utf-8", errors="ignore"))
                    audio_url = data.get("url") or (data.get("data") or {}).get("url")
                    if audio_url:
                        with urllib.request.urlopen(audio_url, timeout=25) as ar:
                            return True, 200, ar.read(), ""
                    if data.get("audio_data"):
                        return True, 200, base64.b64decode(data["audio_data"]), ""
                    return False, resp.status, None, f"接口未返回音频数据：{str(data)[:120]}"
            except urllib.error.HTTPError as e:
                err_body = ""
                try:
                    err_body = e.read().decode("utf-8", errors="ignore")[:180]
                except Exception:
                    pass
                return False, e.code, None, f"HTTP {e.code}: {err_body or e.reason}"
            except Exception as exc:
                return False, 0, None, str(exc)

        return self.execute_with_key_rotation(_attempt)

    def _cleanup_tts_cache(self, max_files: int = 120) -> None:
        try:
            TMP_TTS_DIR.mkdir(parents=True, exist_ok=True)
            files = sorted(TMP_TTS_DIR.glob("tts_*.*"), key=lambda p: p.stat().st_mtime, reverse=True)
            for old in files[max_files:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    def _synthesize_local_voicestudio(
        self,
        text: str,
        instruct: str = "",
        profile_id: str = "",
        guidance_scale: str = "",
        base_http_url: str = "http://127.0.0.1:8765",
    ) -> Dict[str, Any]:
        clean_txt = (text or "").strip()
        if not clean_txt:
            return {"ok": False, "error": "台词内容不能为空。"}
        display_transcript = strip_vocal_tags_for_display(clean_txt) or clean_txt

        with self._vs_gen_lock:
            st = self.get_voicestudio_status()
            if not st.get("running"):
                start_res = self.start_voicestudio_silent()
                if not start_res.get("ok"):
                    return {"ok": False, "error": start_res.get("error") or "无法自动启动本地 VoiceStudio 后台"}
                st = self.get_voicestudio_status()
                if not st.get("running"):
                    # 后台刚拉起时最多再多等 15 秒，避免冷启动首次调用直接失败
                    wait_deadline = time.time() + 15.0
                    while time.time() < wait_deadline:
                        time.sleep(0.8)
                        st = self.get_voicestudio_status()
                        if st.get("running"):
                            break
                if not st.get("running"):
                    return {"ok": False, "error": "本地 VoiceStudio 后台仍在初始化（端口 3900 未就绪），请稍等几秒后重试。"}

            base = self._vs_base_url()
            pid = (profile_id or "").strip() or "87d99bc2"
            gscale = (str(guidance_scale or "").strip()) or "2.8"
            inst = (instruct or "").strip()

            fields: Dict[str, str] = {
                "profile_id": pid,
                "engine": "audiocpp",
                "language": "zh",
                "guidance_scale": gscale,
                "text": clean_txt,
            }
            if inst:
                fields["instruct"] = inst

            boundary = uuid.uuid4().hex
            parts: List[bytes] = []
            for k, v in fields.items():
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
                )
            parts.append(f"--{boundary}--\r\n".encode("utf-8"))
            body = b"".join(parts)

            t0 = time.perf_counter()
            audio_bytes: bytes = b""
            dur_hdr: Optional[str] = None
            last_err = ""
            max_attempts = 2

            for attempt in range(1, max_attempts + 1):
                req = urllib.request.Request(
                    f"{base}/generate",
                    data=body,
                    method="POST",
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=240) as resp:
                        audio_bytes = resp.read()
                        dur_hdr = resp.headers.get("X-Audio-Duration")
                    if audio_bytes and len(audio_bytes) >= 256:
                        last_err = ""
                        break
                    last_err = "本地 VoiceStudio 返回了空音频数据。"
                    retryable = True
                except urllib.error.HTTPError as e:
                    err_body = ""
                    try:
                        err_body = e.read().decode("utf-8", errors="ignore")[:240]
                    except Exception:
                        pass
                    if e.code in (500, 502, 503, 504):
                        last_err = f"本地 VoiceStudio 引擎瞬时异常（HTTP {e.code}）：{err_body or e.reason}"
                        retryable = True
                    else:
                        last_err = f"本地 VoiceStudio 请求参数或状态异常（HTTP {e.code}）：{err_body or e.reason}"
                        retryable = False
                except Exception as exc:
                    last_err = f"连接本地 VoiceStudio 失败：{exc}"
                    retryable = True

                logger.warning(
                    "[voicestudio] 第 %d/%d 次合成失败（retryable=%s）: %s",
                    attempt,
                    max_attempts,
                    retryable,
                    last_err,
                )
                if not retryable or attempt >= max_attempts:
                    prefix = "本地 VoiceStudio 自动重试后仍失败：" if (retryable and max_attempts > 1) else ""
                    return {"ok": False, "error": f"{prefix}{last_err}"}
                time.sleep(1.5)

            if not audio_bytes or len(audio_bytes) < 256:
                return {"ok": False, "error": last_err or "本地 VoiceStudio 返回了空音频数据。"}

            VOICESTUDIO_MCP_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            ts_str = time.strftime("%Y%m%d_%H%M%S", time.localtime())
            out_file = VOICESTUDIO_MCP_OUTPUT_DIR / f"pet_voice_{ts_str}_{uuid.uuid4().hex[:4]}.wav"
            out_file.write_bytes(audio_bytes)

            dur_est = 0.0
            if dur_hdr:
                try:
                    dur_est = round(float(dur_hdr), 1)
                except Exception:
                    dur_est = 0.0
            if dur_est <= 0:
                try:
                    with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                        if wf.getframerate() > 0:
                            dur_est = round(wf.getnframes() / float(wf.getframerate()), 1)
                except Exception:
                    dur_est = max(1.0, round(len(audio_bytes) / 48000.0, 1))

            # 写入 sidecar .meta.json，保证前端「转文字」拿到干净人类可读文本与精准时长
            meta_file = out_file.with_name(out_file.name + ".meta.json")
            try:
                meta_file.write_text(
                    json.dumps(
                        {
                            "transcript": display_transcript,
                            "duration_sec": dur_est,
                            "engine": "local:voicestudio",
                            "voice_id": pid,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
            except Exception:
                pass

            latency_ms = int((time.perf_counter() - t0) * 1000)
            self._last_latency_ms = latency_ms
            self._last_engine_used = "local:voicestudio"
            self._vs_last_activity_ts = time.time()

            return {
                "ok": True,
                "file_path": str(out_file.resolve()),
                "duration_sec": dur_est,
                "transcript": display_transcript,
                "engine": "local:voicestudio",
                "engine_used": "local:voicestudio",
                "voice_id": pid,
                "latency_ms": latency_ms,
                "cached": False,
            }

    def synthesize_speech(
        self,
        text: str,
        character_id: str = "",
        override_voice_id: str = "",
        force_full: bool = True,
        base_http_url: str = "http://127.0.0.1:8765",
        instruct: str = "",
        profile_id: str = "",
        guidance_scale: str = "",
        force_route: str = "",
    ) -> Dict[str, Any]:
        clean_txt = (text or "").strip()
        if not clean_txt:
            return {"ok": False, "error": "台词内容不能为空。"}

        route_mode = (force_route or self._settings.get("route_mode") or "cloud").strip().lower()
        has_local_acting = bool((instruct or "").strip()) or bool(re.search(r"\[[\u4e00-\u9fff]{1,6}\]", clean_txt))
        use_local = (route_mode == "local") or (route_mode == "hybrid" and has_local_acting)
        if use_local:
            local_pid = (profile_id or "").strip()
            if not local_pid and override_voice_id and len(override_voice_id.strip()) <= 16 and "-" not in override_voice_id:
                local_pid = override_voice_id.strip()
            return self._synthesize_local_voicestudio(
                clean_txt,
                instruct=instruct,
                profile_id=local_pid,
                guidance_scale=guidance_scale,
                base_http_url=base_http_url,
            )

        cloud = self._settings.get("cloud", {})
        explicit_vid = (override_voice_id or "").strip()
        voice_id = explicit_vid or str(cloud.get("default_voice_id") or DEFAULT_USER_VOICE_ID).strip()
        model = str(cloud.get("model") or "moss-tts-2.0-flash-preview").strip()
        fmt = str(cloud.get("response_format") or "mp3").strip()
        if fmt not in ("mp3", "wav", "ogg"):
            fmt = "mp3"
        base_url = str(cloud.get("base_url") or "https://api.mosi.cn/v1/audio/speech").strip()

        cache_key = hashlib.sha1(f"{model}|{voice_id}|{fmt}|{clean_txt}".encode("utf-8")).hexdigest()[:16]
        display_transcript = strip_vocal_tags_for_display(clean_txt) or clean_txt
        TMP_TTS_DIR.mkdir(parents=True, exist_ok=True)
        out_file = TMP_TTS_DIR / f"tts_{cache_key}.{fmt}"
        meta_file = out_file.with_name(out_file.name + ".meta.json")

        if out_file.exists() and out_file.stat().st_size > 256:
            dur_est = max(1.0, round(out_file.stat().st_size / 16000.0, 1))
            if not meta_file.exists():
                try:
                    meta_file.write_text(
                        json.dumps({"transcript": display_transcript, "duration_sec": dur_est, "engine": f"cloud:{model}(cache)", "voice_id": voice_id}, ensure_ascii=False),
                        encoding="utf-8",
                    )
                except Exception:
                    pass
            return {
                "ok": True,
                "url": f"{base_http_url}/api/voice/audio/{out_file.name}",
                "audio_url": f"{base_http_url}/api/voice/audio/{out_file.name}",
                "file_path": str(out_file.resolve()),
                "duration_sec": dur_est,
                "transcript": display_transcript,
                "engine": f"cloud:{model}(cache)",
                "engine_used": f"cloud:{model}(cache)",
                "voice_id": voice_id,
                "latency_ms": 1,
                "cached": True,
            }

        t0 = time.perf_counter()
        ok, audio_bytes, key_label, cloud_err = self._call_moss_cloud_tts(
            clean_txt, voice_id, model, fmt, base_url, override_explicit=bool(explicit_vid)
        )
        if not ok or not audio_bytes:
            return {"ok": False, "error": cloud_err}

        latency_ms = int((time.perf_counter() - t0) * 1000)
        engine_used = f"cloud:{model}"
        self._last_latency_ms = latency_ms
        self._last_engine_used = engine_used

        out_file.write_bytes(audio_bytes)
        dur_est = max(1.0, round(len(audio_bytes) / 16000.0, 1))
        if fmt == "wav":
            try:
                with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
                    if wf.getframerate() > 0:
                        dur_est = round(wf.getnframes() / float(wf.getframerate()), 1)
            except Exception:
                pass
        try:
            meta_file.write_text(
                json.dumps({"transcript": display_transcript, "duration_sec": dur_est, "engine": engine_used, "voice_id": voice_id}, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception:
            pass
        self._cleanup_tts_cache()

        return {
            "ok": True,
            "url": f"{base_http_url}/api/voice/audio/{out_file.name}",
            "audio_url": f"{base_http_url}/api/voice/audio/{out_file.name}",
            "file_path": str(out_file.resolve()),
            "duration_sec": dur_est,
            "transcript": display_transcript,
            "engine": engine_used,
            "engine_used": engine_used,
            "key_label": key_label,
            "voice_id": voice_id,
            "latency_ms": latency_ms,
            "cached": False,
        }

    # ------------------------------------------------------------------
    # 本地 VoiceStudio 静默后台管理 + 空闲看门狗自动卸载模型 + 自动清缓存
    # ------------------------------------------------------------------

    def _vs_base_url(self) -> str:
        port = int((self._settings.get("voicestudio") or {}).get("port") or 3900)
        return f"http://127.0.0.1:{port}"

    def _vs_latest_output_mtime(self) -> float:
        latest = 0.0
        for d in (VOICESTUDIO_ROOT / "data" / "outputs", VOICESTUDIO_MCP_OUTPUT_DIR):
            try:
                if not d.exists():
                    continue
                for p in d.iterdir():
                    if p.is_file() and p.suffix.lower() in (".wav", ".mp3", ".ogg", ".flac", ".m4a"):
                        mt = p.stat().st_mtime
                        if mt > latest:
                            latest = mt
            except Exception:
                pass
        return latest

    def get_voicestudio_status(self) -> Dict[str, Any]:
        base = self._vs_base_url()
        running = False
        loaded_models: List[Any] = []
        loaded_count = 0
        try:
            with urllib.request.urlopen(f"{base}/model/loaded", timeout=1.2) as r:
                if r.status == 200:
                    running = True
                    data = json.loads(r.read().decode("utf-8", errors="ignore"))
                    loaded_models = data.get("models") if isinstance(data.get("models"), list) else []
                    loaded_count = int(data.get("count") or len(loaded_models))
        except Exception:
            running = False

        now = time.time()
        idle_sec = 0
        if running and loaded_count > 0:
            last_act = max(self._vs_last_activity_ts, self._vs_latest_output_mtime())
            if last_act <= 0:
                if self._vs_last_loaded_seen_ts <= 0:
                    self._vs_last_loaded_seen_ts = now
                last_act = self._vs_last_loaded_seen_ts
            idle_sec = max(0, int(now - last_act))
        else:
            self._vs_last_loaded_seen_ts = 0.0

        managed_pid = 0
        if self._vs_proc is not None and self._vs_proc.poll() is None:
            managed_pid = int(self._vs_proc.pid or 0)

        return {
            "running": running,
            "mcp_url": f"{base}/mcp/",
            "loaded_count": loaded_count,
            "loaded_models": loaded_models,
            "idle_sec": idle_sec,
            "managed_pid": managed_pid,
            "last_unload_at": self._vs_last_unload_at,
            "last_unload_msg": self._vs_last_unload_msg,
        }

    def start_voicestudio_silent(self) -> Dict[str, Any]:
        st = self.get_voicestudio_status()
        if st["running"]:
            return {"ok": True, "already_running": True, "message": "VoiceStudio 后台已在运行（端口 3900）", "status": st}

        py_exe = VOICESTUDIO_PYTHONW if VOICESTUDIO_PYTHONW.exists() else VOICESTUDIO_PYTHON
        main_py = VOICESTUDIO_BACKEND_DIR / "main.py"
        if not py_exe.exists() or not main_py.exists():
            return {"ok": False, "error": f"未找到 VoiceStudio 后台运行环境：{py_exe}"}

        env = os.environ.copy()
        env["OMNIVOICE_DATA_DIR"] = str(VOICESTUDIO_ROOT / "data")
        env["OMNIVOICE_ENGINES_DIR"] = str(VOICESTUDIO_ROOT / "engines")
        env["OMNIVOICE_CACHE_DIR"] = str(VOICESTUDIO_ROOT / "models")
        env["OMNIVOICE_MCP_BASE_PATH"] = str(VOICESTUDIO_MCP_OUTPUT_DIR)
        env["OMNIVOICE_MCP_OUTPUT_MODE"] = "files"
        env["PYTHONUTF8"] = "1"

        cf = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._vs_proc = subprocess.Popen(
                [str(py_exe), str(main_py)],
                cwd=str(VOICESTUDIO_BACKEND_DIR),
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=cf,
            )
        except Exception as exc:
            return {"ok": False, "error": f"静默启动 VoiceStudio 失败：{exc}"}

        # 等待端口 3900 就绪（最长 18 秒）
        deadline = time.time() + 18.0
        while time.time() < deadline:
            cur = self.get_voicestudio_status()
            if cur["running"]:
                return {"ok": True, "already_running": False, "message": "已静默启动 VoiceStudio 后台（无窗口，MCP 已就绪）", "status": cur}
            if self._vs_proc.poll() is not None:
                return {"ok": False, "error": f"VoiceStudio 后台进程提前退出（exit={self._vs_proc.returncode}）"}
            time.sleep(0.6)
        return {"ok": True, "starting": True, "message": "VoiceStudio 后台正在初始化中，请稍等几秒后刷新状态", "status": self.get_voicestudio_status()}

    def unload_voicestudio_models(self, reason: str = "手动卸载") -> Dict[str, Any]:
        base = self._vs_base_url()
        req = urllib.request.Request(
            f"{base}/system/flush-memory?unload_model=true",
            data=b"{}",
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
                data = json.loads(raw) if raw.strip() else {}
            self._vs_last_unload_at = int(time.time())
            self._vs_last_unload_msg = f"{reason}成功"
            self._vs_last_loaded_seen_ts = 0.0
            logger.info("[voicestudio] 模型卸载完成（%s）", reason)
            return {"ok": True, "message": f"已调用 VoiceStudio 内置卸载接口释放显存（{reason}）", "result": data, "status": self.get_voicestudio_status()}
        except Exception as exc:
            return {"ok": False, "error": f"卸载模型失败（请确认 VoiceStudio 正在运行）：{exc}"}

    def stop_voicestudio(self) -> Dict[str, Any]:
        st = self.get_voicestudio_status()
        if st["running"]:
            self.unload_voicestudio_models(reason="关闭前卸载")
        stopped = False
        if self._vs_proc is not None and self._vs_proc.poll() is None:
            try:
                self._vs_proc.terminate()
                self._vs_proc.wait(timeout=5)
                stopped = True
            except Exception:
                try:
                    self._vs_proc.kill()
                    stopped = True
                except Exception:
                    pass
            self._vs_proc = None
        return {
            "ok": True,
            "stopped_managed": stopped,
            "message": "已静默关闭 VoiceStudio 后台进程" if stopped else "已卸载模型（外部手动启动的 VoiceStudio 窗口未强杀）",
            "status": self.get_voicestudio_status(),
        }

    def cleanup_audio_caches(self) -> Dict[str, Any]:
        vs_cfg = self._settings.get("voicestudio") or {}
        max_files = int(vs_cfg.get("cache_max_files") or 60)
        max_age_sec = int(vs_cfg.get("cache_max_age_days") or 3) * 86400
        now = time.time()
        removed_count = 0
        freed_bytes = 0

        targets = [
            TMP_TTS_DIR,
            VOICESTUDIO_ROOT / "data" / "outputs",
            VOICESTUDIO_ROOT / "data" / "preview",
        ]
        for folder in targets:
            try:
                if not folder.exists():
                    continue
                audio_files = sorted(
                    [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in (".mp3", ".wav", ".ogg", ".flac", ".m4a")],
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for idx, p in enumerate(audio_files):
                    try:
                        st = p.stat()
                        expired = (now - st.st_mtime) > max_age_sec
                        overflow = idx >= max_files
                        if expired or overflow:
                            sz = st.st_size
                            p.unlink(missing_ok=True)
                            removed_count += 1
                            freed_bytes += sz
                            meta = p.with_name(p.name + ".meta.json")
                            if meta.exists():
                                freed_bytes += meta.stat().st_size
                                meta.unlink(missing_ok=True)
                    except Exception:
                        pass
            except Exception:
                pass

        self._last_cache_cleanup_ts = now
        return {
            "ok": True,
            "removed_files": removed_count,
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
        }

    def _start_watchdog(self) -> None:
        t = threading.Thread(target=self._watchdog_loop, name="hajimi-voice-watchdog", daemon=True)
        t.start()

    def _watchdog_loop(self) -> None:
        while True:
            time.sleep(30.0)
            try:
                vs_cfg = self._settings.get("voicestudio") or {}
                auto_unload = bool(vs_cfg.get("auto_unload_enabled", True))
                idle_limit = int(vs_cfg.get("idle_unload_sec") or 300)
                if auto_unload and idle_limit > 0:
                    st = self.get_voicestudio_status()
                    if st["running"] and st["loaded_count"] > 0 and st["idle_sec"] >= idle_limit:
                        self.unload_voicestudio_models(reason=f"闲置满 {idle_limit} 秒自动卸载")
                if time.time() - self._last_cache_cleanup_ts >= 1800:
                    self.cleanup_audio_caches()
            except Exception as exc:
                logger.debug("[voice_watchdog] 巡检忽略异常: %s", exc)


voice_gateway = VoiceGateway()
