"""设置界面的后端（纯 Python，不依赖界面，单元测试直接调用）。

- FIELDS：每个设置项的类型、范围和说明。界面据此渲染表单，这里据此校验；
- 读取当前配置；写回 config.toml 时用 tomlkit，保留注释和顺序，写之前备份成 config.toml.bak；
- 模型来源切换与检查、钥匙串里的 API Key、ChatGPT 登录、测试连接、权限、语音、Javis.app。
界面（settings_window.py）通过 dispatch(method, params) 调用 api_* 方法。
"""
from __future__ import annotations

import math
import os
import re
import shutil
import tempfile
import threading
import time
import tomllib
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

import tomlkit

from .. import __version__, secrets
from ..auth.chatgpt import USAGE_URL, WELCOME_BODY, WELCOME_TITLE, AuthError, get_auth
from ..config import DEFAULTS, ROOT, auth_dir, ensure_config, load_config
from . import system

ANT_PROFILE = Path.home() / ".config" / "anthropic"
LINKS = {
    "usage": USAGE_URL,
    "openai_keys": "https://platform.openai.com/api-keys",
    "claude_keys": "https://platform.claude.com/settings/keys",
}


class SettingsError(Exception):
    """直接显示给用户的错误。"""


@dataclass(frozen=True)
class Field:
    page: str
    section: str
    key: str
    kind: str  # bool | int | float | text | choice | list | multi | hours
    label: str
    help: str = ""
    choices: tuple = ()  # ((值, 显示名), ...)
    min: float | None = None
    max: float | None = None
    step: float | None = None
    default: object = None
    suggestions: tuple = ()
    placeholder: str = ""
    pattern: str = ""
    pattern_msg: str = ""
    required: bool = False
    optional: bool = False  # 留空 = 从配置里删掉这一项（用默认值）

    @property
    def id(self) -> str:
        return f"{self.section}.{self.key}"


PAGES = [
    {"id": "general", "title": "通用"}, {"id": "model", "title": "模型"},
    {"id": "proactive", "title": "主动建议"}, {"id": "perception", "title": "观察与隐私"},
    {"id": "voice", "title": "语音"}, {"id": "memory", "title": "记忆与技能"},
    {"id": "permissions", "title": "权限"}, {"id": "about", "title": "关于"},
]
TRIGGERS = (("stuck_on_error", "卡在报错上"), ("context_switch", "频繁切换窗口"), ("ping_pong", "在两个窗口间来回切"),
            ("long_session", "久坐提醒"), ("distraction", "分心提醒"), ("late_night", "深夜提醒"),
            ("battery_low", "电量低"))
SOUNDS = tuple((s, s) for s in ("Glass", "Ping", "Pop", "Purr", "Hero", "Submarine", "Funk", "Tink", "Blow",
                                "Bottle", "Frog", "Morse", "Sosumi", "Basso"))
_PROXY = r"^https?://[^\s/:]+(:\d{1,5})?/?$"

