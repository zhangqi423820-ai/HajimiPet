"""多模态输入支持模块（面向开源社区的多兼容端口架构）。

职责：
1. 暂存剪贴板图片、框选截图、麦克风录音至 data/tmp_uploads/，并自动清理过期临时文件。
2. 将拖入或选取的本地文件安全登记到 media_registry，统一生成附件描述与 AGY 原生 media 载荷。
3. 语音转文字（STT）三通道路由：
   - agy：直连 AGY 通道（作为音频附件直接发给多模态模型）
   - api：多厂商预设（硅基流动 / Groq / OpenAI / 自定义任意 OpenAI 兼容端口）
   - local：本地离线 sherpa-onnx + SenseVoice-Small (INT8) 推理与小白状态引导
4. 软键盘中文拼音输入引擎：
   - 本地轻量离线拼音词库与高频词组匹配（零依赖、毫秒级、断网可用；若装有 Pinyin2Hanzi 自动增强）
   - 可选云端拼音联想 API（内置 Google Input Tools 与自定义端口，带 LRU 缓存与超时自动降级）
"""

from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import hashlib
import io
import json
import mimetypes
import os
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from media_parser import AUDIO_EXTS, IMAGE_EXTS, media_registry

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TMP_UPLOAD_DIR = PROJECT_ROOT / "data" / "tmp_uploads"
MODELS_DIR = PROJECT_ROOT / "data" / "models" / "asr"

# 常见语音 API 预设（开源社区友好：所有参数均可被用户覆盖）
STT_API_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "moss",
        "label": "MOSS 模思语音（moss-transcribe-diarize-pro，推荐）",
        "base_url": "https://api.mosi.cn/v1/audio/transcriptions",
        "default_model": "moss-transcribe-diarize-pro",
        "guide": "模思智能官方语音识别接口，国内直连稳定、中文准确率高、支持多种音视频格式与热词。填入 MOSS API Key 即可直接使用。",
    },
    {
        "id": "siliconflow",
        "label": "硅基流动 SiliconFlow（国内直连推荐）",
        "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
        "default_model": "FunAudioLLM/SenseVoiceSmall",
        "guide": "国内直连速度快、中文标点准。前往 cloud.siliconflow.cn 注册后在 API 密钥页面创建 Key 填入即可。",
    },
    {
        "id": "groq",
        "label": "Groq Whisper（海外极速 / 含免费档）",
        "base_url": "https://api.groq.com/openai/v1/audio/transcriptions",
        "default_model": "whisper-large-v3-turbo",
        "guide": "响应极快且提供每日免费额度（需可访问外网）。前往 console.groq.com 获取 API Key。",
    },
    {
        "id": "openai",
        "label": "OpenAI 官方语音接口",
        "base_url": "https://api.openai.com/v1/audio/transcriptions",
        "default_model": "gpt-4o-mini-transcribe",
        "guide": "兼容 gpt-4o-mini-transcribe 与 whisper-1。填写 OpenAI API Key 即可使用。",
    },
    {
        "id": "custom",
        "label": "自定义 OpenAI 兼容端口（OneAPI / 本地网关等）",
        "base_url": "",
        "default_model": "whisper-1",
        "guide": "支持任意兼容 OpenAI /v1/audio/transcriptions multipart 格式的中转站、本地 Ollama/Whisper 网关或私有部署服务。",
    },
]

PINYIN_CLOUD_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "google_cn",
        "label": "GoogleCN 国内直连云拼音（免密钥，推荐）",
        "url": "https://www.google.cn/inputtools/request?text={q}&itc=zh-t-i0-pinyin&num=12&cp=0&cs=1&ie=utf-8&oe=utf-8",
        "guide": "国内直连稳定、整句联想准确且免密钥；配合本地词库 0 延迟秒出 + 云端异步补全，断网无感兜底。",
    },
    {
        "id": "custom",
        "label": "自定义云拼音接口（JSON）",
        "url": "",
        "guide": "填支持 {q} 占位符的 GET 接口地址，返回 JSON 数组或 {candidates: [...]} 即可自动解析。",
    },
]


def _ensure_tmp_dir() -> Path:
    TMP_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return TMP_UPLOAD_DIR


def cleanup_old_tmp_uploads(max_age_days: int = 7) -> int:
    """清理过期的临时上传/截图文件，防止磁盘膨胀。"""
    if not TMP_UPLOAD_DIR.exists():
        return 0
    cutoff = time.time() - max(1, max_age_days) * 86400
    removed = 0
    for p in TMP_UPLOAD_DIR.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
                removed += 1
        except Exception:
            continue
    return removed


def _safe_filename(name: str, fallback_ext: str = ".bin") -> str:
    raw = os.path.basename((name or "").strip())
    raw = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw).strip(" .")
    if not raw:
        raw = f"file_{int(time.time())}{fallback_ext}"
    if "." not in raw and fallback_ext:
        raw += fallback_ext
    return raw[:120]


def _path_to_file_url(p: Path) -> str:
    norm = str(p.resolve()).replace("\\", "/")
    if not norm.startswith("/"):
        norm = "/" + norm
    return "file://" + urllib.parse.quote(norm, safe="/:()")


def _describe_registered(reg: Dict[str, Any], base_url: str = "http://127.0.0.1:8765") -> Dict[str, Any]:
    local_path = reg["local_path"]
    p = Path(local_path)
    ext = reg.get("ext") or p.suffix.lower()
    mime = reg.get("mime") or mimetypes.guess_type(local_path)[0] or "application/octet-stream"
    kind = reg.get("kind") or ("image" if ext in IMAGE_EXTS else ("audio" if ext in AUDIO_EXTS else "file"))
    tid = reg["id"]
    return {
        "id": tid,
        "name": reg["name"],
        "kind": kind,
        "ext": ext,
        "mime_type": mime,
        "local_path": local_path,
        "file_url": _path_to_file_url(p),
        "size_bytes": reg.get("size_bytes", 0),
        "url": f"{base_url}/api/media/{tid}",
        "thumb_url": f"{base_url}/api/media/{tid}?w=320" if kind == "image" else "",
    }


def save_uploaded_bytes(
    data: bytes,
    filename: str = "",
    mime_type: str = "",
    prefix: str = "upload",
    base_url: str = "http://127.0.0.1:8765",
) -> Dict[str, Any]:
    """将前端上传的二进制（截图、剪贴板图、录音）落盘并登记到 media_registry。"""
    if not data:
        raise ValueError("上传内容为空")
    if len(data) > 50 * 1024 * 1024:
        raise ValueError("单个临时文件超过 50MB 上限")

    _ensure_tmp_dir()
    ext = Path(filename).suffix.lower() if filename else ""
    if not ext and mime_type:
        guessed = mimetypes.guess_extension(mime_type.split(";")[0].strip())
        if guessed:
            ext = ".jpg" if guessed == ".jpe" else guessed
    if not ext:
        ext = ".png" if "image" in (mime_type or "") else (".webm" if "audio" in (mime_type or "") else ".bin")

    safe_name = _safe_filename(filename or f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}{ext}", fallback_ext=ext)
    uniq = uuid.uuid4().hex[:8]
    stem = Path(safe_name).stem[:64]
    final_path = TMP_UPLOAD_DIR / f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{uniq}_{stem}{ext}"
    final_path.write_bytes(data)

    reg = media_registry.register(str(final_path), allow_any_file=True)
    if not reg:
        raise RuntimeError("临时文件登记失败")
    item = _describe_registered(reg, base_url=base_url)
    item["display_name"] = safe_name
    return item


