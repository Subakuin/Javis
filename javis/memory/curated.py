"""Hermes 式长期记忆：两份有上限、由 Agent 自己维护的 Markdown 文件。

- MEMORY.md：Javis 自己的笔记（环境事实、约定、踩过的坑），默认 2,200 字符
- USER.md  ：用户画像（偏好、习惯、沟通风格），默认 1,375 字符

设计要点（与 Hermes 一致）：
- 条目之间用单独一行的 `§` 分隔，条目可以多行
- 会话开始时把两份文件渲染成"冻结快照"放进系统提示词，会话中途不变（保护提示缓存）；
  写入立即落盘，但下个会话才进入提示词，工具返回值反映实时状态
- memory 工具只有 add / patch / remove 三个动作，支持 operations 批量；
  容量只在整批执行后检查，满了就要求 Agent 在同一批里先删减再添加
- 写入前做安全扫描；完全重复的条目不重复添加
"""
from __future__ import annotations

import difflib
import os
import re
import tempfile
import threading
from pathlib import Path

from ..agent.security import explain, scan

DELIM = "\n§\n"
_SPLIT = re.compile(r"^\s*§\s*$", re.M)

TARGETS = {
    "memory": ("MEMORY.md", "MEMORY（你的笔记）"),
    "user": ("USER.md", "USER PROFILE（关于用户）"),
}


class CuratedMemory:
    def __init__(self, root: Path, memory_limit: int = 2200, user_limit: int = 1375,
                 user_profile_enabled: bool = True):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.limits = {"memory": memory_limit, "user": user_limit}
        self.user_profile_enabled = user_profile_enabled
        self._lock = threading.Lock()

    # ---- 读 -------------------------------------------------------------------
    def path(self, target: str) -> Path:
        return self.root / TARGETS[target][0]

    def entries(self, target: str) -> list[str]:
        p = self.path(target)
        if not p.exists():
            return []
        return [e.strip() for e in _SPLIT.split(p.read_text(encoding="utf-8")) if e.strip()]

    @staticmethod
    def usage_of(entries: list[str]) -> int:
        return len(DELIM.join(entries))

    def usage(self, target: str) -> str:
        return f"{self.usage_of(self.entries(target)):,}/{self.limits[target]:,}"

    def render(self, target: str) -> str:
        """渲染一个目标的快照块；未通过安全扫描的条目（例如被手工改坏）不会进入提示词。"""
        entries = [e for e in self.entries(target) if not scan(e)]
        used, limit = self.usage_of(entries), self.limits[target]
        header = f"{TARGETS[target][1]} [{used * 100 // limit}% — {used:,}/{limit:,} 字符]"
        return header + "\n" + (DELIM.join(entries) if entries else "（空）")

    def snapshot(self) -> str:
        blocks = [self.render("memory")]
        if self.user_profile_enabled:
            blocks.append(self.render("user"))
        return "\n\n".join(blocks)

    # ---- 写 -------------------------------------------------------------------
    def _write(self, target: str, entries: list[str]) -> None:
        p = self.path(target)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".tmp-", suffix=".md")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(DELIM.join(entries) + ("\n" if entries else ""))
        os.replace(tmp, p)

    @staticmethod
    def _match(entries: list[str], old: str, span: bool = False) -> tuple[int, str | None]:
        exact = [i for i, e in enumerate(entries) if e == old.strip()]
        if len(exact) == 1:  # 整条完全匹配优先
            return exact[0], None
        hits = [i for i, e in enumerate(entries) if old in e]
        if not hits:
            return -1, "old_text 没有匹配到任何条目"
        if len(hits) > 1:
            return -1, f"old_text 同时匹配到 {len(hits)} 个条目，请提供更长、唯一的片段"
        if span and entries[hits[0]].count(old) > 1:  # patch 要替换片段，片段必须唯一
            return -1, "old_text 在该条目中出现了多次，请提供更长的片段"
        return hits[0], None

    @staticmethod
    def _closest(entries: list[str], old: str) -> list[str]:
        return difflib.get_close_matches(old, entries, n=3, cutoff=0.1) or entries[:3]

    def apply(self, target: str, operations: list[dict]) -> dict:
        """执行一批操作（同一目标）。全部成功才落盘。"""
        if target not in TARGETS:
            return {"success": False, "error": "target 必须是 'memory' 或 'user'"}
        if target == "user" and not self.user_profile_enabled:
            return {"success": False, "error": "用户画像已在配置中关闭"}
        if not operations:
            return {"success": False, "error": "没有要执行的操作"}
        with self._lock:
            entries = self.entries(target)
            notes: list[str] = []
            for op in operations:
                action = (op or {}).get("action")
                if action == "replace":
                    return {"success": False, "error": "没有 replace 动作，请用 patch（old_text + content）"}
                if action == "add":
                    content = (op.get("content") or "").strip()
                    if not content:
                        return {"success": False, "error": "add 需要 content"}
                    if problems := scan(content):
                        return {"success": False, "error": f"内容未通过安全检查：{explain(problems)}"}
                    if content in entries:
                        notes.append("已存在完全相同的条目，未重复添加")
                        continue
                    entries.append(content)
                elif action in ("patch", "remove"):
                    old = op.get("old_text") or ""
                    if not old.strip():
                        return {"success": False, "error": f"{action} 需要 old_text"}
                    idx, err = self._match(entries, old, span=action == "patch")
                    if err:
                        return {"success": False, "error": err, "closest_entries": self._closest(entries, old)}
                    if action == "remove":
                        entries.pop(idx)
                        continue
                    content = op.get("content")
                    if content is None:
                        return {"success": False, "error": "patch 需要 content（替换 old_text 的新文本）"}
                    if problems := scan(content):
                        return {"success": False, "error": f"内容未通过安全检查：{explain(problems)}"}
                    entries[idx] = (content.strip() if entries[idx] == old.strip()
                                    else entries[idx].replace(old, content, 1).strip())
                    if not entries[idx]:
                        entries.pop(idx)
                else:
                    return {"success": False, "error": f"未知动作：{action}（可用 add / patch / remove）"}

            used, limit = self.usage_of(entries), self.limits[target]
            if used > limit:
                return {
                    "success": False,
                    "error": (f"{target} 容量不足：执行后为 {used:,}/{limit:,} 字符。请在同一个 operations 批次里"
                              "删除或精简旧条目，再添加新条目。"),
                    "usage": self.usage(target),
                    "current_entries": self.entries(target),
                }
            self._write(target, entries)
            result = {"success": True, "target": target, "usage": f"{used:,}/{limit:,}", "entries": len(entries)}
            if used > limit * 0.8:
                notes.append("容量已超过 80%，建议合并精简条目")
            if notes:
                result["notes"] = notes
            return result
