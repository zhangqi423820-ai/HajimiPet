"""HajimiPet 极轻量 MOSS 云端语音 MCP 服务（纯标准库 stdio JSON-RPC 2.0，单工具极省上下文）。

供 Antigravity / 哈基米原生调用，彻底替代命令行脚本执行：
- 仅暴露 1 个工具：send_voice(text, voice_id="")
- 转发给本机 HajimiPet 语音网关（127.0.0.1:8765/api/voice/synthesize），复用多 Key 无限轮换池与单 Key 专属音色绑定
- 0 显存占用、低延迟、极少 token 消耗
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Dict

_VOCAL_TAG_PAIR_RE = re.compile(
    r"\[(?:[\u4e00-\u9fff]{1,8}|[a-zA-Z][a-zA-Z0-9_\-\s]{0,16})\]"
)
_BROKEN_VOCAL_TAG_RE = re.compile(
    r"\[(?:耳语|轻声|低语|吸气|呼气|叹气|轻笑|笑声|偷笑|窃笑|咯咯笑|闷笑|冷笑|苦笑|嗤笑|停顿|喘息|哽咽|抽泣|咳嗽|清嗓|哈欠|鼻息|气声|撒娇|嘟囔|嗯哼|呜咽|吮吸|吞咽|啧|哼|sigh|laugh|laughter|whisper|gasp|pause|chuckle|giggle|breath|cough|yawn)\s*",
    re.IGNORECASE,
)


def _clean_display_label(text: str) -> str:
    s = str(text or "")
    s = _VOCAL_TAG_PAIR_RE.sub("", s)
    s = _BROKEN_VOCAL_TAG_RE.sub("", s)
    s = s.replace("[", "").replace("]", "").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"^\s*[，,、；;：:]+\s*", "", s)
    return s.strip()

BACKEND_URL = os.environ.get("HAJIMI_VOICE_API", "http://127.0.0.1:8765/api/voice/synthesize")

TOOL_DEF = {
    "name": "send_voice",
    "description": "统一语音合成总机（自动按桌宠当前开关走云端 MOSS 或本地 VoiceStudio，严禁再写脚本或跑命令）。入参传纯净口语台词，本地高演技模式可额外传 instruct 中文语气导演词与 guidance_scale。",
    "inputSchema": {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "哈基米要说出口的纯净口语台词（本地高演技模式可带中括号声乐标签如 [轻笑]、[叹气]），不要夹带动作说明或 Markdown。",
            },
            "instruct": {
                "type": "string",
                "description": "可选：本地 VoiceStudio 中文导演语气指令（如语气、情绪、节奏、贴耳气声等），留空则走默认或云端模式。",
            },
            "guidance_scale": {
                "type": "string",
                "description": "可选：本地模式导演跟随强度 CFG（默认 2.8）。",
            },
            "voice_id": {
                "type": "string",
                "description": "可选：指定云端 MOSS 音色 ID 或本地 VoiceStudio profile_id，留空则自动使用默认音色。",
            },
        },
        "required": ["text"],
    },
}


def _call_gateway(text: str, voice_id: str = "", instruct: str = "", guidance_scale: str = "") -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "text": (text or "").strip(),
        "force_full": True,
    }
    if (voice_id or "").strip():
        payload["voice_id"] = voice_id.strip()
    if (instruct or "").strip():
        payload["instruct"] = instruct.strip()
    if (guidance_scale or "").strip():
        payload["guidance_scale"] = guidance_scale.strip()
    req = urllib.request.Request(
        BACKEND_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:
            return json.loads(resp.read().decode("utf-8", errors="ignore"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="ignore")[:240]
        except Exception:
            pass
        return {"ok": False, "error": f"HTTP {e.code}: {body or e.reason}"}
    except Exception as exc:
        return {"ok": False, "error": f"无法连接桌宠语音网关（请确认哈基米桌宠已运行）：{exc}"}


def _write_msg(msg: Dict[str, Any]) -> None:
    line = json.dumps(msg, ensure_ascii=False) + "\n"
    sys.stdout.write(line)
    sys.stdout.flush()


def _handle_request(req: Dict[str, Any]) -> None:
    method = req.get("method", "")
    req_id = req.get("id")
    params = req.get("params") or {}

    # Notifications have no id -> no response
    if req_id is None:
        return

    if method == "initialize":
        proto = params.get("protocolVersion") or "2024-11-05"
        _write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "moss-voice", "version": "1.0.0"},
            },
        })
        return

    if method == "ping":
        _write_msg({"jsonrpc": "2.0", "id": req_id, "result": {}})
        return

    if method == "tools/list":
        _write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": [TOOL_DEF]},
        })
        return

    if method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments") or {}
        if name != "send_voice":
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"未知工具：{name}"}],
                },
            })
            return

        spoken = str(args.get("text") or "").strip()
        vid = str(args.get("voice_id") or "").strip()
        instruct = str(args.get("instruct") or "").strip()
        gscale = str(args.get("guidance_scale") or "").strip()
        if not spoken:
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": "台词不能为空"}],
                },
            })
            return

        res = _call_gateway(spoken, vid, instruct, gscale)
        if not res.get("ok") or not res.get("file_path"):
            _write_msg({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"语音合成失败：{res.get('error') or '未知错误'}"}],
                },
            })
            return

        raw_label = str(res.get("transcript") or spoken)
        safe_label = _clean_display_label(raw_label) or "语音消息"
        file_path = str(res["file_path"]).strip()
        dur = res.get("duration_sec") or 0
        out_text = f"![voice:{safe_label}]({file_path})\n（已合成 {dur} 秒，直接原样输出上面这行即可显示为拟真语音条）"
        _write_msg({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": out_text}],
            },
        })
        return

    _write_msg({
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    })


def main() -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        if isinstance(req, dict):
            _handle_request(req)


if __name__ == "__main__":
    main()
