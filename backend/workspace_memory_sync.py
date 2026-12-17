# -*- coding: utf-8 -*-
"""
工作区原生 Markdown 记忆 / 手账 / 常驻任务 / 印象 同步引擎（SSOT）
===================================================================
- 公共原件存放在 data/workspace_memory/{shared_memory.md, shared_tasks.md}
- 角色绑定的 AGY 本地项目目录 <project>/memory/ 下：
  - shared_memory.md / shared_tasks.md 通过同盘 NTFS 硬链接直接映射总管原件（零复制、实时直读直写），
    每次同步自动体检 inode，若被外部原子保存写断链则自动按最新 mtime 合并并重连硬链接；跨盘自动降级镜像。
  - role_memory.md / persona_state.md / tasks.md / diary.md 原生落地在角色项目目录内。
- 所有写入均采用原地覆写（不走 rename 替换）+ 改前自动备份到 .snapshots/（保留最近 30 份）。
"""
from __future__ import annotations

import os
import time
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MASTER_DIR = DATA_DIR / "workspace_memory"
SNAPSHOT_DIR = MASTER_DIR / ".snapshots"
MAX_SNAPSHOTS_PER_FILE = 30


def _backup_before_overwrite(path: Path) -> None:
    if not path.exists():
        return
    try:
        old_text = path.read_text(encoding="utf-8", errors="replace")
        if not old_text.strip():
            return
        SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_stem = f"{path.parent.name}_{path.stem}"
        snap = SNAPSHOT_DIR / f"{safe_stem}_{stamp}.md"
        if not snap.exists():
            snap.write_text(old_text, encoding="utf-8")
        prefix = f"{safe_stem}_"
        snaps = sorted(
            [p for p in SNAPSHOT_DIR.glob(f"{prefix}*.md") if p.is_file()],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in snaps[MAX_SNAPSHOTS_PER_FILE:]:
            try:
                stale.unlink()
            except Exception:
                pass
    except Exception:
        pass


def _write_inplace(path: Path, content: str) -> bool:
    """原地覆写文件（不替换 inode，保证 NTFS 硬链接不断裂）。返回是否发生实际写入。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = (content or "").replace("\r\n", "\n")
    if path.exists():
        try:
            old = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            if old == normalized:
                return False
        except Exception:
            pass
        _backup_before_overwrite(path)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(normalized)
    return True


def _ensure_hardlink(master_path: Path, link_path: Path) -> Dict[str, Any]:
    """
    确保 link_path 是 master_path 的 NTFS 硬链接；
    若被外部编辑器原子替换写断链，自动比对 mtime 保留更新版本并重新建立硬链接。
    跨盘时自动降级为同步镜像。
    """
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if not master_path.exists():
        _write_inplace(master_path, "")

    if link_path.exists():
        try:
            st_m = os.stat(master_path)
            st_l = os.stat(link_path)
            if st_m.st_dev == st_l.st_dev and st_m.st_ino == st_l.st_ino:
                return {"mode": "hardlink", "healed": False, "inode": st_m.st_ino}
            if st_m.st_dev == st_l.st_dev:
                if st_l.st_mtime > st_m.st_mtime + 0.5:
                    newer = link_path.read_text(encoding="utf-8", errors="replace")
                    _write_inplace(master_path, newer)
                link_path.unlink()
                os.link(str(master_path), str(link_path))
                st_new = os.stat(master_path)
                return {"mode": "hardlink", "healed": True, "inode": st_new.st_ino}
            else:
                content_m = master_path.read_text(encoding="utf-8", errors="replace")
                _write_inplace(link_path, content_m)
                return {"mode": "mirror_cross_drive", "healed": False}
        except Exception:
            content_m = master_path.read_text(encoding="utf-8", errors="replace")
            _write_inplace(link_path, content_m)
            return {"mode": "mirror_fallback", "healed": False}

    try:
        os.link(str(master_path), str(link_path))
        st_new = os.stat(master_path)
        return {"mode": "hardlink", "healed": False, "inode": st_new.st_ino}
    except OSError:
        content_m = master_path.read_text(encoding="utf-8", errors="replace")
        _write_inplace(link_path, content_m)
        return {"mode": "mirror_cross_drive", "healed": False}


def _render_memories_md(title: str, subtitle: str, rows: List[Dict[str, Any]]) -> str:
    lines = [
        f"# {title}",
        "",
        f"> {subtitle}",
        "",
    ]
    if not rows:
        lines.append("（暂无记录）")
        lines.append("")
        return "\n".join(lines)

    pinned = [r for r in rows if r.get("pinned")]
    normal = [r for r in rows if not r.get("pinned")]

    def _emit_group(heading: str, items: List[Dict[str, Any]]) -> None:
        if not items:
            return
        lines.append(f"## {heading}")
        lines.append("")
        for it in items:
            cat = str(it.get("category") or "note").strip()
            content = str(it.get("content") or "").strip().replace("\n", " ")
            updated = str(it.get("updated_at") or it.get("created_at") or "")[:10]
            meta = f"（分类：{cat}" + (f"，更新：{updated}" if updated else "") + "）"
            lines.append(f"- {content} {meta}")
        lines.append("")

    _emit_group("置顶重要记忆", pinned)
    _emit_group("长期记忆条目", normal)
    return "\n".join(lines)


def _render_tasks_md(
    title: str,
    subtitle: str,
    task_notes: List[Dict[str, Any]],
    todos: Optional[List[Dict[str, Any]]] = None,
) -> str:
    lines = [
        f"# {title}",
        "",
        f"> {subtitle}",
        "",
        "## 常驻任务开关",
        "",
    ]
    if not task_notes:
        lines.append("（暂无常驻任务）")
        lines.append("")
    else:
        for n in task_notes:
            enabled = bool(n.get("enabled"))
            flag = "[开启]" if enabled else "[关闭]"
            t = str(n.get("title") or "").strip()
            c = str(n.get("content") or "").strip()
            head = f"- {flag} **{t}**：{c}" if t else f"- {flag} {c}"
            lines.append(head)
        lines.append("")

    if todos is not None:
        lines.append("## 角色待办与约定")
        lines.append("")
        lines.append("> 注：标注为「主人未审核通过」的条目表示你曾记下过这个小念头，但主人尚未点头确认；你有印象即可，在未通过前不要强行当作已约定事项执行。")
        lines.append("")
        if not todos:
            lines.append("（暂无待办约定）")
            lines.append("")
        else:
            for td in todos:
                st = str(td.get("status") or "open")
                approved = bool(td.get("approved", True))
                box = "[x]" if st == "done" else "[ ]"
                approval_tag = "" if approved else " [主人未审核通过，暂未生效]"
                c = str(td.get("content") or "").strip()
                note = str(td.get("note") or "").strip()
                suffix = f"（备注：{note}）" if note else ""
                lines.append(f"- {box}{approval_tag} {c}{suffix}")
            lines.append("")
    return "\n".join(lines)


def _render_persona_state_md(
    char_name: str,
    impression: Dict[str, Any],
    quirks: List[Dict[str, Any]],
    growth: List[Dict[str, Any]],
) -> str:
    lines = [
        f"# {char_name} · 印象、小习惯与成长状态",
        "",
        "> 由桌宠记忆总管与项目目录共用，记录当前关系基调、相处印象与长期养成的小习惯。",
        "",
        "## 对主人的印象与关系基调",
        "",
    ]
    tone = str(impression.get("relationship_tone") or "").strip()
    summary = str(impression.get("summary") or "").strip()
    tags = impression.get("tags") or []
    if tone:
        lines.append(f"- **关系基调**：{tone}")
    if tags:
        lines.append(f"- **印象标签**：{'、'.join(str(t) for t in tags if t)}")
    if summary:
        lines.append(f"- **综合印象**：{summary}")
    if not (tone or tags or summary):
        lines.append("（暂无印象记录）")
    lines.append("")

    lines.append("## 专属小习惯与口癖")
    lines.append("")
    if not quirks:
        lines.append("（暂无小习惯记录）")
        lines.append("")
    else:
        for q in quirks:
            cat = str(q.get("category") or "习惯").strip()
            c = str(q.get("content") or "").strip()
            lines.append(f"- [{cat}] {c}")
        lines.append("")

    lines.append("## 成长里程碑")
    lines.append("")
    lines.append("> 注：标注为「主人未审核通过」的成长想法表示你曾有过这个念头但主人尚未批准，你知道自己想过即可，未通过前不强行融入人设。")
    lines.append("")
    if not growth:
        lines.append("（暂无成长记录）")
        lines.append("")
    else:
        for g in growth:
            raw_status = str(g.get("status") or "active")
            enabled = bool(g.get("enabled", True))
            if raw_status == "pending":
                st = "[主人未审核通过，暂未生效]"
            elif raw_status == "archived":
                st = "[已归档]"
            else:
                st = "[生效]" if enabled else "[停用]"
            t = str(g.get("title") or "").strip()
            c = str(g.get("content") or "").strip()
            lines.append(f"- {st} **{t}**：{c}" if t else f"- {st} {c}")
        lines.append("")
    return "\n".join(lines)


def _render_diary_md(char_name: str, diaries: List[Dict[str, Any]]) -> str:
    lines = [
        f"# {char_name} · 宠物手账",
        "",
        "> 记录日常点滴、心情与主人批注；由桌宠手账面板与本项目共用。",
        "",
    ]
    if not diaries:
        lines.append("（还没有写过手账）")
        lines.append("")
        return "\n".join(lines)

    for d in diaries:
        dt = str(d.get("diary_date") or "").strip() or "未标注日期"
        title = str(d.get("title") or "").strip()
        mood = str(d.get("mood") or "").strip()
        body = str(d.get("content") or "").strip()
        user_note = str(d.get("user_note") or "").strip()
        heading = f"## {dt}" + (f" · {title}" if title else "") + (f"（心情：{mood}）" if mood else "")
        lines.append(heading)
        lines.append("")
        if body:
            lines.append(body)
            lines.append("")
        if user_note:
            lines.append(f"> 主人批注：{user_note}")
            lines.append("")
    return "\n".join(lines)


class WorkspaceMemorySync:
    """将公共/专属记忆、常驻任务、手账、印象同步到项目内 Markdown（公共文件走 NTFS 硬链接）。"""

    def __init__(self, memory_store: Any, persona_mgr: Any) -> None:
        self.memory_store = memory_store
        self.persona_mgr = persona_mgr
        self._lock = threading.Lock()
        self.last_sync_report: Dict[str, Any] = {}

    def _resolve_role_memory_dir(self, char: Dict[str, Any]) -> Path:
        proj_path = str(char.get("agy_project_path") or "").strip()
        if proj_path and Path(proj_path).exists():
            return Path(proj_path) / "memory"
        return MASTER_DIR / "roles" / str(char.get("id") or "default")

    def sync_all(self) -> Dict[str, Any]:
        with self._lock:
            MASTER_DIR.mkdir(parents=True, exist_ok=True)
            master_shared_mem = MASTER_DIR / "shared_memory.md"
            master_shared_tasks = MASTER_DIR / "shared_tasks.md"

            shared_mems = self.memory_store.list_memories(scope_filter="global")
            shared_tasks = self.memory_store.list_task_notes(scope="global", enabled_only=False)
            _write_inplace(
                master_shared_mem,
                _render_memories_md(
                    "公共核心记忆（全局共享）",
                    "唯一原件存于桌宠总管目录，通过系统级硬链接直通各角色 AGY 项目，所有角色共享。",
                    shared_mems,
                ),
            )
            _write_inplace(
                master_shared_tasks,
                _render_tasks_md(
                    "公共常驻任务（全局共享）",
                    "标记为 [开启] 的任务对所有角色生效；在桌宠面板切换开关会实时同步到此文件。",
                    shared_tasks,
                    todos=None,
                ),
            )

            role_reports: Dict[str, Any] = {}
            chars = self.persona_mgr.list_characters() if self.persona_mgr else []
            for ch in chars:
                cid = str(ch.get("id") or "").strip()
                if not cid:
                    continue
                cname = str(ch.get("name") or cid)
                mem_dir = self._resolve_role_memory_dir(ch)
                mem_dir.mkdir(parents=True, exist_ok=True)

                hl_mem = _ensure_hardlink(master_shared_mem, mem_dir / "shared_memory.md")
                hl_tasks = _ensure_hardlink(master_shared_tasks, mem_dir / "shared_tasks.md")

                # 角色专属记忆（兼容 character:<id> 与裸 <id> 两种 scope）
                role_mems = list(self.memory_store.list_memories(scope_filter=f"character:{cid}"))
                seen_mids = {m.get("id") for m in role_mems}
                for m in self.memory_store.list_memories(scope_filter=cid):
                    if m.get("id") not in seen_mids:
                        role_mems.append(m)
                _write_inplace(
                    mem_dir / "role_memory.md",
                    _render_memories_md(
                        f"{cname} · 角色专属记忆",
                        f"仅属于 {cname} 项目的专属记忆；由桌宠记忆总管与本项目共用。",
                        role_mems,
                    ),
                )

                # 角色专属常驻任务 + 待办约定（兼容 character:<id> 与裸 <id>）
                role_tasks = list(self.memory_store.list_task_notes(scope=f"character:{cid}", enabled_only=False))
                seen_tids = {t.get("id") for t in role_tasks}
                for t in self.memory_store.list_task_notes(scope=cid, enabled_only=False):
                    if t.get("id") not in seen_tids:
                        role_tasks.append(t)
                role_todos = self.memory_store.list_character_todos(cid)
                _write_inplace(
                    mem_dir / "tasks.md",
                    _render_tasks_md(
                        f"{cname} · 专属常驻任务与待办",
                        "标记为 [开启] 的常驻任务请在新对话及日常协作中持续跟进。",
                        role_tasks,
                        todos=role_todos,
                    ),
                )

                imp = self.memory_store.get_character_impression(cid)
                quirks = self.memory_store.list_character_quirks(cid)
                growth = self.memory_store.list_character_growth(cid)
                _write_inplace(
                    mem_dir / "persona_state.md",
                    _render_persona_state_md(cname, imp, quirks, growth),
                )

                diaries = self.memory_store.list_character_diaries(cid, limit=120)
                _write_inplace(
                    mem_dir / "diary.md",
                    _render_diary_md(cname, diaries),
                )

                role_reports[cid] = {
                    "name": cname,
                    "memory_dir": str(mem_dir),
                    "shared_memory_link": hl_mem,
                    "shared_tasks_link": hl_tasks,
                    "counts": {
                        "shared_memories": len(shared_mems),
                        "role_memories": len(role_mems),
                        "shared_tasks": len(shared_tasks),
                        "role_tasks": len(role_tasks),
                        "todos": len(role_todos),
                        "diaries": len(diaries),
                    },
                }

            report = {
                "ok": True,
                "synced_at": time.time(),
                "master_dir": str(MASTER_DIR),
                "roles": role_reports,
            }
            self.last_sync_report = report
            return report

    def get_active_enabled_tasks_summary(self, character_id: str) -> List[Dict[str, Any]]:
        """返回当前角色（含全局）所有已开启的常驻任务，用于新话题按需极简提示。"""
        try:
            return self.memory_store.get_active_task_notes_for_character(character_id) or []
        except Exception:
            return []