def register_local_paths(
    paths: List[str],
    base_url: str = "http://127.0.0.1:8765",
) -> List[Dict[str, Any]]:
    """批量校验并登记拖入或选取的本地文件。"""
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for raw in paths or []:
        s = str(raw or "").strip()
        if not s:
            continue
        reg = media_registry.register(s, allow_any_file=True)
        if not reg:
            continue
        lp = reg["local_path"]
        if lp in seen:
            continue
        seen.add(lp)
        out.append(_describe_registered(reg, base_url=base_url))
    return out


def build_agy_media_payload(
    attachments: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """将附件清单转换为：
    1. AGY SendUserCascadeMessage 原生 media 数组（图片/音频/PDF 内联数据 + 缩略图）
    2. 附加在提示词末尾的本地文件引用行（供 AGY 文件工具读取任意类型文件）
    """
    media_items: List[Dict[str, Any]] = []
    file_ref_lines: List[str] = []

    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        raw_path = str(att.get("local_path") or "").strip()
        if not raw_path:
            continue
        p = Path(raw_path)
        if not p.exists() or not p.is_file():
            continue

        name = str(att.get("display_name") or att.get("name") or p.name)
        ext = p.suffix.lower()
        mime = str(att.get("mime_type") or mimetypes.guess_type(str(p))[0] or "application/octet-stream")
        uri = str(p.resolve()).replace("\\", "/")
        file_url = _path_to_file_url(p)
        size_bytes = p.stat().st_size

        # 图片 / 音频 / PDF 且体积 <= 15MB 时，组装 AGY 原生 media 字段
        can_inline_media = (
            ext in IMAGE_EXTS
            or ext in AUDIO_EXTS
            or ext in {".webm", ".pdf"}
        ) and size_bytes <= 15 * 1024 * 1024

        if can_inline_media:
            try:
                raw_bytes = p.read_bytes()
                inline_b64 = base64.b64encode(raw_bytes).decode("ascii")
                thumb_b64 = ""
                if ext in IMAGE_EXTS:
                    try:
                        from PIL import Image
                        with Image.open(io.BytesIO(raw_bytes)) as im:
                            im = im.convert("RGB")
                            im.thumbnail((320, 320))
                            buf = io.BytesIO()
                            im.save(buf, format="JPEG", quality=78)
                            thumb_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                    except Exception:
                        thumb_b64 = ""
                entry: Dict[str, Any] = {
                    "mimeType": mime,
                    "description": name,
                    "inlineData": inline_b64,
                    "uri": uri,
                }
                if thumb_b64:
                    entry["thumbnail"] = thumb_b64
                media_items.append(entry)
            except Exception:
                pass

        # 无论是否已内联 media，均附上可点击路径说明，确保 AGY 工具可直接读取原文件
        kind_label = "图片" if ext in IMAGE_EXTS else ("音频" if (ext in AUDIO_EXTS or ext == ".webm") else "文件")
        file_ref_lines.append(f"- [{name}]({file_url})（{kind_label}，本地路径：`{str(p.resolve())}`）")

    return media_items, file_ref_lines


# ============================================================================
# 语音转文字（STT）多通道引擎：API（OpenAI 兼容多厂商） + 本地 sherpa-onnx
# ============================================================================

def _encode_multipart(
    fields: Dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> Tuple[bytes, str]:
    boundary = f"----HajimiBoundary{uuid.uuid4().hex}"
    chunks: List[bytes] = []
    for k, v in fields.items():
        if v is None or v == "":
            continue
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{v}\r\n".encode("utf-8"))

    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode("utf-8")
    )
    chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _transcribe_via_openai_compatible_api(
    audio_bytes: bytes,
    filename: str,
    mime_type: str,
    cfg: Dict[str, Any],
) -> Dict[str, Any]:
    base_url = str(cfg.get("base_url") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    language = str(cfg.get("language") or "zh").strip()
    custom_headers_raw = str(cfg.get("custom_headers") or "").strip()

    is_moss = "mosi.cn" in base_url.lower()
    if not base_url:
        return {"ok": False, "error": "请先在「语音与输入设置」里填写语音 API 地址（Base URL）。"}
    if not is_moss and not api_key and "127.0.0.1" not in base_url and "localhost" not in base_url:
        return {"ok": False, "error": "请先在「语音与输入设置」里填写语音 API Key。"}

    fields: Dict[str, str] = {}
    if model:
        fields["model"] = model
    if is_moss:
        fields["response_format"] = "json"
    elif language and language != "auto":
        fields["language"] = language

    body, ct = _encode_multipart(
        fields=fields,
        file_field="file",
        filename=_safe_filename(filename or "voice.wav", ".wav"),
        file_bytes=audio_bytes,
        content_type=mime_type or "audio/wav",
    )

    base_headers: Dict[str, str] = {
        "Content-Type": ct,
        "Accept": "application/json",
        "User-Agent": "HajimiPet/1.0",
    }
    if custom_headers_raw:
        try:
            extra = json.loads(custom_headers_raw)
            if isinstance(extra, dict):
                for hk, hv in extra.items():
                    if hk and hv is not None:
                        base_headers[str(hk)] = str(hv)
        except Exception:
            pass

    def _do_request(use_key: str):
        headers = dict(base_headers)
        if use_key:
            headers["Authorization"] = f"Bearer {use_key}"
        req = urllib.request.Request(base_url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=35.0) as resp:
                raw_text = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw_text)
                text = str(parsed.get("text") or parsed.get("transcript") or "").strip()
            except json.JSONDecodeError:
                text = raw_text.strip()
            return True, 200, text, ""
        except urllib.error.HTTPError as he:
            detail = ""
            try:
                detail = he.read().decode("utf-8", errors="replace")[:240]
            except Exception:
                detail = str(he)
            return False, he.code, "", f"语音接口返回 HTTP {he.code}：{detail}"
        except Exception as exc:
            return False, 0, "", f"语音接口连接失败：{exc}"

    if is_moss:
        from voice_gateway import voice_gateway
        ok, text, key_label, err = voice_gateway.execute_with_key_rotation(
            _do_request, fallback_single_key=api_key
        )
        if ok:
            return {"ok": True, "text": text, "engine": "api", "model": model, "key_label": key_label}
        return {"ok": False, "error": err}

    ok, _code, text, err = _do_request(api_key)
    if ok:
        return {"ok": True, "text": text, "engine": "api", "model": model}
    return {"ok": False, "error": err}


_LOCAL_SHERPA_CACHE: Dict[str, Any] = {"dir": "", "recognizer": None}


def get_local_stt_status(custom_model_dir: str = "") -> Dict[str, Any]:
    """检测本机是否已安装 sherpa-onnx 与 SenseVoice-Small (INT8) 模型。"""
    has_pkg = False
    try:
        import sherpa_onnx  # noqa: F401
        has_pkg = True
    except Exception:
        has_pkg = False

    candidates: List[Path] = []
    if custom_model_dir and custom_model_dir.strip():
        candidates.append(Path(custom_model_dir.strip()))
    candidates.append(MODELS_DIR / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17-int8")
    candidates.append(MODELS_DIR / "SenseVoice-Small-INT8")
    if MODELS_DIR.exists():
        for sub in MODELS_DIR.iterdir():
            if sub.is_dir() and sub not in candidates:
                candidates.append(sub)

    found_dir = ""
    found_model = ""
    found_tokens = ""
    for d in candidates:
        if not d.exists() or not d.is_dir():
            continue
        tok = d / "tokens.txt"
        mod = d / "model.int8.onnx"
        if not mod.exists():
            mod = d / "model.onnx"
        if tok.exists() and mod.exists():
            found_dir = str(d)
            found_model = str(mod)
            found_tokens = str(tok)
            break

    ready = has_pkg and bool(found_dir)
    if ready:
        guide = f"本地离线语音模型已就绪（{found_dir}），断网也能毫秒级转字。"
    elif not has_pkg:
        guide = (
            "尚未安装轻量推理引擎 sherpa-onnx。可在项目 backend/.venv 环境执行 "
            "pip install sherpa-onnx，并下载 sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17-int8 "
            f"解压到 {MODELS_DIR}。"
        )
    else:
        guide = (
            "已安装 sherpa-onnx，但未找到 SenseVoice 模型文件（model.int8.onnx 与 tokens.txt）。"
            f"请将模型解压到 {MODELS_DIR} 或在下方指定模型目录。"
        )

    return {
        "ready": ready,
        "has_package": has_pkg,
        "has_model": bool(found_dir),
        "model_dir": found_dir,
        "model_path": found_model,
        "tokens_path": found_tokens,
        "default_models_dir": str(MODELS_DIR),
        "guide": guide,
    }


def _decode_wav_to_float32_16k(wav_bytes: bytes) -> Tuple[List[float], int]:
    """解析前端录制的 PCM WAV 字节为单声道 float32 数组。"""
    import numpy as np

    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        n_channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        n_frames = wf.getnframes()
        raw = wf.readframes(n_frames)

    if sampwidth == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sampwidth == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        raise ValueError(f"暂不支持 {sampwidth * 8}bit WAV，请使用 16bit PCM")

    if n_channels > 1:
        arr = arr.reshape(-1, n_channels).mean(axis=1)

    if framerate != 16000 and len(arr) > 0:
        # 轻量线性重采样至 16kHz
        target_len = max(1, int(round(len(arr) * 16000.0 / framerate)))
        x_old = np.linspace(0.0, 1.0, num=len(arr), endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
        arr = np.interp(x_new, x_old, arr).astype(np.float32)
        framerate = 16000

    return arr.tolist(), framerate


def _transcribe_via_local_sherpa(audio_bytes: bytes, cfg: Dict[str, Any]) -> Dict[str, Any]:
    custom_dir = str(cfg.get("local_model_dir") or "").strip()
    status = get_local_stt_status(custom_dir)
    if not status["ready"]:
        return {"ok": False, "error": status["guide"], "need_setup": True}

    try:
        import sherpa_onnx

        model_dir = status["model_dir"]
        if _LOCAL_SHERPA_CACHE["dir"] != model_dir or _LOCAL_SHERPA_CACHE["recognizer"] is None:
            recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=status["model_path"],
                tokens=status["tokens_path"],
                num_threads=max(2, min(4, os.cpu_count() or 2)),
                use_itn=True,
                language=str(cfg.get("language") or "auto"),
                provider="cpu",
            )
            _LOCAL_SHERPA_CACHE["dir"] = model_dir
            _LOCAL_SHERPA_CACHE["recognizer"] = recognizer

        recognizer = _LOCAL_SHERPA_CACHE["recognizer"]
        samples, sr = _decode_wav_to_float32_16k(audio_bytes)
        stream = recognizer.create_stream()
        stream.accept_waveform(sr, samples)
        recognizer.decode_stream(stream)
        text = str(getattr(stream.result, "text", "") or "").strip()
        return {"ok": True, "text": text, "engine": "local", "model": "SenseVoice-Small-INT8"}
    except Exception as exc:
        return {"ok": False, "error": f"本地离线识别失败：{exc}"}


def transcribe_audio(
    audio_bytes: bytes,
    filename: str,
    mime_type: str,
    engine: str,
    cfg: Dict[str, Any],
    base_url: str = "http://127.0.0.1:8765",
) -> Dict[str, Any]:
    """统一语音转文字入口（MOSS / 多兼容云端 API / 本地离线 sherpa-onnx）。"""
    mode = (engine or "api").strip().lower()
    if mode == "local":
        return _transcribe_via_local_sherpa(audio_bytes, cfg)
    return _transcribe_via_openai_compatible_api(audio_bytes, filename, mime_type, cfg)


def test_stt_connection(engine: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """测试当前语音通道连通性（生成 0.6 秒静音 WAV 测试，零风险）。"""
    mode = (engine or "api").strip().lower()
    if mode == "local":
        st = get_local_stt_status(str(cfg.get("local_model_dir") or ""))
        return {"ok": st["ready"], "message": st["guide"], "status": st}

    # 生成 0.6s 16kHz 静音 WAV 做真实接口连通测试
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 9600)
    res = _transcribe_via_openai_compatible_api(buf.getvalue(), "ping.wav", "audio/wav", cfg)
    if res.get("ok"):
        return {"ok": True, "message": "连接成功，语音识别 API 接口响应正常。"}
    return {"ok": False, "message": res.get("error") or "连接失败"}


# ============================================================================
# 自绘软键盘中文拼音输入引擎（离线词库 + 可选云端联想 API + LRU 缓存）
# ============================================================================

# 高频双字/多字词组（大幅提升离线整词输入手感）
_OFFLINE_PHRASES: Dict[str, List[str]] = {
    "nihao": ["你好", "您好"],
    "ni": ["你", "呢", "拟", "泥", "逆", "尼"],
    "wo": ["我", "握", "卧", "窝", "沃"],
    "ta": ["他", "她", "它", "踏", "塔", "塌"],
    "women": ["我们"],
    "nimen": ["你们"],
    "tamen": ["他们", "她们", "它们"],
    "xiexie": ["谢谢"],
    "bu": ["不", "步", "部", "布", "补", "捕"],
    "bukeqi": ["不客气"],
    "duibuqi": ["对不起"],
    "meiguanxi": ["没关系"],
    "haode": ["好的"],
    "keyi": ["可以", "刻意"],
    "shenme": ["什么"],
    "zenme": ["怎么"],
    "weishenme": ["为什么"],
    "xianzai": ["现在"],
    "jintian": ["今天"],
    "mingtian": ["明天"],
    "zuotian": ["昨天"],
    "zaoshang": ["早上"],
    "wanshang": ["晚上"],
    "bangwo": ["帮我"],
    "bangmang": ["帮忙"],
    "kanyixia": ["看一下"],
    "kankan": ["看看"],
    "zhege": ["这个"],
    "nage": ["那个"],
    "zheli": ["这里"],
    "nali": ["那里", "哪里"],
    "yixia": ["一下"],
    "yiqi": ["一起"],
    "yijing": ["已经"],
    "haishi": ["还是"],
    "yinwei": ["因为"],
    "suoyi": ["所以"],
    "danshi": ["但是"],
    "ruguo": ["如果"],
    "ranhou": ["然后"],
    "huozhe": ["或者"],
    "erqie": ["而且"],
    "suiran": ["虽然"],
    "zhidao": ["知道"],
    "juede": ["觉得"],
    "xihuan": ["喜欢"],
    "xiwang": ["希望"],
    "xuyao": ["需要"],
    "yinggai": ["应该"],
    "keneng": ["可能"],
    "yiding": ["一定"],
    "feichang": ["非常"],
    "tebie": ["特别"],
    "zhen": ["真", "针", "阵", "镇", "珍"],
    "zhende": ["真的"],
    "taihaole": ["太好了"],
    "meiwenti": ["没问题"],
    "wenti": ["问题"],
    "fangfa": ["方法"],
    "fangan": ["方案"],
    "wenjian": ["文件"],
    "tupian": ["图片"],
    "jietu": ["截图"],
    "yuyin": ["语音"],
    "jianpan": ["键盘"],
    "ruanjian": ["软件"],
    "diannao": ["电脑"],
    "shouji": ["手机"],
    "daima": ["代码"],
    "xiangmu": ["项目"],
    "gongneng": ["功能"],
    "shezhi": ["设置"],
    "kaiguan": ["开关"],
    "lianjie": ["链接", "连接"],
    "fasong": ["发送"],
    "shuru": ["输入"],
    "shuchu": ["输出"],
    "xiugai": ["修改"],
    "youhua": ["优化"],
    "ceshi": ["测试"],
    "jiancha": ["检查"],
    "baocun": ["保存"],
    "shanchu": ["删除"],
    "chongqi": ["重启"],
    "dakai": ["打开"],
    "guanbi": ["关闭"],
    "kaishi": ["开始"],
    "jieshu": ["结束"],
    "wancheng": ["完成"],
    "jixu": ["继续"],
    "tingzhi": ["停止"],
    "queren": ["确认"],
    "quxiao": ["取消"],
    "hajimi": ["哈基米"],
    "zhuochong": ["桌宠"],
    "feiyu": ["肥鱼"],
    "dafeiyu": ["大肥鱼"],
    "liaotian": ["聊天"],
    "qipao": ["气泡"],
    "kaixin": ["开心"],
    "keai": ["可爱"],
    "lihai": ["厉害"],
    "piaoliang": ["漂亮"],
    "ganxie": ["感谢"],
    "zaijian": ["再见"],
    "wanan": ["晚安"],
    "zaoan": ["早安"],
    "chifan": ["吃饭"],
    "shuijiao": ["睡觉"],
    "xiuxi": ["休息"],
    "gongzuo": ["工作"],
    "xuexi": ["学习"],
    "shijian": ["时间"],
    "difang": ["地方"],
    "dongxi": ["东西"],
    "shiqing": ["事情"],
    "yisi": ["意思"],
    "shihou": ["时候"],
    "pengyou": ["朋友"],
    "laoshi": ["老师"],
    "tongxue": ["同学"],
    "jiaren": ["家人"],
    "kaifazhe": ["开发者"],
    "kaiyuan": ["开源"],
    "shequ": ["社区"],
    "yonghu": ["用户"],
    "xiguan": ["习惯"],
    "jianyi": ["建议"],
    "zongjie": ["总结"],
    "fanyi": ["翻译"],
    "jieshi": ["解释"],
    "fenxi": ["分析"],
    "zhengli": ["整理"],
    "sousuo": ["搜索"],
    "xiazai": ["下载"],
    "anzhuang": ["安装"],
    "peizhi": ["配置"],
    "moxing": ["模型"],
    "jiekou": ["接口"],
    "bendi": ["本地"],
    "yunduan": ["云端"],
    "lixian": ["离线"],
    "qingliang": ["轻量"],
    "haoyong": ["好用"],
    "meiyou": ["没有"],
    "buyao": ["不要"],
    "buneng": ["不能"],
    "bushi": ["不是"],
    "yige": ["一个"],
    "yixie": ["一些"],
    "yidian": ["一点"],
    "henhao": ["很好"],
    "bucuo": ["不错"],
    "jiushi": ["就是"],
    "zheyang": ["这样"],
    "nayang": ["那样"],
    "zhijie": ["直接"],
    "mashang": ["马上"],
    "suibian": ["随便"],
    "zhuyi": ["注意"],
    "queding": ["确定"],
    "mingbai": ["明白"],
    "shoudao": ["收到"],
}

# 常用全音节单字表（覆盖日常 98%+ 常用汉字，零外部依赖）
_OFFLINE_SYLLABLES: Dict[str, str] = {
    "a": "啊阿呵吖腌",
    "ai": "爱哀哎矮挨癌艾碍埃",
    "an": "安按案暗岸氨俺鞍",
    "ang": "昂肮盎",
    "ao": "奥傲熬澳凹袄熬",
    "ba": "把吧八巴爸拔霸罢坝芭",
    "bai": "白百摆败拜柏掰",
    "ban": "办半班版般搬板伴扮颁",
    "bang": "帮棒榜绑邦旁镑",
    "bao": "包保报宝抱暴爆薄饱剥",
    "bei": "被北备背倍杯悲碑辈贝",
    "ben": "本奔苯笨",
    "beng": "崩蹦泵绷",
    "bi": "比必笔币毕避闭壁鼻逼彼",
    "bian": "变边便编遍辩辨扁鞭",
    "biao": "表标飙镖",
    "bie": "别憋瘪",
    "bin": "宾滨彬濒",
    "bing": "并病兵冰饼柄",
    "bo": "波播博伯脖剥泊薄勃",
    "bu": "不步部布补捕堡怖哺",
    "ca": "擦拆",
    "cai": "才采菜彩猜财材裁踩",
    "can": "参残餐惨灿惭",
    "cang": "藏仓苍舱",
    "cao": "草操曹槽糙",
    "ce": "测策册侧厕",
    "ceng": "曾层蹭",
    "cha": "查差茶插察叉岔刹",
    "chai": "拆柴差",
    "chan": "产禅缠颤铲馋",
    "chang": "长常场厂唱尝畅昌肠偿",
    "chao": "超朝吵抄潮炒巢",
    "che": "车彻撤扯澈",
    "chen": "陈沉晨尘趁称衬臣",
    "cheng": "成城程称承诚乘盛撑橙",
    "chi": "吃持池迟尺齿翅赤痴",
    "chong": "充重冲虫宠崇",
    "chou": "抽愁臭仇筹丑酬",
    "chu": "出处初除触楚厨储畜",
    "chuan": "传穿船川串喘",
    "chuang": "创窗床闯疮",
    "chui": "吹垂锤炊",
    "chun": "春纯唇蠢醇",
    "chuo": "戳绰",
    "ci": "次此词辞磁刺慈瓷赐",
    "cong": "从聪葱丛匆",
    "cou": "凑",
    "cu": "粗促醋簇",
    "cuan": "窜篡攒",
    "cui": "催脆翠摧",
    "cun": "存村寸",
    "cuo": "错措搓挫撮",
    "da": "大打达答搭哒",
    "dai": "带代待戴袋贷呆歹",
    "dan": "但单弹淡蛋担胆诞旦丹",
    "dang": "当党档挡荡",
    "dao": "到道导倒刀岛稻盗悼",
    "de": "的得德",
    "dei": "得",
    "deng": "等登灯邓瞪凳",
    "di": "的地第低底抵敌弟递帝滴",
    "dian": "点电店典垫颠淀殿碘",
    "diao": "调掉吊雕钓",
    "die": "跌叠蝶爹碟",
    "ding": "定顶订丁盯钉鼎",
    "diu": "丢",
    "dong": "动东懂冬洞冻董",
    "dou": "都斗豆抖兜陡",
    "du": "度读独毒堵赌肚杜渡督",
    "duan": "段短断端锻",
    "dui": "对队堆兑",
    "dun": "顿盾吨蹲炖钝",
    "duo": "多朵躲夺拖堕舵",
    "e": "额恶饿俄鹅哦扼遏",
    "ei": "诶",
    "en": "恩嗯摁",
    "er": "而二儿耳尔饵",
    "fa": "发法罚乏伐阀",
    "fan": "反翻饭犯范繁凡返烦贩",
    "fang": "方放房防访仿芳妨",
    "fei": "非费飞肥废肺沸菲",
    "fen": "分份粉纷奋愤氛坟",
    "feng": "风封丰峰疯缝锋奉凤",
    "fo": "佛",
    "fou": "否",
    "fu": "服复副福付负富府父附妇扶符幅",
    "ga": "嘎咖尬",
    "gai": "改该概盖钙",
    "gan": "感干敢赶甘肝杆柑",
    "gang": "刚钢港岗纲缸",
    "gao": "高告搞稿膏糕",
    "ge": "个各格歌哥割隔革阁鸽",
    "gei": "给",
    "gen": "跟根",
    "geng": "更耕梗耿",
    "gong": "工公共功供攻宫弓贡",
    "gou": "够构购狗勾沟钩",
    "gu": "故固古顾股鼓谷孤姑骨估",
    "gua": "挂瓜刮寡",
    "guai": "怪乖拐",
    "guan": "关管观官馆惯冠灌罐",
    "guang": "光广逛",
    "gui": "规贵归鬼柜轨桂跪",
    "gun": "滚棍",
    "guo": "国过果锅郭裹",
    "ha": "哈蛤",
    "hai": "还海害孩咳嗨",
    "han": "汉含寒喊汗韩罕焊",
    "hang": "行航杭",
    "hao": "好号毫豪耗浩",
    "he": "和合河何核喝盒贺荷赫",
    "hei": "黑嘿",
    "hen": "很恨狠痕",
    "heng": "横恒哼衡",
    "hong": "红洪宏轰哄虹鸿",
    "hou": "后候厚猴喉吼",
    "hu": "护户互呼湖胡虎糊忽弧",
    "hua": "话化花画划华滑哗",
    "huai": "坏怀淮徊",
    "huan": "换还环欢缓患幻唤",
    "huang": "黄慌皇荒晃谎煌",
    "hui": "会回挥汇灰毁慧辉悔惠",
    "hun": "混婚魂昏浑",
    "huo": "或活火获货伙霍豁",
    "ji": "机及基记级计极集给济际几己技既纪季急激鸡寄剂迹",
    "jia": "家加价假架驾甲佳夹嫁",
    "jian": "建间见件简检减尖坚肩渐键剑剪监兼践",
    "jiang": "将讲江降奖姜酱疆",
    "jiao": "教交叫较角脚胶焦骄娇缴搅",
    "jie": "接结解界节借姐街戒阶截杰洁",
    "jin": "进今近金尽紧仅禁劲巾津筋",
    "jing": "经精京静镜竞境警净径惊敬晶",
    "jiong": "窘炯",
    "jiu": "就九久酒救究旧纠舅",
    "ju": "具据局举句巨居距聚拒剧俱",
    "juan": "卷捐圈倦眷",
    "jue": "觉决绝掘爵",
    "jun": "军均君菌俊",
    "ka": "卡咖喀",
    "kai": "开凯慨楷",
    "kan": "看刊砍堪勘坎",
    "kang": "抗康扛慷",
    "kao": "考靠烤拷",
    "ke": "可科客刻课克颗渴壳咳棵",
    "ken": "肯啃恳",
    "keng": "坑吭",
    "kong": "空控恐孔",
    "kou": "口扣抠寇",
    "ku": "苦库哭酷裤枯窟",
    "kua": "夸跨垮",
    "kuai": "快块筷会",
    "kuan": "宽款",
    "kuang": "况矿框狂旷",
    "kui": "亏愧溃窥",
    "kun": "困昆捆",
    "kuo": "扩阔括",
    "la": "拉啦辣腊垃",
    "lai": "来赖莱",
    "lan": "兰蓝览栏懒烂拦篮",
    "lang": "浪狼朗廊",
    "lao": "老劳牢捞涝姥",
    "le": "了乐勒",
    "lei": "类累雷泪垒蕾",
    "leng": "冷愣棱",
    "li": "里理力立利离例历丽礼李励粒梨璃",
    "lia": "俩",
    "lian": "连联练脸链恋廉莲炼",
    "liang": "两量亮良凉粮梁辆谅",
    "liao": "了料聊疗辽撩",
    "lie": "列烈裂猎劣",
    "lin": "林临邻淋琳",
    "ling": "领另零令灵龄铃凌",
    "liu": "流留六刘柳溜硫",
    "long": "龙隆笼拢聋",
    "lou": "楼漏露搂",
    "lu": "路录陆露律绿炉鹿鲁芦",
    "lv": "律旅绿率滤屡驴",
    "luan": "乱卵",
    "lue": "略掠",
    "lun": "论轮伦",
    "luo": "落罗逻洛螺裸",
    "ma": "吗妈马码骂麻嘛",
    "mai": "买卖麦迈脉埋",
    "man": "满慢漫曼蛮瞒",
    "mang": "忙盲茫芒",
    "mao": "毛猫贸帽貌冒矛",
    "me": "么",
    "mei": "没美每妹煤眉梅媒枚",
    "men": "们门闷",
    "meng": "梦猛蒙萌盟孟",
    "mi": "米密秘迷蜜谜觅",
    "mian": "面免棉眠绵勉",
    "miao": "秒描苗妙庙瞄",
    "mie": "灭蔑",
    "min": "民敏闽悯",
    "ming": "明名命鸣铭",
    "miu": "谬",
    "mo": "模末磨膜摸默莫魔墨",
    "mou": "某谋",
    "mu": "目木母幕墓牧慕姆",
    "na": "那拿哪纳娜呐",
    "nai": "奶耐乃奈",
    "nan": "南难男暖",
    "nang": "囊",
    "nao": "脑闹恼挠",
    "ne": "呢哪",
    "nei": "内那",
    "nen": "嫩",
    "neng": "能",
    "ni": "你呢拟泥逆尼妮",
    "nian": "年念粘燃",
    "niang": "娘酿",
    "niao": "鸟尿",
    "nie": "捏镍",
    "nin": "您",
    "ning": "宁凝拧柠",
    "niu": "牛扭纽",
    "nong": "农浓弄",
    "nu": "怒努奴",
    "nv": "女",
    "nuan": "暖",
    "nue": "虐",
    "nuo": "诺挪糯",
    "o": "哦喔噢",
    "ou": "欧偶呕藕",
    "pa": "怕爬拍趴帕",
    "pai": "拍排派牌徘",
    "pan": "盘判盼攀叛潘",
    "pang": "旁胖庞",
    "pao": "跑泡抛炮袍",
    "pei": "配培陪赔佩胚",
    "pen": "喷盆",
    "peng": "朋碰捧棚膨",
    "pi": "批皮疲脾匹屁辟啤",
    "pian": "片偏篇骗",
    "piao": "票飘漂朴",
    "pie": "撇瞥",
    "pin": "品拼贫频聘",
    "ping": "平评凭瓶屏苹坪",
    "po": "破迫坡泼婆颇",
    "pou": "剖",
    "pu": "普铺扑谱葡朴瀑",
    "qi": "起其期气七企奇齐器汽弃妻骑棋启泣漆",
    "qia": "恰洽卡掐",
    "qian": "前千钱签浅欠迁牵铅谦潜",
    "qiang": "强墙抢枪腔",
    "qiao": "桥巧敲悄乔侨翘",
    "qie": "且切窃茄",
    "qin": "亲勤侵琴禽芹",
    "qing": "请清情轻青晴庆倾氢",
    "qiong": "穷琼",
    "qiu": "求球秋丘囚",
    "qu": "去取区趣曲驱屈渠",
    "quan": "全权圈劝泉拳犬",
    "que": "确却缺雀",
    "qun": "群裙",
    "ran": "然燃染",
    "rang": "让壤嚷",
    "rao": "绕扰饶",
    "re": "热惹",
    "ren": "人任认忍仁刃",
    "reng": "仍扔",
    "ri": "日",
    "rong": "容融荣绒熔",
    "rou": "肉柔揉",
    "ru": "如入乳儒辱",
    "ruan": "软",
    "rui": "瑞锐",
    "run": "润",
    "ruo": "若弱",
    "sa": "撒洒萨",
    "sai": "赛塞腮",
    "san": "三散伞",
    "sang": "桑丧嗓",
    "sao": "扫骚嫂",
    "se": "色涩瑟",
    "sen": "森",
    "seng": "僧",
    "sha": "杀沙傻啥纱刹",
    "shai": "晒筛",
    "shan": "山善闪删衫扇陕",
    "shang": "上商伤赏尚",
    "shao": "少烧稍绍哨勺",
    "she": "设社射涉舍蛇摄舌",
    "shei": "谁",
    "shen": "什深身神审申伸甚肾慎",
    "sheng": "生声省升胜剩圣盛绳",
    "shi": "是时十使事实市世识式师始示士适试视室食石史失势湿诗狮",
    "shou": "手收受首守售瘦兽授",
    "shu": "书数树属术输熟舒束疏叔鼠署蔬",
    "shua": "刷耍",
    "shuai": "率帅摔衰甩",
    "shuan": "拴",
    "shuang": "双爽霜",
    "shui": "水谁睡税",
    "shun": "顺瞬",
    "shuo": "说硕",
    "si": "思四死司丝私似斯寺撕",
    "song": "送松宋耸颂",
    "sou": "搜艘",
    "su": "速素苏诉宿塑俗肃",
    "suan": "算酸蒜",
    "sui": "虽随岁碎遂",
    "sun": "损孙笋",
    "suo": "所缩索锁",
    "ta": "他她它踏塔塌",
    "tai": "太台态抬泰胎",
    "tan": "谈探叹碳弹坦贪滩坛",
    "tang": "糖堂躺汤唐烫",
    "tao": "套逃讨淘桃陶涛",
    "te": "特",
    "teng": "疼腾藤",
    "ti": "提体题替踢梯屉",
    "tian": "天田填甜添",
    "tiao": "条调跳挑",
    "tie": "铁贴帖",
    "ting": "听停庭挺厅亭",
    "tong": "同通统痛童铜桶筒",
    "tou": "头投透偷",
    "tu": "图突土吐涂兔徒途",
    "tuan": "团",
    "tui": "推退腿",
    "tun": "吞屯",
    "tuo": "拖脱托妥拓",
    "wa": "挖瓦娃哇袜",
    "wai": "外歪",
    "wan": "完万晚玩湾碗弯顽",
    "wang": "网往望王忘旺汪",
    "wei": "为位委维微未卫危味围尾威伟违喂",
    "wen": "文问闻稳温吻纹",
    "weng": "翁嗡",
    "wo": "我握卧窝沃",
    "wu": "无五物务武午舞误屋污乌雾悟",
    "xi": "西系息希习细喜洗吸稀戏昔溪袭膝",
    "xia": "下夏吓狭瞎虾峡",
    "xian": "现先线限显县险鲜献闲弦嫌",
    "xiang": "想向相像项响香乡享箱详祥",
    "xiao": "小消笑效校晓销肖削",
    "xie": "些写谢协鞋血斜泄卸携",
    "xin": "新心信欣辛薪",
    "xing": "行性形兴星幸醒姓刑",
    "xiong": "兄胸雄熊",
    "xiu": "修休秀袖绣锈",
    "xu": "需许续序虚徐须蓄",
    "xuan": "选宣旋悬玄",
    "xue": "学雪血削穴",
    "xun": "训寻迅询巡循",
    "ya": "压亚牙呀押雅鸭芽",
    "yan": "研言眼严演验烟沿盐颜延岩燕厌",
    "yang": "样养阳洋扬央羊氧",
    "yao": "要药摇腰邀咬耀遥",
    "ye": "也业夜叶爷野页液",
    "yi": "一以已意议义医易衣移依艺异益仪忆亿遗椅疑",
    "yin": "因音引印银阴隐饮",
    "ying": "应影营英迎硬映赢鹰",
    "yo": "哟",
    "yong": "用永拥勇泳咏",
    "you": "有又由游友优右油邮幼忧犹",
    "yu": "与于语育预雨鱼玉遇余宇欲羽愈域豫",
    "yuan": "元员原院远源愿园圆援怨",
    "yue": "月越约阅乐跃",
    "yun": "运云允韵孕晕",
    "za": "杂砸咱",
    "zai": "在再载灾仔栽",
    "zan": "咱赞暂",
    "zang": "脏葬藏",
    "zao": "早造遭糟燥澡枣",
    "ze": "则责择泽",
    "zei": "贼",
    "zen": "怎",
    "zeng": "增曾赠",
    "zha": "扎炸查渣眨",
    "zhai": "摘窄债宅",
    "zhan": "展战站占粘斩盏",
    "zhang": "长张章涨掌账障丈",
    "zhao": "找照招着赵兆罩",
    "zhe": "这着者折哲遮",
    "zhei": "这",
    "zhen": "真针阵镇珍震振诊",
    "zheng": "正政整证争征挣症",
    "zhi": "之只知制直指至治质职志值支址纸枝织脂执",
    "zhong": "中重种众终钟忠肿",
    "zhou": "周州洲舟轴皱",
    "zhu": "主住注助著筑珠猪煮竹逐",
    "zhua": "抓爪",
    "zhuai": "拽",
    "zhuan": "转专传砖赚",
    "zhuang": "装状撞庄妆壮",
    "zhui": "追坠缀",
    "zhun": "准",
    "zhuo": "桌捉桌着浊",
    "zi": "自子字资紫仔姿滋",
    "zong": "总宗综纵棕踪",
    "zou": "走奏",
    "zu": "组族足祖阻租卒",
    "zuan": "钻",
    "zui": "最嘴罪醉",
    "zun": "尊遵",
    "zuo": "做作坐左座昨",
}

_VALID_SYLLABLES_SORTED = sorted(_OFFLINE_SYLLABLES.keys(), key=len, reverse=True)
_CLOUD_PINYIN_CACHE: "OrderedDict[str, List[str]]" = OrderedDict()
_CLOUD_PINYIN_CACHE_MAX = 2000


def _segment_pinyin(raw: str) -> List[str]:
    """贪心正向最大匹配切分连续拼音串（如 'woshishui' -> ['wo','shi','shui']）。"""
    s = re.sub(r"[^a-z']", "", (raw or "").lower())
    out: List[str] = []
    for part in s.split("'"):
        i = 0
        n = len(part)
        while i < n:
            matched = ""
            for syl in _VALID_SYLLABLES_SORTED:
                if part.startswith(syl, i):
                    matched = syl
                    break
            if matched:
                out.append(matched)
                i += len(matched)
            else:
                out.append(part[i])
                i += 1
    return out


def _offline_pinyin_candidates(query: str, limit: int = 24) -> List[str]:
    q = re.sub(r"[^a-z']", "", (query or "").lower())
    if not q:
        return []
    q_plain = q.replace("'", "")
    results: List[str] = []
    seen: set = set()

    def _add(word: str) -> None:
        w = (word or "").strip()
        if w and w not in seen:
            seen.add(w)
            results.append(w)

    # 1. 精确词组匹配
    for w in _OFFLINE_PHRASES.get(q_plain, []):
        _add(w)

    # 2. 前缀词组匹配（如输入 nih -> 你好）
    if len(q_plain) >= 2:
        for k, words in _OFFLINE_PHRASES.items():
            if k.startswith(q_plain) and k != q_plain:
                for w in words:
                    _add(w)
                    if len(results) >= 8:
                        break
            if len(results) >= 8:
                break

    # 3. 简拼匹配（如 nh -> 你好, jt -> 今天, bw -> 帮我）
    if 2 <= len(q_plain) <= 4:
        for k, words in _OFFLINE_PHRASES.items():
            segs = _segment_pinyin(k)
            initials = "".join(s[0] for s in segs if s)
            if initials == q_plain:
                for w in words:
                    _add(w)

    # 4. 可选 Pinyin2Hanzi 整句增强（若用户环境安装了该库）
    segs = _segment_pinyin(q)
    if len(segs) >= 2:
        try:
            from Pinyin2Hanzi import DefaultDagParams, dag  # type: ignore

            dag_params = DefaultDagParams()
            dag_res = dag(dag_params, segs, path_num=5)
            for item in dag_res:
                _add("".join(item.path))
        except Exception:
            pass

        # 内置多音节拼接兜底：取每个音节首字拼出整词
        joined = "".join(_OFFLINE_SYLLABLES[s][0] for s in segs if s in _OFFLINE_SYLLABLES)
        if len(joined) == len(segs):
            _add(joined)

    # 5. 单音节单字候选
    if q_plain in _OFFLINE_SYLLABLES:
        for ch in _OFFLINE_SYLLABLES[q_plain]:
            _add(ch)
    elif segs and segs[0] in _OFFLINE_SYLLABLES:
        for ch in _OFFLINE_SYLLABLES[segs[0]]:
            _add(ch)
    else:
        # 前缀音节补全（例如输入 zh -> 展示 zhe/zhi/zhong 首字）
        for syl, chars in _OFFLINE_SYLLABLES.items():
            if syl.startswith(q_plain):
                for ch in chars[:4]:
                    _add(ch)
                if len(results) >= limit:
                    break

    return results[:limit]


def _cloud_pinyin_candidates(
    query: str,
    preset: str = "google_cn",
    custom_url: str = "",
) -> Tuple[List[str], bool]:
    """尝试请求国内直连云端拼音联想接口（带 LRU 缓存 + 0.9s 短超时，失败返回空列表由调用方无感降级）。"""
    q = re.sub(r"[^a-z']", "", (query or "").lower())
    if not q:
        return [], False

    norm_preset = (preset or "google_cn").strip()
    if norm_preset == "google_input_tools":
        norm_preset = "google_cn"

    cache_key = f"{norm_preset}|{custom_url}|{q}"
    if cache_key in _CLOUD_PINYIN_CACHE:
        _CLOUD_PINYIN_CACHE.move_to_end(cache_key)
        return list(_CLOUD_PINYIN_CACHE[cache_key]), True

    if norm_preset == "custom" and custom_url.strip():
        url = custom_url.strip().replace("{q}", urllib.parse.quote(q))
    else:
        url = (
            f"https://www.google.cn/inputtools/request?text={urllib.parse.quote(q)}"
            "&itc=zh-t-i0-pinyin&num=12&cp=0&cs=1&ie=utf-8&oe=utf-8"
        )

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) HajimiPet/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=0.95) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw)
        cands: List[str] = []
        # GoogleCN Input Tools 格式: ["SUCCESS", [["nihao", ["你好", "拟好", ...], ...]]]
        if isinstance(data, list) and len(data) >= 2 and data[0] == "SUCCESS":
            blocks = data[1]
            if isinstance(blocks, list) and blocks and isinstance(blocks[0], list) and len(blocks[0]) >= 2:
                raw_list = blocks[0][1]
                if isinstance(raw_list, list):
                    cands = [str(x).strip() for x in raw_list if str(x).strip()]
        elif isinstance(data, dict):
            raw_list = data.get("candidates") or data.get("items") or []
            if isinstance(raw_list, list):
                cands = [str(x).strip() for x in raw_list if str(x).strip()]
        elif isinstance(data, list):
            cands = [str(x).strip() for x in data if isinstance(x, str) and x.strip()]

        if cands:
            _CLOUD_PINYIN_CACHE[cache_key] = cands[:18]
            while len(_CLOUD_PINYIN_CACHE) > _CLOUD_PINYIN_CACHE_MAX:
                _CLOUD_PINYIN_CACHE.popitem(last=False)
            return cands[:18], True
    except Exception:
        pass
    return [], False


