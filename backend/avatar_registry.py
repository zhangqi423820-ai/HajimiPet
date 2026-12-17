"""
HajimiPet Avatar Registry & Self-Onboarding Introspector
负责：
1. 三类立绘驱动接口识别：vts_avatar（VTS 皮套）/ live2d_standard（标准 Live2D）/ bongocat（键鼠桌宠）/ media（图片视频）
2. 模型能力自省（Asset Introspection）：读取 .model3.json / .cdi3.json / .vtube.json / *.exp3.json / *.motion3.json，
   自动生成规范化 avatar_manifest.json，供前端驱动与 AI MCP 共同使用。
3. 能力校验：确保 AI 与外部工具只触发当前立绘真实存在的表情、配对动作与参数，不发无效空气指令。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = "1.0.0"

SUPPORTED_PROPS: List[Dict[str, Any]] = [
    {
        "id": "hand",
        "label": "手",
        "verb": "摸了摸",
        "description": "默认手势，温柔抚摸、揉脸、贴贴与长按安抚",
    },
    {
        "id": "feather",
        "label": "羽毛",
        "verb": "用羽毛轻挠了",
        "description": "轻柔挠痒，触发怕痒微颤、眯眼躲闪与笑意",
    },
    {
        "id": "wand",
        "label": "逗猫棒",
        "verb": "用逗猫棒晃着逗了",
        "description": "好奇追看、眨眼歪头、想伸手抓与开心反应",
    },
    {
        "id": "whip",
        "label": "皮鞭",
        "verb": "用小皮鞭轻抽了一下",
        "description": "轻抽恶作剧，触发惊吓微颤、害羞脸红或鼓脸娇嗔",
    },
]

# 部位语义关键词映射（兼容中文/英文/拼音命名）
PART_SEMANTIC_RULES: List[Tuple[str, str, Tuple[str, ...]]] = [
    ("ear_l", "左耳", ("左耳", "ear_l", "earl", "leftear", "left_ear")),
    ("ear_r", "右耳", ("右耳", "ear_r", "earr", "rightear", "right_ear")),
    ("ear", "耳朵", ("耳", "ear", "cat_ear", "catear")),
    ("tail", "尾巴", ("尾", "tail")),
    ("cheek_l", "左脸颊", ("左脸", "cheek_l", "cheekl", "leftcheek")),
    ("cheek_r", "右脸颊", ("右脸", "cheek_r", "cheekr", "rightcheek")),
    ("cheek", "脸颊", ("脸颊", "脸蛋", "腮", "cheek", "face")),
    ("head", "头顶", ("头顶", "刘海", "前发", "后发", "头发", "呆毛", "head", "hair", "ahoge")),
    ("eye", "眼睛", ("眼", "眉", "eye", "brow")),
    ("mouth", "嘴巴", ("嘴", "唇", "口", "mouth", "lip")),
    ("neck", "脖子", ("脖", "颈", "领", "neck", "collar")),
    ("chest", "胸口", ("胸", "心口", "chest", "bust")),
    ("hand", "小手", ("手", "臂", "袖", "hand", "arm", "sleeve")),
    ("belly", "肚子", ("腹", "腰", "肚", "belly", "waist")),
    ("leg", "腿", ("腿", "脚", "袜", "leg", "foot", "thigh")),
    ("body", "身体", ("身", "衣", "裙", "body", "cloth", "dress", "torso")),
]


def _safe_read_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="ignore"))
    except Exception:
        return None


def _classify_part_semantic(part_id: str, part_name: str) -> Tuple[str, str]:
    blob = f"{part_id} {part_name}".lower()
    for key, label, keywords in PART_SEMANTIC_RULES:
        if any(kw in blob for kw in keywords):
            return key, label
    return "body", part_name or part_id or "身体"


def _detect_blush_param(
    param_map: Dict[str, str],
    expressions: List[Dict[str, Any]],
) -> Optional[Dict[str, Any]]:
    """探测模型真实的脸红参数（优先 ParamCheek，其次从 cdi3 / exp3 反查）。"""
    for pid in ("ParamCheek", "ParamBlush", "CheekBlush"):
        if pid in param_map:
            return {"param_id": pid, "min": 0.0, "max": 1.0, "source": "standard"}

    # 从 cdi3 参数中文名或 ID 匹配脸红/害羞
    for pid, pname in param_map.items():
        blob = f"{pid} {pname}".lower()
        if any(k in blob for k in ("脸红", "害羞", "blush", "cheekblush", "redface")):
            return {"param_id": pid, "min": 0.0, "max": 1.0, "source": "cdi3"}

    # 从 .exp3.json 中找文件名含「脸红/害羞/blush」的真实受控参数
    for exp in expressions:
        ename = str(exp.get("name") or "").lower()
        if any(k in ename for k in ("脸红", "害羞", "blush", "shy")):
            params = exp.get("params") or []
            if params:
                top = params[0]
                return {
                    "param_id": top["id"],
                    "min": 0.0,
                    "max": float(top.get("value", 1.0) or 1.0),
                    "source": f"exp3:{exp.get('name')}",
                }
    return None


def _pair_motion_actions(
    vtube_hotkeys: List[Dict[str, Any]],
    motion_files: List[Dict[str, str]],
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """
    识别配对进退动作（例如 竖手指打开/关闭、抚胸手打开/关闭、狗尾巴草打开/关闭），
    并返回冲突前缀列表以便过滤掉会与 .motion3.json 打架的静态 .exp3.json。
    """
    actions: List[Dict[str, Any]] = []
    conflict_keywords: List[str] = []

    open_entries: Dict[str, Dict[str, Any]] = {}
    close_entries: Dict[str, Dict[str, Any]] = {}

    for hk in vtube_hotkeys:
        if hk.get("Action") != "TriggerAnimation":
            continue
        name = str(hk.get("Name") or "").strip()
        file_name = str(hk.get("File") or "").strip()
        if not name or not file_name:
            continue
        stops_on_last = bool(hk.get("StopsOnLastFrame"))
        if name.endswith("打开") or name.endswith("开"):
            stem = re.sub(r"(打开|开)$", "", name)
            open_entries[stem] = {
                "name": name,
                "file": file_name,
                "stops_on_last_frame": stops_on_last,
            }
        elif name.endswith("关闭") or name.endswith("关"):
            stem = re.sub(r"(关闭|关)$", "", name)
            close_entries[stem] = {
                "name": name,
                "file": file_name,
                "stops_on_last_frame": stops_on_last,
            }

    motion_by_name = {m["file_name"]: m["file"] for m in motion_files}

    for stem, enter in open_entries.items():
        exit_entry = close_entries.get(stem)
        aliases = [stem]
        if "抚胸" in stem:
            aliases.extend(["举手", "抚胸"])
        elif "狗尾" in stem:
            aliases.extend(["狗尾草", "狗尾巴草", "叼草"])
        elif "竖手指" in stem or "竖食指" in stem:
            aliases.extend(["竖手指", "竖食指", "指人"])
            conflict_keywords.extend(["竖食指", "竖手指"])

        actions.append({
            "id": stem,
            "aliases": list(dict.fromkeys(aliases)),
            "type": "paired_motion" if exit_entry else "one_shot_motion",
            "enter": {
                "name": enter["name"],
                "file_name": enter["file"],
                "file": motion_by_name.get(enter["file"], enter["file"]),
                "stops_on_last_frame": enter["stops_on_last_frame"],
            },
            "exit": (
                {
                    "name": exit_entry["name"],
                    "file_name": exit_entry["file"],
                    "file": motion_by_name.get(exit_entry["file"], exit_entry["file"]),
                    "stops_on_last_frame": False,
                }
                if exit_entry
                else None
            ),
        })
        conflict_keywords.append(stem)

    return actions, list(dict.fromkeys(conflict_keywords))


def inspect_skin_dir(skin_dir: Path, skin_id: Optional[str] = None) -> Dict[str, Any]:
    """对任意皮肤目录进行静态资产自省，输出标准化的 avatar_manifest 结构。"""
    sid = skin_id or skin_dir.name
    skin_json = _safe_read_json(skin_dir / "skin.json") or {}
    display_name = str(skin_json.get("name") or sid)

    model_files = sorted(skin_dir.rglob("*.model3.json"), key=lambda p: len(p.parts))
    if not model_files:
        return {
            "schema_version": SCHEMA_VERSION,
            "skin_id": sid,
            "name": display_name,
            "driver_type": "media",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "capabilities": {
                "expressions": [],
                "actions": [],
                "parts": [],
                "props": [p["id"] for p in SUPPORTED_PROPS],
            },
            "quirks": {},
            "diagnostics": ["未检测到 .model3.json，按媒体立绘模式运行"],
        }

    model_file = model_files[0]
    model_data = _safe_read_json(model_file) or {}
    file_refs = model_data.get("FileReferences") or {}

    # 1. 扫描 .cdi3.json 参数与部位
    param_map: Dict[str, str] = {}
    parts_list: List[Dict[str, str]] = []
    cdi_files = sorted(skin_dir.rglob("*.cdi3.json"), key=lambda p: len(p.parts))
    for cdi_file in cdi_files[:1]:
        cdi = _safe_read_json(cdi_file) or {}
        for p in cdi.get("Parameters") or []:
            pid = str(p.get("Id") or "").strip()
            if pid:
                param_map[pid] = str(p.get("Name") or pid).strip()
        for pt in cdi.get("Parts") or []:
            ptid = str(pt.get("Id") or "").strip()
            ptname = str(pt.get("Name") or ptid).strip()
            if ptid:
                sem_key, sem_label = _classify_part_semantic(ptid, ptname)
                parts_list.append({
                    "id": ptid,
                    "name": ptname,
                    "semantic_key": sem_key,
                    "semantic_label": sem_label,
                })

    # 2. 扫描 .vtube.json
    vtube_files = sorted(skin_dir.rglob("*.vtube.json"), key=lambda p: len(p.parts))
    vtube_data = _safe_read_json(vtube_files[0]) if vtube_files else None
    vtube_hotkeys = (vtube_data or {}).get("Hotkeys") or []
    vtube_params = (vtube_data or {}).get("ParameterSettings") or []

    # 3. 判定驱动类型（三类统一接口）
    is_bongocat = bool(
        list(skin_dir.rglob("left-keys"))
        or "CatParamLeftHandDown" in param_map
        or "ParamMouseX" in param_map
        or bool((skin_json.get("slots") or {}).get("full", {}).get("bongocat"))
    )
    if is_bongocat:
        driver_type = "bongocat"
    elif vtube_data is not None:
        driver_type = "vts_avatar"
    else:
        driver_type = "live2d_standard"

    # 4. 扫描动作与配对进退动作
    motion_files: List[Dict[str, str]] = []
    for mf in sorted(skin_dir.rglob("*.motion3.json")):
        motion_files.append({
            "name": mf.name[:-len(".motion3.json")],
            "file_name": mf.name,
            "file": mf.relative_to(skin_dir).as_posix(),
        })
    paired_actions, conflict_keywords = _pair_motion_actions(vtube_hotkeys, motion_files)

    # 5. 扫描 .exp3.json 表情并过滤与配对动作冲突的静态开关
    expressions: List[Dict[str, Any]] = []
    filtered_conflicts: List[str] = []
    for ef in sorted(skin_dir.rglob("*.exp3.json")):
        ename = ef.name[:-len(".exp3.json")]
        edata = _safe_read_json(ef) or {}
        eparams = [
            {
                "id": str(item.get("Id") or ""),
                "value": item.get("Value", 1.0),
                "blend": str(item.get("Blend") or "Add"),
            }
            for item in (edata.get("Parameters") or [])
            if item.get("Id")
        ]
        is_conflict = any(
            kw and kw in ename and (ename.endswith("开") or ename.endswith("关") or ename.endswith("打开") or ename.endswith("关闭"))
            for kw in conflict_keywords
        )
        if is_conflict:
            filtered_conflicts.append(ename)
            continue
        expressions.append({
            "name": ename,
            "file": ef.relative_to(skin_dir).as_posix(),
            "params": eparams,
        })

    # 6. 自动探测模型特性与坑点（Quirks）
    eye_ball_x_inverted = False
    mouth_smile_targets: List[str] = []
    vts_input_map: Dict[str, List[Dict[str, Any]]] = {}
    for ps in vtube_params:
        inp = str(ps.get("Input") or "").strip()
        outp = str(ps.get("OutputLive2D") or "").strip()
        if not inp or not outp:
            continue
        out_lo = float(ps.get("OutputRangeLower", 0.0) or 0.0)
        out_hi = float(ps.get("OutputRangeUpper", 1.0) or 1.0)
        vts_input_map.setdefault(inp, []).append({
            "output": outp,
            "in_range": [float(ps.get("InputRangeLower", 0.0) or 0.0), float(ps.get("InputRangeUpper", 1.0) or 1.0)],
            "out_range": [out_lo, out_hi],
            "smoothing": float(ps.get("Smoothing", 0.0) or 0.0),
        })
        if inp in ("EyeRightX", "EyeLeftX") and outp == "ParamEyeBallX" and out_lo > out_hi:
            eye_ball_x_inverted = True
        if inp == "MouthSmile":
            mouth_smile_targets.append(outp)

    blush_info = _detect_blush_param(param_map, expressions)
    model_motion_groups = list((file_refs.get("Motions") or {}).keys())
    has_tap_motion = "Tap" in model_motion_groups or "TapBody" in model_motion_groups

    # 汇总去重后的语义部位列表
    semantic_parts_map: Dict[str, str] = {}
    for pt in parts_list:
        semantic_parts_map.setdefault(pt["semantic_key"], pt["semantic_label"])

    diagnostics: List[str] = [
        f"识别驱动类型: {driver_type}",
        f"参数总数: {len(param_map)}, 部位总数: {len(parts_list)}, 有效表情: {len(expressions)}, 配对动作: {len(paired_actions)}",
    ]
    if blush_info:
        diagnostics.append(f"自动绑定脸红参数: {blush_info['param_id']} (来源: {blush_info['source']})")
    else:
        diagnostics.append("未找到专用脸红参数，将自动降级为温和微笑与抬头微倾")
    if eye_ball_x_inverted:
        diagnostics.append("检测到 VTS EyeBallX 输出区间反向，前端将自动归一化视线方向")
    if len(set(mouth_smile_targets)) > 1:
        diagnostics.append(
            f"检测到 VTS MouthSmile 同时映射到 {', '.join(sorted(set(mouth_smile_targets)))}，前端将解耦眼笑与嘴角避免互相覆盖"
        )
    if filtered_conflicts:
        diagnostics.append(f"已自动屏蔽与配对动画冲突的静态表情: {', '.join(filtered_conflicts)}")
    if not has_tap_motion:
        diagnostics.append("model3.json 无 Tap 动作组，前端将跳过无效 playMotionGroup('Tap') 调用")

    return {
        "schema_version": SCHEMA_VERSION,
        "skin_id": sid,
        "name": display_name,
        "driver_type": driver_type,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model_file": model_file.relative_to(skin_dir).as_posix(),
        "vtube_file": vtube_files[0].relative_to(skin_dir).as_posix() if vtube_files else None,
        "counts": {
            "parameters": len(param_map),
            "parts": len(parts_list),
            "expressions": len(expressions),
            "actions": len(paired_actions),
            "motions": len(motion_files),
        },
        "capabilities": {
            "expressions": [e["name"] for e in expressions],
            "expression_details": expressions,
            "actions": paired_actions,
            "action_names": [a["id"] for a in paired_actions],
            "motion_groups": model_motion_groups,
            "semantic_parts": [
                {"key": k, "label": v} for k, v in semantic_parts_map.items()
            ],
            "props": SUPPORTED_PROPS,
        },
        "quirks": {
            "blush_param": blush_info,
            "eye_ball_x_inverted": eye_ball_x_inverted,
            "mouth_smile_conflict_targets": sorted(set(mouth_smile_targets)) if len(set(mouth_smile_targets)) > 1 else [],
            "filtered_conflict_expressions": filtered_conflicts,
            "has_tap_motion": has_tap_motion,
            "has_param_eye_smile": "EyeSmile" in param_map,
            "has_param_mouth_form": "ParamMouthForm" in param_map,
            "has_param_cheek": "ParamCheek" in param_map,
            "has_param_jaw_open": "JawOpen" in param_map,
            "has_param_mouth_open_y": "ParamMouthOpenY" in param_map,
        },
        "diagnostics": diagnostics,
    }


def onboard_skin(
    skins_dir: Path,
    skin_id: Optional[str] = None,
    skin_path: Optional[str] = None,
    write_manifest: bool = True,
) -> Dict[str, Any]:
    """对单个皮肤或自定义目录执行自接入并落盘 avatar_manifest.json。"""
    if skin_path:
        target_dir = Path(skin_path).expanduser().resolve()
        if not target_dir.exists() or not target_dir.is_dir():
            return {"ok": False, "error": f"目录不存在: {skin_path}"}
        sid = skin_id or target_dir.name
    else:
        if not skin_id:
            return {"ok": False, "error": "请提供 skin_id 或 skin_path"}
        target_dir = skins_dir / skin_id
        if not target_dir.exists() or not target_dir.is_dir():
            return {"ok": False, "error": f"皮肤不存在: {skin_id}"}
        sid = skin_id

    manifest = inspect_skin_dir(target_dir, sid)
    manifest_path = target_dir / "avatar_manifest.json"
    if write_manifest:
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return {
        "ok": True,
        "skin_id": sid,
        "manifest_path": str(manifest_path),
        "manifest": manifest,
    }


def get_skin_manifest(skins_dir: Path, skin_id: str, auto_generate: bool = True) -> Optional[Dict[str, Any]]:
    """读取皮肤的 avatar_manifest.json；若不存在则自动生成并落盘。"""
    target_dir = skins_dir / skin_id
    if not target_dir.exists() or not target_dir.is_dir():
        return None
    manifest_path = target_dir / "avatar_manifest.json"
    if manifest_path.exists():
        data = _safe_read_json(manifest_path)
        if data and data.get("schema_version") == SCHEMA_VERSION:
            return data
    if auto_generate:
        res = onboard_skin(skins_dir, skin_id=skin_id, write_manifest=True)
        if res.get("ok"):
            return res.get("manifest")
    return inspect_skin_dir(target_dir, skin_id)


def list_all_skin_manifests(skins_dir: Path) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    if not skins_dir.exists():
        return results
    for skin_dir in sorted(skins_dir.iterdir()):
        if skin_dir.is_dir() and (skin_dir / "skin.json").exists():
            m = get_skin_manifest(skins_dir, skin_dir.name, auto_generate=True)
            if m:
                results.append(m)
    return results
