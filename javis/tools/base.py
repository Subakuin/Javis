"""与模型无关的工具层：定义、过滤、审批与执行。

每个 Provider 只负责把 ToolRegistry 翻译成自己的格式（Anthropic / OpenAI），
工具的实现、权限与审批逻辑都在这里统一处理。
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Callable

log = logging.getLogger(__name__)

# (工具名, 参数摘要) -> 是否允许
Approver = Callable[[str, str], bool]


@dataclass
class ToolResult:
    text: str
    images: list[str] = field(default_factory=list)  # 本地图片路径，多模态模型可直接"看"
    is_error: bool = False

    @classmethod
    def error(cls, msg: str) -> "ToolResult":
        return cls(msg, is_error=True)

    @classmethod
    def data(cls, obj, is_error: bool = False) -> "ToolResult":
        return cls(json.dumps(obj, ensure_ascii=False), is_error=is_error)


@dataclass
class ToolContext:
    channel: str  # cli | menubar | voice | cron | briefing | review
    interactive: bool  # 用户是否在场（决定能否审批、能否用交互专属工具）
    approver: Approver | None = None
    session_id: str | None = None


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict  # JSON Schema（type=object）
    handler: Callable[[dict, ToolContext], ToolResult]
    toolset: str = "core"
    # True = 每次都要用户确认；也可以是 (args)->bool，按参数决定是否需要确认
    approval: bool | Callable[[dict], bool] = False
    interactive_only: bool = False  # 只在用户在场时提供（如读剪贴板）

    def needs_approval(self, args: dict) -> bool:
        return self.approval(args) if callable(self.approval) else bool(self.approval)


def _summarize(args: dict, limit: int = 300) -> str:
    text = json.dumps(args, ensure_ascii=False)
    return text if len(text) <= limit else text[:limit] + "…"


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None, web_search: bool = False):
        self._tools: dict[str, Tool] = {}
        self.web_search = web_search  # 是否允许 Provider 附加服务端联网搜索
        for t in tools or []:
            self.add(t)

    def add(self, tool: Tool) -> None:
        self._tools[tool.name] = tool

    def names(self) -> list[str]:
        return list(self._tools)

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def filtered(self, *, toolsets: set[str] | None = None, interactive: bool = True,
                 exclude: set[str] | None = None, web_search: bool | None = None) -> "ToolRegistry":
        keep = [
            t for t in self._tools.values()
            if (toolsets is None or t.toolset in toolsets)
            and (interactive or not t.interactive_only)
            and (interactive or not t.approval)  # 无人在场时，需要确认的工具一律不提供
            and t.name not in (exclude or set())
        ]
        return ToolRegistry(keep, self.web_search if web_search is None else web_search)

    # ---- 各家格式 -----------------------------------------------------------
    def anthropic_schema(self) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in self._tools.values()]

    def openai_schema(self) -> list[dict]:
        return [{"type": "function",
                 "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
                for t in self._tools.values()]

    # ---- 执行 ---------------------------------------------------------------
    def execute(self, name: str, args: dict | None, ctx: ToolContext) -> ToolResult:
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult.error(f"未知工具：{name}")
        args = args if isinstance(args, dict) else {}
        if tool.needs_approval(args):
            if not (ctx.interactive and ctx.approver):
                return ToolResult.error("该操作需要用户当面确认，当前场景无法执行。")
            if not ctx.approver(name, _summarize(args)):
                return ToolResult.error("用户拒绝了这次操作。")
        try:
            return tool.handler(args, ctx)
        except Exception as e:  # noqa: BLE001 - 工具异常要回传给模型，而不是让循环崩溃
            log.exception("工具 %s 执行失败", name)
            return ToolResult.error(f"{type(e).__name__}: {e}")