FIELDS: list[Field] = [
    # 通用
    Field("general", "agent", "persona_name", "text", "助手名字", "菜单栏和对话里用的名字", required=True),
    Field("general", "agent", "user_title", "text", "对你的称呼", "首次运行时写进 SOUL.md；之后想改，直接编辑 SOUL.md"),
    Field("general", "jarvis", "city", "text", "天气城市", "用于天气和晨间简报（城市名会发给 Open-Meteo 查询）",
          placeholder="上海"),
    Field("general", "jarvis", "briefing", "bool", "晨间简报", "每天第一次在电脑前活动时，播报天气、日程和待办"),
    Field("general", "jarvis", "briefing_hour", "int", "简报最早几点", min=0, max=23),
    Field("general", "jarvis", "calendar", "bool", "读取日历", "允许读取「日历」里的日程"),
    Field("general", "jarvis", "allow_shell", "bool", "允许执行终端命令", "开启后多一个 run_shell 工具，每次执行前都会先问你"),
    Field("general", "notify", "sound", "choice", "通知提示音", choices=(("", "无声"),) + SOUNDS, default="Glass"),
    Field("general", "general", "proxy", "text", "网络代理",
          "从 Javis.app 启动时读不到终端里的代理设置；需要代理才能访问模型时填这里", placeholder="http://127.0.0.1:7890",
          pattern=_PROXY, pattern_msg="格式如 http://127.0.0.1:7890", optional=True),
    Field("general", "general", "log_level", "choice", "日志级别",
          choices=(("INFO", "普通"), ("DEBUG", "调试（更详细）"), ("WARNING", "只记警告")), default="INFO"),
    # 主动建议
    Field("proactive", "proactive", "enabled", "multi", "开启的提醒", choices=TRIGGERS,
          default=[t[0] for t in TRIGGERS]),
    Field("proactive", "proactive", "use_llm_judge", "bool", "让模型判断要不要开口",
          "关闭后只按规则打分：省额度，但更容易打扰", default=True),
    Field("proactive", "proactive", "attach_screenshot", "bool", "判断时附带截图",
          "判断更准，但会把截图发给模型服务商", default=False),
    Field("proactive", "proactive", "min_interval_minutes", "int", "两条建议最少间隔（分钟）", min=1, max=240, default=10),
    Field("proactive", "proactive", "max_per_hour", "int", "每小时最多几条", min=0, max=20, default=3),
    Field("proactive", "proactive", "trigger_cooldown_minutes", "int", "同类提醒冷却（分钟）", min=1, max=1440,
          default=45),
    Field("proactive", "proactive", "break_minutes", "int", "连续工作多久提醒休息（分钟）", min=10, max=480, default=50),
    Field("proactive", "proactive", "distraction_minutes", "int", "分心多久提醒（分钟）", min=5, max=240, default=20),
    Field("proactive", "proactive", "late_night_hours", "hours", "深夜时段", "从几点到几点算深夜", default=[23, 5]),
    Field("proactive", "proactive", "battery_warning", "int", "电量低于多少提醒（%）", min=5, max=50, default=15),
    Field("proactive", "proactive", "focus_apps", "list", "专注类应用", "在这些应用里时少打扰你"),
    Field("proactive", "proactive", "distraction_keywords", "list", "分心关键词", "窗口标题里出现这些词时算分心"),
    # 观察与隐私
    Field("perception", "perception", "screenshot", "bool", "截屏", "用来理解你在做什么（需要「屏幕录制」权限），截图只存在本机"),
    Field("perception", "perception", "screenshot_interval", "int", "最短截屏间隔（秒）", "切换窗口时会立即截",
          min=10, max=3600),
    Field("perception", "perception", "ocr", "bool", "识别截图里的文字", "用 Apple Vision 在本机识别"),
    Field("perception", "perception", "retention_days", "int", "截图保留天数", min=0, max=90),
    Field("perception", "perception", "idle_threshold", "int", "多久没操作算离开（秒）", min=30, max=3600),
    Field("perception", "general", "tick_seconds", "int", "采样间隔（秒）", min=1, max=60),
    Field("perception", "perception", "app_blacklist", "list", "隐私黑名单", "这些应用不截屏、不记录窗口标题"),
    # 语音
    Field("voice", "voice", "enabled", "bool", "启动时开启语音唤醒", "也可以在菜单栏里随时开关"),
    Field("voice", "voice", "wake_word", "choice", "唤醒方式",
          choices=(("openwakeword", "说 “Hey Jarvis”"), ("keyword", "说“贾维斯”（识别关键词）"),
                   ("none", "不唤醒，只用按下说话"))),
    Field("voice", "voice", "wake_threshold", "float", "唤醒阈值", "越低越容易唤醒，也越容易误触发",
          min=0.1, max=0.95, step=0.05),
    Field("voice", "voice", "keywords", "list", "唤醒关键词", "唤醒方式选“识别关键词”时使用"),
    Field("voice", "voice", "stt", "choice", "语音识别",
          choices=(("sensevoice", "SenseVoice（本机，推荐）"), ("mlx_whisper", "MLX Whisper（本机）"),
                   ("faster_whisper", "faster-whisper（本机）"), ("openai_compat", "在线接口"))),
    Field("voice", "voice", "language", "choice", "识别语言",
          choices=(("auto", "自动"), ("zh", "中文"), ("en", "英语"), ("yue", "粤语"), ("ja", "日语"), ("ko", "韩语")),
          default="auto"),
    Field("voice", "voice", "tts", "choice", "语音播报",
          choices=(("say", "系统语音（本机）"), ("edge", "Edge 神经语音（在线，更自然）"),
                   ("elevenlabs", "ElevenLabs（在线）"), ("openai_compat", "在线接口"))),
    Field("voice", "voice", "say_voice", "text", "系统语音音色", "系统设置 → 辅助功能 → 朗读内容 里可以下载更多音色",
          default="Tingting"),
    Field("voice", "voice", "tts_voice", "text", "在线语音音色", "Edge 语音用；英式管家感可选 en-GB-RyanNeural",
          suggestions=("zh-CN-YunxiNeural", "zh-CN-XiaoxiaoNeural", "zh-CN-YunyangNeural", "en-GB-RyanNeural",
                       "en-US-GuyNeural"), default="zh-CN-YunxiNeural"),
    Field("voice", "voice", "speak_suggestions", "bool", "读出主动建议"),
    Field("voice", "voice", "follow_up_seconds", "int", "回答后免唤醒继续说（秒）", min=0, max=30),
    Field("voice", "voice", "max_spoken_chars", "int", "最多朗读多少字", "更长的回复只读开头，全文发通知",
          min=50, max=4000, default=400),
    # 记忆与技能
    Field("memory", "memory", "review_enabled", "bool", "后台复盘", "自动把值得记住的信息写进记忆和技能"),
    Field("memory", "memory", "nudge_interval", "int", "每几轮对话复盘一次", min=1, max=100),
    Field("memory", "memory", "user_profile_enabled", "bool", "维护用户画像（USER.md）"),
    Field("memory", "memory", "memory_char_limit", "int", "MEMORY.md 字数上限", min=500, max=20000),
    Field("memory", "memory", "user_char_limit", "int", "USER.md 字数上限", min=300, max=20000),
    Field("memory", "skills", "creation_nudge_interval", "int", "累计多少次工具调用后考虑沉淀技能", min=1, max=200),
    Field("memory", "agent", "max_tool_steps", "int", "单轮最多调用几次工具", min=1, max=50),
]

