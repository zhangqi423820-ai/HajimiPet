"""
独立陪伴活体长期记忆存储与本地向量检索模块（阶段三点六 · 彻底隔离 Hindsight 编程记忆）
核心能力：
1. 独立 SQLite 数据库：data/companion_memory.db，绝不读写任何 Hindsight 目录或接口。
2. 三层协作架构：
   - 核心工作记忆（memories）：全局共享基础画像 + 角色专属主观印象，支持来源标注（手动/自动/历史导入）与去重更新。
   - 待审核草稿区（memory_drafts）：当开启「入库前需我确认」时，新提炼的候选记忆先暂存此处待审核。
   - 轻量本地语义目录（archive_index）：严格白名单制（仅桌宠内对话 + 用户授权的 AGY 项目），不重复囤积原始长文，纯本地 0 云端 Token 建立语义索引供按需联想回溯。
3. 内置零依赖本地轻量向量化 + 混合检索（可选挂载本机 Ollama Embedding），按当前话题精准召回，不把全量记忆硬塞上下文烧 Token。
4. 集成 BackupManager：每次自动入库、批量导入或回滚前强制留存快照（近 20 版），100% 可逆防丢。
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

from backup_manager import BackupManager


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
MEMORY_DB_PATH = DATA_DIR / "companion_memory.db"
MEMORY_SETTINGS_PATH = DATA_DIR / "memory_settings.json"

VALID_CATEGORIES = ("偏好", "事实", "习惯", "约定", "印象", "其他")
DEFAULT_QUIRK_CATEGORIES = ("XP",)
VALID_SOURCES = ("manual", "auto", "history_import")

LOCAL_VEC_DIM = 192
_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+|[\u4e00-\u9fff]")

JOURNAL_FREQ_PRESETS: Dict[str, Dict[str, int]] = {
    "active": {
        "todo_trigger_turns": 3,
        "proactive_interval_min": 30,
        "diary_trigger_turns": 4,
        "growth_trigger_turns": 10,
    },
    "normal": {
        "todo_trigger_turns": 5,
        "proactive_interval_min": 60,
        "diary_trigger_turns": 6,
        "growth_trigger_turns": 15,
    },
    "quiet": {
        "todo_trigger_turns": 10,
        "proactive_interval_min": 120,
        "diary_trigger_turns": 10,
        "growth_trigger_turns": 25,
    },
}

DEFAULT_MEMORY_SETTINGS: Dict[str, Any] = {
    "auto_memory_enabled": False,        # 自动记忆总开关（默认关闭）
    "auto_memory_scope": "pet_only",     # pet_only | authorized_agy
    "authorized_project_ids": [],        # 严格白名单：用户明确勾选授权的 AGY 项目 ID
    "require_approval": False,           # 入库前需我确认（默认关闭 = 静默直存 + 自动留备份）
    "auto_trigger_turns": 3,             # 每攒几轮触发一次后台主观整理（省 Token 且有呼吸感）
    "extractor_engine": "agy_lite",      # agy_lite（云端 AGY） | ollama（本机）
    "agy_model": "auto",                 # 云端 AGY 提炼模型：auto（跟随 AGY）或真实 AGY 模型 ID
    "ollama_base_url": "http://127.0.0.1:11434",
    "ollama_model": "qwen2.5:3b",
    "ollama_embed_model": "",            # 可选：填写本机 Ollama 向量模型名（如 nomic-embed-text），留空用内置零依赖本地向量
    "micro_feedback": True,              # 静默直存时在气泡角落轻提示“悄悄记下了一件小事”
    "impression_dynamic_enabled": True,  # 允许角色在聊天中动态演化「她眼中的我」与「角色记下的我的癖好」
    "impression_require_approval": True, # 「她眼中的我」与「角色记下的我的癖好」写入/修改前默认需用户审核
    "quirk_categories": list(DEFAULT_QUIRK_CATEGORIES),  # 癖好分类标签（支持用户自定义扩充，AI 会实时读取）
    # ---- 她的手账（角色待办 / 角色日记 / 角色成长） ----
    "journal_enabled": True,             # 她的手账总开关（关闭后暂停一切后台待办/日记/成长生成与冒泡）
    "journal_badge_in_dnd": True,        # 勿扰开启时：不弹气泡，但安静保留未读小徽章（关闭则连徽章也静音隐藏）
    "journal_last_read_diary_ts": 0.0,   # 最近一次查看日记的时间戳（用于前端新日记未读提醒）
    "journal_freq_preset": "normal",     # active（黏人高频）| normal（日常均衡）| quiet（佛系低频）| custom（自定义）
    "todo_enabled": True,                # 角色待办总开关
    "todo_require_approval": False,      # 角色待办写入是否需审批（默认关）
    "todo_trigger_turns": 5,             # 每聊几轮整理一次角色待办
    "proactive_enabled": True,           # 允许角色按待办主动冒泡搭话
    "proactive_dnd": False,              # 一键勿扰（打开后绝不主动冒泡）
    "proactive_interval_min": 60,        # 主动冒泡最短间隔（分钟）
    "diary_enabled": True,               # 角色日记总开关（免审批）
    "diary_trigger_turns": 6,            # 当天累计聊几轮自动写/追加今日日记
    "growth_enabled": True,              # 角色成长总开关
    "growth_require_approval": True,     # 角色成长默认开审批
    "growth_trigger_turns": 15,          # 每积累几轮反思一次成长方向
}


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def _extract_features(text: str) -> List[str]:
    """提取中英文混合词元 + 中文二元/三元组，兼顾精确关键词与中文语义重叠"""
    norm = _normalize_text(text)
    if not norm:
        return []
    feats: List[str] = []
    # 英文/数字词 + 单个汉字
    tokens = _TOKEN_RE.findall(norm)
    for tok in tokens:
        if len(tok) > 1:
            feats.append(f"w:{tok}")
        else:
            feats.append(f"c:{tok}")
    # 连续中文串的 2-gram 与 3-gram（核心中文语义特征）
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", norm):
        n = len(run)
        for i in range(n - 1):
            feats.append(f"b:{run[i:i+2]}")
        for i in range(n - 2):
            feats.append(f"t:{run[i:i+3]}")
    return feats


def _compute_local_vector(text: str, dim: int = LOCAL_VEC_DIM) -> List[float]:
    """零依赖、纯本地毫秒级语义哈希向量（L2 归一化），0 云端 Token"""
    feats = _extract_features(text)
    if not feats:
        return []
    vec = [0.0] * dim
    for feat in feats:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest[:4], "little")
        idx = h % dim
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        # 2-gram 和英文词权重大于单字，提升区分度
        weight = 1.6 if feat.startswith(("b:", "w:")) else (1.3 if feat.startswith("t:") else 0.7)
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-9:
        return []
    return [round(v / norm, 4) for v in vec]


def _try_ollama_embedding(text: str, base_url: str, model: str, timeout: float = 4.0) -> Optional[List[float]]:
    if not text or not base_url or not model:
        return None
    base = base_url.rstrip("/")
    payload = json.dumps({"model": model, "prompt": text[:1500]}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/api/embeddings",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            emb = data.get("embedding")
            if isinstance(emb, list) and len(emb) >= 16:
                norm = math.sqrt(sum(float(x) * float(x) for x in emb))
                if norm > 1e-9:
                    return [round(float(x) / norm, 5) for x in emb]
    except Exception:
        return None
    return None


def _cosine_sim(v1: Sequence[float], v2: Sequence[float]) -> float:
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    return float(sum(a * b for a, b in zip(v1, v2)))


def _keyword_overlap(query: str, target: str) -> float:
    q_feats = _extract_features(query)
    t_feats = _extract_features(target)
    q_bi = set(f for f in q_feats if f.startswith(("b:", "w:")))
    t_bi = set(f for f in t_feats if f.startswith(("b:", "w:")))
    q_c = set(f for f in q_feats if f.startswith("c:"))
    t_c = set(f for f in t_feats if f.startswith("c:"))
    char_cov = (len(q_c & t_c) / max(1.0, len(q_c))) if (q_c and t_c) else 0.0
    if q_bi and t_bi:
        inter = len(q_bi & t_bi)
        if inter > 0:
            # 命中 1 个核心词/中文二元组即给强信号，并叠加单字覆盖率区分精准度
            bi_score = min(1.0, 0.38 + 0.22 * (inter - 1))
            return min(1.0, 0.75 * bi_score + 0.25 * char_cov)
    return 0.35 * char_cov


class MemoryStore:
    def __init__(self, db_path: Optional[Path] = None, backup_mgr: Optional[BackupManager] = None) -> None:
        self.db_path = db_path or MEMORY_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.backup_mgr = backup_mgr or BackupManager()
        self._settings_cache: Optional[Dict[str, Any]] = None
        self._db_lock = threading.RLock()
        self._init_db()

    @contextlib.contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._db_lock:
            conn = sqlite3.connect(str(self.db_path), timeout=20.0)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout=15000")
                yield conn
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                try:
                    conn.close()
                except Exception:
                    pass

    def _init_db(self) -> None:
        with self._connect() as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            except Exception:
                pass
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '事实',
                    scope TEXT NOT NULL DEFAULT 'global',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    source TEXT NOT NULL DEFAULT 'manual',
                    source_conv_id TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    embedding_json TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            # 兼容旧库平滑迁移字段
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(memories)").fetchall()}
            migrations = [
                ("source", "TEXT NOT NULL DEFAULT 'manual'"),
                ("source_conv_id", "TEXT NOT NULL DEFAULT ''"),
                ("reason", "TEXT NOT NULL DEFAULT ''"),
                ("embedding_json", "TEXT NOT NULL DEFAULT ''"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE memories ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_drafts (
                    id TEXT PRIMARY KEY,
                    content TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '印象',
                    scope TEXT NOT NULL DEFAULT 'global',
                    source TEXT NOT NULL DEFAULT 'auto',
                    source_conv_id TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    conflict_target_id TEXT NOT NULL DEFAULT '',
                    conflict_old_content TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS archive_index (
                    id TEXT PRIMARY KEY,
                    conv_id TEXT NOT NULL,
                    project_id TEXT NOT NULL DEFAULT '',
                    project_name TEXT NOT NULL DEFAULT '',
                    turn_index INTEGER NOT NULL DEFAULT 0,
                    role TEXT NOT NULL DEFAULT 'user',
                    snippet TEXT NOT NULL,
                    embedding_json TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    indexed_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS character_impressions (
                    character_id TEXT PRIMARY KEY,
                    summary TEXT NOT NULL DEFAULT '',
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    relationship_tone TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS character_quirks (
                    id TEXT PRIMARY KEY,
                    character_id TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT '小怪癖',
                    content TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'manual',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            q_cols = {r["name"] for r in conn.execute("PRAGMA table_info(character_quirks)").fetchall()}
            if "category" not in q_cols:
                conn.execute("ALTER TABLE character_quirks ADD COLUMN category TEXT NOT NULL DEFAULT '小怪癖'")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS impression_drafts (
                    id TEXT PRIMARY KEY,
                    character_id TEXT NOT NULL,
                    draft_type TEXT NOT NULL DEFAULT 'impression',
                    target_id TEXT NOT NULL DEFAULT '',
                    old_content TEXT NOT NULL DEFAULT '',
                    new_summary TEXT NOT NULL DEFAULT '',
                    new_tone TEXT NOT NULL DEFAULT '',
                    new_tags_json TEXT NOT NULL DEFAULT '[]',
                    new_quirk TEXT NOT NULL DEFAULT '',
                    new_quirk_category TEXT NOT NULL DEFAULT '小怪癖',
                    reason TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                )
                """
            )
            d_cols = {r["name"] for r in conn.execute("PRAGMA table_info(impression_drafts)").fetchall()}
            if "new_quirk_category" not in d_cols:
                conn.execute("ALTER TABLE impression_drafts ADD COLUMN new_quirk_category TEXT NOT NULL DEFAULT '小怪癖'")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_notes (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT 'global',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS character_todos (
                    id TEXT PRIMARY KEY,
                    character_id TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    note TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'auto',
                    approved INTEGER NOT NULL DEFAULT 1,
                    last_mentioned_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS character_diaries (
                    id TEXT PRIMARY KEY,
                    character_id TEXT NOT NULL,
                    diary_date TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    mood TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    user_note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    UNIQUE(character_id, diary_date)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS character_growth (
                    id TEXT PRIMARY KEY,
                    character_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_scope ON memories(scope)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_quirks_char ON character_quirks(character_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_imp_drafts_char ON impression_drafts(character_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_notes_enabled ON task_notes(enabled, scope)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_char_todos_char ON character_todos(character_id, status, approved)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_char_diaries_char ON character_diaries(character_id, diary_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_char_growth_char ON character_growth(character_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archive_conv ON archive_index(conv_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_archive_proj ON archive_index(project_id)")
            conn.commit()

    # -------------------- 设置管理（默认全部关闭） --------------------

    def get_settings(self) -> Dict[str, Any]:
        if self._settings_cache is not None:
            return dict(self._settings_cache)
        merged = dict(DEFAULT_MEMORY_SETTINGS)
        if MEMORY_SETTINGS_PATH.exists():
            try:
                raw = json.loads(MEMORY_SETTINGS_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k in DEFAULT_MEMORY_SETTINGS:
                        if k in raw:
                            merged[k] = raw[k]
            except Exception:
                pass
        # 类型兜底
        merged["auto_memory_enabled"] = bool(merged.get("auto_memory_enabled", False))
        merged["require_approval"] = bool(merged.get("require_approval", False))
        merged["micro_feedback"] = bool(merged.get("micro_feedback", True))
        if merged.get("auto_memory_scope") not in ("pet_only", "authorized_agy"):
            merged["auto_memory_scope"] = "pet_only"
        if merged.get("extractor_engine") not in ("agy_lite", "ollama"):
            merged["extractor_engine"] = "agy_lite"
        try:
            merged["auto_trigger_turns"] = max(1, min(10, int(merged.get("auto_trigger_turns", 3))))
        except Exception:
            merged["auto_trigger_turns"] = 3
        if not isinstance(merged.get("authorized_project_ids"), list):
            merged["authorized_project_ids"] = []
        self._settings_cache = merged
        return dict(merged)

    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        cur = self.get_settings()
        for k, v in (patch or {}).items():
            if k in DEFAULT_MEMORY_SETTINGS and v is not None:
                cur[k] = v
        # 规范化
        cur["auto_memory_enabled"] = bool(cur["auto_memory_enabled"])
        cur["require_approval"] = bool(cur["require_approval"])
        cur["micro_feedback"] = bool(cur["micro_feedback"])
        if cur["auto_memory_scope"] not in ("pet_only", "authorized_agy"):
            cur["auto_memory_scope"] = "pet_only"
        if cur["extractor_engine"] not in ("agy_lite", "ollama"):
            cur["extractor_engine"] = "agy_lite"
        try:
            cur["auto_trigger_turns"] = max(1, min(10, int(cur["auto_trigger_turns"])))
        except Exception:
            cur["auto_trigger_turns"] = 3
        if isinstance(cur["authorized_project_ids"], list):
            cur["authorized_project_ids"] = [str(x).strip() for x in cur["authorized_project_ids"] if str(x).strip()]
        else:
            cur["authorized_project_ids"] = []
        # 手账档位与参数规范化
        preset = str(cur.get("journal_freq_preset") or "normal").strip()
        if preset not in ("active", "normal", "quiet", "custom"):
            preset = "normal"
        cur["journal_freq_preset"] = preset
        if preset in JOURNAL_FREQ_PRESETS and "journal_freq_preset" in (patch or {}):
            for pk, pv in JOURNAL_FREQ_PRESETS[preset].items():
                cur[pk] = pv
        cur["journal_enabled"] = bool(cur.get("journal_enabled", True))
        cur["journal_badge_in_dnd"] = bool(cur.get("journal_badge_in_dnd", True))
        try:
            cur["journal_last_read_diary_ts"] = max(0.0, float(cur.get("journal_last_read_diary_ts", 0.0)))
        except Exception:
            cur["journal_last_read_diary_ts"] = 0.0
        cur["todo_enabled"] = bool(cur.get("todo_enabled", True))
        cur["todo_require_approval"] = bool(cur.get("todo_require_approval", False))
        cur["proactive_enabled"] = bool(cur.get("proactive_enabled", True))
        cur["proactive_dnd"] = bool(cur.get("proactive_dnd", False))
        cur["diary_enabled"] = bool(cur.get("diary_enabled", True))
        cur["growth_enabled"] = bool(cur.get("growth_enabled", True))
        cur["growth_require_approval"] = bool(cur.get("growth_require_approval", True))
        try:
            cur["todo_trigger_turns"] = max(1, min(30, int(cur.get("todo_trigger_turns", 5))))
        except Exception:
            cur["todo_trigger_turns"] = 5
        try:
            cur["proactive_interval_min"] = max(10, min(480, int(cur.get("proactive_interval_min", 60))))
        except Exception:
            cur["proactive_interval_min"] = 60
        try:
            cur["diary_trigger_turns"] = max(2, min(40, int(cur.get("diary_trigger_turns", 6))))
        except Exception:
            cur["diary_trigger_turns"] = 6
        try:
            cur["growth_trigger_turns"] = max(3, min(60, int(cur.get("growth_trigger_turns", 15))))
        except Exception:
            cur["growth_trigger_turns"] = 15
        cur["ollama_base_url"] = str(cur.get("ollama_base_url") or "http://127.0.0.1:11434").strip()
        cur["ollama_model"] = str(cur.get("ollama_model") or "qwen2.5:3b").strip()
        cur["ollama_embed_model"] = str(cur.get("ollama_embed_model") or "").strip()

        MEMORY_SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        MEMORY_SETTINGS_PATH.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        self._settings_cache = cur
        return dict(cur)

    # -------------------- 本地向量计算 --------------------

    def _embed_text(self, text: str) -> List[float]:
        cfg = self.get_settings()
        embed_model = cfg.get("ollama_embed_model") or ""
        if embed_model:
            vec = _try_ollama_embedding(text, cfg.get("ollama_base_url") or "", embed_model)
            if vec:
                return vec
        return _compute_local_vector(text)

    def _parse_vec(self, raw_json: str, fallback_text: str) -> List[float]:
        if raw_json:
            try:
                v = json.loads(raw_json)
                if isinstance(v, list) and v:
                    return v
            except Exception:
                pass
        return _compute_local_vector(fallback_text)

    # -------------------- 自动快照备份与一键回滚 --------------------

    def create_snapshot(self, reason: str = "auto") -> Optional[str]:
        """将当前全部记忆与草稿导出为快照，交给 BackupManager 按 20 版滚动留存"""
        try:
            snap_payload = {
                "version": 2,
                "saved_at": time.time(),
                "reason": reason,
                "memories": self.list_memories("all"),
                "drafts": self.list_drafts(),
            }
            tmp_path = DATA_DIR / ".tmp_memory_snapshot.json"
            tmp_path.write_text(json.dumps(snap_payload, ensure_ascii=False, indent=2), encoding="utf-8")
            snap_name = self.backup_mgr.backup_file_before_change(
                category="companion_memory",
                item_id="main",
                source_path=tmp_path,
                reason=reason,
            )
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            return snap_name
        except Exception:
            return None

    def list_snapshots(self) -> Dict[str, Any]:
        return self.backup_mgr.list_backups("companion_memory", "main", ext=".json")

    def restore_snapshot(self, backup_id: str) -> Dict[str, Any]:
        raw = self.backup_mgr.read_backup_content("companion_memory", "main", backup_id)
        if not raw:
            return {"ok": False, "error": "未找到对应的记忆快照"}
        try:
            data = json.loads(raw)
            mems = data.get("memories") or []
            drafts = data.get("drafts") or []
        except Exception as exc:
            return {"ok": False, "error": f"快照解析失败：{exc}"}

        # 恢复前先备份当前状态，保证 100% 可逆
        self.create_snapshot(reason="before_restore")
        now = time.time()
        with self._connect() as conn:
            conn.execute("DELETE FROM memories")
            conn.execute("DELETE FROM memory_drafts")
            for m in mems:
                content = (m.get("content") or "").strip()
                if not content:
                    continue
                vec = _compute_local_vector(content)
                conn.execute(
                    """
                    INSERT INTO memories (id, content, category, scope, pinned, source, source_conv_id, reason, embedding_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        m.get("id") or f"mem_{uuid.uuid4().hex[:12]}",
                        content,
                        m.get("category") if m.get("category") in VALID_CATEGORIES else "其他",
                        m.get("scope") or "global",
                        1 if m.get("pinned") else 0,
                        m.get("source") if m.get("source") in VALID_SOURCES else "manual",
                        m.get("source_conv_id") or "",
                        m.get("reason") or "",
                        json.dumps(vec),
                        float(m.get("created_at") or now),
                        float(m.get("updated_at") or now),
                    ),
                )
            for d in drafts:
                content = (d.get("content") or "").strip()
                if not content:
                    continue
                conn.execute(
                    """
                    INSERT INTO memory_drafts (id, content, category, scope, source, source_conv_id, reason, conflict_target_id, conflict_old_content, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        d.get("id") or f"drf_{uuid.uuid4().hex[:12]}",
                        content,
                        d.get("category") if d.get("category") in VALID_CATEGORIES else "印象",
                        d.get("scope") or "global",
                        d.get("source") if d.get("source") in VALID_SOURCES else "auto",
                        d.get("source_conv_id") or "",
                        d.get("reason") or "",
                        d.get("conflict_target_id") or "",
                        d.get("conflict_old_content") or "",
                        float(d.get("created_at") or now),
                    ),
                )
            conn.commit()
        return {"ok": True, "restored_memories": len(mems), "restored_drafts": len(drafts)}

    # -------------------- 正式记忆 CRUD --------------------

    def _row_to_memory(self, r: sqlite3.Row) -> Dict[str, Any]:
        return {
            "id": r["id"],
            "content": r["content"],
            "category": r["category"],
            "scope": r["scope"],
            "pinned": bool(r["pinned"]),
            "source": r["source"] or "manual",
            "source_conv_id": r["source_conv_id"] or "",
            "reason": r["reason"] or "",
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        }

    def list_memories(self, scope_filter: Optional[str] = None, source_filter: Optional[str] = None) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if scope_filter and scope_filter != "all":
            clauses.append("scope = ?")
            params.append(scope_filter)
        if source_filter and source_filter != "all":
            clauses.append("source = ?")
            params.append(source_filter)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, content, category, scope, pinned, source, source_conv_id, reason, created_at, updated_at
                FROM memories
                {where_sql}
                ORDER BY pinned DESC, updated_at DESC
                """,
                params,
            ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def find_similar_memory(self, content: str, scope: str, threshold: float = 0.78) -> Optional[Dict[str, Any]]:
        """基于本地语义向量 + 关键词重叠查找高相似旧记忆，用于自动去重与合并"""
        clean = (content or "").strip()
        if not clean:
            return None
        q_vec = self._embed_text(clean)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, content, category, scope, pinned, source, source_conv_id, reason, embedding_json, created_at, updated_at
                FROM memories
                WHERE scope = ?
                """,
                (scope,),
            ).fetchall()
        best_row = None
        best_score = 0.0
        norm_new = _normalize_text(clean)
        for r in rows:
            if _normalize_text(r["content"]) == norm_new:
                return self._row_to_memory(r)
            t_vec = self._parse_vec(r["embedding_json"], r["content"])
            sim = _cosine_sim(q_vec, t_vec) if len(q_vec) == len(t_vec) else _cosine_sim(_compute_local_vector(clean), _compute_local_vector(r["content"]))
            kw = _keyword_overlap(clean, r["content"])
            score = 0.65 * sim + 0.35 * kw
            if score > best_score:
                best_score = score
                best_row = r
        if best_row is not None and best_score >= threshold:
            return self._row_to_memory(best_row)
        return None

    def add_memory(
        self,
        content: str,
        category: str = "事实",
        scope: str = "global",
        pinned: bool = False,
        source: str = "manual",
        source_conv_id: str = "",
        reason: str = "",
    ) -> Dict[str, Any]:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("记忆内容不能为空")
        cat = category if category in VALID_CATEGORIES else "其他"
        src = source if source in VALID_SOURCES else "manual"
        sc = (scope or "global").strip()
        if sc != "global" and not sc.startswith("character:"):
            sc = f"character:{sc}"
        now = time.time()
        mid = f"mem_{uuid.uuid4().hex[:12]}"
        vec = self._embed_text(clean)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memories (id, content, category, scope, pinned, source, source_conv_id, reason, embedding_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (mid, clean, cat, sc, 1 if pinned else 0, src, source_conv_id or "", reason or "", json.dumps(vec), now, now),
            )
            conn.commit()
        return {
            "id": mid,
            "content": clean,
            "category": cat,
            "scope": sc,
            "pinned": bool(pinned),
            "source": src,
            "source_conv_id": source_conv_id or "",
            "reason": reason or "",
            "created_at": now,
            "updated_at": now,
        }

    def update_memory(
        self,
        mem_id: str,
        content: Optional[str] = None,
        category: Optional[str] = None,
        scope: Optional[str] = None,
        pinned: Optional[bool] = None,
        reason: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        precomputed_emb: Optional[str] = None
        if content is not None:
            clean_in = content.strip()
            if not clean_in:
                raise ValueError("记忆内容不能为空")
            # 先在锁外完成向量计算，避免持锁期间阻塞并发 SQLite 写入
            precomputed_emb = json.dumps(self._embed_text(clean_in))
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, content, category, scope, pinned, source, source_conv_id, reason, embedding_json, created_at, updated_at FROM memories WHERE id = ?",
                (mem_id,),
            ).fetchone()
            if not row:
                return None
            new_content = (content if content is not None else row["content"]).strip()
            if not new_content:
                raise ValueError("记忆内容不能为空")
            new_cat = category if (category in VALID_CATEGORIES) else row["category"]
            new_scope = row["scope"]
            if scope is not None:
                sc = scope.strip()
                new_scope = "global" if sc == "global" else (sc if sc.startswith("character:") else f"character:{sc}")
            new_pinned = (1 if pinned else 0) if pinned is not None else row["pinned"]
            new_reason = reason if reason is not None else (row["reason"] or "")
            new_emb = precomputed_emb if precomputed_emb is not None else (row["embedding_json"] or "")
            now = time.time()
            conn.execute(
                """
                UPDATE memories
                SET content = ?, category = ?, scope = ?, pinned = ?, reason = ?, embedding_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_content, new_cat, new_scope, new_pinned, new_reason, new_emb, now, mem_id),
            )
            conn.commit()
        return {
            "id": mem_id,
            "content": new_content,
            "category": new_cat,
            "scope": new_scope,
            "pinned": bool(new_pinned),
            "source": row["source"] or "manual",
            "source_conv_id": row["source_conv_id"] or "",
            "reason": new_reason,
            "created_at": row["created_at"],
            "updated_at": now,
        }

    def delete_memory(self, mem_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?", (mem_id,))
            conn.commit()
            return cur.rowcount > 0

    def batch_delete_memories(self, mem_ids: List[str]) -> int:
        clean_ids = [str(x).strip() for x in (mem_ids or []) if str(x).strip()]
        if not clean_ids:
            return 0
        self.create_snapshot(reason="batch_delete")
        placeholders = ",".join("?" for _ in clean_ids)
        with self._connect() as conn:
            cur = conn.execute(f"DELETE FROM memories WHERE id IN ({placeholders})", clean_ids)
            conn.commit()
            return cur.rowcount

    # -------------------- 待审核草稿区 CRUD --------------------

    def list_drafts(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, content, category, scope, source, source_conv_id, reason, conflict_target_id, conflict_old_content, created_at
                FROM memory_drafts
                ORDER BY created_at DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def add_draft(
        self,
        content: str,
        category: str = "印象",
        scope: str = "global",
        source: str = "auto",
        source_conv_id: str = "",
        reason: str = "",
        conflict_target_id: str = "",
        conflict_old_content: str = "",
    ) -> Dict[str, Any]:
        clean = (content or "").strip()
        if not clean:
            raise ValueError("草稿内容不能为空")
        cat = category if category in VALID_CATEGORIES else "印象"
        src = source if source in VALID_SOURCES else "auto"
        sc = (scope or "global").strip()
        if sc != "global" and not sc.startswith("character:"):
            sc = f"character:{sc}"
        # 防止草稿区自己重复堆积相同内容
        norm_new = _normalize_text(clean)
        for existing in self.list_drafts():
            if existing["scope"] == sc and _normalize_text(existing["content"]) == norm_new:
                return existing
        now = time.time()
        did = f"drf_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO memory_drafts (id, content, category, scope, source, source_conv_id, reason, conflict_target_id, conflict_old_content, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (did, clean, cat, sc, src, source_conv_id or "", reason or "", conflict_target_id or "", conflict_old_content or "", now),
            )
            conn.commit()
        return {
            "id": did,
            "content": clean,
            "category": cat,
            "scope": sc,
            "source": src,
            "source_conv_id": source_conv_id or "",
            "reason": reason or "",
            "conflict_target_id": conflict_target_id or "",
            "conflict_old_content": conflict_old_content or "",
            "created_at": now,
        }

    def approve_draft(self, draft_id: str, edits: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM memory_drafts WHERE id = ?", (draft_id,)).fetchone()
        if not row:
            return {"ok": False, "error": "未找到该草稿"}
        edits = edits or {}
        content = (edits.get("content") if edits.get("content") is not None else row["content"]).strip()
        category = edits.get("category") or row["category"]
        scope = edits.get("scope") or row["scope"]
        target_id = row["conflict_target_id"] or ""
        self.create_snapshot(reason="approve_draft")
        if target_id:
            updated = self.update_memory(target_id, content=content, category=category, scope=scope, reason=row["reason"] or "")
            if updated:
                self.reject_draft(draft_id)
                return {"ok": True, "action": "updated", "memory": updated}
        saved = self.add_memory(
            content=content,
            category=category,
            scope=scope,
            source=row["source"] or "auto",
            source_conv_id=row["source_conv_id"] or "",
            reason=row["reason"] or "",
        )
        self.reject_draft(draft_id)
        return {"ok": True, "action": "added", "memory": saved}

    def reject_draft(self, draft_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memory_drafts WHERE id = ?", (draft_id,))
            conn.commit()
            return cur.rowcount > 0

    def approve_all_drafts(self) -> Dict[str, Any]:
        drafts = self.list_drafts()
        if not drafts:
            return {"ok": True, "count": 0}
        self.create_snapshot(reason="approve_all")
        count = 0
        for d in drafts:
            target_id = d.get("conflict_target_id") or ""
            done = False
            if target_id:
                updated = self.update_memory(
                    target_id,
                    content=d["content"],
                    category=d["category"],
                    scope=d["scope"],
                    reason=d.get("reason") or "",
                )
                done = updated is not None
            if not done:
                self.add_memory(
                    content=d["content"],
                    category=d["category"],
                    scope=d["scope"],
                    source=d.get("source") or "auto",
                    source_conv_id=d.get("source_conv_id") or "",
                    reason=d.get("reason") or "",
                )
            self.reject_draft(d["id"])
            count += 1
        return {"ok": True, "count": count}

    def clear_drafts(self) -> int:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM memory_drafts")
            conn.commit()
            return cur.rowcount

    # -------------------- 严格白名单本地语义目录（0 云端 Token） --------------------

    def index_conversation_turns(
        self,
        conv_id: str,
        project_id: str,
        project_name: str,
        messages: List[Dict[str, Any]],
    ) -> int:
        """为已授权对话建轻量本地语义检索目录（只存短摘录和向量，不重复囤积完整日志）"""
        if not conv_id or not messages:
            return 0
        now = time.time()
        inserted = 0
        with self._connect() as conn:
            conn.execute("DELETE FROM archive_index WHERE conv_id = ?", (conv_id,))
            # 将相邻的 user + assistant 合并为一条紧凑语义片段，搜索更准、条目更少
            turn_idx = 0
            i = 0
            while i < len(messages):
                m = messages[i]
                role = m.get("role") or "user"
                text = (m.get("text") or "").strip()
                if not text or text == "（戳了桌宠一下）":
                    i += 1
                    continue
                snippet = f"用户：{text[:180]}" if role == "user" else f"回复：{text[:180]}"
                if role == "user" and i + 1 < len(messages) and messages[i + 1].get("role") == "assistant":
                    reply = (messages[i + 1].get("text") or "").strip()
                    if reply:
                        snippet = f"用户：{text[:140]}｜回复：{reply[:140]}"
                    i += 2
                else:
                    i += 1
                if len(snippet) < 12:
                    continue
                vec = self._embed_text(snippet)
                aid = f"idx_{conv_id[:10]}_{turn_idx}"
                conn.execute(
                    """
                    INSERT OR REPLACE INTO archive_index
                    (id, conv_id, project_id, project_name, turn_index, role, snippet, embedding_json, created_at, indexed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (aid, conv_id, project_id or "", project_name or "", turn_idx, role, snippet, json.dumps(vec), now, now),
                )
                turn_idx += 1
                inserted += 1
            conn.commit()
        return inserted

    def get_index_stats(self) -> Dict[str, int]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS turns, COUNT(DISTINCT conv_id) AS convs FROM archive_index"
            ).fetchone()
        return {"indexed_turns": int(row["turns"] or 0), "indexed_convs": int(row["convs"] or 0)}

    def search_archive(
        self,
        query_text: str,
        limit: int = 3,
        allowed_project_ids: Optional[Sequence[str]] = None,
        exclude_conv_id: str = "",
        min_score: float = 0.24,
    ) -> List[Dict[str, Any]]:
        clean = (query_text or "").strip()
        if len(clean) < 3:
            return []
        q_vec = self._embed_text(clean)
        q_local = _compute_local_vector(clean)
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, conv_id, project_id, project_name, turn_index, snippet, embedding_json
                FROM archive_index
                ORDER BY indexed_at DESC
                LIMIT 1200
                """
            ).fetchall()
        allowed_set = set(allowed_project_ids) if allowed_project_ids is not None else None
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for r in rows:
            if exclude_conv_id and r["conv_id"] == exclude_conv_id:
                continue
            pid = r["project_id"] or ""
            # 严格白名单过滤：桌宠专属项目（空或 __pet__）放行，其余必须在白名单内
            if allowed_set is not None and pid and pid != "__pet__" and pid not in allowed_set:
                continue
            t_vec = self._parse_vec(r["embedding_json"], r["snippet"])
            sim = max(0.0, _cosine_sim(q_vec, t_vec) if len(q_vec) == len(t_vec) else _cosine_sim(q_local, _compute_local_vector(r["snippet"])))
            kw = _keyword_overlap(clean, r["snippet"])
            score = 0.55 * sim + 0.45 * kw
            if score >= min_score:
                scored.append((score, {
                    "conv_id": r["conv_id"],
                    "project_name": r["project_name"] or "过往对话",
                    "snippet": r["snippet"],
                    "score": round(score, 3),
                }))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:limit]]

    # -------------------- 核心工作记忆 + 按话题混合召回 --------------------

    def get_relevant_memories(
        self,
        character_id: str,
        query_text: str = "",
        core_limit: int = 12,
        recall_limit: int = 6,
        min_recall_score: float = 0.16,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """返回 (核心常驻记忆, 本轮按话题联想召回的记忆)，兼顾活人感与省 Token"""
        char_scope = f"character:{character_id}"
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, content, category, scope, pinned, source, reason, embedding_json, updated_at
                FROM memories
                WHERE scope = 'global' OR scope = ?
                ORDER BY pinned DESC, updated_at DESC
                """,
                (char_scope,),
            ).fetchall()
        if not rows:
            return [], []

        all_items = [dict(r) for r in rows]
        # 1. 核心工作区：全部置顶 + 最近更新的若干条，直接常驻脑海
        pinned_items = [it for it in all_items if it["pinned"]]
        non_pinned = [it for it in all_items if not it["pinned"]]
        core_items = pinned_items[:core_limit]
        rem_slots = max(0, core_limit - len(core_items))
        core_items.extend(non_pinned[:rem_slots])
        core_ids = {it["id"] for it in core_items}

        # 2. 联想召回区：从剩余记忆中按本地向量 + 关键词混合挑出与当前话题最相关的
        rest = [it for it in all_items if it["id"] not in core_ids]
        recalled: List[Dict[str, Any]] = []
        clean_q = (query_text or "").strip()
        if rest and len(clean_q) >= 2:
            q_vec = self._embed_text(clean_q)
            q_local = _compute_local_vector(clean_q)
            scored: List[Tuple[float, Dict[str, Any]]] = []
            for it in rest:
                t_vec = self._parse_vec(it.get("embedding_json") or "", it["content"])
                sim = _cosine_sim(q_vec, t_vec) if len(q_vec) == len(t_vec) else _cosine_sim(q_local, _compute_local_vector(it["content"]))
                kw = _keyword_overlap(clean_q, it["content"])
                score = 0.65 * sim + 0.35 * kw
                if score >= min_recall_score:
                    scored.append((score, it))
            scored.sort(key=lambda x: x[0], reverse=True)
            recalled = [it for _, it in scored[:recall_limit]]
        return core_items, recalled

    # -------------------- 角色眼中的我（角色主观印象画像） --------------------

    def get_character_impression(self, character_id: str) -> Dict[str, Any]:
        cid = (character_id or "").strip()
        if not cid:
            return {"character_id": "", "summary": "", "tags": [], "relationship_tone": "", "updated_at": 0.0}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT character_id, summary, tags_json, relationship_tone, updated_at FROM character_impressions WHERE character_id = ?",
                (cid,),
            ).fetchone()
        if not row:
            return {"character_id": cid, "summary": "", "tags": [], "relationship_tone": "", "updated_at": 0.0}
        try:
            tags = json.loads(row["tags_json"] or "[]")
            if not isinstance(tags, list):
                tags = []
        except Exception:
            tags = []
        return {
            "character_id": row["character_id"],
            "summary": row["summary"] or "",
            "tags": [str(t).strip() for t in tags if str(t).strip()][:8],
            "relationship_tone": row["relationship_tone"] or "",
            "updated_at": float(row["updated_at"] or 0.0),
        }

    def list_character_impressions(self) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT character_id, summary, tags_json, relationship_tone, updated_at FROM character_impressions"
            ).fetchall()
        for row in rows:
            try:
                tags = json.loads(row["tags_json"] or "[]")
                if not isinstance(tags, list):
                    tags = []
            except Exception:
                tags = []
            result[row["character_id"]] = {
                "character_id": row["character_id"],
                "summary": row["summary"] or "",
                "tags": [str(t).strip() for t in tags if str(t).strip()][:8],
                "relationship_tone": row["relationship_tone"] or "",
                "updated_at": float(row["updated_at"] or 0.0),
            }
        return result

    def save_character_impression(
        self,
        character_id: str,
        summary: str,
        tags: Optional[List[str]] = None,
        relationship_tone: str = "",
        create_snapshot: bool = True,
    ) -> Dict[str, Any]:
        cid = (character_id or "").strip()
        if not cid:
            raise ValueError("character_id 不能为空")
        clean_summary = (summary or "").strip()
        clean_tone = (relationship_tone or "").strip()[:60]
        clean_tags = [str(t).strip()[:16] for t in (tags or []) if str(t).strip()][:8]
        now = time.time()
        if create_snapshot:
            self.create_snapshot(reason=f"update_impression_{cid}")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO character_impressions (character_id, summary, tags_json, relationship_tone, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(character_id) DO UPDATE SET
                    summary = excluded.summary,
                    tags_json = excluded.tags_json,
                    relationship_tone = excluded.relationship_tone,
                    updated_at = excluded.updated_at
                """,
                (cid, clean_summary, json.dumps(clean_tags, ensure_ascii=False), clean_tone, now),
            )
            conn.commit()
        return self.get_character_impression(cid)

    # -------------------- 角色记下的我的癖好（按角色卡与分类标签管理，支持动态演化） --------------------

    def get_quirk_categories(self) -> List[str]:
        cfg = self.get_settings()
        raw = cfg.get("quirk_categories")
        if not isinstance(raw, list) or not raw:
            return list(DEFAULT_QUIRK_CATEGORIES)
        seen = []
        for item in raw:
            s = str(item or "").strip()[:14]
            if s and s not in seen:
                seen.append(s)
        return seen or list(DEFAULT_QUIRK_CATEGORIES)

    def add_quirk_category(self, name: str) -> List[str]:
        clean = (name or "").strip()[:14]
        if not clean:
            raise ValueError("标签名不能为空")
        cats = self.get_quirk_categories()
        if clean not in cats:
            cats.append(clean)
            self.update_settings({"quirk_categories": cats})
        return cats

    def remove_quirk_category(self, name: str) -> List[str]:
        clean = (name or "").strip()
        cats = [c for c in self.get_quirk_categories() if c != clean]
        if not cats:
            cats = list(DEFAULT_QUIRK_CATEGORIES)
        self.update_settings({"quirk_categories": cats})
        return cats

    def list_character_quirks(self, character_id: str = "") -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        with self._connect() as conn:
            if cid:
                rows = conn.execute(
                    "SELECT id, character_id, category, content, reason, source, created_at, updated_at FROM character_quirks WHERE character_id = ? ORDER BY updated_at DESC",
                    (cid,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, character_id, category, content, reason, source, created_at, updated_at FROM character_quirks ORDER BY updated_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def add_character_quirk(
        self,
        character_id: str,
        content: str,
        category: str = "XP",
        reason: str = "",
        source: str = "manual",
        create_snapshot: bool = False,
    ) -> Dict[str, Any]:
        cid = (character_id or "").strip()
        clean = (content or "").strip()
        cat = (category or "XP").strip()[:14] or "XP"
        if not cid or not clean:
            raise ValueError("角色或内容不能为空")
        if create_snapshot:
            self.create_snapshot(reason=f"add_quirk_{cid}")
        qid = f"qrk_{uuid.uuid4().hex[:12]}"
        now = time.time()
        src = source if source in VALID_SOURCES else "manual"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO character_quirks (id, character_id, category, content, reason, source, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (qid, cid, cat, clean, (reason or "").strip(), src, now, now),
            )
            conn.commit()
        return {
            "id": qid,
            "character_id": cid,
            "category": cat,
            "content": clean,
            "reason": (reason or "").strip(),
            "source": src,
            "created_at": now,
            "updated_at": now,
        }

    def update_character_quirk(
        self,
        quirk_id: str,
        content: Optional[str] = None,
        category: Optional[str] = None,
        reason: Optional[str] = None,
        create_snapshot: bool = False,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM character_quirks WHERE id = ?", (quirk_id,)).fetchone()
            if not row:
                return None
            new_c = (content if content is not None else row["content"]).strip()
            new_cat = (category if category is not None else (row["category"] or "小怪癖")).strip()[:14] or "小怪癖"
            new_r = (reason if reason is not None else row["reason"]).strip()
            if not new_c:
                raise ValueError("内容不能为空")
            if create_snapshot:
                self.create_snapshot(reason=f"update_quirk_{row['character_id']}")
            now = time.time()
            conn.execute(
                "UPDATE character_quirks SET content = ?, category = ?, reason = ?, updated_at = ? WHERE id = ?",
                (new_c, new_cat, new_r, now, quirk_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM character_quirks WHERE id = ?", (quirk_id,)).fetchone()
        return dict(updated) if updated else None

    def delete_character_quirk(self, quirk_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM character_quirks WHERE id = ?", (quirk_id,))
            conn.commit()
            return cur.rowcount > 0

    def batch_delete_character_quirks(self, quirk_ids: Sequence[str]) -> int:
        clean_ids = [str(x).strip() for x in (quirk_ids or []) if str(x).strip()]
        if not clean_ids:
            return 0
        self.create_snapshot(reason="batch_delete_quirks")
        placeholders = ",".join("?" for _ in clean_ids)
        with self._connect() as conn:
            cur = conn.execute(f"DELETE FROM character_quirks WHERE id IN ({placeholders})", clean_ids)
            conn.commit()
            return int(cur.rowcount or 0)

    # -------------------- 动态印象/癖好待审核草稿 --------------------

    def list_impression_drafts(self, character_id: str = "") -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        with self._connect() as conn:
            if cid:
                rows = conn.execute(
                    "SELECT * FROM impression_drafts WHERE character_id = ? ORDER BY created_at DESC",
                    (cid,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM impression_drafts ORDER BY created_at DESC").fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            try:
                d["new_tags"] = json.loads(d.get("new_tags_json") or "[]")
            except Exception:
                d["new_tags"] = []
            out.append(d)
        return out

    def add_impression_draft(
        self,
        character_id: str,
        draft_type: str,
        reason: str = "",
        target_id: str = "",
        old_content: str = "",
        new_summary: str = "",
        new_tone: str = "",
        new_tags: Optional[List[str]] = None,
        new_quirk: str = "",
        new_quirk_category: str = "小怪癖",
    ) -> Dict[str, Any]:
        did = f"impd_{uuid.uuid4().hex[:12]}"
        now = time.time()
        tags_list = [str(t).strip()[:16] for t in (new_tags or []) if str(t).strip()][:8]
        qcat = (new_quirk_category or "小怪癖").strip()[:14] or "小怪癖"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO impression_drafts
                (id, character_id, draft_type, target_id, old_content, new_summary, new_tone, new_tags_json, new_quirk, new_quirk_category, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    character_id,
                    draft_type,
                    target_id or "",
                    old_content or "",
                    (new_summary or "").strip(),
                    (new_tone or "").strip(),
                    json.dumps(tags_list, ensure_ascii=False),
                    (new_quirk or "").strip(),
                    qcat,
                    (reason or "").strip(),
                    now,
                ),
            )
            conn.commit()
        return {
            "id": did,
            "character_id": character_id,
            "draft_type": draft_type,
            "target_id": target_id or "",
            "old_content": old_content or "",
            "new_summary": (new_summary or "").strip(),
            "new_tone": (new_tone or "").strip(),
            "new_tags": tags_list,
            "new_quirk": (new_quirk or "").strip(),
            "new_quirk_category": qcat,
            "reason": (reason or "").strip(),
            "created_at": now,
        }

    def approve_impression_draft(self, draft_id: str) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM impression_drafts WHERE id = ?", (draft_id,)).fetchone()
            if not row:
                return {"ok": False, "error": "草稿不存在"}
            d = dict(row)
            conn.execute("DELETE FROM impression_drafts WHERE id = ?", (draft_id,))
            conn.commit()

        cid = d["character_id"]
        dtype = d["draft_type"]
        qcat = (d.get("new_quirk_category") or "小怪癖").strip() or "小怪癖"
        if dtype == "impression":
            cur = self.get_character_impression(cid)
            try:
                ntags = json.loads(d.get("new_tags_json") or "[]")
            except Exception:
                ntags = []
            saved = self.save_character_impression(
                character_id=cid,
                summary=d.get("new_summary") or cur.get("summary") or "",
                tags=ntags if ntags else cur.get("tags") or [],
                relationship_tone=d.get("new_tone") or cur.get("relationship_tone") or "",
                create_snapshot=True,
            )
            return {"ok": True, "type": "impression", "impression": saved}
        elif dtype == "quirk_update" and d.get("target_id"):
            upd = self.update_character_quirk(
                d["target_id"],
                content=d.get("new_quirk") or "",
                category=qcat,
                reason=d.get("reason") or "",
                create_snapshot=True,
            )
            if upd:
                return {"ok": True, "type": "quirk_update", "quirk": upd}
        added = self.add_character_quirk(
            character_id=cid,
            content=d.get("new_quirk") or "",
            category=qcat,
            reason=d.get("reason") or "",
            source="auto",
            create_snapshot=True,
        )
        return {"ok": True, "type": "quirk_add", "quirk": added}

    def reject_impression_draft(self, draft_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM impression_drafts WHERE id = ?", (draft_id,))
            conn.commit()
            return cur.rowcount > 0

    # -------------------- 任务笔记（常驻任务，可开关） --------------------

    def list_task_notes(self, scope: str = "all", enabled_only: bool = False) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if scope and scope != "all":
            clauses.append("scope = ?")
            params.append(scope)
        if enabled_only:
            clauses.append("enabled = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT id, title, content, scope, enabled, created_at, updated_at "
                f"FROM task_notes {where} ORDER BY enabled DESC, updated_at DESC",
                params,
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["enabled"] = bool(item.get("enabled", 1))
            out.append(item)
        return out

    def get_active_task_notes_for_character(self, character_id: str) -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        char_scope = f"character:{cid}" if cid else ""
        with self._connect() as conn:
            if char_scope:
                rows = conn.execute(
                    "SELECT id, title, content, scope, enabled, created_at, updated_at "
                    "FROM task_notes WHERE enabled = 1 AND scope IN ('global', ?) ORDER BY updated_at DESC",
                    (char_scope,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, content, scope, enabled, created_at, updated_at "
                    "FROM task_notes WHERE enabled = 1 AND scope = 'global' ORDER BY updated_at DESC"
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["enabled"] = bool(item.get("enabled", 1))
            out.append(item)
        return out

    def _norm_scope(self, scope: str) -> str:
        sc = (scope or "global").strip() or "global"
        return "global" if sc == "global" else (sc if sc.startswith("character:") else f"character:{sc}")

    def add_task_note(
        self,
        content: str,
        title: str = "",
        scope: str = "global",
        enabled: bool = True,
    ) -> Dict[str, Any]:
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("任务内容不能为空")
        clean_title = (title or "").strip()[:60]
        clean_scope = self._norm_scope(scope)
        now = time.time()
        note_id = f"tsk_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO task_notes (id, title, content, scope, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (note_id, clean_title, clean_content, clean_scope, 1 if enabled else 0, now, now),
            )
            conn.commit()
        return {
            "id": note_id,
            "title": clean_title,
            "content": clean_content,
            "scope": clean_scope,
            "enabled": bool(enabled),
            "created_at": now,
            "updated_at": now,
        }

    def update_task_note(
        self,
        note_id: str,
        content: Optional[str] = None,
        title: Optional[str] = None,
        scope: Optional[str] = None,
        enabled: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM task_notes WHERE id = ?", (note_id,)).fetchone()
            if not row:
                return None
            new_content = (content if content is not None else row["content"]).strip()
            if not new_content:
                raise ValueError("任务内容不能为空")
            new_title = (title if title is not None else row["title"]).strip()[:60]
            new_scope = self._norm_scope(scope) if scope is not None else row["scope"]
            new_enabled = (1 if enabled else 0) if enabled is not None else int(row["enabled"])
            now = time.time()
            conn.execute(
                "UPDATE task_notes SET title = ?, content = ?, scope = ?, enabled = ?, updated_at = ? WHERE id = ?",
                (new_title, new_content, new_scope, new_enabled, now, note_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM task_notes WHERE id = ?", (note_id,)).fetchone()
        if not updated:
            return None
        item = dict(updated)
        item["enabled"] = bool(item.get("enabled", 1))
        return item

    def delete_task_note(self, note_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM task_notes WHERE id = ?", (note_id,))
            conn.commit()
            return cur.rowcount > 0

    # -------------------- 角色待办（角色自主念头与闭环） --------------------

    def list_character_todos(self, character_id: str = "") -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        with self._connect() as conn:
            if cid:
                rows = conn.execute(
                    "SELECT * FROM character_todos WHERE character_id = ? "
                    "ORDER BY approved ASC, CASE status WHEN 'open' THEN 0 WHEN 'done' THEN 1 ELSE 2 END, updated_at DESC",
                    (cid,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM character_todos "
                    "ORDER BY approved ASC, CASE status WHEN 'open' THEN 0 WHEN 'done' THEN 1 ELSE 2 END, updated_at DESC"
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["approved"] = bool(item.get("approved", 1))
            out.append(item)
        return out

    def add_character_todo(
        self,
        character_id: str,
        content: str,
        note: str = "",
        source: str = "auto",
        approved: bool = True,
    ) -> Dict[str, Any]:
        cid = (character_id or "").strip() or "hajimi"
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("待办内容不能为空")
        clean_note = (note or "").strip()[:200]
        now = time.time()
        todo_id = f"ctd_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO character_todos
                    (id, character_id, content, status, note, source, approved, last_mentioned_at, created_at, updated_at)
                VALUES (?, ?, ?, 'open', ?, ?, ?, 0, ?, ?)
                """,
                (todo_id, cid, clean_content, clean_note, source, 1 if approved else 0, now, now),
            )
            conn.commit()
        return {
            "id": todo_id,
            "character_id": cid,
            "content": clean_content,
            "status": "open",
            "note": clean_note,
            "source": source,
            "approved": bool(approved),
            "last_mentioned_at": 0.0,
            "created_at": now,
            "updated_at": now,
        }

    def update_character_todo(
        self,
        todo_id: str,
        content: Optional[str] = None,
        status: Optional[str] = None,
        note: Optional[str] = None,
        approved: Optional[bool] = None,
        last_mentioned_at: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM character_todos WHERE id = ?", (todo_id,)).fetchone()
            if not row:
                return None
            new_content = (content if content is not None else row["content"]).strip()
            if not new_content:
                raise ValueError("待办内容不能为空")
            new_status = status if status in ("open", "done", "dropped") else row["status"]
            new_note = (note if note is not None else row["note"]).strip()[:200]
            new_approved = (1 if approved else 0) if approved is not None else int(row["approved"])
            new_mentioned = float(last_mentioned_at) if last_mentioned_at is not None else float(row["last_mentioned_at"] or 0.0)
            now = time.time()
            conn.execute(
                """
                UPDATE character_todos
                SET content = ?, status = ?, note = ?, approved = ?, last_mentioned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_content, new_status, new_note, new_approved, new_mentioned, now, todo_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM character_todos WHERE id = ?", (todo_id,)).fetchone()
        if not updated:
            return None
        item = dict(updated)
        item["approved"] = bool(item.get("approved", 1))
        return item

    def delete_character_todo(self, todo_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM character_todos WHERE id = ?", (todo_id,))
            conn.commit()
            return cur.rowcount > 0

    def pick_proactive_todo(self, character_id: str) -> Optional[Dict[str, Any]]:
        cid = (character_id or "").strip() or "hajimi"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM character_todos WHERE character_id = ? AND status = 'open' AND approved = 1 "
                "ORDER BY last_mentioned_at ASC, updated_at DESC LIMIT 1",
                (cid,),
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["approved"] = bool(item.get("approved", 1))
        return item

    # -------------------- 角色日记（按自然日一天一篇，免审批） --------------------

    def list_character_diaries(self, character_id: str = "", limit: int = 60) -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        with self._connect() as conn:
            if cid:
                rows = conn.execute(
                    "SELECT * FROM character_diaries WHERE character_id = ? ORDER BY diary_date DESC LIMIT ?",
                    (cid, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM character_diaries ORDER BY diary_date DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
        return [dict(r) for r in rows]

    def get_character_diary_by_date(self, character_id: str, diary_date: str) -> Optional[Dict[str, Any]]:
        cid = (character_id or "").strip() or "hajimi"
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM character_diaries WHERE character_id = ? AND diary_date = ?",
                (cid, diary_date),
            ).fetchone()
        return dict(row) if row else None

    def upsert_character_diary(
        self,
        character_id: str,
        diary_date: str,
        content: str,
        title: str = "",
        mood: str = "",
        append_if_exists: bool = False,
    ) -> Dict[str, Any]:
        cid = (character_id or "").strip() or "hajimi"
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("日记内容不能为空")
        clean_title = (title or "").strip()[:50]
        clean_mood = (mood or "").strip()[:20]
        now = time.time()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM character_diaries WHERE character_id = ? AND diary_date = ?",
                (cid, diary_date),
            ).fetchone()
            if existing:
                final_content = (
                    f"{existing['content'].rstrip()}\n\n{clean_content}"
                    if append_if_exists and existing["content"]
                    else clean_content
                )
                final_title = clean_title or existing["title"]
                final_mood = clean_mood or existing["mood"]
                conn.execute(
                    "UPDATE character_diaries SET title = ?, mood = ?, content = ?, updated_at = ? WHERE id = ?",
                    (final_title, final_mood, final_content, now, existing["id"]),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM character_diaries WHERE id = ?", (existing["id"],)).fetchone()
            else:
                did = f"cdy_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO character_diaries
                        (id, character_id, diary_date, title, mood, content, user_note, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)
                    """,
                    (did, cid, diary_date, clean_title, clean_mood, clean_content, now, now),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM character_diaries WHERE id = ?", (did,)).fetchone()
        return dict(row)

    def update_character_diary(
        self,
        diary_id: str,
        user_note: Optional[str] = None,
        content: Optional[str] = None,
        title: Optional[str] = None,
        mood: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM character_diaries WHERE id = ?", (diary_id,)).fetchone()
            if not row:
                return None
            new_note = (user_note if user_note is not None else row["user_note"]).strip()[:200]
            new_content = (content if content is not None else row["content"]).strip()
            new_title = (title if title is not None else row["title"]).strip()[:50]
            new_mood = (mood if mood is not None else row["mood"]).strip()[:20]
            now = time.time()
            conn.execute(
                "UPDATE character_diaries SET title = ?, mood = ?, content = ?, user_note = ?, updated_at = ? WHERE id = ?",
                (new_title, new_mood, new_content, new_note, now, diary_id),
            )
            conn.commit()
            updated = conn.execute("SELECT * FROM character_diaries WHERE id = ?", (diary_id,)).fetchone()
        return dict(updated) if updated else None

    def delete_character_diary(self, diary_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM character_diaries WHERE id = ?", (diary_id,))
            conn.commit()
            return cur.rowcount > 0

    # -------------------- 角色成长（生效槽位上限5条 + 成长足迹 + 默认审批） --------------------

    def list_character_growth(self, character_id: str = "") -> List[Dict[str, Any]]:
        cid = (character_id or "").strip()
        with self._connect() as conn:
            if cid:
                rows = conn.execute(
                    "SELECT * FROM character_growth WHERE character_id = ? AND status != 'rejected' "
                    "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, updated_at DESC",
                    (cid,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM character_growth WHERE status != 'rejected' "
                    "ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, updated_at DESC"
                ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["enabled"] = bool(item.get("enabled", 1))
            out.append(item)
        return out

    def _enforce_growth_slot_limit(self, conn: sqlite3.Connection, character_id: str, max_active: int = 5) -> None:
        rows = conn.execute(
            "SELECT id FROM character_growth WHERE character_id = ? AND status = 'active' ORDER BY updated_at DESC",
            (character_id,),
        ).fetchall()
        if len(rows) > max_active:
            overflow_ids = [r["id"] for r in rows[max_active:]]
            placeholders = ",".join("?" for _ in overflow_ids)
            conn.execute(
                f"UPDATE character_growth SET status = 'archived', enabled = 0 WHERE id IN ({placeholders})",
                overflow_ids,
            )

    def add_character_growth(
        self,
        character_id: str,
        title: str,
        content: str,
        reason: str = "",
        status: str = "pending",
    ) -> Dict[str, Any]:
        cid = (character_id or "").strip() or "hajimi"
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("成长内容不能为空")
        clean_title = (title or "").strip()[:40]
        clean_reason = (reason or "").strip()[:200]
        clean_status = status if status in ("pending", "active", "archived") else "pending"
        now = time.time()
        gid = f"cgr_{uuid.uuid4().hex[:12]}"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO character_growth
                    (id, character_id, title, content, reason, status, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (gid, cid, clean_title, clean_content, clean_reason, clean_status, now, now),
            )
            if clean_status == "active":
                self._enforce_growth_slot_limit(conn, cid, max_active=5)
            conn.commit()
        return {
            "id": gid,
            "character_id": cid,
            "title": clean_title,
            "content": clean_content,
            "reason": clean_reason,
            "status": clean_status,
            "enabled": True,
            "created_at": now,
            "updated_at": now,
        }

    def update_character_growth(
        self,
        growth_id: str,
        status: Optional[str] = None,
        enabled: Optional[bool] = None,
        title: Optional[str] = None,
        content: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM character_growth WHERE id = ?", (growth_id,)).fetchone()
            if not row:
                return None
            new_status = status if status in ("pending", "active", "archived", "rejected") else row["status"]
            new_enabled = (1 if enabled else 0) if enabled is not None else int(row["enabled"])
            if new_status == "active" and status == "active" and enabled is None:
                new_enabled = 1
            new_title = (title if title is not None else row["title"]).strip()[:40]
            new_content = (content if content is not None else row["content"]).strip()
            now = time.time()
            conn.execute(
                "UPDATE character_growth SET title = ?, content = ?, status = ?, enabled = ?, updated_at = ? WHERE id = ?",
                (new_title, new_content, new_status, new_enabled, now, growth_id),
            )
            if new_status == "active":
                self._enforce_growth_slot_limit(conn, row["character_id"], max_active=5)
            conn.commit()
            updated = conn.execute("SELECT * FROM character_growth WHERE id = ?", (growth_id,)).fetchone()
        if not updated:
            return None
        item = dict(updated)
        item["enabled"] = bool(item.get("enabled", 1))
        return item

    def delete_character_growth(self, growth_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM character_growth WHERE id = ?", (growth_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_journal_unread_summary(self, character_id: str) -> Dict[str, Any]:
        """汇总当前角色手账的未读日记、待审批待办与待审批成长数量（供立绘小徽章与手账面板使用）。"""
        cid = (character_id or "hajimi").strip()
        cfg = self.get_settings()
        last_read_ts = float(cfg.get("journal_last_read_diary_ts") or 0.0)
        todos = self.list_character_todos(cid)
        diaries = self.list_character_diaries(cid, limit=30)
        growth = self.list_character_growth(cid)

        pending_todos = sum(1 for t in todos if t.get("status") == "open" and not t.get("approved"))
        pending_growth = sum(1 for g in growth if g.get("status") == "pending")
        # 首次启用未读追踪时，不把历史旧日记全部误报为未读：仅当已初始化时间戳后新写/追加的日记计入未读
        if last_read_ts <= 0.0 and diaries:
            latest_ts = max(float(d.get("updated_at") or d.get("created_at") or 0.0) for d in diaries)
            if latest_ts > 0.0:
                self.update_settings({"journal_last_read_diary_ts": latest_ts})
                last_read_ts = latest_ts
        unread_diaries = sum(
            1 for d in diaries
            if float(d.get("updated_at") or d.get("created_at") or 0.0) > last_read_ts + 0.01
        )
        total = pending_todos + pending_growth + unread_diaries
        suggested_tab = "todos"
        if pending_todos > 0:
            suggested_tab = "todos"
        elif pending_growth > 0:
            suggested_tab = "growth"
        elif unread_diaries > 0:
            suggested_tab = "diaries"
        return {
            "character_id": cid,
            "unread_diaries": unread_diaries,
            "pending_todos": pending_todos,
            "pending_growth": pending_growth,
            "total": total,
            "suggested_tab": suggested_tab,
            "journal_enabled": bool(cfg.get("journal_enabled", True)),
            "proactive_dnd": bool(cfg.get("proactive_dnd", False)),
            "journal_badge_in_dnd": bool(cfg.get("journal_badge_in_dnd", True)),
        }

    def mark_diaries_read(self, character_id: str = "") -> Dict[str, Any]:
        """标记当前日记已读（将已读水位推进到当前时间）。"""
        self.update_settings({"journal_last_read_diary_ts": time.time()})
        return self.get_journal_unread_summary(character_id or "hajimi")

    def build_followup_recall_hint(
        self,
        character_id: str,
        query_text: str,
        exclude_conv_id: str = "",
    ) -> str:
        """多轮对话中途的按需联想提示：仅当本句有明确信息量且强命中相关记忆或历史线索时才轻注入，短句闲聊零干扰"""
        clean = (query_text or "").strip()
        # 去掉标点/空白后不足 8 个字符的短句闲聊（如“让我摸摸”“嘿嘿嘿，你猜猜”）不触发跨项目旧记忆联想
        meaningful = re.sub(r"[\s，。！？、,.!?~～…—\-_:：;；()（）\[\]【】\"'“”‘’]+", "", clean)
        if len(meaningful) < 8:
            return ""
        _, recalled = self.get_relevant_memories(
            character_id,
            query_text=clean,
            core_limit=10,
            recall_limit=2,
            min_recall_score=0.38,
        )
        cfg = self.get_settings()
        archive_hits = self.search_archive(
            clean,
            limit=1,
            allowed_project_ids=cfg.get("authorized_project_ids") or [],
            exclude_conv_id=exclude_conv_id,
            min_score=0.55,
        )
        if not recalled and not archive_hits:
            return ""
        lines = ["（你脑海里刚好闪过相关旧记忆，可自然顺手接上，不必刻意解释："]
        for it in recalled[:2]:
            snippet = re.sub(r"\s+", " ", str(it["content"] or "")).strip()[:120]
            if snippet:
                lines.append(f"  · {snippet}")
        for h in archive_hits[:1]:
            snippet = re.sub(r"\s+", " ", str(h["snippet"] or "")).strip()[:120]
            if snippet:
                lines.append(f"  · 过往线索({h['project_name']}): {snippet}")
        lines.append("）")
        return "\n".join(lines)
