"""
角色管理、AGY 主 Agent、项目边界权限与双层技能库统一管理模块
设计原则：
1. 以「角色卡」为唯一一级实体（packs/personas/*.json）：
   - 每个角色卡必须绑定一个核心 AGY 项目（新建时默认自动在本机 AGY 创建独立同名项目）；
   - 启动时自动确保内置模板角色卡（「哈基米」「大肥鱼」）均已正确初始化并绑定 AGY 项目。
2. 项目可见范围权限（project_scope，与右键「纯陪伴/只读/完全体」动作能力权限正交不冲突）：
   - single：默认仅可见自己的专属项目；
   - multi：可见专属项目 + 白名单勾选的多个授权项目；
   - global：全局可见，可跨项目访问 AGY 全部项目。
3. 配套 AGY 主 Agent（base_agent）：
   - 空字符串表示跟随「AGY 默认 Agent」；
   - 可手动指定任意本机 AGY 主 Agent（~/.gemini/config/agents/*.md），并支持前端原地查看与安全写回 .md。
4. 双层技能库（与 AGY 桌面端原生目录 100% 同步）：
   - 公共技能库（Global）：~/.gemini/config/skills/<id>/SKILL.md，全局共享，支持按角色快捷勾选启停及增删改；
   - 项目技能库（Project）：<项目目录>/.agents/skills/<id>/SKILL.md，仅跟随当前角色/项目生效，支持快捷勾选启停及增删改。
"""
import hashlib
import json
import os
import re
import shutil
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backup_manager import BackupManager


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
WORKSPACES_DIR = DATA_DIR / "workspaces"
AGENTS_MD_PROFILES_DIR = DATA_DIR / "agents_md_profiles"
PERSONAS_DIR = PROJECT_ROOT / "packs" / "personas"
AGENT_BINDINGS_PATH = DATA_DIR / "agy_agent_bindings.json"

USER_HOME = Path.home()
AGY_AGENTS_DIR = USER_HOME / ".gemini" / "config" / "agents"
AGY_PROJECTS_DIR = USER_HOME / ".gemini" / "config" / "projects"
AGY_SKILLS_DIR = USER_HOME / ".gemini" / "config" / "skills"
AGY_RULES_DIR = USER_HOME / ".gemini" / "config" / "rules"
DEFAULT_AGY_PROJECTS_ROOT = Path(os.environ.get("AGY_PROJECTS_ROOT", str(Path.home() / "AGY")))

INTERNAL_HAJIMI_PROFILES = {"hajimi-companion", "hajimi-readonly", "hajimi-full"}
VALID_SCOPES = {"single", "multi", "global"}
VALID_RULE_TRIGGERS = {"always_on", "model_decision", "glob", "manual"}


def _parse_frontmatter(md_text: str) -> Tuple[Dict[str, Any], str, str]:
    """轻量解析 Markdown 顶部 YAML frontmatter，返回 (meta, raw_frontmatter, body)"""
    text = (md_text or "").lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, "", text
    m = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*\r?\n?(.*)$", text, re.S)
    if not m:
        return {}, "", text
    raw_fm, body = m.group(1), m.group(2)
    meta: Dict[str, Any] = {}
    current_list_key: Optional[str] = None
    for line in raw_fm.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key:
            meta.setdefault(current_list_key, []).append(stripped[2:].strip().strip("'\""))
            continue
        if ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            v = v.strip()
            if not v:
                current_list_key = k
                meta[k] = []
            else:
                current_list_key = None
                if v.lower() == "true":
                    meta[k] = True
                elif v.lower() == "false":
                    meta[k] = False
                else:
                    meta[k] = v.strip("'\"")
    return meta, raw_fm, body.strip()


def _slugify_id(name: str) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-").lower()
    if len(ascii_part) >= 2:
        return ascii_part[:28]
    import time
    return f"role-{int(time.time() * 1000) % 10000000}"


def _path_to_agy_folder_uri(p: Path) -> str:
    resolved = p.resolve()
    posix = resolved.as_posix()
    if len(posix) >= 2 and posix[1] == ":":
        drive = posix[0].lower()
        rest = urllib.parse.quote(posix[2:], safe="/")
        return f"file:///{drive}%3A{rest}"
    return "file://" + urllib.parse.quote(posix, safe="/")


def _agy_folder_uri_to_path(uri: str) -> Optional[Path]:
    if not uri or not uri.startswith("file://"):
        return None
    raw = urllib.parse.unquote(uri[len("file://"):])
    # Windows "/" -> ""
    if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
        raw = raw[1:]
    try:
        return Path(raw)
    except Exception:
        return None