# ---- 模型 --------------------------------------------------------------------------------------
PROVIDERS = (("anthropic", "Claude（Anthropic）"), ("openai_responses", "OpenAI Responses"),
             ("openai_compat", "OpenAI 兼容接口"), ("mock", "离线模板（Mock）"))
EFFORTS = {
    "anthropic": ("low", "medium", "high", "xhigh", "max"),
    "openai_responses": ("low", "medium", "high", "xhigh"),
    "openai_compat": ("low", "medium", "high"),
}
# ChatGPT 账号的模型列表写明了每个模型支持的思考深度（GPT-6.x 有 max / ultra）；界面再按所选模型收窄
CHATGPT_EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra")
MODEL_SUGGESTIONS = {  # 没有账号模型列表时的常用选项；其他模型在界面里选「自定义…」
    "anthropic": ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"),
    "openai_responses": ("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna"),
    "openai_compat": ("deepseek-chat", "deepseek-reasoner", "qwen-plus", "qwen-max"),
}
_ALL_EFFORTS = tuple((e, e) for e in CHATGPT_EFFORTS)
MODEL_FIELDS: list[Field] = [
    Field("model", "llm", "provider", "choice", "提供方", choices=PROVIDERS),
    Field("model", "llm", "auth", "choice", "计费方式", choices=(("api_key", "API Key"), ("chatgpt", "ChatGPT 账号")),
          optional=True),
    Field("model", "llm", "model", "text", "模型", pattern=r"^[\w.:/@+-]{1,100}$", pattern_msg="模型名不对",
          optional=True),
    Field("model", "llm", "effort", "choice", "思考深度", choices=_ALL_EFFORTS, optional=True),
    Field("model", "llm", "base_url", "text", "接口地址", pattern=r"^https?://\S+$", pattern_msg="以 http:// 或 https:// 开头",
          optional=True),
    Field("model", "llm", "api_key_env", "text", "Key 名称", pattern=r"^[A-Z][A-Z0-9_]{1,63}$",
          pattern_msg="大写字母、数字和下划线，如 DEEPSEEK_API_KEY", optional=True),
    Field("model", "llm", "web_search", "bool", "联网搜索"),
    Field("model", "llm_judge", "effort", "choice", "评审思考深度", choices=_ALL_EFFORTS, optional=True),
    Field("model", "llm_judge", "model", "text", "评审模型", "留空则和主模型相同", pattern=r"^[\w.:/@+-]{1,100}$",
          pattern_msg="模型名不对", optional=True),
]
FIELD_INDEX = {f.id: f for f in FIELDS + MODEL_FIELDS}
_RAW_SECTIONS = ("llm_judge", "llm_review")  # 这两节显示文件里的原值（没写 = 沿用主模型）


