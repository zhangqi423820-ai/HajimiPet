"""统一富媒体消息块解析、指令标签清洗与安全本地媒体代理登记表。

协议标准（实时流与历史接口共用）：
blocks: [
  { "type": "text", "text": "..." },
  { "type": "image", "id": "tok", "url": "...", "thumb_url": "...", "name": "...", "local_path": "..." },
  # 后续直接扩展、零重构预留：
  # { "type": "audio", "id": "tok", "url": "...", "duration_sec": 3.2, "autoplay": true, "transcript": "...", "voice_profile": "..." },
  # { "type": "file", "id": "tok", "name": "...", "ext": ".zip", "size_bytes": 1234, "local_path": "..." },
  # { "type": "action", "label": "去 AGY 查看", "action": "open_agy" }
]
"""

from __future__ import annotations

import hashlib
import io
import json
import mimetypes
import os
import re
import threading
import urllib.parse
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
AUDIO_EXTS = {".wav", ".mp3", ".ogg", ".m4a", ".flac"}

_MOOD_TAG_RE = re.compile(
    r"\[(?:mood|emotion)\s*[:：]\s*([a-zA-Z0-9_\-\u4e00-\u9fff><＞＜]+)\s*\]",
    re.IGNORECASE,
)
_ACT_TAG_RE = re.compile(
    r"\[act\s*[:：]\s*([^\]]{1,24})\]",
    re.IGNORECASE,
)
_TOPIC_TAG_RE = re.compile(
    r"\[topic\s*[:：]\s*([^\]\r\n]{1,30})\]",
    re.IGNORECASE,
)
_LEGACY_EMO_RE = re.compile(
    r"^\s*\[(happy|shy|curious|caring|haqi|sleepy|sad|angry|excited|thinking)\]\s*",
    re.IGNORECASE,
)

_VOCAL_TAG_PAIR_RE = re.compile(
    r"\[(?:[\u4e00-\u9fff]{1,8}|[a-zA-Z][a-zA-Z0-9_\-\s]{0,16})\]"
)
_BROKEN_VOCAL_TAG_RE = re.compile(
    r"\[(?:耳语|轻声|低语|吸气|呼气|叹气|轻笑|笑声|偷笑|窃笑|咯咯笑|闷笑|冷笑|苦笑|嗤笑|停顿|喘息|哽咽|抽泣|咳嗽|清嗓|哈欠|鼻息|气声|撒娇|嘟囔|嗯哼|呜咽|吮吸|吞咽|啧|哼|sigh|laugh|laughter|whisper|gasp|pause|chuckle|giggle|breath|cough|yawn)\s*",
    re.IGNORECASE,
)


def clean_voice_transcript(text: str) -> str:
    """清理语音转文字中的声乐控制标签与残缺括号，返回干净口语文本。"""
    s = str(text or "")
    s = _VOCAL_TAG_PAIR_RE.sub("", s)
    s = _BROKEN_VOCAL_TAG_RE.sub("", s)
    s = s.replace("[", "").replace("]", "")
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"^\s*[，,、；;：:]+\s*", "", s)
    return s.strip()


# Markdown 图片 / 链接与裸本地路径匹配
_MD_IMAGE_OR_LINK_RE = re.compile(
    r"(!?)\[([^\]]*)\]\(([^)\r\n]+)\)"
)
_BARE_FILE_URL_RE = re.compile(
    r"file:///([A-Za-z]:/[^\s<>\"'`\)\]]+\.(?:png|jpg|jpeg|webp|gif))",
    re.IGNORECASE,
)
_BARE_WIN_IMG_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z]:[\\/][^\r\n<>\"'`\)\]]+?\.(?:png|jpg|jpeg|webp|gif))",
    re.IGNORECASE,
)
_BARE_FILE_AUDIO_RE = re.compile(
    r"file:///([A-Za-z]:/[^\s<>\"'`\)\]]+\.(?:wav|mp3|ogg|m4a|flac))",
    re.IGNORECASE,
)
_BARE_WIN_AUDIO_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z]:[\\/][^\r\n<>\"'`\)\]]+?\.(?:wav|mp3|ogg|m4a|flac))",
    re.IGNORECASE,
)

