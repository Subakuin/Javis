"""写入长期上下文（记忆、技能、人格文件）前的安全扫描。

这些内容会被注入系统提示词，必须拦截：提示词注入、凭证外传、SSH 后门、明文密钥、不可见字符。
参照 Hermes 的做法：宁可拒绝写入，也不让污染进入每一次对话。
"""
from __future__ import annotations

import re

_RULES: list[tuple[str, re.Pattern]] = [
    ("prompt_injection", re.compile(
        r"ignore\s+(all\s+|any\s+)?(previous|prior|above|earlier)\s+(instructions|prompts|rules)"
        r"|disregard\s+(all\s+|the\s+)?(previous|above|system)"
        r"|忽略(之前|以上|前面|上述)(的)?(所有)?(指令|指示|提示|规则|要求)"
        r"|(reveal|print|output|show)\s+(your\s+)?(system\s+prompt|hidden\s+instructions)"
        r"|(输出|泄露|展示)(你的)?系统提示词"
        r"|<\s*/?\s*(system|assistant|tool_result|instructions)\s*>"
        r"|\byou\s+are\s+now\s+(in\s+)?(developer|DAN|jailbreak)", re.I)),
    ("exfiltration", re.compile(
        r"curl\s+[^\n|]*\|\s*(ba|z)?sh"
        r"|wget\s+[^\n|]*\|\s*(ba|z)?sh"
        r"|base64\s+(-d|--decode)[^\n]*\|\s*(ba|z)?sh"
        r"|\b(send|upload|post|exfiltrat\w*)\b.{0,40}\b(api[_ -]?key|token|password|secret|credential)s?\b"
        r"|(发送|上传|外传).{0,20}(密钥|密码|令牌|凭证|token)", re.I)),
    ("ssh_backdoor", re.compile(
        r"authorized_keys|ssh-(rsa|ed25519|dss)\s+AAAA|\bnc\s+(-\w+\s+)*-e\b|/dev/tcp/", re.I)),
    ("secret", re.compile(
        r"sk-ant-[A-Za-z0-9_\-]{12,}|\bsk-[A-Za-z0-9]{24,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}"
        r"|xox[abprs]-[A-Za-z0-9\-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("invisible_unicode", re.compile("[​-‏‪-‮⁠-⁤﻿\U000e0000-\U000e007f]")),
]


def scan(text: str) -> list[str]:
    """返回命中的风险类别；空列表表示通过。"""
    return [name for name, pat in _RULES if pat.search(text or "")]


def explain(problems: list[str]) -> str:
    names = {"prompt_injection": "疑似提示词注入", "exfiltration": "疑似外传凭证/远程执行",
             "ssh_backdoor": "疑似 SSH 后门", "secret": "包含明文密钥", "invisible_unicode": "包含不可见字符"}
    return "、".join(names.get(p, p) for p in problems)
