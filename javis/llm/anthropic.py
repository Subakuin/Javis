"""Claude（Anthropic 官方 Python SDK）。

凭证由 SDK 自动解析：ANTHROPIC_API_KEY（或配置里的 api_key）→ `ant auth login` 的登录态。
环境里的 ANTHROPIC_AUTH_TOKEN 默认忽略（多为宿主程序注入），use_env_auth_token = true 时才使用。
需要：pip install anthropic
"""
from __future__ import annotations

import logging
import os

from .base import LLMError, LLMProvider, Message, OnTool, encode_image

try:
    import anthropic
except ImportError:  # pragma: no cover
    anthropic = None  # type: ignore

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
WEB_SEARCH_TOOL = "web_search_20260209"
_CAP_NOTE = "（系统提示：本轮工具调用次数已达上限，请基于已获得的信息直接给出最终答复，不要再调用工具。）"


def _block_type(b) -> str:
    return b.get("type", "") if isinstance(b, dict) else getattr(b, "type", "")


def echo_content(blocks: list) -> list:
    """按官方规则整理要回传的 assistant 内容。

    发生拒答降级时，最后一个 fallback 块之前的 thinking / tool_use / 未配对的 server_tool_use
    不能回传；fallback 块本身必须原位保留。没有 fallback 块时原样回传（思考块必须原样保留）。
    """
    idx = max((i for i, b in enumerate(blocks) if _block_type(b) == "fallback"), default=-1)
    if idx < 0:
        return list(blocks)
    result_ids = {getattr(b, "tool_use_id", None) for b in blocks if _block_type(b).endswith("_tool_result")}
    kept = []
    for i, b in enumerate(blocks):
        t = _block_type(b)
        if i < idx:
            if t == "server_tool_use" and getattr(b, "id", None) not in result_ids:
                continue
            if t not in ("text", "server_tool_use", "fallback") and not t.endswith("_tool_result"):
                continue
        kept.append(b)
    return kept