def query_pinyin_candidates(
    query: str,
    use_cloud: bool = False,
    cloud_preset: str = "google_cn",
    cloud_url: str = "",
    mode: str = "both",
) -> Dict[str, Any]:
    """统一拼音候选查询：支持 local（0延迟秒出）/ cloud（仅云端异步补全）/ both（合并）。"""
    q = re.sub(r"[^a-z']", "", (query or "").lower())
    if not q:
        return {"ok": True, "query": "", "candidates": [], "source": "local"}

    req_mode = (mode or "both").strip().lower()
    if req_mode == "local" or not use_cloud:
        local_cands = _offline_pinyin_candidates(q, limit=24)
        return {"ok": True, "query": q, "candidates": local_cands, "source": "local"}

    if req_mode == "cloud":
        cloud_cands, hit_cloud = _cloud_pinyin_candidates(q, preset=cloud_preset, custom_url=cloud_url)
        if not hit_cloud:
            return {"ok": True, "query": q, "candidates": [], "source": "local_fallback"}
        return {"ok": True, "query": q, "candidates": cloud_cands[:18], "source": "cloud"}

    local_cands = _offline_pinyin_candidates(q, limit=24)
    cloud_cands, hit_cloud = _cloud_pinyin_candidates(q, preset=cloud_preset, custom_url=cloud_url)
    if not hit_cloud:
        return {"ok": True, "query": q, "candidates": local_cands, "source": "local_fallback"}

    merged: List[str] = []
    seen: set = set()
    for w in cloud_cands + local_cands:
        if w not in seen:
            seen.add(w)
            merged.append(w)
    return {"ok": True, "query": q, "candidates": merged[:24], "source": "cloud"}


