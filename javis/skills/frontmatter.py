"""SKILL.md 的 YAML frontmatter 解析。装了 PyYAML 就用它，否则用一个够用的极简解析器。"""
from __future__ import annotations

import re

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover
    yaml = None

_FM = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)(.*)\Z", re.S)


def split(text: str) -> tuple[dict, str]:
    """返回 (frontmatter 字典, 正文)。没有 frontmatter 时返回 ({}, 原文)。"""
    m = _FM.match(text or "")
    if not m:
        return {}, text or ""
    raw, body = m.group(1), m.group(2)
    try:
        meta = (yaml.safe_load(raw) if yaml else _mini_yaml(raw)) or {}
    except Exception:  # noqa: BLE001
        meta = {}
    return (meta if isinstance(meta, dict) else {}), body


def _scalar(v: str):
    v = v.strip()
    if not v:
        return ""
    if v[0] in "\"'" and v[-1] == v[0] and len(v) >= 2:
        return v[1:-1]
    if v.startswith("[") and v.endswith("]"):
        return [_scalar(x) for x in v[1:-1].split(",") if x.strip()]
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    try:
        return int(v)
    except ValueError:
        try:
            return float(v)
        except ValueError:
            return v


def _mini_yaml(text: str) -> dict:
    """支持：key: value、嵌套字典（缩进）、行内列表 [a, b]、块列表 - item。"""
    root: dict = {}
    stack: list[tuple[int, object]] = [(-1, root)]
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    for i, line in enumerate(lines):
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        while stack and indent <= stack[-1][0]:
            stack.pop()
        parent = stack[-1][1]
        if s.startswith("- "):
            if isinstance(parent, list):
                parent.append(_scalar(s[2:]))
            continue
        key, _, val = s.partition(":")
        key = key.strip()
        if not isinstance(parent, dict):
            continue
        if val.strip():
            parent[key] = _scalar(val)
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        child: object = [] if nxt.strip().startswith("- ") else {}
        parent[key] = child
        stack.append((indent, child))
    return root


def dump(meta: dict) -> str:
    """生成 frontmatter 文本（只在需要写回元数据时使用）。"""
    if yaml:
        return "---\n" + yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip() + "\n---\n"
    lines = ["---"]
    for k, v in meta.items():
        if isinstance(v, list):
            lines.append(f"{k}: [{', '.join(str(x) for x in v)}]")
        elif not isinstance(v, dict):
            lines.append(f"{k}: {v}")
    return "\n".join(lines + ["---", ""])