def model_source(llm: dict) -> str:
    provider = llm.get("provider", "mock")
    if provider == "openai_responses":
        return "chatgpt" if llm.get("auth") == "chatgpt" else "openai"
    return {"anthropic": "anthropic", "openai_compat": "compat"}.get(provider, "mock")


def model_ready(cfg: dict, auth=None) -> tuple[bool, str]:
    """主模型能不能用（只看凭证是否齐全，不发请求）。"""
    llm = cfg["llm"]
    source = model_source(llm)
    if source == "mock":
        return False, "现在用的是离线模板（Mock），不会调用真实模型"
    if source == "chatgpt":
        st = (auth or get_auth(auth_dir(cfg))).status()
        if st:
            return True, f"已用 ChatGPT 账号登录：{st['email'] or '已登录'}"
        return False, "还没有用 ChatGPT 账号登录：点「Continue with ChatGPT」"
    if source == "anthropic":
        if llm.get("api_key") or os.environ.get("ANTHROPIC_API_KEY") or secrets.get_secret("ANTHROPIC_API_KEY"):
            return True, "已找到 Claude API Key"
        if ANT_PROFILE.exists():
            return True, "已找到 ant 登录态"
        return False, "缺少 Claude 凭证：在下面填入 API Key"
    env = llm.get("api_key_env") or "OPENAI_API_KEY"
    if llm.get("api_key") or os.environ.get(env) or secrets.get_secret(env):
        return True, f"已找到 {env}"
    base = llm.get("base_url") or ""
    if source == "compat" and re.match(r"^https?://(localhost|127\.0\.0\.1)", base):
        return True, "本机接口，不需要 Key"
    if source == "openai" and base and "api.openai.com" not in base:
        return True, "使用中转地址（没有设置 Key）"
    return False, f"缺少 {env}：在下面填入 API Key"


def check_model(llm: dict, judge: dict | None = None) -> dict[str, str]:
    """模型设置之间的一致性检查，返回 {字段 id: 错误}。"""
    errors: dict[str, str] = {}
    provider = llm.get("provider")
    if provider not in dict(PROVIDERS):
        return {"llm.provider": f"不支持的提供方：{provider}"}
    if provider == "mock":
        return errors
    if not llm.get("model"):
        errors["llm.model"] = "请填写模型名"
    chatgpt = provider == "openai_responses" and llm.get("auth") == "chatgpt"
    allowed = CHATGPT_EFFORTS if chatgpt else EFFORTS[provider]
    name = "ChatGPT 账号" if chatgpt else dict(PROVIDERS)[provider]
    for fid, effort in (("llm.effort", llm.get("effort")), ("llm_judge.effort", (judge or {}).get("effort"))):
        if effort and effort not in allowed:
            errors[fid] = f"{name} 不支持 {effort}（可选：{' / '.join(allowed)}）"
    if provider == "openai_compat" and not llm.get("base_url"):
        errors["llm.base_url"] = "兼容接口需要填写接口地址"
    if llm.get("auth") == "chatgpt" and provider != "openai_responses":
        errors["llm.auth"] = "ChatGPT 账号只能配合 OpenAI Responses 使用"
    return errors


