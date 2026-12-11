"""OpenAI 兼容的 /chat/completions 接口（含 function calling 工具循环）。

适用于 OpenAI、DeepSeek、通义千问、Kimi、智谱、以及本地 Ollama / LM Studio / vLLM 等。
注意：OpenAI 的 GPT-6.x（如 gpt-6.2-sol）在 Chat Completions 里不能调用工具，请改用 openai_responses。
"""
from __future__ import annotations

import json
import os

from .base import LLMError, LLMProvider, Message, OnTool, encode_image
from .http_util import post_json


class OpenAICompatProvider(LLMProvider):
    name = "openai_compat"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        self.base_url = cfg.get("base_url", "https://api.openai.com/v1").rstrip("/")
        env = cfg.get("api_key_env", "OPENAI_API_KEY")
        self.api_key = cfg.get("api_key") or os.environ.get(env, "")
        if not self.model:
            raise LLMError("openai_compat 需要在配置中指定 model")
        # OpenAI 官方接口已弃用 max_tokens（推理模型不兼容），改用 max_completion_tokens；其他兼容服务仍用 max_tokens
        self.token_param = cfg.get("max_tokens_param") or (
            "max_completion_tokens" if "api.openai.com" in self.base_url else "max_tokens")
        self.reasoning = cfg.get("reasoning", False)  # true 时发送 reasoning_effort

    def _content(self, text: str, images: list[str]):
        if not (images and self.supports_vision):
            return text
        parts = [{"type": "text", "text": text}]
        for img in images:
            media, data = encode_image(img)
            parts.append({"type": "image_url", "image_url": {"url": f"data:{media};base64,{data}"}})
        return parts

    def _post(self, messages: list, max_tokens: int | None, tools: list | None = None,
              effort: str | None = None) -> dict:
        payload = {"model": self.model, self.token_param: max_tokens or self.max_tokens, "messages": messages}
        if self.reasoning and (effort or self.effort):
            payload["reasoning_effort"] = effort or self.effort
        if tools:
            payload["tools"] = tools
        headers = {"authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = post_json(f"{self.base_url}/chat/completions", payload, headers, self.timeout)
        try:
            return data["choices"][0]["message"]
        except (KeyError, IndexError) as e:
            raise LLMError(f"响应格式异常: {str(data)[:300]}") from e

    def complete(self, system: str, messages: list[Message], *,
                 max_tokens: int | None = None, effort: str | None = None) -> str:
        msgs = [{"role": "system", "content": system}]
        msgs += [{"role": m.role, "content": self._content(m.content, m.images)} for m in messages]
        return self._post(msgs, max_tokens, effort=effort).get("content") or ""

    def chat(self, system, history, user, tools=None, ctx=None, *,
             max_steps: int = 12, effort: str | None = None, on_tool: OnTool | None = None) -> str:
        history.append({"role": "user", "content": self._content(user.content, user.images)})
        tool_defs = tools.openai_schema() if tools is not None and len(tools) else None
        for step in range(max_steps + 1):
            # 最后一步不再提供工具，迫使模型给出最终答复
            msg = self._post([{"role": "system", "content": system}] + history, None,
                             tool_defs if step < max_steps else None, effort=effort)
            calls = msg.get("tool_calls") or []
            assistant = {"role": "assistant", "content": msg.get("content") or ""}
            if calls:
                assistant["tool_calls"] = calls
            history.append(assistant)
            if not calls:
                return msg.get("content") or ""
            images = []
            for c in calls:
                fn = c.get("function", {})
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except json.JSONDecodeError:
                    args = {}
                if on_tool:
                    on_tool(fn.get("name", ""), args)
                r = tools.execute(fn.get("name", ""), args, ctx)
                history.append({"role": "tool", "tool_call_id": c.get("id"),
                                "content": ("[错误] " if r.is_error else "") + (r.text or "(无输出)")})
                images += r.images
            if images and self.supports_vision:  # tool 消息不能带图，改用一条 user 消息附上
                history.append({"role": "user", "content": self._content("（上面工具返回的图片）", images)})
        return history[-1].get("content") or ""
