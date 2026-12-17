"""
HajimiPet 全局防丢备份、确认修改保护与恢复默认模块
职责：
1. 初始基线快照（data/backups/defaults/）：首次发现内置角色（哈基米/哈基米）、本机 AGY 主 Agent 或技能时，自动留存一份不可覆盖的初始基线，供「恢复默认」使用。
2. 写入前自动备份（data/backups/history/）：每次修改或删除角色卡、AGY 主 Agent (.md) 或技能 (SKILL.md) 之前，强制自动保存一份带时间戳的备份（每项保留最近 20 个版本，零丢失）。
3. 一键回滚与恢复默认：恢复操作前同样先备份当前状态，确保任何操作都可逆。
4. 预留云端同步/备份扩展接口（后续阶段接入云盘/远端快照时复用同一快照清单格式）。
"""
from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKUPS_ROOT = PROJECT_ROOT / "data" / "backups"
DEFAULTS_DIR = BACKUPS_ROOT / "defaults"
HISTORY_DIR = BACKUPS_ROOT / "history"
MAX_HISTORY_PER_ITEM = 20


def _safe_key(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", (raw or "").strip()).strip("_") or "item"


class BackupManager:
    def __init__(self) -> None:
        DEFAULTS_DIR.mkdir(parents=True, exist_ok=True)
        HISTORY_DIR.mkdir(parents=True, exist_ok=True)

    def _default_path(self, category: str, item_id: str, ext: str) -> Path:
        d = DEFAULTS_DIR / _safe_key(category)
        d.mkdir(parents=True, exist_ok=True)
        return d / f"{_safe_key(item_id)}{ext}"

    def _history_dir(self, category: str, item_id: str) -> Path:
        d = HISTORY_DIR / _safe_key(category) / _safe_key(item_id)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def ensure_default_snapshot(self, category: str, item_id: str, source_path: Path) -> bool:
        """首次留存初始基线（若已存在则不覆盖，保证恢复默认永远可靠）"""
        if not source_path or not source_path.exists() or not source_path.is_file():
            return False
        ext = source_path.suffix or ".bak"
        dst = self._default_path(category, item_id, ext)
        if dst.exists():
            return False
        try:
            dst.write_text(source_path.read_text(encoding="utf-8", errors="replace"), encoding="utf-8")
            return True
        except Exception:
            return False

    def backup_file_before_change(
        self, category: str, item_id: str, source_path: Path, reason: str = "update"
    ) -> Optional[str]:
        """在覆写或删除前自动留存带时间戳的历史版本，并按上限轮转"""
        if not source_path or not source_path.exists() or not source_path.is_file():
            return None
        ext = source_path.suffix or ".bak"
        hdir = self._history_dir(category, item_id)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        safe_reason = _safe_key(reason)[:16]
        snap_name = f"{ts}_{safe_reason}{ext}"
        snap_path = hdir / snap_name
        try:
            content = source_path.read_text(encoding="utf-8", errors="replace")
            snap_path.write_text(content, encoding="utf-8")
            # 自动清理超出保留上限的旧备份
            snaps = sorted(hdir.glob(f"*{ext}"), key=lambda p: p.name, reverse=True)
            for old in snaps[MAX_HISTORY_PER_ITEM:]:
                try:
                    old.unlink()
                except OSError:
                    pass
            return snap_name
        except Exception:
            return None

    def list_backups(self, category: str, item_id: str, ext: str = ".json") -> Dict[str, Any]:
        default_file = self._default_path(category, item_id, ext)
        hdir = self._history_dir(category, item_id)
        items: List[Dict[str, Any]] = []
        if hdir.exists():
            snaps = sorted(hdir.glob(f"*{ext}"), key=lambda p: p.name, reverse=True)
            for p in snaps:
                stat = p.stat()
                parts = p.stem.split("_")
                label_time = p.stem
                if len(parts) >= 2 and len(parts[0]) == 8 and len(parts[1]) == 6:
                    label_time = (
                        f"{parts[0][:4]}-{parts[0][4:6]}-{parts[0][6:8]} "
                        f"{parts[1][:2]}:{parts[1][2:4]}:{parts[1][4:6]}"
                    )
                reason = parts[3] if len(parts) >= 4 else "save"
                items.append({
                    "id": p.name,
                    "time": label_time,
                    "reason": reason,
                    "size": stat.st_size,
                })
        return {
            "category": category,
            "item_id": item_id,
            "has_default": default_file.exists(),
            "history": items,
        }

    def read_default_content(self, category: str, item_id: str, ext: str = ".json") -> Optional[str]:
        default_file = self._default_path(category, item_id, ext)
        if not default_file.exists():
            return None
        return default_file.read_text(encoding="utf-8", errors="replace")

    def read_backup_content(self, category: str, item_id: str, backup_id: str) -> Optional[str]:
        safe_name = Path(backup_id or "").name
        if not safe_name or safe_name != backup_id:
            return None
        target = self._history_dir(category, item_id) / safe_name
        if not target.exists() or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")

    def set_default_from_content(self, category: str, item_id: str, ext: str, content: str) -> bool:
        dst = self._default_path(category, item_id, ext)
        dst.write_text(content, encoding="utf-8")
        return True

    def delete_backups(self, category: str, item_id: str, backup_ids: List[str]) -> int:
        hdir = self._history_dir(category, item_id)
        removed = 0
        for bid in backup_ids or []:
            safe_name = Path(bid or "").name
            if not safe_name or safe_name != bid:
                continue
            target = hdir / safe_name
            if target.exists() and target.is_file():
                try:
                    target.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