def validate(field: Field, value):
    """把界面传来的值校验并规整成要写进配置的值；None 表示删掉这一项。出错抛 ValueError。"""
    kind = field.kind
    if value is None or (value == "" and field.optional and kind in ("text", "choice")):
        if field.optional:
            return None
        raise ValueError("不能为空")
    if kind == "bool":
        if not isinstance(value, bool):
            raise ValueError("应为开或关")
        return value
    if kind in ("int", "float"):
        if isinstance(value, bool):
            raise ValueError("应为数字")
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise ValueError("应为数字") from None
        if not math.isfinite(num):
            raise ValueError("应为数字")
        if kind == "int":
            if num != int(num):
                raise ValueError("应为整数")
            num = int(num)
        if (field.min is not None and num < field.min) or (field.max is not None and num > field.max):
            lo, hi = (f"{x:g}" if x is not None else "" for x in (field.min, field.max))
            raise ValueError(f"范围是 {lo}–{hi}")
        return num
    if kind == "text":
        if not isinstance(value, str):
            raise ValueError("应为文字")
        value = value.strip()
        if "\n" in value or len(value) > 500:
            raise ValueError("太长或包含换行")
        if not value and field.required:
            raise ValueError("不能为空")
        if value and field.pattern and not re.match(field.pattern, value):
            raise ValueError(field.pattern_msg or "格式不对")
        return value
    if kind == "choice":
        if value not in [c[0] for c in field.choices]:
            raise ValueError("不是可选的值")
        return value
    if kind in ("list", "multi"):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ValueError("应为文字列表")
        items = list(dict.fromkeys(v.strip() for v in value if v.strip()))
        if kind == "multi":
            options = [c[0] for c in field.choices]
            if any(v not in options for v in items):
                raise ValueError("包含不可选的值")
            return [o for o in options if o in items]
        if len(items) > 200 or any(len(v) > 100 or "\n" in v for v in items):
            raise ValueError("条目太多或太长")
        return items
    if kind == "hours":
        if (not isinstance(value, list) or len(value) != 2
                or not all(isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 23 for v in value)):
            raise ValueError("应为两个 0–23 的整数")
        return list(value)
    raise ValueError(f"未知类型 {kind}")


def _plain(item):
    return item.unwrap() if hasattr(item, "unwrap") else item