# ============================================================================
# Windows 可见窗口边界自动嗅探（供截图工具自动吸附窗口区域，纯只读、零键鼠模拟）
# ============================================================================

def list_visible_window_rects() -> List[Dict[str, Any]]:
    """按从前到后（Z-Order）返回当前桌面可见顶层窗口的物理像素矩形。"""
    if os.name != "nt":
        return []
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi

        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        DWMWA_CLOAKED = 14
        GWL_EXSTYLE = -20
        WS_EX_TOOLWINDOW = 0x00000080

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        results: List[Dict[str, Any]] = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            cloaked = ctypes.c_int(0)
            try:
                dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                if cloaked.value != 0:
                    return True
            except Exception:
                pass

            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            if ex_style & WS_EX_TOOLWINDOW:
                return True

            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title or title in (
                "Program Manager",
                "Windows Input Experience",
                "框选截图",
                "智能截图与标注",
                "哈基米桌宠",
                "多模态输入与软键盘设置",
                "星光软键盘",
            ):
                return True

            rect = RECT()
            hr = 1
            try:
                hr = dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect))
            except Exception:
                hr = 1
            if hr != 0:
                if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    return True

            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w < 48 or h < 36:
                return True

            results.append({
                "x": int(rect.left),
                "y": int(rect.top),
                "width": int(w),
                "height": int(h),
                "title": title[:48],
            })
            return True

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        return results[:80]
    except Exception:
        return []


