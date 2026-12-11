"""OpenAI Responses API（POST /v1/responses），带工具循环。

GPT-6.2 Sol / Astra 这类新模型：Chat Completions 能聊天，但**工具调用只支持 Responses API**。
按官方文档的无状态用法实现：
- store=false：服务端不保存对话，每次请求都带上完整历史；
- 上一轮返回的 output 条目（加密的推理条目、带 phase 的消息、function_call、web_search_call）原样追加回历史，
  再追加 function_call_output。历史只追加不改写：GPT-6.2 起改动前缀会让 API 丢弃之前的推理；
- 系统提示词放在 input 第一条 developer 消息里（GPT-6.2 起顶层 instructions 会排到 input 之后，不利于提示缓存）；
- 不传 temperature / top_p（GPT-6.2 不支持）；reasoning.effort 不能为 none。

两种计费方式（配置里的 auth）：
- api_key（默认）：OPENAI_API_KEY 或兼容中转，按 API 用量计费；
- chatgpt：用 ChatGPT 账号登录（python -m javis login），用 ChatGPT 套餐额度。只能请求官方
  https://api.openai.com/v1/responses，必须 store=false + stream=true（SSE），max_output_tokens 等字段不支持。
  出错时直接报错，不会悄悄换成 API Key 计费。
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from ..auth.chatgpt import RESOURCE, USAGE_URL, AuthError, get_auth
from ..net import urlopen
from .base import LLMError, LLMProvider, Message, OnTool, encode_image
from .http_util import post_json

log = logging.getLogger(__name__)

_CAP_NOTE = "（系统提示：本轮工具调用次数已达上限，请基于已获得的信息直接给出最终答复，不要再调用工具。）"

# ---- ChatGPT 套餐（auth = "chatgpt"）------------------------------------------------------------
# 官方文档列出的、套餐模式不接受的请求字段：发送前去掉
PLAN_UNSUPPORTED = ("background", "conversation", "max_output_tokens", "max_tool_calls", "metadata", "moderation",
                    "multi_agent", "prompt", "prompt_cache_retention", "safety_identifier", "temperature",
                    "top_logprobs", "top_p", "truncation", "user")
PLAN_RETRYABLE = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}
PLAN_BACKOFF = (2.0, 6.0)  # 暂时不可用（503）时的重试间隔，秒
PLAN_MESSAGES = {
    "subscription_sharing_usage_limit_exceeded":
        f"ChatGPT 套餐额度已用完（Plus 的 5 小时额度与 ChatGPT、Codex 等共用），请稍后再试。用量：{USAGE_URL}",
    "subscription_sharing_user_not_eligible":
        "这个 ChatGPT 账号目前不能在第三方应用里使用套餐额度（需要符合条件的付费套餐，或这项功能还没向你的账号开放）",
    "subscription_sharing_usage_unavailable": "ChatGPT 套餐的用量服务暂时不可用，请稍后再试",
    "subscription_sharing_user_unavailable": "暂时无法确认你的 ChatGPT 账号状态，请稍后再试",
    "subscription_sharing_route_not_supported": "ChatGPT 套餐模式不支持这个接口",
    "subscription_sharing_invalid_user": "ChatGPT 登录状态无效，请重新运行 python -m javis login",
    "chatpass_v2_scope_not_authorized": "授权里缺少「使用 ChatGPT 套餐」权限：重新运行 python -m javis login，并在授权页同意",
    "chatpass_v2_invalid_authorization_context": "ChatGPT 授权已失效，请重新运行 python -m javis login",
}
_CODE_RE = re.compile(r"^[a-z][a-z0-9_.]+$")


class StreamError(Exception):
    """套餐模式的请求错误：HTTP 状态码、错误码（如 subscription_sharing_usage_limit_exceeded）、出错的参数。"""

    def __init__(self, message: str, *, status: int = 0, code=None, param=None):
        super().__init__(message)
        self.status, self.code, self.param = status, str(code or ""), str(param or "")


def _parse_error_body(raw: str) -> tuple[str, str, str]:
    """(code, param, message)。错误体可能是 {"error": {...}}，也可能是 {"detail": ...}。"""
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        return "", "", raw[:300]
    err = (body.get("error") or body.get("detail")) if isinstance(body, dict) else None
    if isinstance(err, dict):
        return (str(err.get("code") or err.get("type") or ""), str(err.get("param") or ""),
                str(err.get("message") or ""))
    if isinstance(err, str):
        return (err, "", "") if _CODE_RE.match(err) else ("", "", err)
    return "", "", raw[:300]


def iter_sse(lines):
    """解析 Server-Sent Events，逐个产出 data 字段里的 JSON（多行 data 按规范用换行拼接）。"""
    data: list[str] = []

    def flush():
        text = "\n".join(data)
        data.clear()
        if text.strip() in ("", "[DONE]"):
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            log.debug("忽略无法解析的 SSE 数据")
            return None

    for raw in lines:
        line = (raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw).rstrip("\r\n")
        if not line:
            if (ev := flush()) is not None:
                yield ev
        elif not line.startswith(":"):  # 冒号开头是注释 / 心跳
            name, _, value = line.partition(":")
            if name == "data":
                data.append(value[1:] if value.startswith(" ") else value)
    if (ev := flush()) is not None:
        yield ev


def stream_response(url: str, payload: dict, token: str, timeout: float) -> dict:
    """发出流式请求并收齐事件，返回与非流式相同结构的 response。只有收到 completed / incomplete 才算结束。"""
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "content-type": "application/json", "accept": "text/event-stream", "authorization": f"Bearer {token}"})
    items: dict[int, dict] = {}
    try:
        with urlopen(req, timeout) as resp:
            for ev in iter_sse(resp):
                kind = ev.get("type", "")
                if kind == "response.output_item.done" and isinstance(ev.get("item"), dict):
                    items[int(ev.get("output_index", len(items)))] = ev["item"]
                elif kind in ("response.completed", "response.incomplete"):
                    data = ev.get("response") or {}
                    if not data.get("output"):  # 最终事件不一定带完整 output：用逐条收到的条目
                        data["output"] = [items[i] for i in sorted(items)]
                    data.setdefault("status", kind.rsplit(".", 1)[1])
                    return data
                elif kind == "response.failed":
                    err = (ev.get("response") or {}).get("error") or {}
                    raise StreamError(err.get("message") or "响应失败", code=err.get("code"), param=err.get("param"))
                elif kind == "error":
                    err = ev["error"] if isinstance(ev.get("error"), dict) else ev
                    raise StreamError(err.get("message") or "流式响应出错", code=err.get("code"), param=err.get("param"))
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode(errors="replace")
        finally:
            e.close()
        code, param, msg = _parse_error_body(raw)
        raise StreamError(msg or code or f"HTTP {e.code}", status=e.code, code=code, param=param) from e
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as e:
        raise StreamError(f"请求失败：{e}", code="network") from e
    raise StreamError("流式响应在完成前中断了", code="stream_incomplete")


def plan_error_message(e: StreamError) -> str:
    if e.code == "subscription_sharing_unsupported_capability":
        return f"ChatGPT 套餐模式不支持这个功能{f'（{e.param}）' if e.param else ''}：{e}"
    if e.code in PLAN_MESSAGES:
        return PLAN_MESSAGES[e.code]
    if e.status == 401:
        return "ChatGPT 登录已失效，请重新运行 python -m javis login"
    if e.status == 429:
        return f"请求太频繁或套餐额度不足，请稍后再试（用量：{USAGE_URL}）：{e}"
    if "model" in e.code:
        return f"{e}（运行 python -m javis login --status 查看这个账号能用的模型）"
    if e.code == "network":
        return f"连不上 OpenAI：{e}"
    return f"ChatGPT 套餐调用出错{f'（HTTP {e.status}）' if e.status else ''}：{e}"


class OpenAIResponsesProvider(LLMProvider):
    name = "openai_responses"

    def __init__(self, cfg: dict):
        super().__init__(cfg)
        if not self.model:
            raise LLMError("openai_responses 需要在配置中指定 model（如 gpt-6.2-sol）")
        self.base_url = cfg.get("base_url", "https://api.openai.com/v1").rstrip("/")
        self.api_key = cfg.get("api_key") or os.environ.get(cfg.get("api_key_env", "OPENAI_API_KEY"), "")
        self.max_tokens = int(cfg.get("max_tokens", 16000))  # max_output_tokens，含推理用量
        self.reasoning = cfg.get("reasoning", True)  # 用非推理模型时设为 false
        self.web_search = cfg.get("web_search", True)
        self.verbosity = cfg.get("verbosity")  # low | medium | high
        self.auth = cfg.get("auth") or "api_key"
        if self.auth not in ("api_key", "chatgpt"):
            raise LLMError(f"auth 只能是 api_key 或 chatgpt，现在是：{self.auth}")
        self.chatgpt = None
        if self.auth == "chatgpt":
            # 套餐额度只能走官方接口：不读 API Key，出错也不换计费方式
            if cfg.get("base_url", RESOURCE).rstrip("/") != RESOURCE:
                log.warning("auth = chatgpt 时只能用官方接口，已忽略 base_url = %s", cfg["base_url"])
            self.base_url, self.api_key = RESOURCE, ""
            self.chatgpt = get_auth(cfg.get("auth_dir") or "~/.javis/auth")

    @property
    def supports_vision(self) -> bool:
        return bool(self.cfg.get("vision", True))

    # ---- 请求 ---------------------------------------------------------------------------
    def _create(self, system: str, items: list, *, max_tokens: int | None = None, effort: str | None = None,
                tools: list | None = None, tool_choice: str | None = None, cache_key: str | None = None) -> dict:
        payload: dict = {
            "model": self.model,
            "input": ([{"role": "developer", "content": system}] if system else []) + items,
            "max_output_tokens": max_tokens or self.max_tokens,
            "store": False,
        }
        if self.reasoning:
            payload["include"] = ["reasoning.encrypted_content"]  # 新版默认就带，显式写上兼容中转与旧版本
            if effort or self.effort:
                payload["reasoning"] = {"effort": effort or self.effort}
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        if self.verbosity:
            payload["text"] = {"verbosity": self.verbosity}
        if cache_key:
            payload["prompt_cache_key"] = cache_key
        if self.chatgpt is not None:
            return self._create_plan(payload)
        if not self.api_key and "api.openai.com" in self.base_url:
            raise LLMError(f"未找到 OpenAI API Key：设置环境变量 {self.cfg.get('api_key_env', 'OPENAI_API_KEY')}")
        headers = {"authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = post_json(f"{self.base_url}/responses", payload, headers, self.timeout)
        err = data.get("error")
        if err or data.get("status") == "failed":
            msg = err.get("message") if isinstance(err, dict) else err
            raise LLMError(f"Responses API 出错：{msg or data.get('status')}")
        return data

    def _create_plan(self, payload: dict) -> dict:
        """ChatGPT 套餐：去掉不支持的字段，store=false + stream=true；401 刷新一次、503 退避重试。"""
        for key in PLAN_UNSUPPORTED:
            payload.pop(key, None)
        payload.update(store=False, stream=True)
        backoff = list(PLAN_BACKOFF)
        refreshed = force_refresh = False
        while True:
            if not self.web_search and payload.get("tools"):
                payload["tools"] = [t for t in payload["tools"] if t.get("type") != "web_search"]
                if not payload["tools"]:
                    payload.pop("tools")
                    payload.pop("tool_choice", None)
            try:
                token = (self.chatgpt.refresh(force=True)["access_token"] if force_refresh
                         else self.chatgpt.access_token())
                force_refresh = False
                return stream_response(f"{self.base_url}/responses", payload, token, max(self.timeout, 300.0))
            except AuthError as e:
                raise LLMError(str(e)) from e
            except StreamError as e:
                if e.status == 401 and not refreshed:  # 令牌可能刚过期或在别处被撤销：强制刷新一次再试
                    refreshed = force_refresh = True
                    continue
                if (e.status == 503 or e.code in PLAN_RETRYABLE) and backoff:
                    time.sleep(backoff.pop(0))
                    continue
                if (e.code == "subscription_sharing_unsupported_capability" and self.web_search
                        and any(t.get("type") == "web_search" for t in payload.get("tools", []))
                        and (not e.param or "tool" in e.param or "web_search" in e.param)):
                    log.warning("ChatGPT 套餐不支持联网搜索工具，已关闭 web_search 后重试")
                    self.web_search = False
                    continue
                raise LLMError(plan_error_message(e)) from e

    def _content(self, text: str, images: list[str]):
        if not (images and self.supports_vision):
            return text
        parts: list[dict] = [{"type": "input_text", "text": text}]
        for img in images:
            media, data = encode_image(img)
            parts.append({"type": "input_image", "image_url": f"data:{media};base64,{data}", "detail": "auto"})
        return parts

    def _tool_defs(self, tools) -> list[dict]:
        if tools is None:
            return []
        # strict=false：Javis 的工具参数里有可选字段，严格模式要求所有字段必填
        defs = [{"type": "function", "name": d["function"]["name"],
                 "description": d["function"].get("description", ""),
                 "parameters": d["function"].get("parameters") or {"type": "object", "properties": {}},
                 "strict": False}
                for d in tools.openai_schema()]
        if tools.web_search and self.web_search:
            defs.append({"type": "web_search"})
        return defs

    @staticmethod
    def _text(output: list[dict]) -> str:
        """取最终回复：有 phase=final_answer 的消息就只取它们（commentary 是调用工具前的旁白）。"""
        msgs = [it for it in output if it.get("type") == "message"]
        final = [m for m in msgs if m.get("phase") == "final_answer"] or msgs
        parts = []
        for m in final:
            for c in m.get("content") or []:
                if c.get("type") == "output_text":
                    parts.append(c.get("text", ""))
                elif c.get("type") == "refusal":
                    parts.append(c.get("refusal", ""))
        return "\n".join(p for p in parts if p).strip()

    # ---- 接口 ---------------------------------------------------------------------------
    def complete(self, system: str, messages: list[Message], *,
                 max_tokens: int | None = None, effort: str | None = None) -> str:
        items = [{"role": "assistant", "content": m.content} if m.role == "assistant"
                 else {"role": "user", "content": self._content(m.content, m.images)} for m in messages]
        data = self._create(system, items, max_tokens=max_tokens, effort=effort)
        text = self._text(data.get("output") or [])
        if not text and data.get("status") == "incomplete":
            raise LLMError(f"回复未完成：{(data.get('incomplete_details') or {}).get('reason', '未知原因')}")
        return text

    def chat(self, system, history, user, tools=None, ctx=None, *,
             max_steps: int = 12, effort: str | None = None, on_tool: OnTool | None = None) -> str:
        history.append({"role": "user", "content": self._content(user.content, user.images)})
        defs = self._tool_defs(tools)
        cache_key = f"javis-{ctx.session_id}" if ctx is not None and ctx.session_id else None
        steps = 0
        while True:
            capped = steps >= max_steps
            # 到上限时保留工具定义（不破坏缓存前缀），用 tool_choice=none 禁止继续调用
            data = self._create(system, history, effort=effort, tools=defs,
                                tool_choice="none" if capped else None, cache_key=cache_key)
            output = data.get("output") or []
            history.extend(output)
            text = self._text(output)
            calls = [it for it in output if it.get("type") == "function_call"]
            if not calls:
                if data.get("status") == "incomplete":
                    reason = (data.get("incomplete_details") or {}).get("reason", "未知原因")
                    text = f"{text}\n（回复未完成：{reason}）".strip()
                return text or "（模型没有给出文字回复）"
            if capped or tools is None:  # 万一仍调用工具：补上取消结果，保证下一轮历史合法
                history.extend({"type": "function_call_output", "call_id": c.get("call_id"),
                                "output": "[已取消] 工具调用次数已达上限"} for c in calls)
                return text or "（工具调用次数过多，已中止本轮）"
            for c in calls:
                name = c.get("name", "")
                try:
                    args = json.loads(c.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments 不是对象")
                except (json.JSONDecodeError, ValueError):
                    history.append({"type": "function_call_output", "call_id": c.get("call_id"),
                                    "output": "[错误] 参数不是合法的 JSON 对象，请重新调用"})
                    continue
                if on_tool:
                    on_tool(name, args)
                r = tools.execute(name, args, ctx)
                text_out = ("[错误] " if r.is_error else "") + (r.text or "(无输出)")
                history.append({"type": "function_call_output", "call_id": c.get("call_id"),
                                "output": self._content(text_out, r.images)})
            steps += 1
            if steps >= max_steps:
                history.append({"role": "developer", "content": _CAP_NOTE})
