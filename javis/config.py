from __future__ import annotations

import copy
import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_NAME = "config.example.toml"  # 仓库里带注释的示例；个人的 config.toml 不提交

DEFAULTS: dict = {
    "general": {"data_dir": "~/.javis", "tick_seconds": 5, "log_level": "INFO"},
    "perception": {"screenshot": True, "screenshot_interval": 60, "ocr": True,
                   "idle_threshold": 300, "app_blacklist": [], "retention_days": 3},
    "llm": {"provider": "mock"},
    "llm_judge": {},
    "llm_review": {},
    "agent": {"persona_name": "Javis", "user_title": "先生", "max_tool_steps": 12, "voice_effort": "low",
              "context_files": []},
    "memory": {"memory_char_limit": 2200, "user_char_limit": 1375, "user_profile_enabled": True,
               "review_enabled": True, "nudge_interval": 8},
    "skills": {"creation_nudge_interval": 12, "external_dirs": []},
    "cron": {"allow_agent_scheduling": False},
    "jarvis": {"city": "", "briefing": True, "briefing_hour": 6, "calendar": True, "allow_shell": False,
               "safe_shortcuts": []},
    "proactive": {},
    "notify": {"voice": False, "sound": "Glass"},
    "voice": {"enabled": False, "wake_word": "openwakeword", "wake_model": "hey_jarvis", "wake_threshold": 0.5,
              "keywords": ["贾维斯", "jarvis", "javis"], "stt": "sensevoice", "tts": "say",
              "speak_suggestions": True, "follow_up_seconds": 6},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def auth_dir(cfg: dict) -> Path:
    """ChatGPT 登录凭证目录：[llm] auth_dir，默认 <data_dir>/auth。"""
    return Path(cfg["llm"].get("auth_dir") or Path(cfg["general"]["data_dir"]) / "auth").expanduser()


def config_path(path: str | Path | None = None) -> Path:
    return Path(path).expanduser().resolve() if path else ROOT / "config.toml"


def ensure_config(path: str | Path | None = None) -> bool:
    """刚 clone 下来、默认位置还没有 config.toml 时，从 config.example.toml 复制一份（权限 0600）；返回是否新建。

    config.toml 里是个人设置（称呼、城市、代理、模型），已写进 .gitignore。只处理默认位置：
    用 -c 指定的文件不存在时照旧按默认值运行，不会在别处创建文件；已有的文件永远不覆盖。
    """
    p = config_path(path)
    example = ROOT / EXAMPLE_NAME
    if p != ROOT / "config.toml" or p.exists() or not example.exists():
        return False
    text = example.read_text(encoding="utf-8")
    try:
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:  # 已存在（另一个进程刚建好）或目录不可写：不覆盖，照旧用内置默认值
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
    except BaseException:
        p.unlink(missing_ok=True)  # 写到一半失败就删掉，下次再生成
        raise
    return True


def apply_runtime_env(cfg: dict) -> list[str]:
    """从 Javis.app 启动时拿不到终端里的环境变量：按配置设置代理，再从钥匙串补上 API Key。

    返回从钥匙串加载的 Key 名（不含值）。已经设置的同名环境变量优先，钥匙串不覆盖它。
    """
    proxy = str(cfg["general"].get("proxy") or "").strip()
    if proxy:  # 配置里写了代理就用它（比终端里的代理变量更明确）
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            os.environ[name] = proxy
        for name in ("NO_PROXY", "no_proxy"):
            os.environ.setdefault(name, "127.0.0.1,localhost,::1")
    from . import secrets

    return secrets.load_into_env(secrets.env_names(cfg))


def load_config(path: str | Path | None = None) -> dict:
    p = config_path(path)
    ensure_config(p)  # 首次运行：从示例生成 config.toml
    user = tomllib.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cfg = _merge(DEFAULTS, user)
    # 评审 / 复盘模型未单独配置的字段沿用主模型（可以给它们配更便宜的模型或更低的 effort）
    cfg["llm_judge"] = _merge(cfg["llm"], cfg.get("llm_judge") or {})
    cfg["llm_review"] = _merge(cfg["llm"], cfg.get("llm_review") or {})
    return cfg