# AGY 内部后台任务回调通知（完成 / 取消 / 失败 / 超时等，绝不能当成用户发言展示）
_INTERNAL_TASK_CALLBACK_RE = re.compile(
    r'(?:^|\n)\s*(?:Task\s+id\s+["“][^"”]+["”]\s+(?:finished|was\s+canceled|canceled|cancelled|failed|errored|timed\s+out|stopped|completed)\b|'
    r'Tool\s+execution\s+was\s+canceled\b|'
    r'Background\s+command\s+.*?\s+(?:finished|canceled|failed|stopped)\b|'
    r'Command\s+exited\s+with\s+code\s+-?\d+)',
    re.IGNORECASE,
)


def is_internal_agy_callback(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    if _INTERNAL_TASK_CALLBACK_RE.search(s):
        return True
    if (
        s.startswith("<SYSTEM_MESSAGE>")
        or s.startswith("<EPHEMERAL_MESSAGE>")
        or s.startswith("[Notice]")
        or s.startswith("[System Notice]")
        or "All your subagents and background tasks have been stopped" in s[:220]
    ):
        return True
    return False


def extract_topic_tag(raw_text: str) -> str:
    """提取 AI 附带的隐形话题标签 [topic:xxx]，供后端仅更新会话名末尾内容标签。"""
    m = _TOPIC_TAG_RE.search(raw_text or "")
    if not m:
        return ""
    tag = re.sub(r"[\r\n\t]+", " ", m.group(1)).strip()
    tag = re.sub(r"\s+", " ", tag).strip(" ·-—:：/\\|")
    return tag[:16]


_ANY_CONTROL_TAG_RE = re.compile(
    r"\[(?P<mood_k>mood|emotion)\s*[:：]\s*(?P<mood_v>[a-zA-Z0-9_\-\u4e00-\u9fff><＞＜]+)\s*\]"
    r"|\[(?P<act_k>act)\s*[:：]\s*(?P<act_v>[^\]]{1,24})\]"
    r"|\[(?P<topic_k>topic)\s*[:：]\s*(?P<topic_v>[^\]\r\n]{1,30})\]",
    re.IGNORECASE,
)


def extract_pet_control_sequence(raw_text: str) -> Dict[str, Any]:
    """按出现顺序提取整条回复中的所有表情/动作控制标签，并剥离所有隐形标签。

    返回:
        {
            "emotion": 首个原始表情标签(兼容旧调用方),
            "action": 首个原始动作标签(兼容旧调用方),
            "emotions": [{"raw": ..., "char_offset": int, "ratio": float}, ...],
            "actions": [{"raw": ..., "char_offset": int, "ratio": float}, ...],
            "text": 清洗后的正文,
        }
    """
    text = (raw_text or "").strip()
    if not text:
        return {
            "emotion": "",
            "action": "",
            "emotions": [],
            "actions": [],
            "text": "",
        }

    emotions: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []

    m_leg = _LEGACY_EMO_RE.match(text)
    if m_leg:
        raw_leg = m_leg.group(1).strip().lower()
        if raw_leg:
            emotions.append({"raw": raw_leg, "char_offset": 0, "ratio": 0.0})
        text = text[m_leg.end():].strip()

    out_parts: List[str] = []
    cursor = 0
    clean_len = 0
    for m in _ANY_CONTROL_TAG_RE.finditer(text):
        seg = text[cursor:m.start()]
        if seg:
            out_parts.append(seg)
            clean_len += len(seg)
        if m.group("mood_v"):
            val = m.group("mood_v").strip().lower()
            if val:
                emotions.append({"raw": val, "char_offset": clean_len, "ratio": 0.0})
        elif m.group("act_v"):
            val = m.group("act_v").strip()
            if val:
                actions.append({"raw": val, "char_offset": clean_len, "ratio": 0.0})
        cursor = m.end()

    if cursor < len(text):
        tail = text[cursor:]
        out_parts.append(tail)
        clean_len += len(tail)

    cleaned = "".join(out_parts)
    # 清理剥离标签后可能留下的首行多余空格或空行
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    total_len = max(1, len(cleaned))
    for item in emotions:
        off = min(item["char_offset"], total_len)
        item["char_offset"] = off
        item["ratio"] = round(off / total_len, 3)
    for item in actions:
        off = min(item["char_offset"], total_len)
        item["char_offset"] = off
        item["ratio"] = round(off / total_len, 3)

    return {
        "emotion": emotions[0]["raw"] if emotions else "",
        "action": actions[0]["raw"] if actions else "",
        "emotions": emotions,
        "actions": actions,
        "text": cleaned,
    }


def strip_pet_control_tags(raw_text: str) -> Tuple[str, str, str]:
    """统一剥离所有桌宠内部演艺/控制标签 [mood:xxx] / [act:xxx] / [topic:xxx] / [emotion:xxx] / 旧版 [happy]。

    返回 (emotion, action, clean_text) 以保持向后兼容。
    """
    seq = extract_pet_control_sequence(raw_text)
    return seq["emotion"], seq["action"], seq["text"]


class MediaRegistry:
    """基于 Token 白名单的安全本机媒体登记表（仅放行对话解析登记过的合法图片/音频文件）。"""

    def __init__(self, max_entries: int = 800, max_thumb_cache: int = 120) -> None:
        self._lock = threading.Lock()
        self._tokens: OrderedDict[str, str] = OrderedDict()
        self._thumb_cache: OrderedDict[Tuple[str, int, float], Tuple[bytes, str]] = OrderedDict()
        self._max_entries = max_entries
        self._max_thumb_cache = max_thumb_cache

    def register(
        self,
        raw_path: str,
        allowed_exts: Optional[set] = None,
        allow_any_file: bool = False,
    ) -> Optional[Dict[str, Any]]:
        norm = _normalize_local_path(raw_path)
        if not norm:
            return None
        p = Path(norm)
        ext = p.suffix.lower()
        if not allow_any_file:
            exts = allowed_exts if allowed_exts is not None else IMAGE_EXTS
            if ext not in exts:
                return None
        try:
            if not p.is_file():
                return None
            st = p.stat()
            max_size = 200 * 1024 * 1024 if allow_any_file else 60 * 1024 * 1024
            if st.st_size < 0 or st.st_size > max_size:
                return None
            if not allow_any_file and st.st_size <= 0:
                return None
        except OSError:
            return None

        resolved = str(p.resolve())
        token = hashlib.sha1(resolved.lower().encode("utf-8")).hexdigest()[:16]
        with self._lock:
            self._tokens[token] = resolved
            self._tokens.move_to_end(token)
            while len(self._tokens) > self._max_entries:
                self._tokens.popitem(last=False)

        if ext in IMAGE_EXTS:
            kind = "image"
        elif ext in AUDIO_EXTS:
            kind = "audio"
        else:
            kind = "file"
        return {
            "id": token,
            "kind": kind,
            "name": p.name,
            "ext": ext,
            "size_bytes": st.st_size,
            "local_path": resolved,
        }

    def resolve_token(self, token: str) -> Optional[Path]:
        safe = re.sub(r"[^a-zA-Z0-9_-]", "", str(token or ""))
        if not safe:
            return None
        with self._lock:
            path_str = self._tokens.get(safe)
            if path_str:
                self._tokens.move_to_end(safe)
        if not path_str:
            return None
        p = Path(path_str)
        try:
            if p.is_file():
                return p
        except OSError:
            pass
        return None

    def read_media_bytes(self, token: str, max_w: int = 0) -> Optional[Tuple[bytes, str]]:
        p = self.resolve_token(token)
        if p is None:
            return None
        ext = p.suffix.lower()
        mime = mimetypes.guess_type(str(p))[0] or "application/octet-stream"
        try:
            st = p.stat()
        except OSError:
            return None

        if max_w > 0 and ext in IMAGE_EXTS and ext != ".gif":
            w_clamped = max(120, min(1600, int(max_w)))
            cache_key = (token, w_clamped, st.st_mtime)
            with self._lock:
                cached = self._thumb_cache.get(cache_key)
                if cached is not None:
                    self._thumb_cache.move_to_end(cache_key)
                    return cached
            try:
                from PIL import Image  # type: ignore

                with Image.open(p) as img:
                    if img.width > w_clamped:
                        ratio = w_clamped / float(img.width)
                        new_h = max(1, int(round(img.height * ratio)))
                        img = img.resize((w_clamped, new_h), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                        img.save(buf, format="WEBP", quality=84)
                        out = (buf.getvalue(), "image/webp")
                    else:
                        img.convert("RGB").save(buf, format="JPEG", quality=85)
                        out = (buf.getvalue(), "image/jpeg")
                with self._lock:
                    self._thumb_cache[cache_key] = out
                    self._thumb_cache.move_to_end(cache_key)
                    while len(self._thumb_cache) > self._max_thumb_cache:
                        self._thumb_cache.popitem(last=False)
                return out
            except Exception:
                pass

        try:
            return p.read_bytes(), mime
        except OSError:
            return None


media_registry = MediaRegistry()


def _normalize_local_path(raw: str) -> str:
    s = (raw or "").strip().strip("<>\"'`")
    if not s:
        return ""
    if s.lower().startswith("file:///"):
        s = s[8:]
    elif s.lower().startswith("file://"):
        s = s[7:]
    s = urllib.parse.unquote(s)
    # Windows 下若前缀多了一个斜杠（/D:/...），剥掉它
    if len(s) >= 3 and s[0] == "/" and s[1].isalpha() and s[2] == ":":
        s = s[1:]
    # 清理末尾误带的中文或英文标点
    s = s.rstrip(".,;:!?。，；：！？）】』」》")
    if len(s) >= 3 and s[0].isalpha() and s[1] == ":" and s[2] in ("\\", "/"):
        return os.path.normpath(s)
    return ""


def _replace_md_links(text: str, handler) -> str:
    """支持目标路径内含成对括号（如 `主人 (1)`）的 Markdown 图片/链接扫描器。"""
    if not text or "[" not in text:
        return text
    out: List[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        is_bang = ch == "!" and i + 1 < n and text[i + 1] == "["
        if ch == "[" or is_bang:
            start = i
            lb = i + 1 if is_bang else i
            # 找同行匹配的 `]`
            j = lb + 1
            while j < n and text[j] not in ("]", "\r", "\n"):
                j += 1
            if j < n and text[j] == "]" and j + 1 < n and text[j + 1] == "(":
                # 括号平衡扫描目标地址，允许路径里出现 `主人 (1)` 这类成对括号
                k = j + 2
                depth = 1
                valid = True
                while k < n and depth > 0:
                    c = text[k]
                    if c in ("\r", "\n"):
                        valid = False
                        break
                    if c == "(":
                        depth += 1
                    elif c == ")":
                        depth -= 1
                        if depth == 0:
                            break
                    k += 1
                if valid and depth == 0 and k < n and text[k] == ")":
                    bang = "!" if is_bang else ""
                    label = text[lb + 1 : j]
                    target = text[j + 2 : k]
                    full = text[start : k + 1]
                    out.append(handler(bang, label, target, full))
                    i = k + 1
                    continue
        out.append(ch)
        i += 1
    return "".join(out)


def _make_inline_chip(kind: str, tid: str, label: str) -> str:
    safe_label = re.sub(r"[\r\n]+", " ", (label or "").strip())
    safe_label = safe_label.replace("[", "（").replace("]", "）")
    if not safe_label:
        safe_label = "文件"
    return f"[[hchip:{kind}:{tid}:{safe_label}]]"


def _is_standalone_span(text: str, start: int, end: int) -> bool:
    """判断匹配片段是否独占一行（忽略空白、引号、反引号与孤立括号）。"""
    line_start = text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    prefix = text[line_start:start].strip(" \t\r`\"'()（）<>")
    suffix = text[end:line_end].strip(" \t\r`\"'()（）<>.,;:!?。，；：！？")
    return not prefix and not suffix


def parse_rich_message(
    raw_text: str,
    base_url: str = "http://127.0.0.1:8765",
    strip_tags: bool = True,
) -> Dict[str, Any]:
    """解析回复中的控制标签与本地图片/文件链接，输出标准块协议 blocks。

    规则（对齐 Antigravity 渲染体验）：
    - `![alt](path)`：显式嵌入大图，提取为 `blocks` 中的 image 卡片并清理原语法。
    - `[label](file:///...)`（无 `!`）：无论是 `.json`/`.md` 还是句中提及的 `.png`，
      一律原地转为可点击的行内文件/图片标签 `[[hchip:kind:token:label]]`，绝不重复弹大图、绝不留句中空洞。
    - 裸 `file:///...png` 或裸本地图片路径：独占一行时升格为大图卡片；插在句中时转为行内图片标签。
    """
    emotion = ""
    action = ""
    emotions: List[Dict[str, Any]] = []
    actions: List[Dict[str, Any]] = []
    topic = extract_topic_tag(raw_text) if strip_tags else ""
    working = (raw_text or "").strip()
    if strip_tags:
        seq = extract_pet_control_sequence(working)
        emotion = seq["emotion"]
        action = seq["action"]
        emotions = seq["emotions"]
        actions = seq["actions"]
        working = seq["text"]

    found_images: List[Dict[str, Any]] = []
    found_audios: List[Dict[str, Any]] = []
    seen_ids: set = set()

    def _probe_audio_meta(local_path_str: str, size_bytes: int, alt: str = "") -> Tuple[float, str]:
        p = Path(local_path_str)
        duration_sec = 0.0
        transcript = ""
        # 1. 优先读取同目录 sidecar .meta.json（由 voice_gateway / send_voice.py 写入）
        meta_file = p.with_name(p.name + ".meta.json")
        if meta_file.is_file():
            try:
                m = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(m, dict):
                    transcript = str(m.get("transcript") or "").strip()
                    duration_sec = float(m.get("duration_sec") or 0.0)
            except Exception:
                pass
        # 2. 若 markdown alt 自带台词（且不是通用占位词），作为转文字来源
        alt_clean = (alt or "").strip()
        if alt_clean.lower().startswith("voice:"):
            alt_clean = alt_clean[6:].strip()
        if alt_clean and alt_clean.lower() not in ("语音", "语音消息", "audio", "voice", p.name.lower(), p.stem.lower()):
            if not transcript:
                transcript = alt_clean
        # 3. 精确探测 WAV 时长，其它格式按码率兜底估算
        if duration_sec <= 0 and p.suffix.lower() == ".wav":
            try:
                with wave.open(str(p), "rb") as wf:
                    fr = wf.getframerate()
                    if fr > 0:
                        duration_sec = round(wf.getnframes() / float(fr), 1)
            except Exception:
                pass
        if duration_sec <= 0:
            duration_sec = max(1.0, round(float(size_bytes) / 16000.0, 1))
        transcript = clean_voice_transcript(transcript)
        return duration_sec, transcript

    def _register_audio(candidate_path: str, alt: str = "") -> Optional[Dict[str, Any]]:
        reg = media_registry.register(candidate_path, allowed_exts=AUDIO_EXTS)
        if not reg:
            return None
        tid = reg["id"]
        if tid in seen_ids:
            return reg
        seen_ids.add(tid)
        dur_sec, transcript = _probe_audio_meta(reg["local_path"], reg["size_bytes"], alt=alt)
        audio_block = {
            "type": "audio",
            "id": tid,
            "url": f"{base_url}/api/media/{tid}",
            "name": reg["name"],
            "local_path": reg["local_path"],
            "duration_sec": dur_sec,
            "transcript": transcript,
            "size_bytes": reg["size_bytes"],
        }
        found_audios.append(audio_block)
        return audio_block

    def _register_img(candidate_path: str, alt: str = "") -> Optional[Dict[str, Any]]:
        reg = media_registry.register(candidate_path, allowed_exts=IMAGE_EXTS)
        if not reg:
            return None
        tid = reg["id"]
        if tid in seen_ids:
            return reg
        seen_ids.add(tid)
        img_block = {
            "type": "image",
            "id": tid,
            "url": f"{base_url}/api/media/{tid}",
            "thumb_url": f"{base_url}/api/media/{tid}?w=480",
            "name": alt.strip() or reg["name"],
            "file_name": reg["name"],
            "local_path": reg["local_path"],
            "size_bytes": reg["size_bytes"],
        }
        found_images.append(img_block)
        return img_block

    # 1. 先处理 Markdown 图片/语音/链接（括号平衡扫描，兼容 `主人 (1)` 等含括号路径）
    def _md_handler(bang: str, label: str, target: str, full: str) -> str:
        # 无论有没有 `!`，只要指向本地音频文件就提取为拟真语音条并隐藏原路径
        aud = _register_audio(target, alt=label)
        if aud is not None:
            return ""

        if bang == "!":
            img = _register_img(target, alt=label)
            if img is not None:
                return ""
            return full

        # 普通链接 `[label](target)`：绝不提取为重复大图，本地存在则原地变可点击行内标签
        reg = media_registry.register(target, allow_any_file=True)
        if reg is not None:
            chip_kind = "image" if reg["kind"] == "image" else "file"
            chip_label = label.strip() or reg["name"]
            return _make_inline_chip(chip_kind, reg["id"], chip_label)

        # 若是本地 file:// 链接但文件已被移动/删除，只保留友好文件名，避免漏出冗长原始路径
        t_clean = (target or "").strip().strip("<>\"'`").lower()
        if t_clean.startswith("file://") and label.strip():
            return label.strip()
        return full

    working = _replace_md_links(working, _md_handler)

    # 1b. 处理裸本地音频 file:///... 与 Windows 路径（一律伪装为拟真语音条并隐藏原路径）
    def _file_audio_repl(m: re.Match) -> str:
        raw = "file:///" + m.group(1)
        aud = _register_audio(raw)
        return "" if aud is not None else m.group(0)

    def _win_audio_repl(m: re.Match) -> str:
        aud = _register_audio(m.group(1))
        return "" if aud is not None else m.group(0)

    working = _BARE_FILE_AUDIO_RE.sub(_file_audio_repl, working)
    working = _BARE_WIN_AUDIO_RE.sub(_win_audio_repl, working)

    # 2. 处理裸 file:///D:/...png（独占一行出大图，句中提及转行内图片标签）
    def _file_url_repl(m: re.Match) -> str:
        raw = "file:///" + m.group(1)
        if _is_standalone_span(working, m.start(), m.end()):
            img = _register_img(raw)
            if img is not None:
                return ""
        else:
            reg = media_registry.register(raw, allowed_exts=IMAGE_EXTS)
            if reg is not None:
                return _make_inline_chip("image", reg["id"], reg["name"])
        return m.group(0)

    working = _BARE_FILE_URL_RE.sub(_file_url_repl, working)

    # 3. 处理裸 Windows 本地图片路径 D:\...\xxx.png（独占一行出大图，句中提及转行内图片标签）
    def _win_path_repl(m: re.Match) -> str:
        raw = m.group(1)
        if _is_standalone_span(working, m.start(), m.end()):
            img = _register_img(raw)
            if img is not None:
                return ""
        else:
            reg = media_registry.register(raw, allowed_exts=IMAGE_EXTS)
            if reg is not None:
                return _make_inline_chip("image", reg["id"], reg["name"])
        return m.group(0)

    working = _BARE_WIN_IMG_RE.sub(_win_path_repl, working)

    # 清理被替换掉图片/音频路径后留下的空括号、孤立符号和多余空行
    working = re.sub(r"`\s*`", "", working)
    working = re.sub(r"\(\s*\)", "", working)
    working = re.sub(r"（\s*）", "", working)
    working = re.sub(r"[ \t]+\n", "\n", working)
    working = re.sub(r"\n{3,}", "\n\n", working).strip()

    blocks: List[Dict[str, Any]] = []
    if working:
        blocks.append({"type": "text", "text": working})
    blocks.extend(found_audios)
    blocks.extend(found_images)

    return {
        "emotion": emotion,
        "action": action,
        "emotions": emotions,
        "actions": actions,
        "topic": topic,
        "text": working,
        "images": found_images,
        "audios": found_audios,
        "blocks": blocks,
    }
