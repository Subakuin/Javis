"""API Key 存在 macOS 钥匙串里：服务名 Javis，账户名就是环境变量名（如 OPENAI_API_KEY）。

从 Javis.app 启动时读不到终端里 export 的环境变量，所以设置界面把 Key 存进钥匙串，
Javis 启动时再把它们放进本进程的环境变量（已经设置了同名环境变量时以环境变量为准）。
读写都用系统自带的 /usr/bin/security：写入时 Key 走标准输入，不出现在命令行参数里（ps 看不到）。
"""
from __future__ import annotations

import logging
import os
import re
import subprocess

log = logging.getLogger(__name__)

SERVICE = "Javis"
KNOWN_NAMES = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_API_KEY")
_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_VALUE_RE = re.compile(r"^[A-Za-z0-9._~+/=:@-]{8,512}$")  # 常见 API Key 的字符集；也保证写入命令无需转义


class SecretError(Exception):
    pass


def disabled() -> bool:
    """JAVIS_NO_KEYCHAIN=1 时完全不碰钥匙串（单元测试用）。"""
    return os.environ.get("JAVIS_NO_KEYCHAIN") == "1"


def _security(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(["/usr/bin/security", *args], input=stdin, capture_output=True, text=True, timeout=15)


def check_name(name: str) -> str:
    if not _NAME_RE.match(name or ""):
        raise SecretError(f"名称不对：{name!r}（应是环境变量名，如 OPENAI_API_KEY）")
    return name


def get_secret(name: str, service: str = SERVICE) -> str | None:
    check_name(name)
    if disabled():
        return None
    try:
        r = _security(["find-generic-password", "-s", service, "-a", name, "-w"])
    except (OSError, subprocess.TimeoutExpired):
        return None
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def set_secret(name: str, value: str, service: str = SERVICE) -> None:
    check_name(name)
    value = (value or "").strip()
    if not _VALUE_RE.match(value):
        raise SecretError("Key 格式不对：只能包含字母、数字和 . _ ~ + / = : @ -，长度 8–512")
    if disabled():
        raise SecretError("钥匙串已停用（JAVIS_NO_KEYCHAIN=1）")
    # security -i 从标准输入读命令：Key 不进入进程参数列表
    command = f'add-generic-password -U -s "{service}" -a "{name}" -l "{service} {name}" -w "{value}"\n'
    try:
        r = _security(["-i"], stdin=command)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SecretError(f"写入钥匙串失败：{e}") from e
    if r.returncode != 0 or get_secret(name, service) != value:
        detail = (r.stderr or "").strip().splitlines()[-1:] or ["未知原因"]
        raise SecretError(f"写入钥匙串失败：{detail[0]}")


def delete_secret(name: str, service: str = SERVICE) -> bool:
    check_name(name)
    if disabled():
        return False
    try:
        return _security(["delete-generic-password", "-s", service, "-a", name]).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def mask(value: str | None) -> str:
    return f"••••{value[-4:]}" if value else ""


def env_names(cfg: dict) -> list[str]:
    """配置里会用到的 Key 名：内置的几个 + 各处 *_api_key_env 指定的名字。"""
    names = list(KNOWN_NAMES)
    for section, key in (("llm", "api_key_env"), ("llm_judge", "api_key_env"), ("llm_review", "api_key_env"),
                         ("voice", "stt_api_key_env"), ("voice", "tts_api_key_env")):
        value = (cfg.get(section) or {}).get(key)
        if isinstance(value, str) and _NAME_RE.match(value) and value not in names:
            names.append(value)
    return names


def load_into_env(names) -> list[str]:
    """把钥匙串里的 Key 放进环境变量（只补没设置的）。返回加载了哪些名字，不记录值。"""
    loaded: list[str] = []
    if disabled():
        return loaded
    for name in names:
        if os.environ.get(name):
            continue
        value = get_secret(name)
        if value:
            os.environ[name] = value
            loaded.append(name)
    if loaded:
        log.info("已从钥匙串加载：%s", "、".join(loaded))
    return loaded
