"""模型调用的统一接口。

上层只依赖两个方法：
- complete()：单次问答（主动评审、日报）
- chat()：带工具的多步对话循环（对话、语音、定时任务、后台复盘）

换模型只需新增一个 Provider 子类并在 factory 中注册。
history 是 Provider 自己格式的消息列表，由会话持有，只追加、不改写
（这样既能命中提示缓存，也满足 Claude 对思考块"历史不可改写"的要求）。
"""
from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from ..tools.base import ToolContext, ToolRegistry

OnTool = Callable[[str, dict], None]  # 工具调用回调（用于 UI 提示）


class LLMError(RuntimeError):
    pass


@dataclass
class Message:
    role: str  # "user" | "assistant"
    content: str
    images: list[str] = field(default_factory=list)  # 本地图片路径（多模态模型可用）


def encode_image(path: str) -> tuple[str, str]:
    """返回 (media_type, base64)。"""
    p = Path(path)
    media = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
    return media, base64.b64encode(p.read_bytes()).decode()


class LLMProvider(ABC):
    name = "base"

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.model = cfg.get("model", "")
        self.max_tokens = int(cfg.get("max_tokens", 800))
        self.timeout = float(cfg.get("timeout", 120))
        self.effort = cfg.get("effort")

    @abstractmethod
    def complete(self, system: str, messages: list[Message], *,
                 max_tokens: int | None = None, effort: str | None = None) -> str:
        """同步返回模型的文本输出；失败抛 LLMError。"""

    def chat(self, system: str, history: list, user: Message,
             tools: "ToolRegistry | None" = None, ctx: "ToolContext | None" = None, *,
             max_steps: int = 12, effort: str | None = None, on_tool: OnTool | None = None) -> str:
        """多步对话。默认实现不支持工具：history 里存的是 Message。"""
        history.append(user)
        text = self.complete(system, history, effort=effort)
        history.append(Message("assistant", text))
        return text

    @property
    def supports_vision(self) -> bool:
        return bool(self.cfg.get("vision", False))
