"""离线 Mock：不调用任何 API，按模板生成回复。默认使用，便于先跑通整套流程。"""
from __future__ import annotations

import json
import re

from .base import LLMProvider, Message


class MockProvider(LLMProvider):
    name = "mock"

    def complete(self, system: str, messages: list[Message], *,
                 max_tokens: int | None = None, effort: str | None = None) -> str:
        last = messages[-1].content if messages else ""

        # 决策层的 judge 请求：要求返回 JSON
        if "JSON" in system and "should_speak" in system:
            hint = re.search(r"触发原因[:：]\s*(.+)", last)
            reason = hint.group(1).strip() if hint else "检测到一个可能需要帮助的情况"
            return json.dumps({
                "should_speak": True,
                "score": 0.7,
                "message": f"（Mock）我注意到：{reason}。需要我帮忙看看吗？",
            }, ensure_ascii=False)

        if "日报" in system or "总结" in system:
            return "（Mock 总结）今天的活动已记录。接入真实模型后，这里会生成结构化日报。"

        return f"（Mock 回复）收到：「{last[:80]}」。在 config.toml 里配置真实模型后我就能真正回答了。"
