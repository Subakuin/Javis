"""Hermes 式技能库：SKILL.md + 渐进式加载 + Agent 自主沉淀。

目录结构（与 Hermes / agentskills.io 一致）：
    ~/.javis/skills/<category>/<name>/SKILL.md
                                      references/ templates/ scripts/ examples/ assets/

渐进式加载：
    Level 0  系统提示词里只放 名称 + 描述（会话内冻结，保护提示缓存）
    Level 1  skill_view(name)          → 完整 SKILL.md
    Level 2  skill_view(name, path)    → 某个参考文件

skill_manage：create / patch / delete / write_file / remove_file，每个动作只接受自己的参数槽。
内置技能用 .bundled_manifest 记录来源哈希：未改动的随版本更新，用户改过的永久跳过。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import threading
from dataclasses import dataclass
from pathlib import Path

from ..agent.security import explain, scan
from . import frontmatter

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SUPPORT_DIRS = ("references", "templates", "scripts", "examples", "assets")
MAX_BODY = 24_000
MAX_REFERENCES = 60
MAX_DESCRIPTION = 1024
_IGNORE = {"__pycache__", ".pytest_cache", ".DS_Store"}

_SLOTS = {
    "create": ({"name", "content"}, {"category"}),
    "patch": ({"name"}, {"old_string", "new_string", "content"}),
    "delete": ({"name"}, set()),
    "write_file": ({"name", "file_path", "file_content"}, set()),
    "remove_file": ({"name", "file_path"}, set()),
}


@dataclass
class Skill:
    name: str
    description: str
    category: str
    path: Path
    meta: dict

    @property
    def skill_md(self) -> Path:
        return self.path / "SKILL.md"

    def _list(self, key: str) -> list[str]:
        v = self.meta.get(key) or []
        return [v] if isinstance(v, str) else list(v)

    @property
    def platforms(self) -> list[str]:
        return self._list("platforms")

    @property
    def requires_tools(self) -> list[str]:
        return self._list("requires_tools")

    @property
    def fallback_for_tools(self) -> list[str]:
        return self._list("fallback_for_tools")


def _hash_dir(path: Path) -> str:
    h = hashlib.sha256()
    for f in sorted(p for p in path.rglob("*") if p.is_file() and not (_IGNORE & set(p.parts))):
        h.update(str(f.relative_to(path)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


class SkillLibrary:
    def __init__(self, root: Path, bundled: Path | None = None, *, platform: str = "macos",
                 external_dirs: list[Path] | None = None):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.bundled = bundled
        self.platform = platform
        self.external_dirs = [d for d in (external_dirs or []) if d.exists()]
        self.available_tools: set[str] | None = None  # 由 App 注入，用于条件激活
        self.version = 0  # 每次技能库变化 +1，会话据此在下一条消息里补一句提示
        self._lock = threading.Lock()

    # ---- 内置技能同步 ------------------------------------------------------------
    def sync_bundled(self) -> list[str]:
        if not self.bundled or not self.bundled.exists() or (self.root / ".no-bundled-skills").exists():
            return []
        manifest_path = self.root / ".bundled_manifest"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        changed = []
        for src_md in sorted(self.bundled.glob("*/*/SKILL.md")):
            src = src_md.parent
            name, category = src.name, src.parent.name
            target = self.root / category / name
            origin = _hash_dir(src)
            entry = manifest.get(name)
            if entry is None:
                if target.exists():
                    continue  # 用户已有同名技能，不覆盖
                shutil.copytree(src, target, ignore=shutil.ignore_patterns(*_IGNORE))
                manifest[name] = {"hash": origin, "category": category}
                changed.append(name)
            elif target.exists() and _hash_dir(target) == entry["hash"] and entry["hash"] != origin:
                shutil.rmtree(target)  # 本地未改动 → 跟随内置版本更新
                shutil.copytree(src, target, ignore=shutil.ignore_patterns(*_IGNORE))
                manifest[name] = {"hash": origin, "category": category}
                changed.append(name)
            # 本地改过（哈希不同）或用户删除了 → 永久跳过
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
        if changed:
            self.version += 1
        return changed

    # ---- 扫描与索引 --------------------------------------------------------------
    def _scan_dir(self, base: Path) -> dict[str, Skill]:
        found: dict[str, Skill] = {}
        for md in sorted(base.rglob("SKILL.md")):
            rel = md.parent.relative_to(base)
            if any(part.startswith((".", "_")) for part in rel.parts) or len(rel.parts) > 2:
                continue
            meta, _ = frontmatter.split(md.read_text(encoding="utf-8", errors="replace"))
            name = str(meta.get("name") or md.parent.name)
            category = rel.parts[0] if len(rel.parts) == 2 else (
                str((meta.get("metadata") or {}).get("javis", {}).get("category", "general"))
                if isinstance(meta.get("metadata"), dict) else "general")
            found[name] = Skill(name, str(meta.get("description") or "").strip(), category, md.parent, meta)
        return found

    def all(self) -> dict[str, Skill]:
        skills: dict[str, Skill] = {}
        for d in self.external_dirs:  # 外部目录优先级低于主目录
            skills.update(self._scan_dir(d))
        skills.update(self._scan_dir(self.root))
        return skills

    def visible(self) -> list[Skill]:
        out = []
        for s in self.all().values():
            if s.platforms and self.platform not in s.platforms:
                continue
            tools = self.available_tools
            if tools is not None:
                if any(t not in tools for t in s.requires_tools):
                    continue
                if s.fallback_for_tools and all(t in tools for t in s.fallback_for_tools):
                    continue  # 首选工具可用时，备用技能隐藏
            out.append(s)
        return sorted(out, key=lambda s: (s.category, s.name))

    def get(self, name: str) -> Skill | None:
        return {s.name: s for s in self.visible()}.get(name)

    def index_text(self) -> str:
        skills = self.visible()
        if not skills:
            return "（暂无技能）"
        lines, cat = [], None
        for s in skills:
            if s.category != cat:
                cat = s.category
                lines.append(f"[{cat}]")
            lines.append(f"- {s.name}: {s.description[:200]}")
        return "\n".join(lines)

    def list(self, category: str | None = None) -> list[dict]:
        return [{"name": s.name, "description": s.description, "category": s.category}
                for s in self.visible() if not category or s.category == category]

    # ---- 查看（Level 1 / 2）-----------------------------------------------------
    def view(self, name: str, path: str | None = None) -> str:
        s = self.get(name)
        if s is None:
            raise KeyError(f"没有名为 {name} 的技能，可用 skills_list 查看")
        if path:
            target = (s.path / path).resolve()
            if not target.is_relative_to(s.path.resolve()) or not target.is_file():
                raise FileNotFoundError(f"技能 {name} 中没有文件 {path}")
            return target.read_text(encoding="utf-8", errors="replace")
        text = s.skill_md.read_text(encoding="utf-8", errors="replace")
        files = [str(p.relative_to(s.path)) for d in SUPPORT_DIRS for p in sorted((s.path / d).rglob("*"))
                 if p.is_file()]
        if files:
            text += "\n\n---\n可用参考文件（用 skill_view(name, path) 读取）：\n" + "\n".join(f"- {f}" for f in files)
        return text

    # ---- 斜杠命令 ----------------------------------------------------------------
    def parse_slash(self, text: str) -> tuple[list[Skill], str]:
        """解析开头最多 5 个 /技能名；遇到第一个不是技能的词就停（文件路径安全）。"""
        names = {s.name: s for s in self.visible()}
        loaded: list[Skill] = []
        rest = text.strip()
        while rest.startswith("/") and len(loaded) < 5:
            token, _, remainder = rest[1:].partition(" ")
            if token not in names:
                break
            loaded.append(names[token])
            rest = remainder.strip()
        return loaded, rest

    # ---- skill_manage -------------------------------------------------------------
    def _lint(self, s: Skill | None, body: str) -> list[str]:
        warnings = []
        if len(body) > MAX_BODY:
            warnings.append(f"oversized-body：正文超过 {MAX_BODY} 字符，建议把细节拆到 references/")
        if s and len([p for d in SUPPORT_DIRS for p in (s.path / d).rglob("*") if p.is_file()]) > MAX_REFERENCES:
            warnings.append(f"references-sprawl：参考文件超过 {MAX_REFERENCES} 个")
        if len(re.findall(r"\b\d{1,2}:\d{2}\b|\d{4}-\d{2}-\d{2}|今天|昨天|刚才|这次", body)) >= 4:
            warnings.append("incident-log-shape：像事件流水账，技能应记录可复用的方法而不是经过")
        return warnings

    def _validate_content(self, name: str, content: str) -> tuple[dict, str]:
        meta, body = frontmatter.split(content)
        if not meta:
            raise ValueError("content 必须以 YAML frontmatter 开头（--- name/description ---）")
        if str(meta.get("name", "")) != name:
            raise ValueError(f"frontmatter 里的 name 必须等于 {name}")
        desc = str(meta.get("description") or "").strip()
        if not desc or len(desc) > MAX_DESCRIPTION:
            raise ValueError(f"description 必填且不超过 {MAX_DESCRIPTION} 字符")
        if problems := scan(content):
            raise ValueError(f"内容未通过安全检查：{explain(problems)}")
        return meta, body

    def manage(self, action: str, **kw) -> dict:
        if action not in _SLOTS:
            return {"success": False, "error": f"未知动作 {action}，可用：{', '.join(_SLOTS)}"}
        required, optional = _SLOTS[action]
        given = {k for k, v in kw.items() if v is not None}
        if missing := required - given:
            return {"success": False, "error": f"{action} 缺少参数：{', '.join(sorted(missing))}"}
        if extra := given - required - optional:
            return {"success": False, "error": f"{action} 不接受参数：{', '.join(sorted(extra))}（整批已拒绝）"}
        name = kw["name"]
        if not NAME_RE.match(name):
            return {"success": False, "error": "name 只能是小写字母、数字和连字符，最长 64"}
        try:
            with self._lock:
                result = getattr(self, f"_{action}")(**{k: kw[k] for k in given})
            self.version += 1
            return result
        except (ValueError, KeyError, FileNotFoundError, FileExistsError) as e:
            return {"success": False, "error": str(e).strip("'\"")}

    def _own(self, name: str) -> Skill:
        s = self._scan_dir(self.root).get(name)
        if s is None:
            raise KeyError(f"技能 {name} 不存在（或位于只读的外部目录）")
        return s

    def _create(self, name: str, content: str, category: str = "custom") -> dict:
        if name in self.all():
            raise FileExistsError(f"技能 {name} 已存在，请用 patch 修改")
        if not NAME_RE.match(category):
            raise ValueError("category 只能是小写字母、数字和连字符")
        _, body = self._validate_content(name, content)
        path = self.root / category / name
        path.mkdir(parents=True)
        (path / "SKILL.md").write_text(content.rstrip() + "\n", encoding="utf-8")
        return {"success": True, "path": str(path), "warnings": self._lint(None, body)}

    def _patch(self, name: str, old_string: str | None = None, new_string: str | None = None,
               content: str | None = None) -> dict:
        s = self._own(name)
        current = s.skill_md.read_text(encoding="utf-8")
        if content is not None:
            if old_string is not None or new_string is not None:
                raise ValueError("patch 要么用 old_string/new_string，要么用 content 整体重写，不能混用")
            updated = content
        else:
            if old_string is None or new_string is None:
                raise ValueError("patch 需要 old_string 和 new_string")
            count = current.count(old_string)
            if count != 1:
                raise ValueError(f"old_string 在 SKILL.md 中出现 {count} 次，必须恰好 1 次")
            updated = current.replace(old_string, new_string, 1)
        _, body = self._validate_content(name, updated)
        s.skill_md.write_text(updated.rstrip() + "\n", encoding="utf-8")
        return {"success": True, "warnings": self._lint(s, body)}

    def _delete(self, name: str) -> dict:
        shutil.rmtree(self._own(name).path)
        return {"success": True}

    def _support_path(self, s: Skill, file_path: str) -> Path:
        rel = Path(file_path)
        if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] not in SUPPORT_DIRS:
            raise ValueError(f"file_path 必须位于 {'/'.join(SUPPORT_DIRS)} 之一下的相对路径")
        return s.path / rel

    def _write_file(self, name: str, file_path: str, file_content: str) -> dict:
        s = self._own(name)
        if problems := scan(file_content):
            raise ValueError(f"内容未通过安全检查：{explain(problems)}")
        target = self._support_path(s, file_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(file_content, encoding="utf-8")
        return {"success": True, "path": str(target), "warnings": self._lint(s, "")}

    def _remove_file(self, name: str, file_path: str) -> dict:
        target = self._support_path(self._own(name), file_path)
        if not target.is_file():
            raise FileNotFoundError(f"文件不存在：{file_path}")
        target.unlink()
        return {"success": True}
