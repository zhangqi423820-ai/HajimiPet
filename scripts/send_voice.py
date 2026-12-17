"""HajimiPet 语音条生成小工具（供 AGY 智能体直接调用）。

默认走本机后端 127.0.0.1:8765 的 MOSS 云端 API + 多 Key 无限轮换池（0 显存占用），
合成完成后自动写入 .meta.json 供前端「转文字」按钮读取，并输出可直接贴进回复的 Markdown 语音条语法。

用法：
  python scripts/send_voice.py "今天辛苦啦，记得早点休息哦。"
  python scripts/send_voice.py --voice-id <音色ID> "口语台词"
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request


def main() -> int:
    parser = argparse.ArgumentParser(description="调用 HajimiPet 语音网关生成拟真语音条音频")
    parser.add_argument("text", help="要说出口的口语台词（可含 [pause 0.6s] 停顿标记）")
    parser.add_argument("--voice-id", default="", help="可选：覆盖指定 MOSS 音色 ID")
    parser.add_argument("--character-id", default="hajimi", help="可选：角色标识")
    parser.add_argument("--base-url", default="http://127.0.0.1:8765", help="HajimiPet 后端地址")
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出完整 JSON")
    args = parser.parse_args()

    text = (args.text or "").strip()
    if not text:
        print("ERROR: 台词不能为空", file=sys.stderr)
        return 2

    payload = json.dumps(
        {
            "text": text,
            "character_id": args.character_id,
            "voice_id": args.voice_id,
            "force_full": True,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    req = urllib.request.Request(
        f"{args.base_url.rstrip('/')}/api/voice/synthesize",
        data=payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        print(f"ERROR: HTTP {e.code} {body}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR: 无法连接 HajimiPet 后端 ({args.base_url}): {exc}", file=sys.stderr)
        return 1

    if not data.get("ok") or not data.get("file_path"):
        print(f"ERROR: 合成失败: {data.get('error') or data}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        fp = data["file_path"]
        dur = data.get("duration_sec", 0)
        print(f"FILE_PATH={fp}")
        print(f"DURATION_SEC={dur}")
        print(f"MARKDOWN=![语音]({fp})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