def _text_of(blocks: list) -> str:
    return "".join(getattr(b, "text", "") for b in blocks if _block_type(b) == "text")


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        if anthropic is None:
            raise LLMError("未安装 anthropic SDK：pip install anthropic")
        self.model = self.model or DEFAULT_MODEL
        # Claude 5 系列思考始终开启，max_tokens 包含思考用量，不宜设得太小
        self.max_tokens = int(cfg.get("max_tokens", 16000))
        self.fallbacks = cfg.get("fallbacks", True)  # 被安全分类器拒答时由服务端自动换模型重试
        self.web_search = cfg.get("web_search", True)
        self.web_search_max_uses = int(cfg.get("web_search_max_uses", 5))
        self.prompt_cache = cfg.get("prompt_cache", True)
        if not cfg.get("use_env_auth_token", False):
            # 其他程序（如宿主应用）注入的 token 不是给 Javis 用的，默认不读取；
            # 即便同时设置了 API Key 也要移除，否则 SDK 会把两种凭证一起发出去
            if os.environ.pop("ANTHROPIC_AUTH_TOKEN", None):
                log.info("已忽略环境中的 ANTHROPIC_AUTH_TOKEN（设置 use_env_auth_token = true 可启用）")
        kwargs: dict = {"timeout": self.timeout}
        if cfg.get("api_key"):
            kwargs["api_key"] = cfg["api_key"]
        if cfg.get("base_url"):
            kwargs["base_url"] = cfg["base_url"]
        try:
            self.client = anthropic.Anthropic(**kwargs)
        except anthropic.AnthropicError as e:
            raise LLMError(f"Claude 客户端初始化失败：{e}") from e

    @property
    def supports_vision(self) -> bool:
        return bool(self.cfg.get("vision", True))

    # ---- 消息构造 -------------------------------------------------------------
    def _image_blocks(self, images: list[str]) -> list[dict]:
        out = []
        for img in images:
            media, data = encode_image(img)
            out.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
        return out

    def _content(self, m: Message):
        if not (m.images and self.supports_vision):
            return m.content
        return self._image_blocks(m.images) + [{"type": "text", "text": m.content}]

    def _tool_result(self, tool_use_id: str, r) -> dict:
        content = r.text or "(无输出)"
        if r.images and self.supports_vision:
            content = [{"type": "text", "text": content}] + self._image_blocks(r.images)
        block = {"type": "tool_result", "tool_use_id": tool_use_id, "content": content}
        if r.is_error:
            block["is_error"] = True
        return block

    # ---- 请求 -----------------------------------------------------------------
    def _create(self, *, system: str, messages: list, max_tokens: int | None = None,
                effort: str | None = None, tools: list | None = None, cache: bool = False):
        params: dict = {
            "model": self.model,
            "max_tokens": max_tokens or self.max_tokens,
            "system": system,
            "messages": messages,
        }
        if effort or self.effort:
            params["output_config"] = {"effort": effort or self.effort}
        if tools:
            params["tools"] = tools
        if cache and self.prompt_cache:
            params["cache_control"] = {"type": "ephemeral"}  # 自动缓存：多轮/多步时复用前缀
        try:
            if self.fallbacks:
                return self.client.beta.messages.create(betas=[FALLBACK_BETA], fallbacks="default", **params)
            return self.client.messages.create(**params)
        except anthropic.AuthenticationError as e:
            raise LLMError("Claude 鉴权失败：请检查 ANTHROPIC_API_KEY，或运行 `ant auth login`") from e
        except anthropic.PermissionDeniedError as e:
            raise LLMError(f"Claude 权限不足：{e.message}") from e
        except anthropic.NotFoundError as e:
            raise LLMError(f"模型不存在或无权访问：{self.model}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Claude 限流（SDK 已自动重试），请稍后再试") from e
        except anthropic.BadRequestError as e:
            raise LLMError(f"请求参数错误：{e.message}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Claude 服务错误 {e.status_code}：{e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError("无法连接 Claude API，请检查网络") from e
        except TypeError as e:
            if "authentication" in str(e).lower():
                raise LLMError("未找到 Claude 凭证：运行 `ant auth login`，或设置 ANTHROPIC_API_KEY") from e
            raise

    def complete(self, system: str, messages: list[Message], *,
                 max_tokens: int | None = None, effort: str | None = None) -> str:
        resp = self._create(system=system, max_tokens=max_tokens, effort=effort,
                            messages=[{"role": m.role, "content": self._content(m)} for m in messages])
        if resp.stop_reason == "refusal":
            raise LLMError("Claude 拒绝了该请求")
        text = _text_of(resp.content)
        if not text and resp.stop_reason == "max_tokens":
            raise LLMError("输出被 max_tokens 截断，请调大该配置")
        return text

    def chat(self, system, history, user, tools=None, ctx=None, *,
             max_steps: int = 12, effort: str | None = None, on_tool: OnTool | None = None) -> str:
        """手写工具循环：Javis 的工具注册表需要同时服务多家模型，并支持审批与图片结果。"""
        tool_defs = tools.anthropic_schema() if tools is not None else []
        if tools is not None and tools.web_search and self.web_search:
            tool_defs.append({"type": WEB_SEARCH_TOOL, "name": "web_search",
                              "max_uses": self.web_search_max_uses})
        history.append({"role": "user", "content": self._content(user)})
        steps = pauses = 0
        while True:
            resp = self._create(system=system, messages=history, effort=effort,
                                tools=tool_defs or None, cache=True)
            content = echo_content(resp.content)
            history.append({"role": "assistant", "content": content})
            calls = [b for b in content if _block_type(b) == "tool_use"]

            if resp.stop_reason == "pause_turn":  # 服务端工具（联网搜索）暂停：原样回传即可继续
                pauses += 1
                if pauses <= max_steps:
                    continue
                return self._finish(history, calls, content, "（搜索步骤过多，已中止）")
            if resp.stop_reason != "tool_use" or not calls:
                fallback = "抱歉，这个请求我无法处理。" if resp.stop_reason == "refusal" else ""
                return self._finish(history, calls, content, fallback)

            steps += 1
            if steps > max_steps:  # 提示过上限仍在调用工具：取消本次调用
                return self._finish(history, calls, content, "（工具调用次数过多，已中止本轮）")
            results = []
            for b in calls:
                if on_tool:
                    on_tool(b.name, b.input)
                if tools is None:
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": "无可用工具", "is_error": True})
                else:
                    results.append(self._tool_result(b.id, tools.execute(b.name, b.input, ctx)))
            if steps == max_steps:
                results.append({"type": "text", "text": _CAP_NOTE})
            history.append({"role": "user", "content": results})

    @staticmethod
    def _finish(history: list, calls: list, content: list, fallback: str) -> str:
        """结束本轮。若最后一条 assistant 里还有未执行的 tool_use，补上"已取消"结果，保证历史合法。"""
        if calls:
            history.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "content": "已取消：本轮未执行", "is_error": True}
                for b in calls]})
        return _text_of(content) or fallback