_LAST_SCREEN_CAPTURE: Dict[str, Any] = {"token": "", "image": None}


def capture_screen_fast(x: int, y: int, width: int, height: int) -> Dict[str, Any]:
    """基于 Win32 GDI (Pillow ImageGrab) 的高速截屏 + 窗口矩形嗅探（~60ms，避免 Electron desktopCapturer 卡顿）。"""
    from PIL import ImageGrab

    w = max(1, int(width))
    h = max(1, int(height))
    bbox = (int(x), int(y), int(x) + w, int(y) + h)
    img = ImageGrab.grab(bbox=bbox, all_screens=True)
    if img.mode != "RGB":
        img = img.convert("RGB")
    windows = list_visible_window_rects()

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    jpeg_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    token = uuid.uuid4().hex
    _LAST_SCREEN_CAPTURE["token"] = token
    _LAST_SCREEN_CAPTURE["image"] = img
    return {
        "ok": True,
        "token": token,
        "data_url": f"data:image/jpeg;base64,{jpeg_b64}",
        "width": img.width,
        "height": img.height,
        "windows": windows,
    }


def crop_cached_capture(token: str, x: int, y: int, width: int, height: int) -> Dict[str, Any]:
    """从最近一次高速截屏原图缓存中无损裁剪 PNG。"""
    img = _LAST_SCREEN_CAPTURE.get("image")
    if img is None or (token and _LAST_SCREEN_CAPTURE.get("token") != token):
        return {"ok": False, "error": "截屏缓存已过期，请重试"}
    cx = max(0, min(img.width - 1, int(x)))
    cy = max(0, min(img.height - 1, int(y)))
    cw = max(1, min(img.width - cx, int(width)))
    ch = max(1, min(img.height - cy, int(height)))
    cropped = img.crop((cx, cy, cx + cw, cy + ch))
    buf = io.BytesIO()
    cropped.save(buf, format="PNG")
    png_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return {"ok": True, "png_base64": png_b64, "width": cw, "height": ch}


