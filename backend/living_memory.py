"""
活体记忆核心引擎（阶段三点六：角色主观记忆 + 自动记忆 + 历史一键导入向导）
职责：
1. 角色主观提炼：结合当前角色的人格、三观与口吻，自主判断对话中什么值得记住，区分「全局共享基础画像」与「角色专属私房印象」，并自动识别去重与旧印象更新。
2. 双引擎省 Token：支持本机 Ollama（0 云端 Token）与云端 AGY 轻量模型（flash_lite，用后即清不污染会话列表、且绝不触发假任务完成提醒）。
3. 历史一键导入向导：先扫描勾选项目并精准估算 Token 消耗，经用户二次确认后才分批提炼，支持实时进度与随时中止；同步为已授权对话建立本地 0 Token 语义索引。
4. 严格隔离 Hindsight 编程记忆，写入前强制留存快照防丢。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from agy_metrics import AgyMetricsScanner
from memory_store import DATA_DIR, MemoryStore, VALID_CATEGORIES


IMPORT_CHECKPOINT_PATH = DATA_DIR / "memory_import_checkpoint.json"


def _humanize_import_error(exc: Exception) -> Tuple[str, str]:
    """将底层异常翻译成小白一眼看懂的大白话原因 + 下一步操作建议"""
    raw = str(exc or "").strip()
    body = ""
    if isinstance(exc, urllib.error.HTTPError):
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            body = ""
    combined = f"{raw} {body}".lower()

    if "exceeds the available context" in combined or ("400" in combined and "context" in combined):
        return (
            "这段对话内容偏长，超过了模型单次能装下的字数上限",
            "已自动跳过该段不影响其他记忆；建议点「接着上次继续」处理剩余对话。",
        )
    if "404" in combined or "not found" in combined:
        return (
            "本机 Ollama 里没找到当前填写的模型名",
            "请先点「记忆引擎与规则」里的「检测本机模型」重新选好模型，再点「接着上次继续」。",
        )
    if "10061" in combined or "connection refused" in combined or "actively refused" in combined:
        return (
            "本机 Ollama 服务暂时连不上（可能还没打开或被关掉了）",
            "请先启动电脑上的 Ollama，再点「接着上次继续」，已存好的记忆不会丢失。",
        )
    if "timed out" in combined or "timeout" in combined:
        return (
            "模型处理这段对话耗时过长触发了防卡死超时保护",
            "如果电脑正在跑大型游戏或视频渲染，可稍后再点「接着上次继续」。",
        )
    if "antigravity" in combined or "未运行" in combined:
        return (
            "未检测到正在运行的 Antigravity 桌面端",
            "请先打开 Antigravity，或在「记忆引擎与规则」里切换本机 Ollama 后再点继续。",
        )
    return (
        f"处理这段对话时遇到临时异常（{raw[:60] or '未知错误'}）",
        "已处理完的记忆都已安全保存，你可以稍后点「接着上次继续」完成剩余对话。",
    )


_IMPORTANT_CUE_RE = re.compile(
    r"(记住|记一下|别忘|以后|约定|习惯|喜欢|讨厌|最烦|忌口|过敏|叫我|称呼|生日|平时|总是|每次|其实我|我一般|我觉得|我比较|对我来说)"
)
_JSON_ARRAY_RE = re.compile(r"\[[\s\S]*\]")


_SLOP_PHRASES = (
    "体现了",
    "值得长久记住",
    "细致的服务",
    "细致关注",
    "高度认可",
    "有效解决",
    "服务表示认可",
    "对用户的关心",
    "对用户需求的理解",
    "详细描述了",
    "详细记录了",
    "是一个重要",
    "令人印象深刻",
)

_TECH_NOISE_RE = re.compile(
    r"(PyTorch|Tailscale|GitHub|CUDA|仓库|分支设置|显卡加速包|工作日志|兼容环境|内网穿透|沙盒模式|快捷键|右键菜单|悬浮球|托盘菜单|触发阈值|安装.*包|解压.*文件|排查并修复|实现了.*功能|锁定语音身份|种子和文本)",
    re.IGNORECASE,
)

_PLACEHOLDER_REASON_RE = re.compile(
    r"(简短说明|说明为什么|为什么想记住|原因写在这里|填写原因|placeholder)",
    re.IGNORECASE,
)


def _clean_memory_content(text: str) -> str:
    s = (text or "").strip()
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"^\s*\d+\s*[\.、,，\)]\s*", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _is_low_quality_memory(content: str) -> bool:
    if len(content) < 6 or len(content) > 120:
        return True
    if any(p in content for p in _SLOP_PHRASES):
        return True
    if _TECH_NOISE_RE.search(content):
        return True
    return False


def _clean_memory_reason(reason: str, content: str) -> str:
    r = _clean_memory_content(reason)
    if not r or len(r) < 3 or _PLACEHOLDER_REASON_RE.search(r):
        return ""
    if any(p in r for p in _SLOP_PHRASES):
        return ""
    if r == content:
        return ""
    return r[:60]


def _extract_json_array(raw_text: str) -> List[Dict[str, Any]]:
    text = (raw_text or "").strip()
    if not text:
        return []
    # 剥离可能包裹的 ```json ... ```
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            return [x for x in parsed if isinstance(x, dict)]
        if isinstance(parsed, dict) and isinstance(parsed.get("items"), list):
            return [x for x in parsed["items"] if isinstance(x, dict)]
    except Exception:
        pass
    m = _JSON_ARRAY_RE.search(text)
    if m:
        try:
            parsed = json.loads(m.group(0))
            if isinstance(parsed, list):
                return [x for x in parsed if isinstance(x, dict)]
        except Exception:
            pass
    return []


def test_ollama_connection(base_url: str, timeout: float = 3.5) -> Dict[str, Any]:
    base = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
    req = urllib.request.Request(f"{base}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            models = [m.get("name") for m in (data.get("models") or []) if m.get("name")]
            return {"ok": True, "models": models, "base_url": base}
    except Exception as exc:
        return {"ok": False, "models": [], "error": f"无法连接本机 Ollama（{exc}）", "base_url": base}


def _call_ollama_json(prompt: str, base_url: str, model: str, timeout: float = 55.0) -> str:
    base = (base_url or "http://127.0.0.1:11434").strip().rstrip("/")
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是一个严谨的角色主观记忆整理助手。请只输出合法的 JSON 数组，不要输出多余解释或 Markdown 标题。",
            },
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "options": {
            "temperature": 0.3,
            "num_ctx": 6144,
            "num_predict": 512,
        },
    }
    req = urllib.request.Request(
        f"{base}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
        msg = data.get("message") or {}
        return str(msg.get("content") or "").strip()


class LivingMemoryManager:
    def __init__(
        self,
        memory_store: MemoryStore,
        persona_mgr: Any,
        brain: Any,
        metrics_scanner: AgyMetricsScanner,
    ) -> None:
        self.memory_store = memory_store
        self.persona_mgr = persona_mgr
        self.brain = brain
        self.metrics_scanner = metrics_scanner

        # 实时自动记忆的对话缓冲区：conv_id -> [{"role": ..., "text": ...}]
        self._turn_buffers: Dict[str, List[Dict[str, str]]] = {}
        self._extract_lock = asyncio.Lock()

        # 她的手账（待办 / 日记 / 成长）独立缓冲与节律计数
        self._journal_buffers: Dict[str, List[Dict[str, str]]] = {}
        self._journal_counts: Dict[str, Dict[str, int]] = {}
        self._journal_lock = asyncio.Lock()
        self._workspace_sync_cb: Optional[Callable[[], None]] = None
        self.last_journal_status: Dict[str, Any] = {"ok": True, "kind": "", "message": "", "ts": 0.0}
        self.last_pet_chat_ts: float = 0.0
        self.last_proactive_ts: float = 0.0

        # 历史一键导入任务状态
        self._import_task: Optional[asyncio.Task] = None
        self._import_cancel_flag: bool = False
        self._import_state: Dict[str, Any] = {
            "running": False,
            "done": False,
            "cancelled": False,
            "total": 0,
            "current": 0,
            "completed": 0,
            "failed_count": 0,
            "current_title": "",
            "saved_count": 0,
            "updated_count": 0,
            "drafted_count": 0,
            "indexed_turns": 0,
            "started_at": 0.0,
            "est_total_seconds": 0.0,
            "error": "",
            "next_step_tip": "",
            "last_warning": "",
            "logs": [],
            "finished_at": 0.0,
        }

    # -------------------- 构建角色主观记忆提炼提示词 --------------------

    def _build_extraction_prompt(
        self,
        dialogue_text: str,
        character: Dict[str, Any],
        existing_memories: List[Dict[str, Any]],
    ) -> str:
        char_name = character.get("name") or "哈基米"
        nick = character.get("nickname_for_user") or "主人"
        persona_desc = (character.get("system_prompt") or "").strip()[:320]

        existing_lines = []
        existing_chars = 0
        for m in existing_memories[:24]:
            sc = "全局" if m["scope"] == "global" else "本角色专属"
            line = f"- id={m['id']} [{m['category']}·{sc}] {(m['content'] or '')[:80]}"
            if existing_chars + len(line) > 1100:
                break
            existing_lines.append(line)
            existing_chars += len(line)
        existing_block = "\n".join(existing_lines) if existing_lines else "（目前记忆本还是空的）"
        safe_dialogue = (dialogue_text or "")[:2400]

        return (
            f"你是「{char_name}」，以下是你的人格设定：\n{persona_desc}\n\n"
            f"请回看下面这段对话，挑出【关于{nick}本人】值得记在心里的个人特点、偏好、习惯、兴趣爱好、作息、审美底线或相处方式（就像贴心朋友/伴侣记住对方的小细节一样）。\n\n"
            "【怎么写（简短自然、像活人说话，15~45字，必须完全来自下方对话，绝不照抄示例）】\n"
            "- 格式参考1：{\"action\":\"add\",\"target_id\":\"\",\"scope\":\"global\",\"category\":\"偏好\",\"content\":\"吃火锅不爱放香菜，偏爱微辣锅底\",\"reason\":\"饮食忌口，以后聊吃的时候记得\"}\n"
            "- 格式参考2：{\"action\":\"add\",\"target_id\":\"\",\"scope\":\"global\",\"category\":\"习惯\",\"content\":\"平时爱折腾本地AI配音和改图工作流，喜欢自己动手调效果\",\"reason\":\"了解他的兴趣方向\"}\n"
            "- 格式参考3：{\"action\":\"add\",\"target_id\":\"\",\"scope\":\"character\",\"category\":\"印象\",\"content\":\"偏好轻松幽默的吐槽互动，不太喜欢太正式的客服腔\",\"reason\":\"摸清他最舒服的沟通风格\"}\n\n"
            "【硬性红线（违反宁可返回 []）】\n"
            "1. 严禁记录装了什么软件、修了什么Bug、配置了什么环境、上传了什么仓库、具体报错/版本号等流水账！但若用户顺带透露了自己的审美、脾气、兴趣爱好或沟通习惯，只提炼“人”的特点。\n"
            "2. 严禁出现“体现了细致服务”“值得长久记住”“高度认可”“对用户需求的理解”等机器人官僚套话！\n"
            "3. 严禁照抄上面的示例，严禁使用 Markdown 加粗或 Emoji。\n"
            "4. 若【已有记忆】里已有相同意思，略过；若需更新旧记忆，用 action=\"update\" 并填对应 target_id。\n"
            "5. 若整段对话完全只是查资料/排错、看不出用户任何个人特点，返回 []。单段最多 2 条。\n\n"
            f"【已有记忆】\n{existing_block}\n\n"
            f"【对话内容】\n{safe_dialogue}\n\n"
            "请只输出纯 JSON 数组（无内容输出 []）："
        )

    async def _run_agy_lite_extraction(self, prompt: str) -> str:
        """通过本机 AGY 的 flash_lite 执行一次隔离的轻量化提炼，用完即删，绝不触发任务提醒"""
        from agy_brain import (
            _call_conversation_service,
            _discover_active_hub,
            _read_transcript_rows,
        )

        hub = _discover_active_hub()
        if not hub:
            raise RuntimeError("本机 Antigravity 未运行，无法使用云端轻量提炼（可改用本机 Ollama）")

        conv_id = ""
        try:
            cfg = self.memory_store.get_settings()
            agy_model = str(cfg.get("agy_model") or "auto").strip()
            create_payload: Dict[str, Any] = {
                "title": "桌宠记忆整理（内部临时）",
                "tags": ["hajimi-pet", "hajimi-memory-internal"],
                "prompt": [{"text": prompt}],
            }
            if agy_model and agy_model != "auto" and agy_model not in ("flash_lite", "flash", "pro"):
                create_payload["model"] = agy_model
            cr = await asyncio.to_thread(
                _call_conversation_service,
                hub,
                "CreateConversation",
                create_payload,
                20.0,
            )
            conv_id = str(cr.get("conversation", {}).get("id") or "")
            if not conv_id:
                raise RuntimeError("未能创建轻量记忆提炼会话")

            # 立刻登记进活跃/冷却表，确保后台任务提醒器 100% 忽略这条内部会话
            self.brain._pet_active_conv_ids.add(conv_id)

            deadline = time.time() + 45.0
            await asyncio.sleep(0.8)
            reply_text = ""
            while time.time() < deadline:
                run_state = None
                try:
                    st = await asyncio.to_thread(
                        _call_conversation_service,
                        hub,
                        "GetConversation",
                        {"conversationId": conv_id},
                    )
                    run_state = st.get("conversation", {}).get("state", {}).get("runState")
                except Exception:
                    pass
                rows = await asyncio.to_thread(_read_transcript_rows, conv_id)
                latest = ""
                for r in rows:
                    if r.get("type") == "PLANNER_RESPONSE" and (r.get("content") or "").strip():
                        latest = (r.get("content") or "").strip()
                if latest and run_state != "RUN_STATE_RUNNING":
                    reply_text = latest
                    break
                await asyncio.sleep(0.5)
            return reply_text
        finally:
            if conv_id:
                self.brain._pet_active_conv_ids.discard(conv_id)
                self.brain._pet_recent_finish[conv_id] = time.time()
                # 尽最大努力清理临时会话，不弄脏用户的 AGY 侧边栏
                try:
                    await asyncio.to_thread(
                        _call_conversation_service,
                        hub,
                        "DeleteConversation",
                        {"conversationId": conv_id},
                        6.0,
                    )
                except Exception:
                    pass

    async def _call_extractor_llm(self, prompt: str) -> List[Dict[str, Any]]:
        cfg = self.memory_store.get_settings()
        engine = cfg.get("extractor_engine") or "agy_lite"
        if engine == "ollama":
            raw = await asyncio.to_thread(
                _call_ollama_json,
                prompt,
                cfg.get("ollama_base_url") or "http://127.0.0.1:11434",
                cfg.get("ollama_model") or "qwen2.5:3b",
            )
        else:
            raw = await self._run_agy_lite_extraction(prompt)
        return _extract_json_array(raw)

    # -------------------- 应用提炼结果（直存+自动备份 或 入待审核草稿） --------------------

    def _apply_extracted_items(
        self,
        items: List[Dict[str, Any]],
        character_id: str,
        source: str,
        source_conv_id: str,
        require_approval: bool,
        create_snapshot: bool = True,
    ) -> Dict[str, Any]:
        saved: List[Dict[str, Any]] = []
        updated: List[Dict[str, Any]] = []
        drafted: List[Dict[str, Any]] = []
        skipped = 0

        valid_items: List[Dict[str, Any]] = []
        for raw in items:
            content = _clean_memory_content(str(raw.get("content") or ""))
            if _is_low_quality_memory(content):
                skipped += 1
                continue
            action = str(raw.get("action") or "add").strip().lower()
            if action not in ("add", "update"):
                skipped += 1
                continue
            raw_scope = str(raw.get("scope") or "global").strip()
            scope = "global" if raw_scope == "global" else f"character:{character_id}"
            cat = str(raw.get("category") or "印象").strip()
            if cat not in VALID_CATEGORIES:
                cat = "印象" if scope != "global" else "事实"
            reason = _clean_memory_reason(str(raw.get("reason") or ""), content)
            target_id = str(raw.get("target_id") or "").strip()
            valid_items.append({
                "action": action,
                "target_id": target_id,
                "scope": scope,
                "category": cat,
                "content": content,
                "reason": reason,
            })

        if not valid_items:
            return {"saved": saved, "updated": updated, "drafted": drafted, "skipped": skipped}

        # 自动直存前先留一份滚动快照，保证 100% 可回滚
        if not require_approval and create_snapshot:
            self.memory_store.create_snapshot(reason=source)

        existing_by_id = {m["id"]: m for m in self.memory_store.list_memories("all")}

        for it in valid_items:
            target_id = it["target_id"] if it["target_id"] in existing_by_id else ""
            old_content = existing_by_id[target_id]["content"] if target_id else ""

            # 二次本地向量去重兜底
            if not target_id:
                sim = self.memory_store.find_similar_memory(it["content"], it["scope"], threshold=0.82)
                if sim:
                    # 如果几乎一模一样就直接跳过；否则视作更新旧印象
                    if len(it["content"]) <= len(sim["content"]) + 4 and it["content"] in sim["content"]:
                        skipped += 1
                        continue
                    target_id = sim["id"]
                    old_content = sim["content"]

            if require_approval:
                d = self.memory_store.add_draft(
                    content=it["content"],
                    category=it["category"],
                    scope=it["scope"],
                    source=source,
                    source_conv_id=source_conv_id,
                    reason=it["reason"],
                    conflict_target_id=target_id,
                    conflict_old_content=old_content,
                )
                drafted.append(d)
            else:
                if target_id:
                    up = self.memory_store.update_memory(
                        mem_id=target_id,
                        content=it["content"],
                        category=it["category"],
                        scope=it["scope"],
                        reason=it["reason"],
                    )
                    if up:
                        updated.append(up)
                        existing_by_id[up["id"]] = up
                        continue
                added = self.memory_store.add_memory(
                    content=it["content"],
                    category=it["category"],
                    scope=it["scope"],
                    source=source,
                    source_conv_id=source_conv_id,
                    reason=it["reason"],
                )
                saved.append(added)
                existing_by_id[added["id"]] = added

        return {"saved": saved, "updated": updated, "drafted": drafted, "skipped": skipped}

    # -------------------- 实时聊天自动记忆钩子 --------------------

    async def on_pet_turn_finished(
        self,
        conv_id: str,
        project_id: str,
        project_name: str,
        user_text: str,
        assistant_text: str,
        character: Dict[str, Any],
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        """每轮桌宠对话结束后后台异步执行：先建本地 0 Token 检索目录，再按开关决定是否自主提炼记忆"""
        clean_u = (user_text or "").strip()
        clean_a = (assistant_text or "").strip()
        if not clean_u or not clean_a:
            return

        # 1. 为桌宠内对话即时维护轻量本地语义目录（纯本地 0 云端 Token，严格属于白名单）
        buf = self._turn_buffers.setdefault(conv_id or "__pet__", [])
        buf.append({"role": "user", "text": clean_u})
        buf.append({"role": "assistant", "text": clean_a})
        if len(buf) > 20:
            buf = buf[-20:]
            self._turn_buffers[conv_id or "__pet__"] = buf

        if conv_id:
            try:
                detail = await asyncio.to_thread(self.metrics_scanner.get_conversation_detail, conv_id)
                msgs = detail.get("messages") or buf
                await asyncio.to_thread(
                    self.memory_store.index_conversation_turns,
                    conv_id,
                    project_id or "__pet__",
                    project_name or f"桌宠 · {character.get('name', '哈基米')}",
                    msgs,
                )
            except Exception:
                pass

        # 1.5 更新她的手账（待办 / 日记 / 成长）独立对话缓冲与节律触发
        self.last_pet_chat_ts = time.time()
        try:
            cid = str(character.get("id") or self.brain.active_character_id or "hajimi")
            jbuf = self._journal_buffers.setdefault(cid, [])
            jbuf.append({"role": "user", "text": clean_u})
            jbuf.append({"role": "assistant", "text": clean_a})
            if len(jbuf) > 24:
                self._journal_buffers[cid] = jbuf[-24:]
            asyncio.create_task(self._on_journal_turn(cid, character, notify_cb=notify_cb))
        except Exception:
            pass

        # 2. 检查自动记忆开关（默认关闭，关闭时绝不消耗任何提炼额度）
        cfg = self.memory_store.get_settings()
        if not cfg.get("auto_memory_enabled"):
            return

        turn_pairs = len(buf) // 2
        trigger_turns = int(cfg.get("auto_trigger_turns") or 3)
        has_strong_cue = bool(_IMPORTANT_CUE_RE.search(clean_u)) and len(clean_u) >= 8

        # 活人感策略：遇到明确重要线索立刻记一笔，否则每攒够 N 轮打包整理省 Token
        if not has_strong_cue and turn_pairs < trigger_turns:
            return

        async with self._extract_lock:
            snapshot_turns = list(self._turn_buffers.get(conv_id or "__pet__", []))
            if not snapshot_turns:
                return
            self._turn_buffers[conv_id or "__pet__"] = []

            dialogue_lines = [
                f"{'用户' if t['role'] == 'user' else (character.get('name') or '角色')}：{t['text'][:320]}"
                for t in snapshot_turns[-10:]
            ]
            dialogue_text = "\n".join(dialogue_lines)
            existing = self.memory_store.list_memories("all")
            prompt = self._build_extraction_prompt(dialogue_text, character, existing)

            try:
                extracted = await self._call_extractor_llm(prompt)
            except Exception:
                return

            if not extracted:
                return

            require_approval = bool(cfg.get("require_approval"))
            res = None
            for attempt in range(2):
                try:
                    res = await asyncio.to_thread(
                        self._apply_extracted_items,
                        extracted,
                        character.get("id") or "hajimi",
                        "auto",
                        conv_id or "",
                        require_approval,
                        True,
                    )
                    break
                except Exception as exc:
                    if attempt == 0 and "locked" in str(exc).lower():
                        await asyncio.sleep(0.6)
                        continue
                    print(f"[living_memory] 自动应用提炼记忆失败（已忽略，不影响对话）: {exc}", flush=True)
                    return
            if not res:
                return

            total_direct = len(res["saved"]) + len(res["updated"])
            total_drafted = len(res["drafted"])

            # 3. 活人感动态演化：若开启了「动态演化她眼中的我与个人癖好」，检查是否需要提出变化（默认走审核草稿）
            imp_direct = 0
            imp_drafted = 0
            if cfg.get("impression_dynamic_enabled", True):
                try:
                    imp_res = await self._maybe_evolve_impression_and_quirks(
                        dialogue_text=dialogue_text,
                        character=character,
                        require_approval=bool(cfg.get("impression_require_approval", True)),
                    )
                    imp_direct = int(imp_res.get("direct") or 0)
                    imp_drafted = int(imp_res.get("drafted") or 0)
                except Exception:
                    pass

            if notify_cb and cfg.get("micro_feedback", True):
                char_name = character.get("name") or "哈基米"
                if imp_drafted > 0:
                    await notify_cb({
                        "type": "memory_recorded",
                        "mode": "draft",
                        "count": imp_drafted,
                        "character_name": char_name,
                        "preview": "印象或个人癖好有新变化",
                        "label": f"{char_name}对你有了新看法，等你审核",
                    })
                elif imp_direct > 0:
                    await notify_cb({
                        "type": "memory_recorded",
                        "mode": "direct",
                        "count": imp_direct,
                        "character_name": char_name,
                        "preview": "悄悄更新了对你的印象",
                        "label": f"{char_name}悄悄更新了对你的印象",
                    })
                elif total_direct > 0:
                    first_txt = (res["saved"] + res["updated"])[0]["content"]
                    upd_n = len(res["updated"])
                    lbl = (
                        f"{char_name}悄悄更新了 {upd_n} 条旧记忆"
                        if upd_n > 0 and len(res["saved"]) == 0
                        else f"{char_name}悄悄记下了 {total_direct} 件小事"
                    )
                    await notify_cb({
                        "type": "memory_recorded",
                        "mode": "direct",
                        "count": total_direct,
                        "character_name": char_name,
                        "preview": first_txt[:28],
                        "label": lbl,
                    })
                elif total_drafted > 0:
                    await notify_cb({
                        "type": "memory_recorded",
                        "mode": "draft",
                        "count": total_drafted,
                        "character_name": char_name,
                        "preview": res["drafted"][0]["content"][:28],
                        "label": f"有 {total_drafted} 条新记忆放进了待审核草稿",
                    })

    async def _maybe_evolve_impression_and_quirks(
        self,
        dialogue_text: str,
        character: Dict[str, Any],
        require_approval: bool = True,
    ) -> Dict[str, int]:
        """活人动态演化：仅在对话确实透露了新癖好或足以改变角色对用户看法时，才提出增量更新"""
        cid = character.get("id") or "hajimi"
        char_name = character.get("name") or "角色"
        persona_desc = (character.get("system_prompt") or "").strip()[:360]
        cur_imp = self.memory_store.get_character_impression(cid)
        cur_quirks = self.memory_store.list_character_quirks(cid)
        quirk_cats = self.memory_store.get_quirk_categories()
        cats_str = " / ".join(quirk_cats)

        quirk_block = "\n".join(
            f"- id={q['id']} [{q.get('category') or '小怪癖'}] {q['content']}" for q in cur_quirks[:18]
        ) or "（暂无）"
        imp_summary = (cur_imp.get("summary") or "")[:500] or "（尚未写下整体印象）"

        prompt = (
            f"你是「{char_name}」，人设：\n{persona_desc}\n\n"
            f"你目前眼中的对方：\n{imp_summary}\n\n"
            f"你目前记下的他的癖好：\n{quirk_block}\n\n"
            f"当前生效的癖好分类标签（包含用户自定义的新标签，请主动留意这些维度）：{cats_str}\n\n"
            f"请看下面刚发生的这段对话，判断两件事（若没有明显变化，必须保持 false / []，绝不硬凑）：\n"
            "1. 对话是否让你对他的整体印象发生了值得更新的变化？\n"
            "2. 对话是否透露了他新的【癖好】（指感官刺激、声控听觉、穿搭视觉、亲密互动、沉浸剧情、独特小怪癖、雷区忌讳，以及上面用户自定义的标签维度），或需要修正上面某条旧癖好？\n"
            "注意：普通工作习惯、软件操作、日常事实归【正式记忆】，绝不要重复写进【癖好】里！\n\n"
            f"【对话】\n{(dialogue_text or '')[:1800]}\n\n"
            "请只输出一个合法 JSON 对象：\n"
            '{"impression_changed":false,"new_tone":"","new_tags":[],"new_summary":"","impression_reason":"","quirk_changes":[{"action":"add或update","target_id":"","category":"必须从上述癖好分类标签中选一个","content":"15~55字自然大白话","reason":"为什么记下或修改"}]}'
        )

        cfg = self.memory_store.get_settings()
        engine = cfg.get("extractor_engine") or "agy_lite"
        if engine == "ollama":
            raw = await asyncio.to_thread(
                _call_ollama_json,
                prompt,
                cfg.get("ollama_base_url") or "http://127.0.0.1:11434",
                cfg.get("ollama_model") or "qwen2.5:3b",
                60.0,
            )
        else:
            raw = await self._run_agy_lite_extraction(prompt)

        m_obj = re.search(r"\{[\s\S]*\}", raw or "")
        if not m_obj:
            return {"direct": 0, "drafted": 0}
        try:
            parsed = json.loads(m_obj.group(0))
        except Exception:
            return {"direct": 0, "drafted": 0}

        direct = 0
        drafted = 0

        if parsed.get("impression_changed"):
            ns = _clean_memory_content(str(parsed.get("new_summary") or ""))
            nt = _clean_memory_content(str(parsed.get("new_tone") or ""))
            ntags = parsed.get("new_tags") if isinstance(parsed.get("new_tags"), list) else []
            ireason = _clean_memory_reason(str(parsed.get("impression_reason") or ""), ns)
            if len(ns) >= 24 and not _is_low_quality_memory(ns[:100]):
                if require_approval:
                    self.memory_store.add_impression_draft(
                        character_id=cid,
                        draft_type="impression",
                        old_content=cur_imp.get("summary") or "",
                        new_summary=ns,
                        new_tone=nt,
                        new_tags=[str(t).strip() for t in ntags if str(t).strip()][:6],
                        reason=ireason,
                    )
                    drafted += 1
                else:
                    self.memory_store.save_character_impression(
                        character_id=cid,
                        summary=ns,
                        tags=[str(t).strip() for t in ntags if str(t).strip()][:6] or cur_imp.get("tags") or [],
                        relationship_tone=nt or cur_imp.get("relationship_tone") or "",
                        create_snapshot=True,
                    )
                    direct += 1

        q_by_id = {q["id"]: q for q in cur_quirks}
        for qc in (parsed.get("quirk_changes") or [])[:2]:
            if not isinstance(qc, dict):
                continue
            qcontent = _clean_memory_content(str(qc.get("content") or ""))
            if _is_low_quality_memory(qcontent):
                continue
            qreason = _clean_memory_reason(str(qc.get("reason") or ""), qcontent)
            qcat = str(qc.get("category") or "").strip()[:14]
            if qcat not in quirk_cats:
                qcat = quirk_cats[0] if quirk_cats else "小怪癖"
            qact = str(qc.get("action") or "add").strip().lower()
            tid = str(qc.get("target_id") or "").strip()
            if qact == "update" and tid in q_by_id:
                if require_approval:
                    self.memory_store.add_impression_draft(
                        character_id=cid,
                        draft_type="quirk_update",
                        target_id=tid,
                        old_content=q_by_id[tid]["content"],
                        new_quirk=qcontent,
                        new_quirk_category=qcat,
                        reason=qreason,
                    )
                    drafted += 1
                else:
                    self.memory_store.update_character_quirk(tid, content=qcontent, category=qcat, reason=qreason, create_snapshot=True)
                    direct += 1
            else:
                if require_approval:
                    self.memory_store.add_impression_draft(
                        character_id=cid,
                        draft_type="quirk_add",
                        new_quirk=qcontent,
                        new_quirk_category=qcat,
                        reason=qreason,
                    )
                    drafted += 1
                else:
                    self.memory_store.add_character_quirk(cid, content=qcontent, category=qcat, reason=qreason, source="auto", create_snapshot=True)
                    direct += 1

        return {"direct": direct, "drafted": drafted}

    # -------------------- 历史一键导入向导（扫描 -> 估费 -> 二次确认执行） --------------------

    def _collect_conversations_by_projects(self) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
        """扫描本机 AGY 项目及各自拥有的会话清单（纯本地只读，0 Token）"""
        projects = self.persona_mgr.list_agy_projects()
        proj_map: Dict[str, Dict[str, Any]] = {
            p["id"]: {
                "id": p["id"],
                "name": p.get("name") or p["id"][:8],
                "folder_path": p.get("folder_path") or "",
                "conv_count": 0,
            }
            for p in projects
        }
        # 兜底分组：未绑定项目的散落/桌宠对话
        proj_map["__unassigned__"] = {
            "id": "__unassigned__",
            "name": "未归属项目的桌宠/散落对话",
            "folder_path": "",
            "conv_count": 0,
        }

        convs_by_proj: Dict[str, List[Dict[str, Any]]] = {pid: [] for pid in proj_map}
        sess_res = self.brain.list_sessions(scope="all", limit=60)
        all_convs = sess_res.get("sessions") or []
        for c in all_convs:
            pid = str(c.get("project_id") or "").strip()
            if pid not in convs_by_proj:
                pid = "__unassigned__"
            convs_by_proj[pid].append(c)
            proj_map[pid]["conv_count"] += 1

        # 过滤掉 0 会话的未归属桶，其余项目按会话数降序展示
        project_list = []
        for pid, info in proj_map.items():
            if pid == "__unassigned__" and info["conv_count"] == 0:
                continue
            project_list.append(info)
        project_list.sort(key=lambda x: (x["conv_count"], x["name"]), reverse=True)
        return project_list, convs_by_proj

    def list_importable_projects(self) -> Dict[str, Any]:
        projects, _ = self._collect_conversations_by_projects()
        cfg = self.memory_store.get_settings()
        return {
            "ok": True,
            "projects": projects,
            "authorized_project_ids": cfg.get("authorized_project_ids") or [],
            "extractor_engine": cfg.get("extractor_engine") or "agy_lite",
            "ollama_model": cfg.get("ollama_model") or "",
        }

    def estimate_history_import(
        self,
        project_ids: List[str],
        max_convs_per_project: int = 8,
    ) -> Dict[str, Any]:
        """勾选范围后精准统计扫描量与预估 Token 消耗（0 实际消耗）"""
        selected = [str(p).strip() for p in (project_ids or []) if str(p).strip()]
        if not selected:
            return {
                "ok": True,
                "matched_convs": 0,
                "matched_turns": 0,
                "total_chars": 0,
                "est_input_tokens": 0,
                "est_output_tokens": 0,
                "est_total_tokens": 0,
                "is_zero_cloud_token": False,
                "convs": [],
            }

        cap = max(1, min(50, int(max_convs_per_project or 8)))
        _, convs_by_proj = self._collect_conversations_by_projects()
        picked: List[Dict[str, Any]] = []
        seen_ids = set()
        for pid in selected:
            for c in (convs_by_proj.get(pid) or [])[:cap]:
                cid = c.get("id") or ""
                if cid and cid not in seen_ids:
                    seen_ids.add(cid)
                    picked.append({**c, "_pid": pid})

        total_chars = 0
        total_turns = 0
        valid_convs: List[Dict[str, Any]] = []
        for c in picked:
            detail = self.metrics_scanner.get_conversation_detail(c["id"])
            msgs = [
                m for m in (detail.get("messages") or [])
                if (m.get("text") or "").strip() and m.get("text") != "（戳了桌宠一下）"
            ]
            if len(msgs) < 2:
                continue
            # 单段会话最多取最有价值的 24 条消息送提炼，控制单次开销
            sample_msgs = msgs[-24:]
            chars = sum(min(len(m.get("text") or ""), 260) for m in sample_msgs)
            total_chars += chars
            total_turns += len(sample_msgs)
            valid_convs.append({
                "id": c["id"],
                "title": c.get("title") or c["id"][:8],
                "project_id": c["_pid"],
                "project_name": c.get("project_name") or "历史对话",
                "turns": len(sample_msgs),
                "chars": chars,
            })

        # 中文约 1.35 字 ≈ 1 Token，加上系统提示词与已有记忆列表（约 900 Token/次）
        est_in = int(total_chars * 0.78) + len(valid_convs) * 900
        est_out = len(valid_convs) * 240
        cfg = self.memory_store.get_settings()
        is_ollama = cfg.get("extractor_engine") == "ollama"
        has_ollama_embed = bool((cfg.get("ollama_embed_model") or "").strip())

        n_convs = len(valid_convs)
        # 预计耗时估算（秒）：区分「仅建本地目录」与「完整提炼」
        idx_per_conv_min = 0.25 if has_ollama_embed else 0.04
        idx_per_conv_max = 0.75 if has_ollama_embed else 0.12
        est_idx_min = max(1, int(round(n_convs * idx_per_conv_min)))
        est_idx_max = max(est_idx_min + 1, int(round(n_convs * idx_per_conv_max)))

        if is_ollama:
            # 本机模型受显存/CPU差异影响，按温和节流估算每段 3.5s ~ 8.5s（含首次冷加载缓冲）
            est_sec_min = max(3, int(round(n_convs * 3.5 + 3)))
            est_sec_max = max(est_sec_min + 4, int(round(n_convs * 8.5 + 6)))
        else:
            est_sec_min = max(4, int(round(n_convs * 4.0)))
            est_sec_max = max(est_sec_min + 5, int(round(n_convs * 9.5)))

        return {
            "ok": True,
            "matched_convs": n_convs,
            "matched_turns": total_turns,
            "total_chars": total_chars,
            "est_input_tokens": est_in,
            "est_output_tokens": est_out,
            "est_total_tokens": est_in + est_out,
            "est_seconds_min": est_sec_min,
            "est_seconds_max": est_sec_max,
            "est_index_seconds_min": est_idx_min,
            "est_index_seconds_max": est_idx_max,
            "is_zero_cloud_token": is_ollama,
            "extractor_engine": cfg.get("extractor_engine") or "agy_lite",
            "convs": valid_convs,
        }

    def _load_checkpoint(self) -> Optional[Dict[str, Any]]:
        if not IMPORT_CHECKPOINT_PATH.exists():
            return None
        try:
            data = json.loads(IMPORT_CHECKPOINT_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (data.get("pending_convs") or []):
                return data
        except Exception:
            pass
        return None

    def _save_checkpoint(self, payload: Dict[str, Any]) -> None:
        try:
            IMPORT_CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
            IMPORT_CHECKPOINT_PATH.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except Exception:
            pass

    def _clear_checkpoint(self) -> None:
        try:
            IMPORT_CHECKPOINT_PATH.unlink(missing_ok=True)
        except OSError:
            pass

    def discard_import_checkpoint(self) -> Dict[str, Any]:
        if self._import_state.get("running"):
            return {"ok": False, "error": "导入正在运行中，请先中止"}
        self._clear_checkpoint()
        return {"ok": True}

    def _append_import_log(self, status: str, title: str, detail: str) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        logs = self._import_state.setdefault("logs", [])
        logs.append({"time": ts, "status": status, "title": title, "detail": detail})
        if len(logs) > 120:
            del logs[:-120]
        if status in ("skip", "error"):
            print(f"[LivingMemory][{ts}][{status}] {title}: {detail}", flush=True)

    def get_import_status(self) -> Dict[str, Any]:
        st = dict(self._import_state)
        now = time.time()
        started = float(st.get("started_at") or 0.0)
        elapsed = max(0.0, (now if st.get("running") else float(st.get("finished_at") or now)) - started) if started > 0 else 0.0
        st["elapsed_seconds"] = int(round(elapsed))
        total = int(st.get("total") or 0)
        completed = int(st.get("completed") or 0)
        if st.get("running") and total > 0:
            rem = max(0, total - completed)
            batch_done = max(0, completed - int(st.get("_resume_base") or 0))
            if batch_done >= 1 and elapsed > 0.5:
                avg = elapsed / batch_done
                st["eta_seconds"] = max(1, int(round(avg * rem)))
            else:
                st["eta_seconds"] = max(1, int(round(float(st.get("est_total_seconds") or rem * 5))))
        else:
            st["eta_seconds"] = 0

        ckpt = None if st.get("running") else self._load_checkpoint()
        if ckpt:
            pending = ckpt.get("pending_convs") or []
            st["checkpoint"] = {
                "has_checkpoint": True,
                "remaining_count": len(pending),
                "completed_count": int(ckpt.get("completed") or 0),
                "total": int(ckpt.get("total") or 0),
                "saved_count": int(ckpt.get("saved_count") or 0),
                "updated_count": int(ckpt.get("updated_count") or 0),
                "drafted_count": int(ckpt.get("drafted_count") or 0),
                "failed_count": int(ckpt.get("failed_count") or 0),
                "pause_reason": ckpt.get("pause_reason") or "上次导入尚未全部完成",
                "next_step_tip": ckpt.get("next_step_tip") or "前面已处理完的记忆均已安全保存，点击「接着上次继续」只跑剩下的对话。",
                "logs": (ckpt.get("logs") or [])[-60:],
            }
        else:
            st["checkpoint"] = {"has_checkpoint": False}
        return st

    def cancel_history_import(self) -> Dict[str, Any]:
        self._import_cancel_flag = True
        return {"ok": True, "cancelling": True}

    async def resume_history_import(self) -> Dict[str, Any]:
        """断点续传：只接着跑上次未完成的剩余对话，绝不从头重复扫"""
        if self._import_state.get("running"):
            return {"ok": False, "error": "当前已有历史导入任务在运行中"}
        ckpt = self._load_checkpoint()
        if not ckpt or not ckpt.get("pending_convs"):
            return {"ok": False, "error": "没有可续传的未完成导入进度"}
        return await self._launch_import_runner(
            target_convs=list(ckpt["pending_convs"]),
            character_id=str(ckpt.get("character_id") or ""),
            index_only=bool(ckpt.get("index_only", False)),
            total_overall=int(ckpt.get("total") or len(ckpt["pending_convs"])),
            base_completed=int(ckpt.get("completed") or 0),
            base_saved=int(ckpt.get("saved_count") or 0),
            base_updated=int(ckpt.get("updated_count") or 0),
            base_drafted=int(ckpt.get("drafted_count") or 0),
            base_indexed=int(ckpt.get("indexed_turns") or 0),
            base_failed=int(ckpt.get("failed_count") or 0),
            base_logs=list(ckpt.get("logs") or []),
            is_resume=True,
        )

    async def start_history_import(
        self,
        project_ids: List[str],
        max_convs_per_project: int = 8,
        character_id: str = "",
        index_only: bool = False,
    ) -> Dict[str, Any]:
        if self._import_state.get("running"):
            return {"ok": False, "error": "当前已有历史导入任务在运行中"}

        est = await asyncio.to_thread(self.estimate_history_import, project_ids, max_convs_per_project)
        target_convs = est.get("convs") or []
        if not target_convs:
            return {"ok": False, "error": "勾选范围内没有可提炼的有效历史对话"}

        # 将用户本次明确勾选的项目加入严格白名单（不自动扫未勾选项目）
        cfg = self.memory_store.get_settings()
        auth_set = set(cfg.get("authorized_project_ids") or [])
        for pid in project_ids or []:
            if pid and pid != "__unassigned__":
                auth_set.add(pid)
        self.memory_store.update_settings({"authorized_project_ids": sorted(auth_set)})

        return await self._launch_import_runner(
            target_convs=target_convs,
            character_id=character_id,
            index_only=index_only,
            total_overall=len(target_convs),
            base_completed=0,
            base_saved=0,
            base_updated=0,
            base_drafted=0,
            base_indexed=0,
            base_failed=0,
            base_logs=[],
            is_resume=False,
        )

    async def _launch_import_runner(
        self,
        target_convs: List[Dict[str, Any]],
        character_id: str,
        index_only: bool,
        total_overall: int,
        base_completed: int,
        base_saved: int,
        base_updated: int,
        base_drafted: int,
        base_indexed: int,
        base_failed: int,
        base_logs: List[Dict[str, Any]],
        is_resume: bool,
    ) -> Dict[str, Any]:
        char = self.persona_mgr.get_character(character_id) if character_id else self.brain._get_active_character()
        if not char:
            char = self.brain._get_active_character()

        est_mid = len(target_convs) * (0.5 if index_only else 5.5)

        self._import_cancel_flag = False
        self._import_state = {
            "running": True,
            "done": False,
            "cancelled": False,
            "total": total_overall,
            "current": base_completed,
            "completed": base_completed,
            "_resume_base": base_completed,
            "failed_count": base_failed,
            "current_title": "",
            "saved_count": base_saved,
            "updated_count": base_updated,
            "drafted_count": base_drafted,
            "indexed_turns": base_indexed,
            "started_at": time.time(),
            "est_total_seconds": est_mid,
            "error": "",
            "next_step_tip": "",
            "last_warning": "",
            "logs": list(base_logs[-80:]),
            "finished_at": 0.0,
        }
        self._append_import_log(
            "info",
            "断点续传启动" if is_resume else "开始导入",
            f"本次待处理 {len(target_convs)} 段对话（总进度 {base_completed}/{total_overall}）",
        )

        async def _runner() -> None:
            consecutive_failures = 0
            remaining = list(target_convs)

            def _persist_progress(pause_reason: str = "", next_tip: str = "") -> None:
                if not remaining:
                    self._clear_checkpoint()
                    return
                self._save_checkpoint({
                    "character_id": char.get("id") or "",
                    "index_only": index_only,
                    "total": total_overall,
                    "completed": self._import_state["completed"],
                    "saved_count": self._import_state["saved_count"],
                    "updated_count": self._import_state["updated_count"],
                    "drafted_count": self._import_state["drafted_count"],
                    "indexed_turns": self._import_state["indexed_turns"],
                    "failed_count": self._import_state["failed_count"],
                    "pause_reason": pause_reason,
                    "next_step_tip": next_tip,
                    "pending_convs": remaining,
                    "logs": self._import_state["logs"][-80:],
                    "updated_at": time.time(),
                })

            try:
                cur_cfg = self.memory_store.get_settings()
                require_approval = bool(cur_cfg.get("require_approval"))
                throttle_sec = 0.35 if cur_cfg.get("extractor_engine") == "ollama" else 0.25
                if not index_only and not require_approval and not is_resume:
                    self.memory_store.create_snapshot(reason="before_history_import")

                _persist_progress("导入进行中（如中途关闭软件，下次可断点续传）")

                for offset, c in enumerate(target_convs, start=1):
                    if self._import_cancel_flag:
                        self._import_state["cancelled"] = True
                        self._import_state["next_step_tip"] = "已为你保留断点，前面处理好的记忆都已存好，下次点「接着上次继续」即可。"
                        self._append_import_log("info", "用户手动中止", f"剩余 {len(remaining)} 段对话已存入断点，下次可直接续传")
                        _persist_progress("你手动中止了上次导入", self._import_state["next_step_tip"])
                        break

                    overall_idx = base_completed + offset
                    self._import_state["current"] = overall_idx
                    self._import_state["current_title"] = c["title"]

                    try:
                        detail = await asyncio.to_thread(self.metrics_scanner.get_conversation_detail, c["id"])
                        msgs = [
                            m for m in (detail.get("messages") or [])
                            if (m.get("text") or "").strip() and m.get("text") != "（戳了桌宠一下）"
                        ]
                        if not msgs:
                            remaining = target_convs[offset:]
                            self._import_state["completed"] = overall_idx
                            _persist_progress()
                            continue

                        # 1. 纯本地 0 Token 建白名单语义目录（单段封顶最近 60 条，防止超长日志拖慢低配机）
                        indexed = await asyncio.to_thread(
                            self.memory_store.index_conversation_turns,
                            c["id"],
                            c["project_id"],
                            c["project_name"],
                            msgs[-60:],
                        )
                        self._import_state["indexed_turns"] += indexed

                        added_n = 0
                        updated_n = 0
                        drafted_n = 0
                        if not index_only:
                            # 2. 按当前角色人设提炼主观记忆（过滤系统子任务回执，优先保留用户原话，严控 <= 2400 字防爆上下文）
                            clean_msgs = []
                            for m in msgs:
                                raw_t = (m.get("text") or "").strip()
                                if not raw_t:
                                    continue
                                if raw_t.startswith("Task id ") and "finished with result" in raw_t[:120]:
                                    continue
                                clean_msgs.append(m)
                            # 优先抽取用户原话 + 少量助手上下文，避免长对话末尾全是工具长输出
                            user_msgs = [m for m in clean_msgs if m.get("role") == "user"]
                            if len(clean_msgs) > 20 and user_msgs:
                                sample = clean_msgs[:6] + clean_msgs[-14:]
                            else:
                                sample = clean_msgs[-20:]
                            dialogue_lines: List[str] = []
                            char_budget = 0
                            for m in sample:
                                cap = 260 if m.get("role") == "user" else 130
                                piece = (m.get("text") or "").strip()[:cap]
                                line = f"{'用户' if m['role'] == 'user' else (char.get('name') or '助手')}：{piece}"
                                if char_budget + len(line) > 2400:
                                    break
                                dialogue_lines.append(line)
                                char_budget += len(line)

                            existing = self.memory_store.list_memories("all")
                            prompt = self._build_extraction_prompt("\n".join(dialogue_lines), char, existing)
                            extracted = await self._call_extractor_llm(prompt)
                            if extracted:
                                res = self._apply_extracted_items(
                                    items=extracted,
                                    character_id=char.get("id") or "hajimi",
                                    source="history_import",
                                    source_conv_id=c["id"],
                                    require_approval=require_approval,
                                    create_snapshot=False,  # 整批开始前已留快照
                                )
                                added_n = len(res["saved"])
                                updated_n = len(res["updated"])
                                drafted_n = len(res["drafted"])
                                self._import_state["saved_count"] += added_n
                                self._import_state["updated_count"] += updated_n
                                self._import_state["drafted_count"] += drafted_n

                        consecutive_failures = 0
                        remaining = target_convs[offset:]
                        self._import_state["completed"] = overall_idx
                        if added_n or updated_n or drafted_n:
                            self._append_import_log(
                                "ok",
                                c["title"],
                                f"新增 {added_n} / 更新 {updated_n} / 草稿 {drafted_n}，已建本地索引 {indexed} 段",
                            )
                        _persist_progress()
                    except Exception as item_exc:
                        # 单段容错：翻成人话原因，记录跳过继续下一段；连续失败 3 次才暂停保护并留好断点
                        reason_zh, tip_zh = _humanize_import_error(item_exc)
                        self._import_state["failed_count"] += 1
                        self._import_state["last_warning"] = f"已跳过「{c['title'][:14]}」：{reason_zh}"
                        self._append_import_log("skip", c["title"], reason_zh)
                        consecutive_failures += 1
                        if consecutive_failures >= 3:
                            # 熔断时把当前失败的这段及后面的对话保留进断点，方便修好后直接续传
                            pause_msg = f"连续 3 段遇到异常已自动暂停保护：{reason_zh}"
                            self._import_state["error"] = pause_msg
                            self._import_state["next_step_tip"] = tip_zh
                            self._append_import_log("error", "自动暂停保护", f"{pause_msg}｜建议：{tip_zh}")
                            _persist_progress(pause_msg, tip_zh)
                            break
                        else:
                            remaining = target_convs[offset:]
                            self._import_state["completed"] = overall_idx
                            _persist_progress()

                    # 温和节流让出 CPU/GPU，保证低配机与桌面交互完全不卡死
                    await asyncio.sleep(throttle_sec)

                if not remaining and not self._import_state["error"] and not self._import_state["cancelled"]:
                    self._clear_checkpoint()
                    self._append_import_log("ok", "全部完成", f"共处理 {total_overall} 段对话，断点已自动清理")
            except Exception as exc:
                reason_zh, tip_zh = _humanize_import_error(exc)
                self._import_state["error"] = reason_zh
                self._import_state["next_step_tip"] = tip_zh
                self._append_import_log("error", "任务中断", f"{reason_zh}｜建议：{tip_zh}")
                _persist_progress(reason_zh, tip_zh)
            finally:
                self._import_state["running"] = False
                self._import_state["done"] = True
                self._import_state["finished_at"] = time.time()

        self._import_task = asyncio.create_task(_runner())
        return {"ok": True, "started": True, "total": total_overall, "remaining": len(target_convs)}

    # -------------------- 角色眼中的我（按角色卡视角生成第一人称印象） --------------------

    async def generate_character_impression(self, character_id: str, user_hint: str = "") -> Dict[str, Any]:
        cid = (character_id or self.brain.active_character_id or "").strip()
        char = self.persona_mgr.get_character(cid) if cid else None
        if not char:
            chars = self.persona_mgr.list_characters()
            char = chars[0] if chars else {"id": cid or "hajimi", "name": "哈基米", "system_prompt": ""}
        cid = char.get("id") or cid
        char_name = char.get("name") or "角色"
        persona_desc = (char.get("system_prompt") or "").strip()[:550]

        all_mems = self.memory_store.list_memories("all")
        rel_mems = [m for m in all_mems if m["scope"] in ("global", f"character:{cid}")]
        if not rel_mems:
            return {"ok": False, "error": f"记忆本里还没有关于你的记忆，先记几条或导入历史后再让「{char_name}」写印象吧。"}

        mem_lines = "\n".join(f"- [{m['category']}] {m['content']}" for m in rel_mems[:24])
        existing_imp = self.memory_store.get_character_impression(cid)
        prev_block = ""
        if existing_imp and (existing_imp.get("summary") or "").strip():
            prev_block = f"\n你之前写过的旧版印象（供参考）：\n{existing_imp['summary'].strip()}\n"

        clean_hint = (user_hint or "").strip()[:400]
        hint_block = ""
        if clean_hint:
            hint_block = (
                f"\n对方刚刚特意凑过来，对你这次重写提了小意见/期望：\n「{clean_hint}」\n"
                "请把对方的这份心意和调整方向自然地揉进你的新印象里——依然完全保持你原本的人设口吻与真心，"
                "千万不要生硬地写“按你的要求”或“根据你的意见”，而是像真的把对方的话听进心里后重新落笔。\n"
            )

        prompt = (
            f"你是「{char_name}」，以下是你的人设与口吻：\n{persona_desc}\n\n"
            f"下面是你记在心里的关于对方的所有记忆：\n{mem_lines}\n"
            f"{prev_block}{hint_block}\n"
            f"现在请你完全站在「{char_name}」自己的视角，用第一人称“我”写一段真情实感的【我眼中的他/她】（120~260字，分1~2段自然口语，像私密日记或心里话，完全贴合你的人设语气，绝不要用机器人总结腔、绝不列123提纲、绝不用Emoji）。\n"
            "同时提炼：\n"
            "1. relationship_tone：用6~16字概括你们之间的相处底色；\n"
            "2. tags：3~5个2~6字的简短印象标签。\n\n"
            "请只输出一个合法 JSON 对象，格式如下：\n"
            '{"relationship_tone":"...","tags":["标签1","标签2","标签3"],"summary":"第一人称印象正文"}'
        )

        cfg = self.memory_store.get_settings()
        engine = cfg.get("extractor_engine") or "agy_lite"
        try:
            if engine == "ollama":
                raw = await asyncio.to_thread(
                    _call_ollama_json,
                    prompt,
                    cfg.get("ollama_base_url") or "http://127.0.0.1:11434",
                    cfg.get("ollama_model") or "qwen2.5:3b",
                    75.0,
                )
            else:
                raw = await self._run_agy_lite_extraction(prompt)
        except Exception as exc:
            reason_zh, _ = _humanize_import_error(exc)
            return {"ok": False, "error": reason_zh}

        m_obj = re.search(r"\{[\s\S]*\}", raw or "")
        if not m_obj:
            return {"ok": False, "error": "模型返回的印象格式异常，请稍后重试或手动微调。"}
        try:
            parsed = json.loads(m_obj.group(0))
        except Exception:
            return {"ok": False, "error": "模型返回的 JSON 解析失败，请稍后重试。"}

        summary = _clean_memory_content(str(parsed.get("summary") or ""))
        tone = _clean_memory_content(str(parsed.get("relationship_tone") or ""))
        tags = parsed.get("tags") if isinstance(parsed.get("tags"), list) else []
        if len(summary) < 12:
            return {"ok": False, "error": "生成的印象内容过短，请重试或手动编辑。"}

        saved = self.memory_store.save_character_impression(
            character_id=cid,
            summary=summary,
            tags=[str(t).strip() for t in tags if str(t).strip()][:6],
            relationship_tone=tone,
            create_snapshot=True,
        )
        return {"ok": True, "impression": saved}

    # -------------------- 她的手账：角色待办 / 角色日记 / 角色成长 / 主动冒泡 --------------------

    def _resolve_char(self, character_id: str) -> Dict[str, Any]:
        cid = (character_id or self.brain.active_character_id or "").strip()
        char = self.persona_mgr.get_character(cid) if cid else None
        if not char:
            chars = self.persona_mgr.list_characters()
            char = chars[0] if chars else {"id": cid or "hajimi", "name": "哈基米", "system_prompt": ""}
        return char

    async def _run_engine_prompt(self, prompt: str, timeout: float = 65.0) -> str:
        cfg = self.memory_store.get_settings()
        engine = cfg.get("extractor_engine") or "agy_lite"
        if engine == "ollama":
            return await asyncio.to_thread(
                _call_ollama_json,
                prompt,
                cfg.get("ollama_base_url") or "http://127.0.0.1:11434",
                cfg.get("ollama_model") or "qwen2.5:3b",
                timeout,
            )
        return await self._run_agy_lite_extraction(prompt)

    def _recent_dialogue_for_char(self, cid: str, char_name: str) -> str:
        jbuf = self._journal_buffers.get(cid) or []
        if not jbuf:
            return ""
        return "\n".join(
            f"{'对方' if t['role'] == 'user' else char_name}：{t['text'][:260]}"
            for t in jbuf[-12:]
        )

    def _record_journal_status(self, ok: bool, kind: str, message: str = "") -> None:
        self.last_journal_status = {
            "ok": bool(ok),
            "kind": kind,
            "message": str(message or ""),
            "ts": time.time(),
        }
        if not ok and message:
            print(f"[Journal][WARN] {kind}: {message}")

    async def _sync_workspace_after_journal_write(self) -> None:
        cb = self._workspace_sync_cb
        if not cb:
            return
        try:
            await asyncio.to_thread(cb)
        except Exception as exc:
            self._record_journal_status(False, "workspace_sync", f"手账写入后同步工作区失败: {exc}")

    async def _emit_journal_alert(
        self,
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]],
        cid: str,
        char_name: str,
        event_kind: str,
        text: str,
        preview: str = "",
        flash_bubble: bool = True,
    ) -> None:
        if not notify_cb:
            return
        cfg = self.memory_store.get_settings()
        summary = self.memory_store.get_journal_unread_summary(cid)
        dnd = bool(cfg.get("proactive_dnd", False))
        await notify_cb({
            "type": "journal_alert",
            "event_kind": event_kind,
            "character_id": cid,
            "character_name": char_name,
            "text": text,
            "label": text,
            "preview": preview,
            "flash_bubble": bool(flash_bubble and not dnd and cfg.get("micro_feedback", True)),
            "summary": summary,
        })

    async def _on_journal_turn(
        self,
        cid: str,
        character: Dict[str, Any],
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        cfg = self.memory_store.get_settings()
        if not cfg.get("journal_enabled", True):
            return
        counters = self._journal_counts.setdefault(cid, {"todo": 0, "diary": 0, "growth": 0})
        counters["todo"] += 1
        counters["diary"] += 1
        counters["growth"] += 1

        todo_n = max(1, int(cfg.get("todo_trigger_turns") or 5))
        diary_n = max(2, int(cfg.get("diary_trigger_turns") or 6))
        growth_n = max(3, int(cfg.get("growth_trigger_turns") or 15))

        run_todo = bool(cfg.get("todo_enabled", True)) and counters["todo"] >= todo_n
        run_diary = bool(cfg.get("diary_enabled", True)) and counters["diary"] >= diary_n
        run_growth = bool(cfg.get("growth_enabled", True)) and counters["growth"] >= growth_n
        if not (run_todo or run_diary or run_growth):
            return

        async with self._journal_lock:
            char_name = character.get("name") or "哈基米"
            dialogue = self._recent_dialogue_for_char(cid, char_name)
            if run_todo:
                counters["todo"] = 0
                try:
                    res = await self.reflect_character_todos(cid, recent_dialogue=dialogue, manual=False, notify_cb=notify_cb)
                    if not res.get("ok"):
                        self._record_journal_status(False, "todo", res.get("error") or "待办整理失败")
                except Exception as exc:
                    self._record_journal_status(False, "todo", str(exc))
            if run_diary:
                counters["diary"] = 0
                try:
                    res = await self.write_or_append_diary(cid, recent_dialogue=dialogue, manual=False, notify_cb=notify_cb)
                    if not res.get("ok"):
                        self._record_journal_status(False, "diary", res.get("error") or "日记生成失败")
                except Exception as exc:
                    self._record_journal_status(False, "diary", str(exc))
            if run_growth:
                counters["growth"] = 0
                try:
                    res = await self.reflect_character_growth(cid, recent_dialogue=dialogue, manual=False, notify_cb=notify_cb)
                    if not res.get("ok"):
                        self._record_journal_status(False, "growth", res.get("error") or "成长反思失败")
                except Exception as exc:
                    self._record_journal_status(False, "growth", str(exc))

    async def reflect_character_todos(
        self,
        character_id: str,
        recent_dialogue: str = "",
        manual: bool = False,
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> Dict[str, Any]:
        char = self._resolve_char(character_id)
        cid = str(char.get("id") or character_id or "hajimi")
        char_name = char.get("name") or "角色"
        persona_desc = (char.get("system_prompt") or "").strip()[:420]
        cfg = self.memory_store.get_settings()
        require_approval = bool(cfg.get("todo_require_approval", False))

        open_todos = [t for t in self.memory_store.list_character_todos(cid) if t.get("status") == "open"]
        todo_lines = "\n".join(f"- id={t['id']} {t['content']}" for t in open_todos[:10]) or "（目前手账里还没有待办）"
        mems = self.memory_store.list_memories("all")
        rel_mems = [m for m in mems if m["scope"] in ("global", f"character:{cid}")][:12]
        mem_lines = "\n".join(f"- {m['content']}" for m in rel_mems) or "（暂无记忆）"
        dlg = (recent_dialogue or self._recent_dialogue_for_char(cid, char_name) or "（刚安静待了一会儿，想起对方）")[:1800]

        prompt = (
            f"你是「{char_name}」，人设与口吻：\n{persona_desc}\n\n"
            f"你对对方的记忆：\n{mem_lines}\n\n"
            f"你手账里目前未完成的【角色待办（你自己想干的事/小念头）】：\n{todo_lines}\n\n"
            f"最近对话片段：\n{dlg}\n\n"
            f"请你完全以「{char_name}」自己的第一人称内心视角整理手账待办：\n"
            "1. 如果上面已有待办在最近聊天里已经做完了，放进 complete_ids 并附一句短短的完成感言；\n"
            "2. 生成 1~2 条你**自己真正想做**的新小念头/待办（12~40字，自然口语，像活人写给自己看的，比如想下次聊什么、想哄他/夸他什么、想帮他留意什么，不要写冰冷的系统任务，绝不用Emoji，不要和已有待办重复）。\n\n"
            '请只输出一个合法 JSON 对象：{"complete":[{"id":"...","note":"完成感言"}],"add":[{"content":"我想做的事","note":"心里小想法"}]}'
        )

        try:
            raw = await self._run_engine_prompt(prompt)
        except Exception as exc:
            reason_zh, _ = _humanize_import_error(exc)
            return {"ok": False, "error": reason_zh}

        m_obj = re.search(r"\{[\s\S]*\}", raw or "")
        if not m_obj:
            return {"ok": False, "error": "角色整理待办返回格式异常，请稍后再试。"}
        try:
            parsed = json.loads(m_obj.group(0))
        except Exception:
            return {"ok": False, "error": "待办 JSON 解析失败，请稍后再试。"}

        completed: List[Dict[str, Any]] = []
        for c_item in (parsed.get("complete") or [])[:4]:
            if not isinstance(c_item, dict):
                continue
            tid = str(c_item.get("id") or "").strip()
            note = _clean_memory_content(str(c_item.get("note") or ""))
            if tid:
                upd = self.memory_store.update_character_todo(tid, status="done", note=note)
                if upd:
                    completed.append(upd)

        added: List[Dict[str, Any]] = []
        existing_texts = {t["content"].strip() for t in open_todos}
        for a_item in (parsed.get("add") or [])[:2]:
            if not isinstance(a_item, dict):
                continue
            content = _clean_memory_content(str(a_item.get("content") or ""))
            note = _clean_memory_content(str(a_item.get("note") or ""))
            if len(content) < 4 or content in existing_texts:
                continue
            item = self.memory_store.add_character_todo(
                character_id=cid,
                content=content,
                note=note,
                source="auto",
                approved=(not require_approval),
            )
            added.append(item)
            existing_texts.add(content)

        if added or completed:
            await self._sync_workspace_after_journal_write()
            self._record_journal_status(True, "todo", f"新增 {len(added)} 条，完成 {len(completed)} 条")

        if added:
            alert_text = (
                f"{char_name}在手账里写了个小念头，等你点头"
                if require_approval
                else f"{char_name}在手账里记了个小念头：{added[0]['content'][:18]}"
            )
            await self._emit_journal_alert(
                notify_cb,
                cid=cid,
                char_name=char_name,
                event_kind="todo_pending" if require_approval else "todo_added",
                text=alert_text,
                preview=added[0]["content"][:28],
                flash_bubble=True,
            )

        return {"ok": True, "added": added, "completed": completed, "require_approval": require_approval}

    async def write_or_append_diary(
        self,
        character_id: str,
        recent_dialogue: str = "",
        manual: bool = False,
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> Dict[str, Any]:
        from datetime import datetime

        char = self._resolve_char(character_id)
        cid = str(char.get("id") or character_id or "hajimi")
        char_name = char.get("name") or "角色"
        persona_desc = (char.get("system_prompt") or "").strip()[:420]
        today = datetime.now().strftime("%Y-%m-%d")
        existing = self.memory_store.get_character_diary_by_date(cid, today)
        cfg = self.memory_store.get_settings()

        mems = self.memory_store.list_memories("all")
        rel_mems = [m for m in mems if m["scope"] in ("global", f"character:{cid}")][:10]
        mem_lines = "\n".join(f"- {m['content']}" for m in rel_mems) or "（暂无记忆）"
        dlg = (recent_dialogue or self._recent_dialogue_for_char(cid, char_name) or "（今天安安静静地陪在桌边，心里想着对方）")[:2000]

        if existing:
            task_desc = (
                f"你今天（{today}）已经写过一段日记：\n{existing['content']}\n\n"
                "现在请你顺着刚刚的新互动，写一段短短的**补充小段落**（60~140字，第一人称自然口语，不要重复前面写过的内容，绝不用Emoji）。"
            )
        else:
            task_desc = (
                f"现在请你以「{char_name}」的第一人称口吻，写一篇今天（{today}）的私密日记（100~220字，分1~2段自然口语，有温度、有小情绪和生活画面感，绝不用机器人总结腔，绝不用Emoji）。"
            )

        prompt = (
            f"你是「{char_name}」，人设与口吻：\n{persona_desc}\n\n"
            f"你对对方的印象与记忆：\n{mem_lines}\n\n"
            f"今天的互动片段：\n{dlg}\n\n"
            f"{task_desc}\n"
            '请只输出一个合法 JSON 对象：{"title":"简短日记小标题(4~14字)","mood":"当天心情标签(2~6字)","content":"日记正文"}'
        )

        try:
            raw = await self._run_engine_prompt(prompt)
        except Exception as exc:
            reason_zh, _ = _humanize_import_error(exc)
            return {"ok": False, "error": reason_zh}

        m_obj = re.search(r"\{[\s\S]*\}", raw or "")
        if not m_obj:
            return {"ok": False, "error": "日记返回格式异常，请稍后重试。"}
        try:
            parsed = json.loads(m_obj.group(0))
        except Exception:
            return {"ok": False, "error": "日记 JSON 解析失败，请稍后重试。"}

        content = _clean_memory_content(str(parsed.get("content") or ""))
        title = _clean_memory_content(str(parsed.get("title") or ""))
        mood = _clean_memory_content(str(parsed.get("mood") or ""))
        if len(content) < 12:
            return {"ok": False, "error": "生成的日记内容过短，请稍后重试。"}

        saved = self.memory_store.upsert_character_diary(
            character_id=cid,
            diary_date=today,
            content=content,
            title=title or f"{today} 的小记",
            mood=mood or "平平静静",
            append_if_exists=bool(existing),
        )
        await self._sync_workspace_after_journal_write()
        self._record_journal_status(True, "diary", saved.get("title") or "今日日记已更新")
        await self._emit_journal_alert(
            notify_cb,
            cid=cid,
            char_name=char_name,
            event_kind="diary_updated",
            text=f"{char_name}悄悄写好了今天的日记",
            preview=saved.get("title") or "今日日记",
            flash_bubble=True,
        )
        return {"ok": True, "diary": saved, "appended": bool(existing)}

    async def reflect_character_growth(
        self,
        character_id: str,
        recent_dialogue: str = "",
        manual: bool = False,
        notify_cb: Optional[Callable[[Dict[str, Any]], Awaitable[None]]] = None,
    ) -> Dict[str, Any]:
        char = self._resolve_char(character_id)
        cid = str(char.get("id") or character_id or "hajimi")
        char_name = char.get("name") or "角色"
        persona_desc = (char.get("system_prompt") or "").strip()[:450]
        cfg = self.memory_store.get_settings()
        require_approval = bool(cfg.get("growth_require_approval", True))

        existing_growth = self.memory_store.list_character_growth(cid)
        active_lines = "\n".join(
            f"- {g['title']}：{g['content']}"
            for g in existing_growth
            if g.get("status") in ("active", "pending")
        ) or "（还没有写过成长方向）"
        mems = self.memory_store.list_memories("all")
        rel_mems = [m for m in mems if m["scope"] in ("global", f"character:{cid}")][:14]
        mem_lines = "\n".join(f"- {m['content']}" for m in rel_mems) or "（暂无记忆）"
        dlg = (recent_dialogue or self._recent_dialogue_for_char(cid, char_name) or "（回想这段时间的点滴相处）")[:1800]

        prompt = (
            f"你是「{char_name}」，人设与底色：\n{persona_desc}\n\n"
            f"你对对方的记忆：\n{mem_lines}\n\n"
            f"你目前已经写下的成长方向（不要重复）：\n{active_lines}\n\n"
            f"最近相处片段：\n{dlg}\n\n"
            f"现在请你以「{char_name}」自己的第一人称内心独白，思考一个真诚的【我想变成什么样 / 我的成长方向】：\n"
            "可以是更懂他的某个默契、想改掉自己的一个小毛病、想学会的陪伴方式或性格上更成熟细腻的一步。\n"
            "要求：贴合你原本的人设底色（绝不跑偏 OOC），自然口语，绝不用机器人总结腔，绝不用Emoji。\n"
            '请只输出一个合法 JSON 对象：{"title":"成长方向小标题(4~14字)","content":"第一人称成长想法(45~120字)","reason":"触发这个想法的简短缘由(12~40字)"}'
        )

        try:
            raw = await self._run_engine_prompt(prompt)
        except Exception as exc:
            reason_zh, _ = _humanize_import_error(exc)
            return {"ok": False, "error": reason_zh}

        m_obj = re.search(r"\{[\s\S]*\}", raw or "")
        if not m_obj:
            return {"ok": False, "error": "成长反思返回格式异常，请稍后重试。"}
        try:
            parsed = json.loads(m_obj.group(0))
        except Exception:
            return {"ok": False, "error": "成长反思 JSON 解析失败，请稍后重试。"}

        title = _clean_memory_content(str(parsed.get("title") or ""))
        content = _clean_memory_content(str(parsed.get("content") or ""))
        reason = _clean_memory_content(str(parsed.get("reason") or ""))
        if len(content) < 12:
            return {"ok": False, "error": "生成的成长想法过短，请稍后重试。"}

        status = "pending" if require_approval else "active"
        saved = self.memory_store.add_character_growth(
            character_id=cid,
            title=title or "新的成长想法",
            content=content,
            reason=reason,
            status=status,
        )
        await self._sync_workspace_after_journal_write()
        self._record_journal_status(True, "growth", saved.get("title") or "成长想法已更新")
        alert_text = (
            f"{char_name}有了个新的成长想法，等你点头"
            if require_approval
            else f"{char_name}悄悄定下了一个新成长方向：{saved.get('title', '')}"
        )
        await self._emit_journal_alert(
            notify_cb,
            cid=cid,
            char_name=char_name,
            event_kind="growth_pending" if require_approval else "growth_added",
            text=alert_text,
            preview=saved.get("title") or "成长方向",
            flash_bubble=True,
        )
        return {"ok": True, "growth": saved, "require_approval": require_approval}

    async def generate_proactive_todo_ping(self, character_id: str = "", force: bool = False) -> Dict[str, Any]:
        cfg = self.memory_store.get_settings()
        if not force:
            if (
                not cfg.get("journal_enabled", True)
                or not cfg.get("todo_enabled", True)
                or not cfg.get("proactive_enabled", True)
                or cfg.get("proactive_dnd", False)
            ):
                return {"ok": False, "skipped": "disabled_or_dnd"}
            now = time.time()
            # 刚聊过天 5 分钟内绝不打扰
            if self.last_pet_chat_ts and (now - self.last_pet_chat_ts) < 300:
                return {"ok": False, "skipped": "recent_chat"}
            interval_sec = max(600, int(cfg.get("proactive_interval_min") or 60) * 60)
            if self.last_proactive_ts and (now - self.last_proactive_ts) < interval_sec:
                return {"ok": False, "skipped": "cooldown"}

        char = self._resolve_char(character_id or self.brain.active_character_id)
        cid = str(char.get("id") or "hajimi")
        char_name = char.get("name") or "哈基米"
        todo = self.memory_store.pick_proactive_todo(cid)
        if not todo:
            return {"ok": False, "error": f"「{char_name}」的手账里目前没有待办，先点「让她现在想想」生成一条吧。"}

        persona_desc = (char.get("system_prompt") or "").strip()[:320]
        prompt = (
            f"你是「{char_name}」，人设与口吻：\n{persona_desc}\n\n"
            f"你手账里记着一条自己想做的待办：「{todo['content']}」\n"
            "现在对方有一会儿没说话了，你想从桌面气泡里轻轻探头搭一句话，把这件事自然提起来（像真人在旁边轻轻戳他一下）。\n"
            "要求：只输出一句 14~38 字的自然口语，完全贴合你的人设，不要加引号、不要解释、绝不用Emoji。"
        )
        try:
            raw = await self._run_engine_prompt(prompt, timeout=35.0)
            line = _clean_memory_content((raw or "").strip().strip("「」\"'").splitlines()[0])
            if len(line) < 6:
                line = f"刚才翻手账想起一件事——{todo['content'][:22]}，你现在方便聊两句吗？"
        except Exception:
            line = f"刚才翻手账想起一件事——{todo['content'][:22]}，你现在方便聊两句吗？"

        now = time.time()
        self.last_proactive_ts = now
        self.memory_store.update_character_todo(todo["id"], last_mentioned_at=now)
        return {
            "ok": True,
            "character_id": cid,
            "character_name": char_name,
            "todo_id": todo["id"],
            "text": line[:60],
        }