def write_config(path: Path, updates: list[tuple[str, str, object]]) -> list[str]:
    """把 (节, 键, 值) 写进 TOML 文件，保留注释和顺序；值为 None 表示删除。返回实际改动的项。"""
    text = path.read_text(encoding="utf-8") if path.exists() else "# Javis 配置文件\n"
    doc = tomlkit.parse(text)
    changed = []
    for section, key, value in updates:
        table = doc.get(section)
        if table is None:
            if value is None:
                continue
            doc[section] = table = tomlkit.table()
        if value is None:
            if key in table:
                del table[key]
                changed.append(f"{section}.{key}")
            continue
        if key in table and _plain(table[key]) == value:
            continue
        table[key] = value
        changed.append(f"{section}.{key}")
    if changed:
        new_text = tomlkit.dumps(doc)
        tomllib.loads(new_text)  # 确认写出来的仍是合法 TOML
        if path.exists():
            shutil.copy2(path, path.with_name(path.name + ".bak"))
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(new_text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return changed


class SettingsAPI:
    def __init__(self, config_path: Path | None = None, *, restart: Callable[[str], None] | None = None):
        self.path = Path(config_path or ROOT / "config.toml").expanduser().resolve()
        ensure_config(self.path)  # 首次运行：先有一份带注释的配置，保存时保留这些注释
        self.restart_cb = restart
        self._login_cancel: threading.Event | None = None

    # ---- 读取 ----
    def _cfg(self) -> dict:
        return load_config(self.path)

    def _raw(self) -> dict:
        try:
            return tomllib.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def _data_dir(self, cfg: dict | None = None) -> Path:
        return Path((cfg or self._cfg())["general"]["data_dir"]).expanduser()

    @property
    def auth(self):
        return get_auth(auth_dir(self._cfg()))

    def values(self) -> dict:
        cfg, raw = self._cfg(), self._raw()
        out = {}
        for f in FIELDS + MODEL_FIELDS:
            source = raw.get(f.section, {}) if f.section in _RAW_SECTIONS else cfg.get(f.section, {})
            value = source.get(f.key)
            if value is None:
                value = DEFAULTS.get(f.section, {}).get(f.key, f.default)
            if value is None and f.kind in ("list", "multi"):
                value = []
            out[f.id] = value
        return out

    def model_info(self, cfg: dict | None = None) -> dict:
        cfg = cfg or self._cfg()
        ready, message = model_ready(cfg, self.auth)
        return {"source": model_source(cfg["llm"]), "ready": ready, "message": message,
                "chatgpt": self.auth.status(), "ant_profile": ANT_PROFILE.exists(),
                "efforts": {"anthropic": EFFORTS["anthropic"], "openai": EFFORTS["openai_responses"],
                            "chatgpt": CHATGPT_EFFORTS, "compat": EFFORTS["openai_compat"]},  # 按模型来源
                "suggestions": MODEL_SUGGESTIONS, "usage_url": USAGE_URL}

    def secrets_state(self, cfg: dict | None = None) -> dict:
        names = secrets.env_names(cfg or self._cfg())
        out = {}
        for name in names:
            saved = secrets.get_secret(name)
            out[name] = {"saved": secrets.mask(saved), "env": bool(os.environ.get(name)) and not saved}
        return out

    # ---- 界面调用 ----
    def dispatch(self, method: str, params: dict | None = None):
        fn = getattr(self, f"api_{method}", None) if re.match(r"^[a-z_]+$", method or "") else None
        if fn is None:
            raise SettingsError(f"未知操作：{method}")
        try:
            return fn(**(params or {}))
        except TypeError as e:
            raise SettingsError(f"参数不对：{e}") from e

    def api_state(self) -> dict:
        cfg = self._cfg()
        data_dir = self._data_dir(cfg)
        fields = [asdict(f) | {"id": f.id} for f in FIELDS]
        for f in fields:
            if f["id"] == "voice.say_voice":
                f["suggestions"] = list(system.say_voices())
        return {
            "pages": PAGES, "fields": fields, "values": self.values(), "model": self.model_info(cfg),
            "secrets": self.secrets_state(cfg), "welcome": {"title": WELCOME_TITLE, "body": WELCOME_BODY},
            "paths": {"config": str(self.path), "data": str(data_dir), "project": str(ROOT)},
            "host": {"app": os.environ.get("JAVIS_APP") == "1", "restart": self.restart_cb is not None,
                     "name": system.host_name()},
            "version": __version__,
        }

    def api_save(self, patch: dict) -> dict:
        if not isinstance(patch, dict):
            raise SettingsError("参数不对")
        errors: dict[str, str] = {}
        updates: list[tuple[str, str, object]] = []
        for section, items in patch.items():
            if not isinstance(items, dict):
                errors[str(section)] = "格式不对"
                continue
            for key, value in items.items():
                field = FIELD_INDEX.get(f"{section}.{key}")
                if field is None:
                    errors[f"{section}.{key}"] = "未知设置项"
                    continue
                try:
                    updates.append((section, key, validate(field, value)))
                except ValueError as e:
                    errors[field.id] = str(e)
        if not errors and any(s in ("llm", "llm_judge") for s, _, _ in updates):
            raw = self._raw()
            llm = {**DEFAULTS["llm"], **raw.get("llm", {})}
            judge = dict(raw.get("llm_judge", {}))
            for section, key, value in updates:
                target = llm if section == "llm" else judge if section == "llm_judge" else None
                if target is not None:
                    target.pop(key, None) if value is None else target.__setitem__(key, value)
            errors.update(check_model(llm, judge))
        if errors:
            return {"ok": False, "errors": errors}
        changed = write_config(self.path, updates)
        return {"ok": True, "changed": changed, "values": self.values(), "model": self.model_info()}

    # ---- 模型 ----
    def api_test_model(self, llm: dict | None = None) -> dict:
        """用表单里（还没保存）的模型设置发一句话，确认能连通。"""
        from ..llm import LLMError, create_provider
        from ..llm.base import Message

        cfg = self._cfg()
        merged = dict(cfg["llm"])
        for key, value in (llm or {}).items():
            field = FIELD_INDEX.get(f"llm.{key}")
            if field is None:
                raise SettingsError(f"未知设置项：llm.{key}")
            try:
                value = validate(field, value)
            except ValueError as e:
                return {"ok": False, "error": f"{field.label}：{e}"}
            merged.pop(key, None) if value is None else merged.__setitem__(key, value)
        if errors := check_model(merged):
            return {"ok": False, "error": "；".join(errors.values())}
        secrets.load_into_env(secrets.env_names({"llm": merged}))
        ready, message = model_ready({**cfg, "llm": merged}, self.auth)  # 缺凭证时直接给界面里的提示
        if not ready:
            return {"ok": False, "error": message}
        merged["auth_dir"] = str(auth_dir(cfg))
        started = time.monotonic()
        try:
            provider = create_provider(merged)
            reply = provider.complete("这是一次连接测试。", [Message("user", "请只回复：OK")],
                                      max_tokens=2000, effort="low")
        except (LLMError, ValueError) as e:
            return {"ok": False, "error": str(e)}
        return {"ok": True, "ms": int((time.monotonic() - started) * 1000), "reply": reply.strip()[:200],
                "model": merged.get("model", "")}

    def api_chatgpt_login(self) -> dict:
        self._login_cancel = threading.Event()
        try:
            creds = self.auth.login(open_browser=webbrowser.open, notify=lambda _msg: None, cancel=self._login_cancel)
        except AuthError as e:
            raise SettingsError(str(e)) from e
        finally:
            self._login_cancel = None
        return {"email": creds.get("email", ""), "welcome": self.auth.first_welcome(), "model": self.model_info()}

    def api_chatgpt_cancel(self) -> dict:
        if self._login_cancel is not None:
            self._login_cancel.set()
        return {}

    def api_chatgpt_logout(self) -> dict:
        ok, message = self.auth.logout()
        return {"ok": ok, "message": message, "model": self.model_info()}

    def api_chatgpt_models(self) -> list[dict]:
        try:
            return self.auth.list_models(include_hidden=True)  # 官方隐藏的也列出，界面放在最后单独一组
        except AuthError as e:
            raise SettingsError(str(e)) from e

    def api_set_secret(self, name: str, value: str) -> dict:
        try:
            secrets.set_secret(name, value)
        except secrets.SecretError as e:
            raise SettingsError(str(e)) from e
        os.environ[name] = value.strip()  # 本进程立即生效（测试连接用）；正在运行的 Javis 重启后生效
        return {"name": name, "saved": secrets.mask(value.strip()), "model": self.model_info()}

    def api_delete_secret(self, name: str) -> dict:
        try:
            deleted = secrets.delete_secret(name)
        except secrets.SecretError as e:
            raise SettingsError(str(e)) from e
        os.environ.pop(name, None)
        return {"name": name, "deleted": deleted, "model": self.model_info()}

    # ---- 权限 ----
    def api_permissions(self, check_automation: bool = False) -> dict:
        """只读状态，不弹授权框；「自动化」没有只读的查法，点“检查”时才查（还没决定时会弹框）。"""
        return {"host": system.host_name(), "accessibility": system.accessibility_trusted(),
                "screen": system.screen_recording_allowed(),
                "automation": system.automation_allowed() if check_automation else None,
                "microphone": system.microphone_status(), "mic_device": system.has_microphone()}

    def api_request_permission(self, kind: str) -> dict:
        if kind == "screen":
            system.request_screen_recording()
        elif kind == "microphone":
            if message := system.request_microphone():
                raise SettingsError(message)
        elif kind == "automation":
            return self.api_permissions(check_automation=True)
        elif kind in system.PRIVACY_PANES:
            system.open_privacy_pane(kind)
        else:
            raise SettingsError(f"未知权限：{kind}")
        return self.api_permissions()

    def api_open_privacy(self, kind: str) -> dict:
        if kind not in system.PRIVACY_PANES:
            raise SettingsError(f"未知权限：{kind}")
        system.open_privacy_pane(kind)
        return {}

    # ---- 语音 ----
    def api_voice_status(self) -> dict:
        import importlib.util

        from ..voice.stt import find_sensevoice

        data_dir = self._data_dir()
        deps = all(importlib.util.find_spec(m) for m in ("sounddevice", "numpy", "webrtcvad"))
        return {"deps": deps, "sensevoice": bool(find_sensevoice(data_dir / "models" / "sensevoice")),
                "mic_device": system.has_microphone(), "microphone": system.microphone_status()}

    def api_tts_preview(self, voice: dict | None = None) -> dict:
        from ..voice.tts import create_tts

        cfg = self._cfg()
        vcfg = dict(cfg["voice"])
        for key, value in (voice or {}).items():
            field = FIELD_INDEX.get(f"voice.{key}")
            if field is None:
                raise SettingsError(f"未知设置项：voice.{key}")
            try:
                vcfg[key] = validate(field, value)
            except ValueError as e:
                raise SettingsError(f"{field.label}：{e}") from e
        tts = create_tts(vcfg)
        tts.speak(f"您好，我是{cfg['agent'].get('persona_name', 'Javis')}，随时为您效劳。", block=True)
        return {"engine": tts.name}

    # ---- 文件与链接 ----
    def api_open(self, target: str) -> dict:
        data_dir = self._data_dir()
        from .appbundle import APP_PATH

        targets = {"config": (self.path, True, False), "data": (data_dir, False, False),
                   "soul": (data_dir / "SOUL.md", True, False), "memories": (data_dir / "memories", False, False),
                   "skills": (data_dir / "skills", False, False), "log": (data_dir / "javis.log", True, False),
                   "app": (APP_PATH, False, True)}
        if target not in targets:
            raise SettingsError(f"未知目标：{target}")
        path, text, reveal = targets[target]
        if not path.exists():
            raise SettingsError(f"还没有生成：{path}（先启动一次 Javis）")
        system.open_path(path, text=text, reveal=reveal)
        return {}

    def api_open_link(self, name: str) -> dict:
        if name not in LINKS:
            raise SettingsError(f"未知链接：{name}")
        system.open_url(LINKS[name])
        return {}

    # ---- Javis.app ----
    def api_app_status(self) -> dict:
        from .appbundle import app_status

        st = app_status()
        st["login_item"] = system.login_item_enabled() if st["installed"] else False
        return st

    def api_install_app(self) -> dict:
        from .appbundle import build_app

        try:
            build_app(data_dir=self._data_dir())
        except (OSError, RuntimeError) as e:
            raise SettingsError(f"安装失败：{e}") from e
        return self.api_app_status()

    def api_remove_app(self) -> dict:
        from .appbundle import remove_app

        remove_app()
        return self.api_app_status()

    def api_set_login_item(self, enabled: bool) -> dict:
        from .appbundle import APP_PATH

        if enabled and not APP_PATH.exists():
            raise SettingsError("请先在「关于」里安装 Javis.app")
        if error := system.set_login_item(APP_PATH, bool(enabled)):
            raise SettingsError(error)
        return self.api_app_status()

    def api_restart(self, page: str = "") -> dict:
        """重启正在运行的 Javis 让设置生效，重启后把设置窗口开回 page 这一页。"""
        if self.restart_cb is None:
            raise SettingsError("从菜单栏打开设置时才能直接重启；现在请手动重新启动 Javis")
        page = page if any(p["id"] == page for p in PAGES) else ""
        threading.Timer(0.3, self.restart_cb, args=(page,)).start()  # 先把回复发回界面
        return {}
