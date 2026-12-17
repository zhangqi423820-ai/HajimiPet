"""
Antigravity 本地上下文监控、Token 消耗账本与聊天记录解析器
融合自 InkContext 核心指标算法，并扩展逐轮 Token 明细、近 7 天日账本与可读聊天记录。
"""
from __future__ import annotations

import json
import os
import re
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from media_parser import is_internal_agy_callback, parse_rich_message


USER_HOME = Path.home()
DEFAULT_BRAIN_DIR = USER_HOME / ".gemini" / "antigravity" / "brain"
DEFAULT_ANNOTATIONS_DIR = USER_HOME / ".gemini" / "antigravity" / "annotations"

_USER_REQ_RE = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")
_PBTXT_TITLE_RE = re.compile(r'title:"((?:[^"\\]|\\.)*)"')
_EMOTION_RE = re.compile(r"^\s*\[([a-zA-Z_]+)\]\s*")
_MASTER_SAY_RE = re.compile(r"主人说：(.*)", re.DOTALL)
_TOOL_OUTPUT_HEAD_RE = re.compile(
    r"^\s*(?:Created At:\s*\d{4}-\d{2}-\d{2}|Completed At:\s*\d{4}-\d{2}-\d{2}|Exit code:|Showing lines\s+\d+|Command:|File:|Error:|Traceback\s*\()",
    re.IGNORECASE,
)


def _is_tool_output_record(raw_c: str) -> bool:
    """判定是否为 AGY 工具调用返回结果（如 view_file / run_command 等 GENERIC 轨迹），严禁误当成用户发言。"""
    s = (raw_c or "").lstrip()
    if not s:
        return True
    if _TOOL_OUTPUT_HEAD_RE.match(s):
        return True
    if "\nCompleted At:" in s[:240] and "\nCreated At:" in ("\n" + s[:120]):
        return True
    return False


def format_model_name(raw_model: str) -> str:
    if not raw_model:
        return "未知模型"
    cleaned = raw_model.strip()
    parts = cleaned.split("-")
    if len(parts) >= 3 and parts[-1].lower() in {"high", "medium", "low", "lite"}:
        parts = parts[:-1]
    return " ".join(p.capitalize() if not p.isdigit() else p for p in parts)


def format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.2f}M"
    if count >= 1_000:
        return f"{count / 1_000:.1f}K"
    return str(count)


def format_relative_time(ts: float, now: Optional[float] = None) -> str:
    if ts <= 0:
        return "未知时间"
    cur = now if now is not None else time.time()
    diff = max(0, int(cur - ts))
    if diff < 10:
        return "刚刚"
    if diff < 60:
        return f"{diff} 秒前"
    if diff < 3600:
        return f"{diff // 60} 分钟前"
    if diff < 86400:
        return f"{diff // 3600} 小时前"
    return f"{diff // 86400} 天前"


def _clean_user_message(raw: str) -> str:
    if not raw:
        return ""
    m = _USER_REQ_RE.search(raw)
    text = m.group(1) if m else raw
    # 如果是哈基米初始/续聊包装提示词，只提取“主人说：”后面的真实话语
    m2 = _MASTER_SAY_RE.search(text)
    if m2:
        text = m2.group(1)
    # 清理系统消息包装
    text = _TAG_RE.sub("", text).strip()
    return text


def _extract_title(raw_content: str, fallback_id: str) -> str:
    text = _clean_user_message(raw_content)
    text = " ".join(text.split()).strip()
    if not text:
        return f"对话 {fallback_id[:8]}"
    return text[:32] + ("…" if len(text) > 32 else "")


def _parse_iso_day_and_time(iso_str: str, fallback_ts: float) -> Tuple[str, str]:
    if iso_str:
        try:
            dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00")).astimezone()
            return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")
        except Exception:
            pass
    dt = datetime.fromtimestamp(fallback_ts)
    return dt.strftime("%Y-%m-%d"), dt.strftime("%H:%M:%S")


