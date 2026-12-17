#!/usr/bin/env python3
"""
HajimiPet Avatar Self-Onboarding & Control MCP Server (stdio, JSON-RPC 2.0)
零第三方依赖（仅 Python 标准库），供任意 AI 客户端：
1. 查询当前或指定立绘皮肤的真实能力清单（表情、配对动作、可触碰部位、道具、模型特性）
2. 触发真实存在的立绘表情或配对动作
3. 一键复位立绘状态
4. 自省并接入任意新放入的 Live2D / VTS / BongoCat 皮肤目录，自动生成 avatar_manifest.json
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List

SERVER_NAME = "hajimi-avatar"
SERVER_VERSION = "1.0.0"
BACKEND_URL = os.environ.get("HAJIMI_BACKEND_URL", "http://127.0.0.1:8765").rstrip("/")

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "avatar_get_capabilities",
        "description": (
            "查询当前激活皮肤（或指定 skin_id）的真实立绘能力清单，"
            "包括驱动类型（vts_avatar / live2d_standard / bongocat）、"
            "全部有效表情、配对进退动作、可触碰部位、支持道具与自动探测的模型特性。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skin_id": {
                    "type": "string",
                    "description": "可选。留空则查询当前正在使用的皮肤。",
                }
            },
        },
    },
    {
        "name": "avatar_trigger",
        "description": (
            "按当前立绘的真实能力清单，触发一个表情（expression / mood）或配对动作（action）。"
            "仅在明确需要实时驱动立绘或做联调验证时调用；普通聊天仍优先使用内联标签 [mood:...][act:...]。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "expression": {
                    "type": "string",
                    "description": "精确表情名（来自 avatar_get_capabilities）或语义情绪（如 happy/shy/angry/surprised/sad）。",
                },
                "action": {
                    "type": "string",
                    "description": "可选。配对进退动作名（如 竖手指 / 举手 / 狗尾草）。",
                },
                "mood": {
                    "type": "string",
                    "description": "可选。语义情绪基调，留空时默认与 expression 一致。",
                },
                "duration_ms": {
                    "type": "integer",
                    "description": "可选。动作或表情持续时长（毫秒），0 表示使用前端自动时长。",
                },
            },
        },
    },
    {
        "name": "avatar_reset",
        "description": "一键复位当前立绘表情与保持中的手势动作，回到自然待机状态。",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "avatar_onboard_skin",
        "description": (
            "对指定皮肤（skin_id）或本地模型目录（skin_path）执行自动资产自省，"
            "识别驱动接口类型、真实表情、配对动作、脸红参数与视线映射问题，并生成 avatar_manifest.json。"
            "若两者都留空，则批量扫描并刷新所有已安装皮肤的清单。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skin_id": {
                    "type": "string",
                    "description": "已安装在 packs/skins/ 下的皮肤 ID，例如 deepseek-free。",
                },
                "skin_path": {
                    "type": "string",
                    "description": "可选。外部模型文件夹的绝对路径。",
                },
                "write_manifest": {
                    "type": "boolean",
                    "description": "是否将生成的 avatar_manifest.json 写入皮肤目录，默认 true。",
                },
            },
        },
    },
]


def _http_json(method: str, path: str, body: Dict[str, Any] | None = None) -> Dict[str, Any]:
    url = f"{BACKEND_URL}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        return {"ok": False, "error": f"HTTP {e.code}: {err_body}"}
    except Exception as e:
        return {"ok": False, "error": f"无法连接 HajimiPet 后端 ({BACKEND_URL}): {e}"}


def _handle_tool_call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    if name == "avatar_get_capabilities":
        sid = str(args.get("skin_id") or "").strip()
        qs = f"?skin_id={urllib.parse.quote(sid)}" if sid else ""
        return _http_json("GET", f"/api/avatar/capabilities{qs}")

    if name == "avatar_trigger":
        return _http_json(
            "POST",
            "/api/avatar/trigger",
            {
                "expression": str(args.get("expression") or "").strip(),
                "action": str(args.get("action") or "").strip(),
                "mood": str(args.get("mood") or "").strip(),
                "duration_ms": int(args.get("duration_ms") or 0),
            },
        )

    if name == "avatar_reset":
        return _http_json("POST", "/api/avatar/reset", {})

    if name == "avatar_onboard_skin":
        return _http_json(
            "POST",
            "/api/avatar/onboard-skin",
            {
                "skin_id": str(args.get("skin_id") or "").strip(),
                "skin_path": str(args.get("skin_path") or "").strip(),
                "write_manifest": args.get("write_manifest", True) is not False,
            },
        )

    return {"ok": False, "error": f"未知工具: {name}"}


def _send(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main() -> None:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue

        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if method == "initialize":
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            })
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": TOOLS},
            })
        elif method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") or {}
            res = _handle_tool_call(tool_name, tool_args)
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(res, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": not bool(res.get("ok", False)),
                },
            })
        elif req_id is not None:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


if __name__ == "__main__":
    main()