class PersonaManager:
    def __init__(self) -> None:
        PERSONAS_DIR.mkdir(parents=True, exist_ok=True)
        WORKSPACES_DIR.mkdir(parents=True, exist_ok=True)
        AGY_PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        AGY_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        AGY_RULES_DIR.mkdir(parents=True, exist_ok=True)
        self.backups = BackupManager()
        self._ensure_default_roles()
        self._capture_initial_baselines()

    def _capture_initial_baselines(self) -> None:
        """首次自动留存内置角色、本机 AGY 主 Agent 及项目 AGENTS.md 的初始默认基线（防误改丢失）"""
        for cid in ("hajimi", "dafeiyu"):
            p = PERSONAS_DIR / f"{cid}.json"
            if p.exists():
                self.backups.ensure_default_snapshot("character", cid, p)
                try:
                    cdata = json.loads(p.read_text(encoding="utf-8"))
                    pid = str(cdata.get("agy_project_id") or "").strip()
                    folder = self.get_project_folder(pid)
                    if folder and (folder / "AGENTS.md").exists():
                        self.backups.ensure_default_snapshot("project_agents_md", pid, folder / "AGENTS.md")
                except Exception:
                    pass
        if AGY_AGENTS_DIR.exists():
            for md in AGY_AGENTS_DIR.glob("*.md"):
                if md.stem not in INTERNAL_HAJIMI_PROFILES:
                    self.backups.ensure_default_snapshot("agy_agent", md.stem, md)

    def ensure_workspace(self, char_id: str, preferred_name: Optional[str] = None) -> Path:
        if preferred_name and DEFAULT_AGY_PROJECTS_ROOT.exists():
            safe_name = re.sub(r'[<>:"/\\|?*]+', "_", preferred_name).strip(" .")
            if safe_name:
                ws = DEFAULT_AGY_PROJECTS_ROOT / safe_name
                ws.mkdir(parents=True, exist_ok=True)
                return ws
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "_", char_id).strip("_") or "default"
        ws = WORKSPACES_DIR / safe
        ws.mkdir(parents=True, exist_ok=True)
        return ws

    def _ensure_default_roles(self) -> None:
        """确保内置模板角色卡（「哈基米」「大肥鱼」）都是完整配置且强绑定 AGY 项目的标准角色卡"""
        try:
            projects = self.list_agy_projects()
            proj_by_id = {p["id"]: p for p in projects}
            proj_by_name = {p["name"]: p for p in projects}

            # 1. 哈基米：确保绑定到独立的「哈基米」AGY 项目，默认使用 AGY 默认 Agent
            hajimi_file = PERSONAS_DIR / "hajimi.json"
            if hajimi_file.exists():
                hdata = json.loads(hajimi_file.read_text(encoding="utf-8"))
                cur_pid = str(hdata.get("agy_project_id") or "").strip()
                changed = False
                if not cur_pid or cur_pid not in proj_by_id:
                    proj = proj_by_name.get("哈基米") or self.create_agy_project(
                        "哈基米", folder_path=self.ensure_workspace("hajimi", "哈基米")
                    )
                    hdata["agy_project_id"] = proj["id"]
                    changed = True
                if "project_scope" not in hdata:
                    hdata["project_scope"] = "single"
                    changed = True
                if "allowed_project_ids" not in hdata:
                    hdata["allowed_project_ids"] = []
                    changed = True
                if "disabled_global_skills" not in hdata:
                    hdata["disabled_global_skills"] = []
                    changed = True
                if "disabled_project_skills" not in hdata:
                    hdata["disabled_project_skills"] = []
                    changed = True
                if changed:
                    hajimi_file.write_text(json.dumps(hdata, ensure_ascii=False, indent=2), encoding="utf-8")

            # 2. 大肥鱼：若存在模板角色卡则补齐默认字段
            dafeiyu_file = PERSONAS_DIR / "dafeiyu.json"
            if dafeiyu_file.exists():
                ddata = json.loads(dafeiyu_file.read_text(encoding="utf-8"))
                dchanged = False
                if "disabled_global_skills" not in ddata:
                    ddata["disabled_global_skills"] = []
                    dchanged = True
                if "disabled_project_skills" not in ddata:
                    ddata["disabled_project_skills"] = []
                    dchanged = True
                if dchanged:
                    dafeiyu_file.write_text(json.dumps(ddata, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def list_agy_projects(self) -> List[Dict[str, str]]:
        """扫描本机 AGY 项目列表（~/.gemini/config/projects/*.json）"""
        projects: List[Dict[str, str]] = []
        if not AGY_PROJECTS_DIR.exists():
            return projects
        for f in sorted(AGY_PROJECTS_DIR.glob("*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                pid = str(data.get("id") or f.stem).strip()
                name = str(data.get("name") or pid).strip()
                res_list = (data.get("projectResources") or {}).get("resources") or []
                folder_uri = ""
                for r in res_list:
                    if isinstance(r, dict):
                        folder_uri = r.get("folderUri") or (r.get("gitFolder") or {}).get("folderUri") or ""
                        if folder_uri:
                            break
                folder_path = _agy_folder_uri_to_path(folder_uri)
                projects.append({
                    "id": pid,
                    "name": name,
                    "folder_uri": folder_uri,
                    "folder_path": str(folder_path) if folder_path else "",
                })
            except Exception:
                continue
        projects.sort(key=lambda x: x["name"])
        return projects

    def get_project_folder(self, project_id: str) -> Optional[Path]:
        if not project_id:
            return None
        for p in self.list_agy_projects():
            if p["id"] == project_id and p.get("folder_path"):
                return Path(p["folder_path"])
        return None

    def create_agy_project(self, name: str, folder_path: Optional[Path] = None) -> Dict[str, str]:
        """在本机 AGY 中真实新建一个项目（写入 ~/.gemini/config/projects/<uuid>.json）"""
        clean_name = (name or "").strip()
        if not clean_name:
            raise ValueError("项目名称不能为空")
        for existing in self.list_agy_projects():
            if existing["name"] == clean_name:
                return existing

        pid = str(uuid.uuid4())
        ws = folder_path or self.ensure_workspace(_slugify_id(clean_name), clean_name)
        ws.mkdir(parents=True, exist_ok=True)
        # 同步创建项目专属规则与技能目录，方便在 AGY 内直接识别
        (ws / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
        (ws / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
        folder_uri = _path_to_agy_folder_uri(ws)
        project_doc = {
            "id": pid,
            "name": clean_name,
            "projectResources": {
                "resources": [
                    {"folderUri": folder_uri}
                ]
            },
            "permissionGrants": {
                "v2Migrated": True
            },
            "settings": {},
            "isWorkspaceOnly": False,
        }
        AGY_PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
        (AGY_PROJECTS_DIR / f"{pid}.json").write_text(
            json.dumps(project_doc, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return {"id": pid, "name": clean_name, "folder_uri": folder_uri, "folder_path": str(ws)}

    def _scan_skills_in_dir(self, base_dir: Path, scope: str) -> List[Dict[str, str]]:
        skills: List[Dict[str, str]] = []
        if not base_dir or not base_dir.exists():
            return skills
        for skill_dir in sorted(base_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.exists():
                continue
            try:
                meta, _fm, body = _parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
                sid = str(meta.get("name") or skill_dir.name).strip()
                desc = str(meta.get("description") or "").strip()
                if not desc and body:
                    first_line = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
                    desc = first_line[:90]
                skills.append({
                    "id": skill_dir.name,
                    "name": sid,
                    "description": desc[:140] if desc else ("全局公共技能" if scope == "global" else "项目专属技能"),
                    "body": body,
                    "scope": scope,
                    "path": str(skill_md),
                })
            except Exception:
                continue
        return skills

    def list_skills(self) -> List[Dict[str, str]]:
        """返回全局公共技能库（~/.gemini/config/skills/）"""
        return self._scan_skills_in_dir(AGY_SKILLS_DIR, "global")

    def list_project_skills(self, project_id: str) -> List[Dict[str, str]]:
        """返回指定项目的专属技能库（<项目目录>/.agents/skills/）"""
        folder = self.get_project_folder(project_id)
        if not folder:
            return []
        return self._scan_skills_in_dir(folder / ".agents" / "skills", "project")

    def save_skill(
        self,
        scope: str,
        skill_id: str,
        name: str,
        description: str,
        body: str,
        project_id: str = "",
    ) -> Dict[str, str]:
        """新建或更新技能（直接写入全局 ~/.gemini/config/skills/ 或项目 <proj>/.agents/skills/）"""
        clean_name = (name or skill_id or "").strip()
        if not clean_name:
            raise ValueError("技能名称不能为空")
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (skill_id or clean_name)).strip("-").lower()
        if not slug:
            slug = _slugify_id(clean_name)

        if scope == "project":
            proj_folder = self.get_project_folder(project_id)
            if not proj_folder:
                raise ValueError("请先为角色绑定有效的 AGY 项目")
            base_dir = proj_folder / ".agents" / "skills"
        else:
            scope = "global"
            base_dir = AGY_SKILLS_DIR

        skill_dir = base_dir / slug
        skill_dir.mkdir(parents=True, exist_ok=True)
        clean_desc = (description or "").replace("\r", " ").replace("\n", " ").strip()
        md_content = f"---\nname: {clean_name}\ndescription: {clean_desc}\n---\n\n{(body or '').strip()}\n"
        skill_md = skill_dir / "SKILL.md"
        if skill_md.exists():
            self.backups.ensure_default_snapshot(f"skill_{scope}", slug, skill_md)
            self.backups.backup_file_before_change(f"skill_{scope}", slug, skill_md, reason="save")
        skill_md.write_text(md_content, encoding="utf-8")
        self.backups.ensure_default_snapshot(f"skill_{scope}", slug, skill_md)
        return {
            "id": slug,
            "name": clean_name,
            "description": clean_desc,
            "body": (body or "").strip(),
            "scope": scope,
            "path": str(skill_md),
        }

    def delete_skill(self, scope: str, skill_id: str, project_id: str = "") -> bool:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "", skill_id or "")
        if not safe:
            return False
        if scope == "project":
            proj_folder = self.get_project_folder(project_id)
            if not proj_folder:
                return False
            target = proj_folder / ".agents" / "skills" / safe
        else:
            target = AGY_SKILLS_DIR / safe
        if target.exists() and target.is_dir():
            skill_md = target / "SKILL.md"
            if skill_md.exists():
                self.backups.backup_file_before_change(f"skill_{scope}", safe, skill_md, reason="delete")
            shutil.rmtree(target, ignore_errors=True)
            return True
        return False

    def _build_default_agents_md(
        self, name: str, nickname: str = "主人", tagline: str = "", system_prompt: str = ""
    ) -> str:
        """为新建或缺少 AGENTS.md 的角色项目生成标准项目说明书骨架"""
        clean_name = (name or "新角色").strip()
        clean_nick = (nickname or "主人").strip()
        clean_tag = (tagline or "").strip()
        clean_prompt = (system_prompt or "").strip()
        lines = [
            f"# {clean_name} · 项目说明书（AGENTS.md）",
            "",
            "## 1. 身份与核心人设",
            f"你是用户的专属桌面伙伴与工作搭档「{clean_name}」，对用户的默认称呼是「{clean_nick}」。",
        ]
        if clean_tag:
            lines.append(f"一句话定位：{clean_tag}")
        if clean_prompt:
            lines.extend(["", "## 2. 性格、说话风格与核心职责", clean_prompt])
        else:
            lines.extend([
                "",
                "## 2. 性格、说话风格与核心职责",
                "在这里补充角色的性格特征、表达语气、核心分工与工作流约定。",
            ])
        lines.extend([
            "",
            "## 3. 项目工作边界",
            "- 本项目目录为当前角色的专属工作区，请优先围绕本项目内的资料、规则（`.agents/rules/`）与技能（`.agents/skills/`）开展工作。",
            "- 若需跨项目协作，请遵循角色管理中配置的项目可见范围权限。",
            "",
        ])
        return "\n".join(lines)

    def get_project_agents_md(self, project_id: str) -> Dict[str, Any]:
        """读取指定 AGY 项目根目录的 AGENTS.md"""
        folder = self.get_project_folder(project_id)
        if not folder:
            return {"exists": False, "path": "", "content": "", "project_id": project_id, "size": 0}
        md_file = folder / "AGENTS.md"
        if not md_file.exists():
            return {"exists": False, "path": str(md_file), "content": "", "project_id": project_id, "size": 0}
        try:
            content = md_file.read_text(encoding="utf-8", errors="replace")
            return {
                "exists": True,
                "path": str(md_file),
                "content": content,
                "project_id": project_id,
                "size": md_file.stat().st_size,
            }
        except Exception:
            return {"exists": False, "path": str(md_file), "content": "", "project_id": project_id, "size": 0}

    def save_project_agents_md(
        self,
        project_id: str,
        content: str,
        sync_active_profile: bool = True,
    ) -> Dict[str, Any]:
        """保存指定项目的 AGENTS.md（写入前自动备份并留存默认基线，并同步更新当前激活存档）"""
        folder = self.get_project_folder(project_id)
        if not folder:
            raise ValueError("请先为角色绑定有效的 AGY 项目")
        folder.mkdir(parents=True, exist_ok=True)
        md_file = folder / "AGENTS.md"
        if md_file.exists():
            self.backups.ensure_default_snapshot("project_agents_md", project_id, md_file)
            self.backups.backup_file_before_change("project_agents_md", project_id, md_file, reason="save")
        text = (content or "").rstrip() + "\n"
        md_file.write_text(text, encoding="utf-8")
        self.backups.ensure_default_snapshot("project_agents_md", project_id, md_file)
        if sync_active_profile:
            self._sync_content_to_active_agents_profile(project_id, text)
        return self.get_project_agents_md(project_id)

    def _agents_profile_dir(self, project_id: str) -> Path:
        pid = str(project_id or "").strip()
        safe = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "_", pid).strip("_")[:36] or "project"
        h = hashlib.sha1(pid.encode("utf-8")).hexdigest()[:8]
        d = AGENTS_MD_PROFILES_DIR / f"{safe}_{h}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _build_pure_rp_agents_md(self, folder: Path) -> str:
        folder_str = str(folder)
        return "\n".join([
            "# AGENTS.md",
            "",
            "> ## 工作区说明",
            f"> 当前目录为 `{folder_str}`。",
            "",
            "## 当前模式：纯净 RP 角色扮演与陪伴模式",
            "",
            "> 本模式专注于沉浸式角色扮演、自然陪伴与情境互动，不掺杂酒馆制卡、世界书编写、脚本调试或工程汇报。",
            "",
            "1. **默认启用沉浸 RP 与陪伴状态**：",
            "   - 开启对话时，自动读取并遵循 `.agents/skills/fiction-writing/SKILL.md` 与项目内人设规则，全天候保持角色沉浸感与情感连贯性。",
            "   - 始终以自然的第一人称口语互动，保持人物语气、情绪起伏、动作描写与立绘/语音配合。",
            "2. **纯净边界（绝不跳戏）**：",
            "   - 不主动输出 SillyTavern 角色卡模板、世界书 JSON、正则表达式、代码方案或工程步骤清单。",
            "   - 除非明确要求切回办事或查询资料，否则不出现路径、显存、后台状态、系统提示词等机器人汇报腔。",
            "3. **记忆与手账协同**：",
            "   - 日常陪伴中的重要约定、偏好、日记与小习惯均存放在本项目 `memory/` 目录（`shared_memory.md`、`role_memory.md`、`persona_state.md`、`diary.md`、`tasks.md`），按需静默读写，保持自然延续。",
            "   - 如需发送语音，遵循 `.agents/rules/voice-note.md` 与 `pet-voice-note` 技能规范，将声音情绪与当下剧情融合。",
            "",
        ])

    def _build_tavern_craft_agents_md(self, folder: Path) -> str:
        folder_str = str(folder)
        return "\n".join([
            "# AGENTS.md",
            "",
            "> ## 工作区说明",
            f"> 当前目录为 `{folder_str}`。",
            "",
            "## 当前模式：酒馆创作与制卡协作模式",
            "",
            "> 本模式专注于 SillyTavern 酒馆角色卡、世界书（Lorebook）、开场白、预设提示词与配套脚本的高效创作与打磨。",
            "",
            "1. **创作优先与结构化交付**：",
            "   - 在保留亲切默契协作语气的同时，以高效率、结构化的方式推进酒馆创作任务，不因冗长寒暄或无关剧情拖慢节奏。",
            "   - 编写角色卡设定、性格层、世界书词条、触发关键词、开场白与正则脚本时，直接给出清晰、规范、可直接导入或复制使用的成品结构。",
            "2. **一致性与文风质量**：",
            "   - 注重人物弧光、伏笔回收、词条触发优先级与 Token 预算控制，避免设定互相打架或空洞堆砌。",
            "   - 涉及长篇剧情段落或开场白润色时，可结合 `.agents/skills/fiction-writing/SKILL.md` 提升画面感与文笔张力。",
            "3. **工作区与文件协同**：",
            "   - 优先在本项目目录及已授权路径下读取参考卡片、草稿与资料，修改或导出文件时保持字段完整、格式严谨。",
            "   - 创作偏好与常用规范可记录于本项目 `memory/` 目录，方便多轮持续迭代。",
            "",
        ])

    def _load_agents_profile_index(self, project_id: str) -> Tuple[Path, Dict[str, Any]]:
        folder = self.get_project_folder(project_id)
        if not folder:
            raise ValueError("请先为角色绑定有效的 AGY 项目")
        pdir = self._agents_profile_dir(project_id)
        idx_file = pdir / "index.json"
        if idx_file.exists():
            try:
                data = json.loads(idx_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("profiles"), list) and data["profiles"]:
                    return pdir, data
            except Exception:
                pass

        # 首次初始化：完整保留现有 AGENTS.md 作为默认存档
        cur_md = self.get_project_agents_md(project_id)
        cur_content = str(cur_md.get("content") or "")
        now_ts = int(time.time())
        profiles: List[Dict[str, Any]] = []

        default_file = pdir / "default_mixed.md"
        default_file.write_text((cur_content.rstrip() + "\n") if cur_content.strip() else "", encoding="utf-8")
        profiles.append({
            "id": "default_mixed",
            "name": "综合模式（原默认）",
            "description": "完整保留当前原有的综合项目说明书",
            "updated_at": now_ts,
        })

        # 为哈基米项目自动预置「RP 陪伴模式」独立存档，便于随时切换
        folder_name_l = folder.name.lower()
        pid_l = str(project_id or "").lower()
        if "哈基米" in folder.name or "hajimi" in folder_name_l or "hajimi" in pid_l or "哈基米" in pid_l:
            pure_rp_content = self._build_pure_rp_agents_md(folder)
            (pdir / "pure_rp.md").write_text(pure_rp_content, encoding="utf-8")
            profiles.append({
                "id": "pure_rp",
                "name": "RP 陪伴模式",
                "description": "基于原文档去除酒馆创作内容，专注沉浸式 RP 扮演陪伴并完整保留工作助手能力",
                "updated_at": now_ts,
            })

        index_data = {
            "project_id": project_id,
            "active_profile_id": "default_mixed",
            "profiles": profiles,
        }
        idx_file.write_text(json.dumps(index_data, ensure_ascii=False, indent=2), encoding="utf-8")
        return pdir, index_data

    def _save_agents_profile_index(self, pdir: Path, index_data: Dict[str, Any]) -> None:
        (pdir / "index.json").write_text(
            json.dumps(index_data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def _sync_content_to_active_agents_profile(self, project_id: str, text: str) -> None:
        try:
            pdir, idx = self._load_agents_profile_index(project_id)
            active_id = str(idx.get("active_profile_id") or "").strip()
            if not active_id:
                return
            (pdir / f"{active_id}.md").write_text(text, encoding="utf-8")
            now_ts = int(time.time())
            for p in idx.get("profiles") or []:
                if p.get("id") == active_id:
                    p["updated_at"] = now_ts
                    break
            self._save_agents_profile_index(pdir, idx)
        except Exception:
            pass

    def list_agents_md_profiles(self, project_id: str) -> Dict[str, Any]:
        pdir, idx = self._load_agents_profile_index(project_id)
        active_id = str(idx.get("active_profile_id") or "")
        out_profiles: List[Dict[str, Any]] = []
        for p in idx.get("profiles") or []:
            pid = str(p.get("id") or "").strip()
            if not pid:
                continue
            md_path = pdir / f"{pid}.md"
            content = md_path.read_text(encoding="utf-8", errors="replace") if md_path.exists() else ""
            out_profiles.append({
                "id": pid,
                "name": str(p.get("name") or pid),
                "description": str(p.get("description") or ""),
                "char_count": len(content),
                "updated_at": int(p.get("updated_at") or 0),
                "is_active": pid == active_id,
            })
        return {
            "project_id": project_id,
            "active_profile_id": active_id,
            "profiles": out_profiles,
        }

    def switch_agents_md_profile(self, project_id: str, profile_id: str) -> Dict[str, Any]:
        pdir, idx = self._load_agents_profile_index(project_id)
        target_id = str(profile_id or "").strip()
        target_meta = next((p for p in (idx.get("profiles") or []) if p.get("id") == target_id), None)
        if not target_meta:
            raise ValueError(f"未找到目标存档：{target_id}")
        md_path = pdir / f"{target_id}.md"
        if not md_path.exists():
            raise ValueError(f"存档文件不存在：{target_id}")
        content = md_path.read_text(encoding="utf-8", errors="replace")
        idx["active_profile_id"] = target_id
        self._save_agents_profile_index(pdir, idx)
        saved_md = self.save_project_agents_md(project_id, content, sync_active_profile=False)
        return {
            "active_profile_id": target_id,
            "active_profile_name": str(target_meta.get("name") or target_id),
            "agents_md": saved_md,
            "profiles": self.list_agents_md_profiles(project_id)["profiles"],
        }

    def save_agents_md_profile(
        self,
        project_id: str,
        name: str,
        content: Optional[str] = None,
        profile_id: str = "",
        description: str = "",
        activate: bool = True,
    ) -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("存档名称不能为空")
        pdir, idx = self._load_agents_profile_index(project_id)
        profiles = idx.get("profiles") or []
        now_ts = int(time.time())

        target_id = str(profile_id or "").strip()
        existing = next((p for p in profiles if p.get("id") == target_id), None) if target_id else None

        if existing:
            existing["name"] = clean_name[:32]
            if description is not None and description != "":
                existing["description"] = str(description).strip()[:80]
            existing["updated_at"] = now_ts
            md_path = pdir / f"{target_id}.md"
            if content is not None:
                text = (content or "").rstrip() + "\n"
                md_path.write_text(text, encoding="utf-8")
            else:
                text = md_path.read_text(encoding="utf-8", errors="replace") if md_path.exists() else ""
        else:
            target_id = f"prof_{uuid.uuid4().hex[:8]}"
            base_text = content if content is not None else str(self.get_project_agents_md(project_id).get("content") or "")
            text = (base_text or "").rstrip() + "\n"
            (pdir / f"{target_id}.md").write_text(text, encoding="utf-8")
            profiles.append({
                "id": target_id,
                "name": clean_name[:32],
                "description": str(description or "").strip()[:80],
                "updated_at": now_ts,
            })
            idx["profiles"] = profiles

        should_sync_md = bool(activate or idx.get("active_profile_id") == target_id)
        if activate:
            idx["active_profile_id"] = target_id
        self._save_agents_profile_index(pdir, idx)

        saved_md = None
        if should_sync_md:
            saved_md = self.save_project_agents_md(project_id, text, sync_active_profile=False)
        else:
            saved_md = self.get_project_agents_md(project_id)

        return {
            "profile_id": target_id,
            "active_profile_id": str(idx.get("active_profile_id") or ""),
            "agents_md": saved_md,
            "profiles": self.list_agents_md_profiles(project_id)["profiles"],
        }

    def delete_agents_md_profile(self, project_id: str, profile_id: str) -> Dict[str, Any]:
        pdir, idx = self._load_agents_profile_index(project_id)
        profiles = idx.get("profiles") or []
        if len(profiles) <= 1:
            raise ValueError("至少需要保留 1 个项目说明书存档")
        target_id = str(profile_id or "").strip()
        new_profiles = [p for p in profiles if p.get("id") != target_id]
        if len(new_profiles) == len(profiles):
            raise ValueError(f"未找到要删除的存档：{target_id}")

        md_path = pdir / f"{target_id}.md"
        if md_path.exists():
            try:
                md_path.unlink()
            except Exception:
                pass

        idx["profiles"] = new_profiles
        switched = False
        if idx.get("active_profile_id") == target_id:
            next_id = str(new_profiles[0]["id"])
            idx["active_profile_id"] = next_id
            switched = True
        self._save_agents_profile_index(pdir, idx)

        if switched:
            next_md_path = pdir / f"{idx['active_profile_id']}.md"
            next_content = next_md_path.read_text(encoding="utf-8", errors="replace") if next_md_path.exists() else ""
            saved_md = self.save_project_agents_md(project_id, next_content, sync_active_profile=False)
        else:
            saved_md = self.get_project_agents_md(project_id)

        return {
            "active_profile_id": str(idx.get("active_profile_id") or ""),
            "agents_md": saved_md,
            "profiles": self.list_agents_md_profiles(project_id)["profiles"],
        }

    def _scan_rules_in_dir(self, base_dir: Path, scope: str) -> List[Dict[str, Any]]:
        rules: List[Dict[str, Any]] = []
        if not base_dir or not base_dir.exists():
            return rules

        seen_ids: Dict[str, Dict[str, Any]] = {}
        candidates: List[Tuple[Path, bool, str]] = []
        for md_file in sorted(base_dir.glob("*.md")):
            if md_file.is_file():
                candidates.append((md_file, True, md_file.stem))
        for dis_file in sorted(base_dir.glob("*.md.disabled")):
            if dis_file.is_file():
                slug = dis_file.name[:-len(".md.disabled")]
                if slug:
                    candidates.append((dis_file, False, slug))

        for md_file, is_enabled, slug in candidates:
            if slug in seen_ids:
                continue
            try:
                raw = md_file.read_text(encoding="utf-8", errors="replace")
                meta, _fm, body = _parse_frontmatter(raw)
                trigger = str(meta.get("trigger") or "always_on").strip()
                if trigger not in VALID_RULE_TRIGGERS:
                    trigger = "always_on"
                desc = str(meta.get("description") or "").strip()
                globs = str(meta.get("globs") or "").strip()
                if not desc and body:
                    first_line = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
                    desc = first_line[:90]
                item = {
                    "id": slug,
                    "name": slug,
                    "trigger": trigger,
                    "description": desc[:140],
                    "globs": globs,
                    "body": body,
                    "scope": scope,
                    "enabled": is_enabled,
                    "path": str(md_file),
                    "size": md_file.stat().st_size,
                }
                seen_ids[slug] = item
                rules.append(item)
            except Exception:
                continue
        rules.sort(key=lambda x: (0 if x.get("enabled") else 1, str(x.get("name") or "").lower()))
        return rules

    def list_global_rules(self) -> List[Dict[str, Any]]:
        """返回全局规则库（~/.gemini/config/rules/*.md）"""
        return self._scan_rules_in_dir(AGY_RULES_DIR, "global")

    def list_project_rules(self, project_id: str) -> List[Dict[str, Any]]:
        """返回指定项目的专属规则库（<项目目录>/.agents/rules/*.md）"""
        folder = self.get_project_folder(project_id)
        if not folder:
            return []
        return self._scan_rules_in_dir(folder / ".agents" / "rules", "project")

    def save_rule(
        self,
        scope: str,
        rule_id: str,
        name: str,
        trigger: str = "always_on",
        description: str = "",
        globs: str = "",
        body: str = "",
        project_id: str = "",
    ) -> Dict[str, Any]:
        """新建或更新规则文件（直接写入 ~/.gemini/config/rules/ 或 <项目目录>/.agents/rules/，写前自动备份）"""
        clean_name = (name or rule_id or "").strip()
        if not clean_name:
            raise ValueError("规则名称不能为空")
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", (rule_id or clean_name)).strip("-").lower()
        if not slug:
            slug = _slugify_id(clean_name)

        trig = (trigger or "always_on").strip()
        if trig not in VALID_RULE_TRIGGERS:
            trig = "always_on"

        if scope == "project":
            proj_folder = self.get_project_folder(project_id)
            if not proj_folder:
                raise ValueError("请先为角色绑定有效的 AGY 项目")
            base_dir = proj_folder / ".agents" / "rules"
        else:
            scope = "global"
            base_dir = AGY_RULES_DIR

        base_dir.mkdir(parents=True, exist_ok=True)
        active_md = base_dir / f"{slug}.md"
        disabled_md = base_dir / f"{slug}.md.disabled"
        is_enabled = True
        if not active_md.exists() and disabled_md.exists():
            rule_md = disabled_md
            is_enabled = False
        else:
            rule_md = active_md

        clean_desc = (description or "").replace("\r", " ").replace("\n", " ").strip()
        clean_globs = (globs or "").replace("\r", " ").replace("\n", " ").strip()
        fm_lines = [f"trigger: {trig}"]
        if clean_desc:
            fm_lines.append(f"description: {clean_desc}")
        if trig == "glob" and clean_globs:
            fm_lines.append(f"globs: {clean_globs}")
        md_content = "---\n" + "\n".join(fm_lines) + "\n---\n\n" + (body or "").strip() + "\n"

        if rule_md.exists():
            self.backups.ensure_default_snapshot(f"rule_{scope}", slug, rule_md)
            self.backups.backup_file_before_change(f"rule_{scope}", slug, rule_md, reason="save")
        rule_md.write_text(md_content, encoding="utf-8")
        self.backups.ensure_default_snapshot(f"rule_{scope}", slug, rule_md)
        return {
            "id": slug,
            "name": slug,
            "trigger": trig,
            "description": clean_desc,
            "globs": clean_globs,
            "body": (body or "").strip(),
            "scope": scope,
            "enabled": is_enabled,
            "path": str(rule_md),
            "size": rule_md.stat().st_size,
        }

    def set_rule_enabled(
        self,
        scope: str,
        rule_id: str,
        enabled: bool,
        project_id: str = "",
    ) -> Dict[str, Any]:
        """启用或停用规则（通过 .md 与 .md.disabled 文件名切换，与 AGY 后台规则扫描双向实时同步）"""
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "", rule_id or "")
        if not safe:
            raise ValueError("规则 ID 无效")
        if scope == "project":
            proj_folder = self.get_project_folder(project_id)
            if not proj_folder:
                raise ValueError("请先为角色绑定有效的 AGY 项目")
            base_dir = proj_folder / ".agents" / "rules"
        else:
            scope = "global"
            base_dir = AGY_RULES_DIR

        active_md = base_dir / f"{safe}.md"
        disabled_md = base_dir / f"{safe}.md.disabled"
        want_enabled = bool(enabled)

        if want_enabled:
            if not active_md.exists() and disabled_md.exists():
                disabled_md.rename(active_md)
            elif not active_md.exists():
                raise ValueError(f"规则文件不存在：{safe}")
            target = active_md
        else:
            if active_md.exists():
                if disabled_md.exists():
                    disabled_md.unlink()
                active_md.rename(disabled_md)
            elif not disabled_md.exists():
                raise ValueError(f"规则文件不存在：{safe}")
            target = disabled_md

        raw = target.read_text(encoding="utf-8", errors="replace")
        meta, _fm, body = _parse_frontmatter(raw)
        trigger = str(meta.get("trigger") or "always_on").strip()
        if trigger not in VALID_RULE_TRIGGERS:
            trigger = "always_on"
        return {
            "id": safe,
            "name": safe,
            "trigger": trigger,
            "description": str(meta.get("description") or "").strip()[:140],
            "globs": str(meta.get("globs") or "").strip(),
            "body": body,
            "scope": scope,
            "enabled": want_enabled,
            "path": str(target),
            "size": target.stat().st_size,
        }

    def delete_rule(self, scope: str, rule_id: str, project_id: str = "") -> bool:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "", rule_id or "")
        if not safe:
            return False
        if scope == "project":
            proj_folder = self.get_project_folder(project_id)
            if not proj_folder:
                return False
            base_dir = proj_folder / ".agents" / "rules"
        else:
            scope = "global"
            base_dir = AGY_RULES_DIR
        deleted = False
        for target in (base_dir / f"{safe}.md", base_dir / f"{safe}.md.disabled"):
            if target.exists() and target.is_file():
                self.backups.backup_file_before_change(f"rule_{scope}", safe, target, reason="delete")
                target.unlink()
                deleted = True
        return deleted

    def list_agy_main_agents(self) -> List[Dict[str, Any]]:
        """扫描本机 AGY 主 Agent（~/.gemini/config/agents/*.md 中 mainAgent: true），供角色卡挂载与快捷编辑"""
        agents: List[Dict[str, Any]] = []
        if not AGY_AGENTS_DIR.exists():
            return agents
        for md_file in sorted(AGY_AGENTS_DIR.glob("*.md")):
            stem = md_file.stem
            if stem in INTERNAL_HAJIMI_PROFILES:
                continue
            try:
                meta, _fm, body = _parse_frontmatter(md_file.read_text(encoding="utf-8", errors="replace"))
                if not meta.get("mainAgent"):
                    continue
                agent_name = str(meta.get("name") or stem).strip()
                desc = str(meta.get("description") or "").strip()
                display_name = agent_name
                if desc:
                    m = re.match(r"^([^\s—\-:：,，(（]{1,12})", desc)
                    if m and any("\u4e00" <= ch <= "\u9fff" for ch in m.group(1)):
                        display_name = m.group(1)
                agents.append({
                    "id": agent_name,
                    "name": display_name,
                    "description_full": desc,
                    "tagline": desc[:80] if desc else "本机 AGY 主 Agent",
                    "system_prompt": body,
                    "path": str(md_file),
                    "meta": {
                        "mainAgent": bool(meta.get("mainAgent", True)),
                        "subagent": bool(meta.get("subagent", False)),
                        "model": str(meta.get("model") or "inherit"),
                        "commandExecutionPolicy": str(meta.get("commandExecutionPolicy") or "eager"),
                        "inheritMcp": bool(meta.get("inheritMcp", True)),
                        "inheritCustomizations": bool(meta.get("inheritCustomizations", True)),
                        "tools": list(meta.get("tools") or []),
                    },
                })
            except Exception:
                continue
        return agents

    def save_agy_agent(
        self,
        agent_name: str,
        description: Optional[str] = None,
        system_prompt: Optional[str] = None,
        agy_project_id: Optional[str] = None,
        meta_patch: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """安全写回本机 AGY 主 Agent（~/.gemini/config/agents/<name>.md，支持更新开关字段与工具清单）"""
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "", agent_name or "")
        if not safe_name or safe_name in INTERNAL_HAJIMI_PROFILES:
            raise ValueError("无效的 AGY 主 Agent 名称")
        md_file = AGY_AGENTS_DIR / f"{safe_name}.md"
        if not md_file.exists():
            raise ValueError(f"未找到本机 AGY 主 Agent：{safe_name}")

        raw_text = md_file.read_text(encoding="utf-8", errors="replace")
        _meta, raw_fm, old_body = _parse_frontmatter(raw_text)

        new_fm = raw_fm
        if description is not None:
            clean_desc = description.replace("\r", " ").replace("\n", " ").strip()
            if re.search(r"(?m)^description\s*:", new_fm):
                new_fm = re.sub(
                    r"(?m)^description\s*:.*$",
                    f"description: {clean_desc}",
                    new_fm,
                    count=1,
                )
            else:
                new_fm = f"description: {clean_desc}\n" + new_fm

        if isinstance(meta_patch, dict):
            for bool_key in ("subagent", "inheritMcp", "inheritCustomizations"):
                if bool_key in meta_patch:
                    val_str = "true" if bool(meta_patch[bool_key]) else "false"
                    if re.search(rf"(?m)^{bool_key}\s*:", new_fm):
                        new_fm = re.sub(rf"(?m)^{bool_key}\s*:.*$", f"{bool_key}: {val_str}", new_fm, count=1)
                    else:
                        new_fm = new_fm.rstrip() + f"\n{bool_key}: {val_str}"
            for str_key in ("model", "commandExecutionPolicy"):
                if str_key in meta_patch and meta_patch[str_key]:
                    val_str = str(meta_patch[str_key]).replace("\r", "").replace("\n", "").strip()
                    if re.search(rf"(?m)^{str_key}\s*:", new_fm):
                        new_fm = re.sub(rf"(?m)^{str_key}\s*:.*$", f"{str_key}: {val_str}", new_fm, count=1)
                    else:
                        new_fm = new_fm.rstrip() + f"\n{str_key}: {val_str}"
            if "tools" in meta_patch and isinstance(meta_patch["tools"], list):
                clean_tools = [str(t).strip() for t in meta_patch["tools"] if str(t).strip()]
                tools_block = "tools:\n" + "\n".join(f"  - {t}" for t in clean_tools) if clean_tools else "tools: []"
                if re.search(r"(?ms)^tools\s*:.*?(?=^\S|\Z)", new_fm):
                    new_fm = re.sub(r"(?ms)^tools\s*:.*?(?=^\S|\Z)", tools_block + "\n", new_fm, count=1)
                else:
                    new_fm = new_fm.rstrip() + "\n" + tools_block

        new_body = system_prompt.strip() if system_prompt is not None else old_body
        updated_md = f"---\n{new_fm.strip()}\n---\n\n{new_body}\n"
        self.backups.ensure_default_snapshot("agy_agent", safe_name, md_file)
        self.backups.backup_file_before_change("agy_agent", safe_name, md_file, reason="save")
        md_file.write_text(updated_md, encoding="utf-8")

        for a in self.list_agy_main_agents():
            if a["id"] == safe_name:
                return a
        return {"id": safe_name}

    def _sync_character_to_base_agent(self, char_data: Dict[str, Any]) -> bool:
        """将角色卡的 system_prompt / tagline 实时同步回其绑定的 AGY 主 Agent (.md)，保留原 YAML 权限与工具头"""
        base_agent = str((char_data or {}).get("base_agent") or "").strip()
        if not base_agent or base_agent in INTERNAL_HAJIMI_PROFILES:
            return False
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "", base_agent)
        if not safe_name:
            return False
        md_file = AGY_AGENTS_DIR / f"{safe_name}.md"
        if not md_file.exists():
            return False
        try:
            raw_text = md_file.read_text(encoding="utf-8", errors="replace")
            meta, raw_fm, old_body = _parse_frontmatter(raw_text)
            new_body = str(char_data.get("system_prompt") or "").strip()
            new_desc = str(char_data.get("tagline") or "").replace("\r", " ").replace("\n", " ").strip()
            old_desc = str(meta.get("description") or "").strip()
            if not new_body:
                return False
            if new_body == old_body.strip() and (not new_desc or new_desc == old_desc):
                return False

            new_fm = raw_fm
            if new_desc:
                if re.search(r"(?m)^description\s*:", new_fm):
                    new_fm = re.sub(r"(?m)^description\s*:.*$", f"description: {new_desc}", new_fm, count=1)
                else:
                    new_fm = f"description: {new_desc}\n" + new_fm
            updated_md = f"---\n{new_fm.strip()}\n---\n\n{new_body}\n"
            self.backups.ensure_default_snapshot("agy_agent", safe_name, md_file)
            self.backups.backup_file_before_change("agy_agent", safe_name, md_file, reason="sync_from_char")
            md_file.write_text(updated_md, encoding="utf-8")
            return True
        except Exception as exc:
            print(f"[PersonaManager] _sync_character_to_base_agent failed ({safe_name}): {exc}")
            return False

    def _sync_base_agent_to_characters(self, agent_name: str) -> List[str]:
        """将 AGY 主 Agent (.md) 的最新正文与简介实时同步到所有绑定了它的角色卡 (.json)"""
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "", agent_name or "")
        if not safe_name or not PERSONAS_DIR.exists():
            return []
        md_file = AGY_AGENTS_DIR / f"{safe_name}.md"
        if not md_file.exists():
            return []
        synced: List[str] = []
        try:
            raw_text = md_file.read_text(encoding="utf-8", errors="replace")
            meta, _raw_fm, body = _parse_frontmatter(raw_text)
            md_body = body.strip()
            md_desc = str(meta.get("description") or "").strip()
            for jf in sorted(PERSONAS_DIR.glob("*.json")):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if str(data.get("base_agent") or "").strip() != safe_name:
                    continue
                old_prompt = str(data.get("system_prompt") or "").strip()
                old_tagline = str(data.get("tagline") or "").strip()
                if md_body == old_prompt and (not md_desc or md_desc == old_tagline):
                    continue
                cid = str(data.get("id") or jf.stem)
                self.backups.ensure_default_snapshot("character", cid, jf)
                self.backups.backup_file_before_change("character", cid, jf, reason="sync_from_agent")
                if md_body:
                    data["system_prompt"] = md_body
                if md_desc:
                    data["tagline"] = md_desc
                jf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                synced.append(cid)
        except Exception as exc:
            print(f"[PersonaManager] _sync_base_agent_to_characters failed ({safe_name}): {exc}")
        return synced

    def _reconcile_external_agent_edit(self, jf: Path, data: Dict[str, Any]) -> Dict[str, Any]:
        """若用户在外部编辑器直接修改了绑定的主 Agent (.md) 且修改时间明显新于角色卡，自动拉取同步到角色卡"""
        base_agent = str(data.get("base_agent") or "").strip()
        if not base_agent or base_agent in INTERNAL_HAJIMI_PROFILES:
            return data
        md_file = AGY_AGENTS_DIR / f"{base_agent}.md"
        if not md_file.exists():
            return data
        try:
            if md_file.stat().st_mtime <= jf.stat().st_mtime + 2.0:
                return data
            raw_text = md_file.read_text(encoding="utf-8", errors="replace")
            meta, _raw_fm, body = _parse_frontmatter(raw_text)
            md_body = body.strip()
            md_desc = str(meta.get("description") or "").strip()
            old_prompt = str(data.get("system_prompt") or "").strip()
            old_tagline = str(data.get("tagline") or "").strip()
            if md_body and (md_body != old_prompt or (md_desc and md_desc != old_tagline)):
                cid = str(data.get("id") or jf.stem)
                self.backups.ensure_default_snapshot("character", cid, jf)
                self.backups.backup_file_before_change("character", cid, jf, reason="sync_external_md")
                data["system_prompt"] = md_body
                if md_desc:
                    data["tagline"] = md_desc
                jf.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        return data

    def list_characters(self) -> List[Dict[str, Any]]:
        """返回所有统一的一级角色卡（哈基米、大肥鱼、及用户新建角色）"""
        items: List[Dict[str, Any]] = []
        if not PERSONAS_DIR.exists():
            return items
        proj_by_id = {p["id"]: p for p in self.list_agy_projects()}
        agents_by_id = {a["id"]: a for a in self.list_agy_main_agents()}

        for p_file in sorted(PERSONAS_DIR.glob("*.json")):
            try:
                data = json.loads(p_file.read_text(encoding="utf-8"))
                cid = str(data.get("id") or p_file.stem).strip()
                is_builtin = cid in ("hajimi", "dafeiyu")
                sys_prompt = str(data.get("system_prompt") or "").strip()
                tagline = str(data.get("tagline") or "").strip()
                if not tagline:
                    tagline = "桌面星光猫耳陪伴少女" if cid == "hajimi" else (sys_prompt[:36] + ("…" if len(sys_prompt) > 36 else ""))

                pid = str(data.get("agy_project_id") or "").strip()
                proj = proj_by_id.get(pid)
                proj_name = proj["name"] if proj else ""
                proj_path = proj["folder_path"] if proj else ""

                scope = str(data.get("project_scope") or "single").strip()
                if scope not in VALID_SCOPES:
                    scope = "single"
                allowed_pids = [
                    str(x).strip()
                    for x in (data.get("allowed_project_ids") or [])
                    if str(x).strip() in proj_by_id and str(x).strip() != pid
                ]

                base_agent = str(data.get("base_agent") or "").strip()
                if base_agent and base_agent not in agents_by_id:
                    base_agent = ""
                base_agent_label = (
                    f"{agents_by_id[base_agent]['name']} ({base_agent})"
                    if base_agent in agents_by_id
                    else "AGY 默认 Agent"
                )

                proj_skills = self.list_project_skills(pid) if pid else []
                proj_rules = self.list_project_rules(pid) if pid else []
                agents_md_info = self.get_project_agents_md(pid) if pid else {"exists": False, "path": "", "content": ""}
                agents_profiles_info = {"active_profile_id": "", "profiles": []}
                if pid and proj:
                    try:
                        agents_profiles_info = self.list_agents_md_profiles(pid)
                    except Exception:
                        pass
                disabled_global = [str(x).strip() for x in (data.get("disabled_global_skills") or []) if str(x).strip()]
                disabled_project = [str(x).strip() for x in (data.get("disabled_project_skills") or []) if str(x).strip()]

                items.append({
                    "id": cid,
                    "source": "builtin" if is_builtin else "custom",
                    "name": str(data.get("name") or cid),
                    "tagline": tagline,
                    "nickname_for_user": str(data.get("nickname_for_user") or "主人"),
                    "system_prompt": sys_prompt,
                    "default_permission": str(data.get("default_permission") or "full"),
                    "agy_project_id": pid if proj else "",
                    "agy_project_name": proj_name,
                    "agy_project_path": proj_path,
                    "project_scope": scope,
                    "allowed_project_ids": allowed_pids,
                    "base_agent": base_agent,
                    "base_agent_label": base_agent_label,
                    "bound_skin_id": str(data.get("bound_skin_id") or "").strip(),
                    "disabled_global_skills": disabled_global,
                    "disabled_project_skills": disabled_project,
                    "project_skills": proj_skills,
                    "project_rules": proj_rules,
                    "agents_md_exists": bool(agents_md_info.get("exists")),
                    "agents_md_path": str(agents_md_info.get("path") or ""),
                    "agents_md_content": str(agents_md_info.get("content") or ""),
                    "agents_md_profiles": agents_profiles_info.get("profiles") or [],
                    "active_agents_profile_id": str(agents_profiles_info.get("active_profile_id") or ""),
                    "proactive_lines": data.get("proactive_lines") or {},
                    "editable": True,
                    "deletable": not is_builtin,
                })
            except Exception:
                continue

        order_map = {"hajimi": 0, "dafeiyu": 1}
        items.sort(key=lambda x: (order_map.get(x["id"], 2), x["name"]))
        return items

    def get_character(self, char_id: str) -> Optional[Dict[str, Any]]:
        if not char_id:
            return None
        # 兼容旧版 agy:my-custom-agent 映射到默认角色卡 hajimi
        if char_id == "agy:my-custom-agent":
            char_id = "hajimi"
        for c in self.list_characters():
            if c["id"] == char_id:
                return c
        return None

    def save_character(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """创建或更新角色卡（强制绑定一个 AGY 项目；支持项目可见范围、配套主 Agent、双层技能开关）"""
        raw_id = str(payload.get("id") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("角色名字不能为空")

        is_new = not bool(raw_id)
        cid = raw_id if raw_id else _slugify_id(name)
        cid = re.sub(r"[^a-zA-Z0-9_-]+", "-", cid).strip("-") or _slugify_id(name)
        target_path = PERSONAS_DIR / f"{cid}.json"

        existing: Dict[str, Any] = {}
        if target_path.exists():
            try:
                existing = json.loads(target_path.read_text(encoding="utf-8"))
            except Exception:
                existing = {}

        perm = str(payload.get("default_permission") or existing.get("default_permission") or "full")
        if perm not in ("companion", "readonly", "full"):
            perm = "full"

        # 强制项目绑定：新建或传 __auto_new__ 或原项目为空时，自动在本机 AGY 创建独立同名项目
        proj_by_id = {p["id"]: p for p in self.list_agy_projects()}
        req_proj = payload.get("agy_project_id")
        if req_proj == "__auto_new__":
            proj = self.create_agy_project(name, folder_path=self.ensure_workspace(cid, name))
            agy_project_id = proj["id"]
        elif isinstance(req_proj, str) and req_proj.strip() in proj_by_id:
            agy_project_id = req_proj.strip()
        else:
            prev_pid = str(existing.get("agy_project_id") or "").strip()
            if prev_pid and prev_pid in proj_by_id:
                agy_project_id = prev_pid
            else:
                proj = self.create_agy_project(name, folder_path=self.ensure_workspace(cid, name))
                agy_project_id = proj["id"]

        scope = str(
            payload.get("project_scope") if payload.get("project_scope") is not None else existing.get("project_scope") or "single"
        ).strip()
        if scope not in VALID_SCOPES:
            scope = "single"

        raw_allowed = payload.get("allowed_project_ids")
        if not isinstance(raw_allowed, list):
            raw_allowed = list(existing.get("allowed_project_ids") or [])
        allowed_project_ids = [
            str(x).strip()
            for x in raw_allowed
            if str(x).strip() in proj_by_id and str(x).strip() != agy_project_id
        ]

        base_agent = str(
            payload.get("base_agent") if payload.get("base_agent") is not None else existing.get("base_agent") or ""
        ).strip()

        bound_skin_id = str(
            payload.get("bound_skin_id") if payload.get("bound_skin_id") is not None else existing.get("bound_skin_id") or ""
        ).strip()

        raw_dis_global = payload.get("disabled_global_skills")
        if not isinstance(raw_dis_global, list):
            raw_dis_global = list(existing.get("disabled_global_skills") or [])
        disabled_global_skills = [str(x).strip() for x in raw_dis_global if str(x).strip()]

        raw_dis_proj = payload.get("disabled_project_skills")
        if not isinstance(raw_dis_proj, list):
            raw_dis_proj = list(existing.get("disabled_project_skills") or [])
        disabled_project_skills = [str(x).strip() for x in raw_dis_proj if str(x).strip()]

        data = {
            "id": cid,
            "name": name,
            "author": existing.get("author") or "User Custom",
            "version": existing.get("version") or "1.0.0",
            "tagline": str(payload.get("tagline") if payload.get("tagline") is not None else existing.get("tagline") or "").strip(),
            "nickname_for_user": str(payload.get("nickname_for_user") or existing.get("nickname_for_user") or "主人").strip(),
            "system_prompt": str(payload.get("system_prompt") if payload.get("system_prompt") is not None else existing.get("system_prompt") or "").strip(),
            "default_permission": perm,
            "agy_project_id": agy_project_id,
            "project_scope": scope,
            "allowed_project_ids": allowed_project_ids,
            "base_agent": base_agent,
            "bound_skin_id": bound_skin_id,
            "disabled_global_skills": disabled_global_skills,
            "disabled_project_skills": disabled_project_skills,
            "emotion_tags": existing.get("emotion_tags") or ["happy", "haqi", "shy", "caring", "curious", "sleepy"],
            "proactive_lines": existing.get("proactive_lines") or {
                "connected": f"{name}上线啦！有什么需要我帮忙的尽管说~",
                "long_idle": f"{name}在桌面陪着你呢，累了记得歇一歇~",
            },
            "voice_profile": existing.get("voice_profile") or {
                "engine": "voicestudio",
                "voice_name": "",
                "enabled": False,
            },
        }
        if target_path.exists():
            self.backups.ensure_default_snapshot("character", cid, target_path)
            self.backups.backup_file_before_change("character", cid, target_path, reason="save")
        target_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self.backups.ensure_default_snapshot("character", cid, target_path)

        # 硬性四层框架兜底：确保专属项目具备 AGENTS.md 与 .agents/rules 目录
        proj_folder = self.get_project_folder(agy_project_id)
        if proj_folder:
            (proj_folder / ".agents" / "rules").mkdir(parents=True, exist_ok=True)
            (proj_folder / ".agents" / "skills").mkdir(parents=True, exist_ok=True)
            req_agents_md = payload.get("agents_md_content")
            agents_md_file = proj_folder / "AGENTS.md"
            if isinstance(req_agents_md, str) and req_agents_md.strip():
                self.save_project_agents_md(agy_project_id, req_agents_md)
            elif not agents_md_file.exists():
                init_md = self._build_default_agents_md(
                    name=name,
                    nickname=data["nickname_for_user"],
                    tagline=data["tagline"],
                    system_prompt=data["system_prompt"],
                )
                self.save_project_agents_md(agy_project_id, init_md)

        return self.get_character(cid) or data

    def delete_character(self, char_id: str) -> bool:
        if not char_id or char_id in ("hajimi", "dafeiyu"):
            return False
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "", char_id)
        p = PERSONAS_DIR / f"{safe}.json"
        if p.exists():
            self.backups.backup_file_before_change("character", safe, p, reason="delete")
            p.unlink()
            return True
        return False

    def _resolve_backup_target(self, category: str, item_id: str, project_id: str = "") -> Tuple[Optional[Path], str]:
        safe = re.sub(r"[^a-zA-Z0-9_-]+", "", item_id or "")
        if not safe:
            return None, ".json"
        if category == "character":
            return PERSONAS_DIR / f"{safe}.json", ".json"
        if category == "agy_agent":
            return AGY_AGENTS_DIR / f"{safe}.md", ".md"
        if category == "project_agents_md":
            pid = (project_id or item_id or "").strip()
            folder = self.get_project_folder(pid)
            if not folder:
                return None, ".md"
            return folder / "AGENTS.md", ".md"
        if category == "rule_global":
            return AGY_RULES_DIR / f"{safe}.md", ".md"
        if category == "rule_project":
            folder = self.get_project_folder(project_id)
            if not folder:
                return None, ".md"
            return folder / ".agents" / "rules" / f"{safe}.md", ".md"
        if category == "skill_global":
            return AGY_SKILLS_DIR / safe / "SKILL.md", ".md"
        if category == "skill_project":
            folder = self.get_project_folder(project_id)
            if not folder:
                return None, ".md"
            return folder / ".agents" / "skills" / safe / "SKILL.md", ".md"
        return None, ".json"

    def list_item_backups(self, category: str, item_id: str) -> Dict[str, Any]:
        ext = ".json" if category == "character" else ".md"
        return self.backups.list_backups(category, item_id, ext=ext)

    def restore_item_default(self, category: str, item_id: str, project_id: str = "") -> Dict[str, Any]:
        target, ext = self._resolve_backup_target(category, item_id, project_id)
        if not target:
            raise ValueError("无效的恢复目标")
        default_content = self.backups.read_default_content(category, item_id, ext=ext)
        if default_content is None:
            raise ValueError("暂无初始默认基线可恢复")
        if target.exists():
            self.backups.backup_file_before_change(category, item_id, target, reason="before_default")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(default_content, encoding="utf-8")
        return {"ok": True, "category": category, "item_id": item_id}

    def restore_item_backup(
        self, category: str, item_id: str, backup_id: str, project_id: str = ""
    ) -> Dict[str, Any]:
        target, _ext = self._resolve_backup_target(category, item_id, project_id)
        if not target:
            raise ValueError("无效的恢复目标")
        content = self.backups.read_backup_content(category, item_id, backup_id)
        if content is None:
            raise ValueError("未找到指定历史备份")
        if target.exists():
            self.backups.backup_file_before_change(category, item_id, target, reason="before_rollback")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"ok": True, "category": category, "item_id": item_id, "backup_id": backup_id}

    def set_item_default(
        self, category: str, item_id: str, backup_id: Optional[str] = None, project_id: str = ""
    ) -> Dict[str, Any]:
        """指定某一历史备份或当前版本作为「初始默认基线」"""
        target, ext = self._resolve_backup_target(category, item_id, project_id)
        if not target:
            raise ValueError("无效的目标")
        if backup_id:
            content = self.backups.read_backup_content(category, item_id, backup_id)
            if content is None:
                raise ValueError("未找到指定历史备份")
        else:
            if not target.exists():
                raise ValueError("当前目标文件不存在")
            content = target.read_text(encoding="utf-8", errors="replace")
        self.backups.set_default_from_content(category, item_id, ext, content)
        return {"ok": True}

    def create_manual_backup(self, category: str, item_id: str, project_id: str = "") -> Dict[str, Any]:
        target, _ext = self._resolve_backup_target(category, item_id, project_id)
        if not target or not target.exists():
            raise ValueError("当前配置尚未保存，无法创建手动备份")
        snap = self.backups.backup_file_before_change(category, item_id, target, reason="manual")
        return {"ok": bool(snap), "backup_id": snap}

    def delete_item_backups(self, category: str, item_id: str, backup_ids: List[str]) -> Dict[str, Any]:
        removed = self.backups.delete_backups(category, item_id, backup_ids)
        return {"ok": True, "removed": removed}

    def read_export_payload(
        self, category: str, item_id: str, backup_id: Optional[str] = None, project_id: str = ""
    ) -> Dict[str, Any]:
        target, ext = self._resolve_backup_target(category, item_id, project_id)
        if not target:
            raise ValueError("无效的导出目标")
        if backup_id:
            content = self.backups.read_backup_content(category, item_id, backup_id)
            if content is None:
                raise ValueError("未找到指定备份")
            suggested = f"{item_id}_{backup_id}"
        else:
            if not target.exists():
                raise ValueError("当前文件不存在")
            content = target.read_text(encoding="utf-8", errors="replace")
            suggested = f"{item_id}_backup{ext}"
        return {"ok": True, "filename": suggested, "ext": ext.lstrip("."), "content": content}