class AgyMetricsScanner:
    def __init__(self) -> None:
        self.brain_dir = Path(os.environ.get("ANTIGRAVITY_BRAIN_DIR") or DEFAULT_BRAIN_DIR)
        self.annotations_dir = Path(
            os.environ.get("ANTIGRAVITY_ANNOTATIONS_DIR") or DEFAULT_ANNOTATIONS_DIR
        )
        self._summary_cache: Dict[Path, Tuple[int, int, Optional[Dict[str, Any]]]] = {}
        self._title_cache: Dict[str, Tuple[int, int, Optional[str]]] = {}

    def _read_annotation_title(self, conv_id: str) -> Optional[str]:
        ann_path = self.annotations_dir / f"{conv_id}.pbtxt"
        try:
            st = ann_path.stat()
        except OSError:
            self._title_cache.pop(conv_id, None)
            return None

        sig = (st.st_mtime_ns, st.st_size)
        cached = self._title_cache.get(conv_id)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            return cached[2]

        title: Optional[str] = None
        try:
            raw = ann_path.read_text(encoding="utf-8", errors="replace")
            m = _PBTXT_TITLE_RE.search(raw)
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
                    title = cleaned
        except OSError:
            title = None

        self._title_cache[conv_id] = (sig[0], sig[1], title)
        return title

    def _pick_transcript_path(self, conv_dir: Path) -> Optional[Path]:
        logs = conv_dir / ".system_generated" / "logs"
        for name in ("transcript_full.jsonl", "transcript.jsonl"):
            p = logs / name
            if p.is_file():
                return p
        return None

    def parse_summary(self, path: Path, hajimi_ids: set[str]) -> Optional[Dict[str, Any]]:
        try:
            st = path.stat()
        except OSError:
            return None

        sig = (st.st_mtime_ns, st.st_size)
        cached = self._summary_cache.get(path)
        if cached is not None and cached[0] == sig[0] and cached[1] == sig[1]:
            item = cached[2]
            if item is None:
                return None
            # 动态刷新相对时间和标注标题
            res = dict(item)
            ann = self._read_annotation_title(res["conversation_id"])
            if ann:
                res["title"] = ann
            res["is_hajimi"] = (
                res["conversation_id"] in hajimi_ids or "哈基米" in res["title"]
            )
            res["updated_relative"] = format_relative_time(res["updated_ts"])
            return res

        conv_id = path.parent.parent.parent.name
        first_user = ""
        model_raw = ""
        step_count = 0
        latest_in = 0
        latest_cache = 0
        latest_out = 0
        total_in = 0
        total_cache = 0
        total_out = 0
        has_compaction = False
        just_compacted = False
        compaction_summary_tokens = 0
        daily_buckets: Dict[str, Dict[str, int]] = defaultdict(
            lambda: {"input": 0, "cache": 0, "output": 0, "steps": 0}
        )

        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    rtype = row.get("type")
                    if rtype == "USER_INPUT" and not first_user:
                        first_user = row.get("content") or ""
                    elif rtype == "CHECKPOINT":
                        has_compaction = True
                        just_compacted = True
                        compaction_summary_tokens = int(row.get("output_tokens") or 0)
                    elif rtype == "PLANNER_RESPONSE":
                        step_count += 1
                        just_compacted = False
                        in_tok = int(row.get("input_tokens") or 0)
                        cache_tok = int(row.get("cache_read_tokens") or 0)
                        out_tok = int(row.get("output_tokens") or 0)
                        if row.get("model"):
                            model_raw = str(row.get("model"))
                        latest_in = in_tok
                        latest_cache = cache_tok
                        latest_out = out_tok
                        total_in += in_tok
                        total_cache += cache_tok
                        total_out += out_tok

                        day_str, _ = _parse_iso_day_and_time(
                            str(row.get("created_at") or ""), st.st_mtime
                        )
                        b = daily_buckets[day_str]
                        b["input"] += in_tok
                        b["cache"] += cache_tok
                        b["output"] += out_tok
                        b["steps"] += 1
        except OSError:
            return None

        if step_count == 0:
            self._summary_cache[path] = (sig[0], sig[1], None)
            return None

        latest_ctx = latest_in + latest_cache
        latest_hit = round((latest_cache / latest_ctx * 100.0), 1) if latest_ctx > 0 else 0.0
        total_prompt = total_in + total_cache
        avg_hit = round((total_cache / total_prompt * 100.0), 1) if total_prompt > 0 else 0.0
        title = self._read_annotation_title(conv_id) or _extract_title(first_user, conv_id)

        item = {
            "conversation_id": conv_id,
            "title": title,
            "is_hajimi": (conv_id in hajimi_ids or "哈基米" in title),
            "model_name": format_model_name(model_raw),
            "model_raw": model_raw,
            "step_count": step_count,
            "latest_input_tokens": latest_in,
            "latest_cache_read_tokens": latest_cache,
            "latest_output_tokens": latest_out,
            "latest_context_tokens": latest_ctx,
            "latest_hit_rate": latest_hit,
            "total_input_tokens": total_in,
            "total_cache_read_tokens": total_cache,
            "total_output_tokens": total_out,
            "total_billable_tokens": total_in + total_out,
            "avg_hit_rate": avg_hit,
            "has_compaction": has_compaction,
            "just_compacted": just_compacted,
            "compaction_summary_tokens": compaction_summary_tokens,
            "updated_ts": st.st_mtime,
            "updated_relative": format_relative_time(st.st_mtime),
            "_daily": dict(daily_buckets),
        }
        self._summary_cache[path] = (sig[0], sig[1], item)
        return dict(item)

    def get_overview(
        self, limit: int = 15, hajimi_sessions: Optional[Dict[str, str]] = None
    ) -> Dict[str, Any]:
        hajimi_ids = set((hajimi_sessions or {}).values())
        if not self.brain_dir.exists():
            return {"conversations": [], "daily_ledger": []}

        candidates: List[Tuple[float, Path]] = []
        try:
            for entry in self.brain_dir.iterdir():
                if not entry.is_dir():
                    continue
                tpath = self._pick_transcript_path(entry)
                if tpath is not None:
                    try:
                        candidates.append((tpath.stat().st_mtime, tpath))
                    except OSError:
                        continue
        except OSError:
            return {"conversations": [], "daily_ledger": []}

        candidates.sort(key=lambda x: x[0], reverse=True)

        conversations: List[Dict[str, Any]] = []
        daily_totals: Dict[str, Dict[str, int]] = defaultdict(
            lambda: {"input": 0, "cache": 0, "output": 0, "steps": 0, "conversations": 0}
        )

        # 扫描最近 40 条对话以汇总近 7 天账本，返回前 limit 条给下拉列表
        for _, tpath in candidates[:40]:
            parsed = self.parse_summary(tpath, hajimi_ids)
            if parsed is None:
                continue
            daily = parsed.pop("_daily", {})
            for day_str, b in daily.items():
                agg = daily_totals[day_str]
                agg["input"] += b["input"]
                agg["cache"] += b["cache"]
                agg["output"] += b["output"]
                agg["steps"] += b["steps"]
                agg["conversations"] += 1
            if len(conversations) < limit:
                conversations.append(parsed)

        daily_ledger: List[Dict[str, Any]] = []
        for day_str in sorted(daily_totals.keys(), reverse=True)[:7]:
            b = daily_totals[day_str]
            prompt_sum = b["input"] + b["cache"]
            hit = round((b["cache"] / prompt_sum * 100.0), 1) if prompt_sum > 0 else 0.0
            daily_ledger.append(
                {
                    "date": day_str,
                    "input_tokens": b["input"],
                    "cache_read_tokens": b["cache"],
                    "output_tokens": b["output"],
                    "steps": b["steps"],
                    "conversations": b["conversations"],
                    "hit_rate": hit,
                }
            )

        return {
            "conversations": conversations,
            "daily_ledger": daily_ledger,
        }

    def get_conversation_detail(self, conv_id: str) -> Dict[str, Any]:
        conv_dir = self.brain_dir / conv_id
        tpath = self._pick_transcript_path(conv_dir)
        if tpath is None:
            return {"ok": False, "messages": [], "steps": []}

        st_mtime = tpath.stat().st_mtime
        messages: List[Dict[str, Any]] = []
        steps: List[Dict[str, Any]] = []

        with tpath.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue

                rtype = row.get("type")
                day_str, time_str = _parse_iso_day_and_time(
                    str(row.get("created_at") or ""), st_mtime
                )

                if rtype == "USER_INPUT":
                    cleaned = _clean_user_message(row.get("content") or "")
                    if cleaned and not is_internal_agy_callback(cleaned):
                        messages.append(
                            {
                                "role": "user",
                                "text": cleaned,
                                "blocks": [{"type": "text", "text": cleaned}],
                                "time": time_str,
                                "date": day_str,
                            }
                        )
                elif rtype in ("SYSTEM_MESSAGE", "GENERIC"):
                    # 仅捕获通过 send-message 注入的真实续聊用户消息：
                    # 1) 严厉拦截所有工具调用返回（Created At / Completed At / 文件读取 / 命令输出），杜绝源码或日志漏进聊天窗；
                    # 2) 严禁对任意 GENERIC 文本做松散的 "主人说：" 或 "戳了一下" 全文子串匹配。
                    raw_c = str(row.get("content") or "")
                    if _is_tool_output_record(raw_c) or is_internal_agy_callback(raw_c):
                        continue
                    msg_m = re.search(
                        r"\[Message\][^\n]*?content=([\s\S]+?)(?:</SYSTEM_MESSAGE>|$)",
                        raw_c,
                    )
                    if not msg_m:
                        continue
                    extracted = msg_m.group(1).strip()
                    if not extracted or is_internal_agy_callback(extracted) or _is_tool_output_record(extracted):
                        continue
                    if "戳了你一下" in extracted or "戳了一下" in extracted:
                        messages.append(
                            {
                                "role": "user",
                                "text": "（戳了桌宠一下）",
                                "blocks": [{"type": "text", "text": "（戳了桌宠一下）"}],
                                "time": time_str,
                                "date": day_str,
                            }
                        )
                        continue
                    # 清理可能附带的「（请保持...）\nXX说：」包装，保留真实发言
                    extracted = re.sub(r"^（[^）\n]{2,80}）\s*", "", extracted).strip()
                    extracted = re.sub(r"^[^\n：:]{1,8}说[：:]\s*", "", extracted).strip()
                    cleaned = _clean_user_message(extracted)
                    if cleaned and not is_internal_agy_callback(cleaned):
                        messages.append(
                            {
                                "role": "user",
                                "text": cleaned,
                                "blocks": [{"type": "text", "text": cleaned}],
                                "time": time_str,
                                "date": day_str,
                            }
                        )
                elif rtype == "PLANNER_RESPONSE":
                    in_tok = int(row.get("input_tokens") or 0)
                    cache_tok = int(row.get("cache_read_tokens") or 0)
                    out_tok = int(row.get("output_tokens") or 0)
                    ctx = in_tok + cache_tok
                    hit = round((cache_tok / ctx * 100.0), 1) if ctx > 0 else 0.0
                    tool_calls = row.get("tool_calls") or []
                    steps.append(
                        {
                            "step_index": int(row.get("step_index") or 0),
                            "time": time_str,
                            "date": day_str,
                            "model": format_model_name(str(row.get("model") or "")),
                            "input_tokens": in_tok,
                            "cache_read_tokens": cache_tok,
                            "output_tokens": out_tok,
                            "context_tokens": ctx,
                            "hit_rate": hit,
                            "tool_count": len(tool_calls) if isinstance(tool_calls, list) else 0,
                        }
                    )

                    raw_reply = (row.get("content") or "").strip()
                    if raw_reply:
                        parsed = parse_rich_message(raw_reply, strip_tags=True)
                        if parsed["text"] or parsed["images"] or parsed.get("audios"):
                            messages.append(
                                {
                                    "role": "assistant",
                                    "emotion": parsed["emotion"],
                                    "action": parsed["action"],
                                    "text": parsed["text"],
                                    "images": parsed["images"],
                                    "audios": parsed.get("audios") or [],
                                    "blocks": parsed["blocks"],
                                    "time": time_str,
                                    "date": day_str,
                                    "model": format_model_name(str(row.get("model") or "")),
                                    "output_tokens": out_tok,
                                }
                            )

        return {
            "ok": True,
            "conversation_id": conv_id,
            "messages": messages[-80:],  # 最多返回最近 80 条消息，轻快流畅
            "steps": list(reversed(steps[-60:])),  # 最新轮次排最上面
        }
