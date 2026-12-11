"""设置界面后端、钥匙串、单实例、Javis.app 打包的测试。

不打开窗口、不碰真实钥匙串（用内存里的假钥匙串）、不写 ~/Applications 和 ~/Library。
"""
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from javis import instance, secrets
from javis.auth.chatgpt import AuthError
from javis.config import ROOT, apply_runtime_env, load_config
from javis.ui import appbundle, system
from javis.ui import settings_api as sa
from javis.ui.settings_api import FIELD_INDEX, SettingsAPI, SettingsError, validate, write_config

CONFIG = """# Javis 配置
[general]
data_dir = "{data}"   # 数据目录
log_level = "INFO"

[llm]
provider = "anthropic"   # 主模型
model = "claude-opus-5-5"
effort = "medium"
# 下面是注释掉的 GPT 配置
# provider = "openai_responses"

[llm_judge]
effort = "low"

[proactive]
max_per_hour = 3   # 每小时最多几条
enabled = ["stuck_on_error", "late_night"]
"""
CLEAN_ENV = ("JAVIS_NO_KEYCHAIN", "JAVIS_APP", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY",
             "DEEPSEEK_API_KEY", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy", "NO_PROXY", "no_proxy")


class FakeKeychain:
    """代替 /usr/bin/security：记录每次调用的参数和标准输入。"""

    def __init__(self):
        self.items: dict[str, str] = {}
        self.calls: list[tuple[list[str], str | None]] = []

    def __call__(self, args, stdin=None):
        self.calls.append((list(args), stdin))
        if args[0] == "find-generic-password":
            name = args[args.index("-a") + 1]
            if name in self.items:
                return subprocess.CompletedProcess(args, 0, self.items[name] + "\n", "")
            return subprocess.CompletedProcess(args, 44, "", "The specified item could not be found.")
        if args == ["-i"]:
            parts = shlex.split(stdin)
            assert parts[0] == "add-generic-password", parts
            self.items[parts[parts.index("-a") + 1]] = parts[parts.index("-w") + 1]
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "delete-generic-password":
            found = self.items.pop(args[args.index("-a") + 1], None) is not None
            return subprocess.CompletedProcess(args, 0 if found else 44, "", "")
        raise AssertionError(args)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.data = self.dir / "data"
        self.cfg = self.dir / "config.toml"
        self.cfg.write_text(CONFIG.format(data=self.data), encoding="utf-8")
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        for name in CLEAN_ENV:
            os.environ.pop(name, None)
        self.keychain = FakeKeychain()
        for target, attr, value in ((secrets, "_security", self.keychain),
                                    (sa, "ANT_PROFILE", self.dir / "no-ant-profile"),
                                    (system, "say_voices", lambda: ("Tingting", "Meijia"))):
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        self.api = SettingsAPI(self.cfg)

    def file(self) -> dict:
        return tomllib.loads(self.cfg.read_text(encoding="utf-8"))


class ValidateTest(unittest.TestCase):
    def test_numbers(self):
        f = FIELD_INDEX["proactive.max_per_hour"]
        self.assertEqual(validate(f, 5.0), 5)
        self.assertIsInstance(validate(f, 5.0), int)
        for bad in (2.5, 21, -1, True, float("nan"), "x", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(f, bad)
        with self.assertRaises(ValueError) as cm:
            validate(f, 50)
        self.assertEqual(str(cm.exception), "范围是 0–20")
        self.assertEqual(validate(FIELD_INDEX["voice.wake_threshold"], 0.35), 0.35)

    def test_text_and_choice(self):
        name = FIELD_INDEX["agent.persona_name"]
        self.assertEqual(validate(name, "  贾维斯 "), "贾维斯")
        for bad in ("   ", "a\nb", "x" * 501, 3):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(name, bad)
        proxy = FIELD_INDEX["general.proxy"]
        self.assertIsNone(validate(proxy, ""))  # 可选项留空 = 从配置里删掉
        self.assertEqual(validate(proxy, "http://127.0.0.1:7890"), "http://127.0.0.1:7890")
        with self.assertRaises(ValueError) as cm:
            validate(proxy, "127.0.0.1:7890")
        self.assertEqual(str(cm.exception), "格式如 http://127.0.0.1:7890")
        sound = FIELD_INDEX["notify.sound"]
        self.assertEqual(validate(sound, ""), "")  # “无声”本身是一个选项
        with self.assertRaises(ValueError):
            validate(sound, "Nope")
        self.assertIsNone(validate(FIELD_INDEX["llm.base_url"], None))
        self.assertIs(validate(FIELD_INDEX["jarvis.briefing"], False), False)
        with self.assertRaises(ValueError):
            validate(FIELD_INDEX["jarvis.briefing"], "yes")

    def test_lists(self):
        bl = FIELD_INDEX["perception.app_blacklist"]
        self.assertEqual(validate(bl, [" 1Password ", "1Password", "", "微信"]), ["1Password", "微信"])
        with self.assertRaises(ValueError):
            validate(bl, "1Password")
        enabled = FIELD_INDEX["proactive.enabled"]
        self.assertEqual(validate(enabled, ["late_night", "stuck_on_error"]), ["stuck_on_error", "late_night"])
        with self.assertRaises(ValueError):
            validate(enabled, ["nope"])
        hours = FIELD_INDEX["proactive.late_night_hours"]
        self.assertEqual(validate(hours, [22, 6]), [22, 6])
        for bad in ([22], [24, 1], [True, 1], ["1", 2]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate(hours, bad)


class WriteConfigTest(Base):
    def test_keeps_comments_and_backs_up(self):
        before = self.cfg.read_text(encoding="utf-8")
        changed = write_config(self.cfg, [
            ("proactive", "max_per_hour", 5), ("llm", "model", "claude-sonnet-5-5"),
            ("general", "proxy", "http://127.0.0.1:7890"), ("voice", "enabled", True),
            ("llm", "effort", None), ("llm", "base_url", None)])
        self.assertEqual(changed, ["proactive.max_per_hour", "llm.model", "general.proxy", "voice.enabled", "llm.effort"])
        text = self.cfg.read_text(encoding="utf-8")
        self.assertRegex(text, r"max_per_hour = 5\s+# 每小时最多几条")
        self.assertIn('provider = "anthropic"   # 主模型', text)
        self.assertIn("# 下面是注释掉的 GPT 配置", text)
        self.assertIn("# Javis 配置", text)
        data = tomllib.loads(text)
        self.assertNotIn("effort", data["llm"])
        self.assertEqual(data["llm_judge"], {"effort": "low"})
        self.assertEqual(data["voice"], {"enabled": True})
        self.assertEqual(data["general"]["proxy"], "http://127.0.0.1:7890")
        self.assertEqual((self.dir / "config.toml.bak").read_text(encoding="utf-8"), before)
        self.assertEqual([p.name for p in self.dir.iterdir() if p.name.startswith(".")], [])  # 没留下临时文件

    def test_noop_leaves_file_alone(self):
        mtime = self.cfg.stat().st_mtime_ns
        self.assertEqual(write_config(self.cfg, [("proactive", "max_per_hour", 3), ("llm", "base_url", None),
                                                 ("nosuch", "x", None)]), [])
        self.assertFalse((self.dir / "config.toml.bak").exists())
        self.assertEqual(self.cfg.stat().st_mtime_ns, mtime)


class SettingsAPITest(Base):
    def test_state(self):
        st = self.api.dispatch("state")
        self.assertEqual([p["id"] for p in st["pages"]],
                         ["general", "model", "proactive", "perception", "voice", "memory", "permissions", "about"])
        v = st["values"]
        self.assertEqual((v["proactive.max_per_hour"], v["llm.model"], v["llm_judge.effort"]), (3, "claude-opus-5-5", "low"))
        self.assertIsNone(v["llm_judge.model"])  # 没写 = 沿用主模型
        self.assertEqual(v["perception.app_blacklist"], [])
        self.assertEqual((st["model"]["source"], st["model"]["ready"]), ("anthropic", False))
        self.assertEqual(st["secrets"]["OPENAI_API_KEY"], {"saved": "", "env": False})
        say = next(f for f in st["fields"] if f["id"] == "voice.say_voice")
        self.assertEqual(say["suggestions"], ["Tingting", "Meijia"])
        self.assertFalse(st["host"]["restart"])
        self.assertEqual(st["paths"]["data"], str(self.data))
        efforts = st["model"]["efforts"]  # 按模型来源给出可选的思考深度
        self.assertEqual(set(efforts), {"anthropic", "openai", "chatgpt", "compat"})
        self.assertEqual((efforts["openai"][-1], efforts["chatgpt"][-1]), ("xhigh", "ultra"))
        json.dumps(st)  # 能原样交给页面

    def test_chatgpt_models_include_hidden(self):
        calls = []

        class Auth:
            def list_models(self, include_hidden=False):
                calls.append(include_hidden)
                if len(calls) > 1:
                    raise AuthError("还没有用 ChatGPT 账号登录", "not_signed_in")
                return [{"slug": "gpt-6.2-sol", "hidden": False}, {"slug": "gpt-5.6-sol", "hidden": True}]

        with mock.patch.object(SettingsAPI, "auth", new_callable=mock.PropertyMock, return_value=Auth()):
            self.assertEqual([m["slug"] for m in self.api.dispatch("chatgpt_models")], ["gpt-6.2-sol", "gpt-5.6-sol"])
            with self.assertRaisesRegex(SettingsError, "还没有用 ChatGPT 账号登录"):
                self.api.dispatch("chatgpt_models")
        self.assertEqual(calls, [True, True])

    def test_save_validates_then_writes(self):
        res = self.api.dispatch("save", {"patch": {"proactive": {"max_per_hour": 50, "nope": 1},
                                                   "agent": {"persona_name": ""}}})
        self.assertFalse(res["ok"])
        self.assertEqual(set(res["errors"]), {"proactive.max_per_hour", "proactive.nope", "agent.persona_name"})
        self.assertFalse((self.dir / "config.toml.bak").exists())  # 有错就一项都不写
        res = self.api.dispatch("save", {"patch": {
            "proactive": {"max_per_hour": 5, "enabled": ["battery_low", "stuck_on_error"]},
            "general": {"proxy": "http://127.0.0.1:7890"}}})
        self.assertTrue(res["ok"], res)
        self.assertEqual(sorted(res["changed"]), ["general.proxy", "proactive.enabled", "proactive.max_per_hour"])
        self.assertEqual(res["values"]["proactive.enabled"], ["stuck_on_error", "battery_low"])
        self.assertEqual(load_config(self.cfg)["proactive"]["max_per_hour"], 5)

    def save_model(self, llm: dict, judge: dict | None = None) -> dict:
        patch = {"llm": llm} | ({"llm_judge": judge} if judge is not None else {})
        return self.api.dispatch("save", {"patch": patch})

    def test_model_source_switching(self):
        # 与界面切到「ChatGPT 账号」后发的补丁一致
        res = self.save_model({"provider": "openai_responses", "auth": "chatgpt", "model": "gpt-6.2-sol", "effort": "medium",
                               "base_url": None, "api_key_env": None, "web_search": True}, {"effort": "low", "model": None})
        self.assertTrue(res["ok"], res)
        llm = self.file()["llm"]
        self.assertEqual((llm["provider"], llm["auth"], llm["model"]), ("openai_responses", "chatgpt", "gpt-6.2-sol"))
        self.assertEqual((res["model"]["source"], res["model"]["message"]),
                         ("chatgpt", "还没有用 ChatGPT 账号登录：点「Continue with ChatGPT」"))
        # ChatGPT 账号的档位按账号的模型列表（GPT-6.x 到 max / ultra）；API Key 方式仍是 low…xhigh
        self.assertTrue(self.save_model({"effort": "ultra"}, {"effort": "max"})["ok"])
        self.assertEqual(self.save_model({"auth": None, "effort": "max"}, {"effort": None})["errors"],
                         {"llm.effort": "OpenAI Responses 不支持 max（可选：low / medium / high / xhigh）"})
        self.assertIn("llm_judge.effort", self.save_model({"auth": None, "effort": "high"}, {"effort": "ultra"})["errors"])
        self.assertTrue(self.save_model({"effort": "medium"}, {"effort": "low"})["ok"])
        self.assertEqual(self.save_model({"provider": "openai_compat", "auth": None, "model": "deepseek-chat"})["errors"],
                         {"llm.base_url": "兼容接口需要填写接口地址"})
        res = self.save_model({"provider": "openai_compat", "auth": None, "model": "deepseek-chat",
                               "base_url": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY"})
        self.assertTrue(res["ok"], res)
        self.assertNotIn("auth", self.file()["llm"])
        self.assertEqual(res["model"]["message"], "缺少 DEEPSEEK_API_KEY：在下面填入 API Key")
        self.assertEqual(self.save_model({"auth": "chatgpt"})["errors"],
                         {"llm.auth": "ChatGPT 账号只能配合 OpenAI Responses 使用"})
        self.assertTrue(self.save_model({"provider": "mock"})["ok"])

    def test_dispatch_guards(self):
        for method in ("nope", "__init__", "_cfg", "state; rm", ""):
            with self.subTest(method=method), self.assertRaises(SettingsError):
                self.api.dispatch(method, {})
        for method, params in (("save", {"wrong": 1}), ("restart", {}), ("open", {"target": "../../etc/passwd"}),
                               ("open_link", {"name": "https://example.com"}), ("request_permission", {"kind": "camera"}),
                               ("open_privacy", {"kind": "camera"})):
            with self.subTest(method=method), self.assertRaises(SettingsError):
                self.api.dispatch(method, params)

    def test_restart_passes_page(self):
        got, pages = threading.Event(), []
        api = SettingsAPI(self.cfg, restart=lambda page: (pages.append(page), got.set()))
        self.assertTrue(api.dispatch("state")["host"]["restart"])
        self.assertEqual(api.dispatch("restart", {"page": "model"}), {})
        self.assertTrue(got.wait(3))
        got.clear()
        api.dispatch("restart", {"page": "../../x"})
        self.assertTrue(got.wait(3))
        self.assertEqual(pages, ["model", ""])

    def test_test_model_checks_before_calling(self):
        call = lambda **llm: self.api.dispatch("test_model", {"llm": llm})  # noqa: E731
        self.assertEqual(call(provider="mock"), {"ok": False, "error": "现在用的是离线模板（Mock），不会调用真实模型"})
        self.assertEqual(call(provider="openai_compat", base_url=None, model="x"),
                         {"ok": False, "error": "兼容接口需要填写接口地址"})
        self.assertEqual(call(provider="openai_responses", auth="chatgpt", model="gpt-6.2-sol")["error"],
                         "还没有用 ChatGPT 账号登录：点「Continue with ChatGPT」")
        self.assertEqual(call(model="bad model name!")["error"], "模型：模型名不对")
        self.assertEqual(call()["error"], "缺少 Claude 凭证：在下面填入 API Key")
        with self.assertRaises(SettingsError):
            call(nope=1)

    def test_test_model_success(self):
        class Stub:
            def complete(self, system, messages, max_tokens=None, effort=None):
                return " OK "
        with mock.patch("javis.llm.create_provider", return_value=Stub()) as create:
            res = self.api.dispatch("test_model", {"llm": {"provider": "openai_compat", "model": "qwen",
                                                           "base_url": "http://127.0.0.1:9/v1"}})
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["reply"], "OK")
        self.assertEqual(create.call_args[0][0]["model"], "qwen")

    def test_secret_api_never_returns_value(self):
        res = self.api.dispatch("set_secret", {"name": "OPENAI_API_KEY", "value": "sk-test-abcdef123456"})
        self.assertEqual(res["saved"], "••••3456")
        self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-test-abcdef123456")  # 本进程立即可用（测试连接）
        self.assertNotIn("sk-test-abcdef123456", json.dumps(self.api.dispatch("state"), ensure_ascii=False))
        with self.assertRaises(SettingsError):
            self.api.dispatch("set_secret", {"name": "OPENAI_API_KEY", "value": "bad value"})
        with self.assertRaises(SettingsError):
            self.api.dispatch("set_secret", {"name": "lower", "value": "sk-test-abcdef123456"})
        self.assertTrue(self.api.dispatch("delete_secret", {"name": "OPENAI_API_KEY"})["deleted"])
        self.assertNotIn("OPENAI_API_KEY", os.environ)

    def test_login_item_needs_installed_app(self):
        app = self.dir / "Javis.app"
        with mock.patch.object(appbundle, "APP_PATH", app), \
                mock.patch.object(system, "launch_agent_path", return_value=self.dir / "agent.plist"):
            with self.assertRaises(SettingsError):
                self.api.dispatch("set_login_item", {"enabled": True})
            appbundle.build_app(app, python=Path("/usr/bin/python3"), data_dir=self.data, icon=False, sounds=False,
                                register=False, embed=False)
            st = self.api.dispatch("set_login_item", {"enabled": True})
            self.assertEqual((st["installed"], st["current"], st["login_item"]), (True, True, True))
            self.assertFalse(self.api.dispatch("set_login_item", {"enabled": False})["login_item"])


class ModelReadyTest(Base):
    def ready(self, **llm):
        return sa.model_ready({"general": {"data_dir": str(self.data)}, "llm": llm})

    def test_sources(self):
        self.assertFalse(self.ready(provider="mock")[0])
        self.assertEqual(self.ready(provider="anthropic"), (False, "缺少 Claude 凭证：在下面填入 API Key"))
        self.keychain.items["ANTHROPIC_API_KEY"] = "sk-ant-test-123456"
        self.assertEqual(self.ready(provider="anthropic"), (True, "已找到 Claude API Key"))
        self.assertEqual(self.ready(provider="openai_responses"), (False, "缺少 OPENAI_API_KEY：在下面填入 API Key"))
        os.environ["OPENAI_API_KEY"] = "sk-test-env-123456"
        self.assertEqual(self.ready(provider="openai_responses"), (True, "已找到 OPENAI_API_KEY"))
        self.assertEqual(self.ready(provider="openai_compat", api_key_env="DEEPSEEK_API_KEY", base_url="https://x.example/v1"),
                         (False, "缺少 DEEPSEEK_API_KEY：在下面填入 API Key"))
        self.assertEqual(self.ready(provider="openai_compat", base_url="http://127.0.0.1:11434/v1", api_key_env="NONE_KEY"),
                         (True, "本机接口，不需要 Key"))
        del os.environ["OPENAI_API_KEY"]
        self.assertEqual(self.ready(provider="openai_responses", base_url="https://relay.example.com/v1"),
                         (True, "使用中转地址（没有设置 Key）"))
        self.assertFalse(self.ready(provider="openai_responses", auth="chatgpt")[0])


class SecretsTest(Base):
    def test_round_trip_keeps_key_out_of_argv(self):
        secrets.set_secret("OPENAI_API_KEY", "  sk-test-abcdef123456 ")
        self.assertEqual(secrets.get_secret("OPENAI_API_KEY"), "sk-test-abcdef123456")
        for args, _stdin in self.keychain.calls:
            self.assertNotIn("sk-test-abcdef123456", " ".join(args))  # ps 里看不到
        self.assertIn('-w "sk-test-abcdef123456"', self.keychain.calls[0][1])
        self.assertEqual(secrets.mask("sk-test-abcdef123456"), "••••3456")
        self.assertTrue(secrets.delete_secret("OPENAI_API_KEY"))
        self.assertIsNone(secrets.get_secret("OPENAI_API_KEY"))
        self.assertFalse(secrets.delete_secret("OPENAI_API_KEY"))

    def test_rejects_unsafe_input(self):
        for bad in ('sk-"; rm -rf ~', "short", "has space 12345678", "x" * 600):
            with self.subTest(bad=bad), self.assertRaises(secrets.SecretError):
                secrets.set_secret("OPENAI_API_KEY", bad)
        with self.assertRaises(secrets.SecretError):
            secrets.get_secret("openai key")
        self.assertEqual(self.keychain.calls, [])

    def test_load_into_env_only_fills_missing(self):
        self.keychain.items.update({"OPENAI_API_KEY": "sk-keychain-openai-1", "ANTHROPIC_API_KEY": "sk-keychain-ant-1"})
        os.environ["OPENAI_API_KEY"] = "sk-from-env-0000"
        with self.assertLogs("javis.secrets", "INFO") as logs:
            loaded = secrets.load_into_env(["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "ELEVENLABS_API_KEY"])
        self.assertEqual(loaded, ["ANTHROPIC_API_KEY"])
        self.assertEqual(os.environ["OPENAI_API_KEY"], "sk-from-env-0000")
        self.assertEqual(os.environ["ANTHROPIC_API_KEY"], "sk-keychain-ant-1")
        self.assertNotIn("sk-keychain", "\n".join(logs.output))

    def test_switch_off(self):
        os.environ["JAVIS_NO_KEYCHAIN"] = "1"
        self.keychain.items["OPENAI_API_KEY"] = "sk-keychain-openai-1"
        self.assertIsNone(secrets.get_secret("OPENAI_API_KEY"))
        self.assertEqual(secrets.load_into_env(["OPENAI_API_KEY"]), [])
        self.assertFalse(secrets.delete_secret("OPENAI_API_KEY"))
        with self.assertRaises(secrets.SecretError):
            secrets.set_secret("OPENAI_API_KEY", "sk-test-abcdef123456")
        self.assertEqual(self.keychain.calls, [])

    def test_env_names_and_runtime_env(self):
        cfg = load_config(self.cfg)
        cfg["llm"]["api_key_env"] = "DEEPSEEK_API_KEY"
        cfg["general"]["proxy"] = "http://127.0.0.1:7890"
        self.assertEqual(secrets.env_names(cfg),
                         ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "ELEVENLABS_API_KEY", "DEEPSEEK_API_KEY"])
        self.keychain.items["DEEPSEEK_API_KEY"] = "sk-keychain-ds-1"
        self.assertEqual(apply_runtime_env(cfg), ["DEEPSEEK_API_KEY"])
        for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            self.assertEqual(os.environ[name], "http://127.0.0.1:7890")
        self.assertEqual(os.environ["NO_PROXY"], "127.0.0.1,localhost,::1")


class InstanceTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_single_instance_and_requests(self):
        self.assertIsNone(instance.running(self.dir))
        rd = instance.run_dir(self.dir)
        (rd / "settings.request").write_text("stale")
        first = instance.InstanceLock(self.dir)
        self.assertTrue(first.acquire("starting"))
        self.assertFalse((rd / "settings.request").exists())  # 上次没处理的请求作废
        first.update("menubar")
        second = instance.InstanceLock(self.dir)
        self.assertFalse(second.acquire("starting"))
        self.assertEqual(second.owner(), {"pid": os.getpid(), "mode": "menubar"})
        self.assertEqual(instance.running(self.dir), {"pid": os.getpid(), "mode": "menubar"})
        req = instance.send_request(rd, "settings", "model")
        self.assertEqual(instance.take_request(rd, "settings"), "model")
        self.assertIsNone(instance.take_request(rd, "settings"))
        self.assertTrue(instance.wait_taken(req, 0.2))
        first.release()
        self.assertIsNone(instance.running(self.dir))
        self.assertTrue(second.acquire("headless"))
        second.release()


class CLITest(Base):
    def run_cli(self, *argv) -> tuple[int, str]:
        from javis.__main__ import main

        out = io.StringIO()
        with redirect_stdout(out), mock.patch("javis.__main__._setup_logging"):
            code = main(["-c", str(self.cfg), *argv])
        return code, out.getvalue()

    def hold_lock(self, mode: str) -> instance.InstanceLock:
        lock = instance.InstanceLock(self.data)
        self.assertTrue(lock.acquire(mode))
        self.addCleanup(lock.release)
        return lock

    def test_settings_opens_in_running_menubar(self):
        lock = self.hold_lock("menubar")
        taken: list = []

        def menubar_timer():  # 模拟菜单栏的 0.5 秒定时器
            for _ in range(60):
                if (page := instance.take_request(lock.dir, "settings")) is not None:
                    taken.append(page)
                    return
                time.sleep(0.05)
        t = threading.Thread(target=menubar_timer)
        t.start()
        code, out = self.run_cli("settings", "--page", "model")
        t.join()
        self.assertEqual((code, out.strip(), taken), (0, "已在正在运行的 Javis 里打开设置窗口", ["model"]))

    def test_run_refuses_second_instance(self):
        lock = self.hold_lock("menubar")
        code, out = self.run_cli("run", "--headless")
        self.assertEqual(code, 1)
        self.assertIn(f"Javis 已经在运行（PID {os.getpid()}）", out)
        os.environ["JAVIS_APP"] = "1"  # 又双击了 Javis.app：请正在运行的那个打开设置
        self.assertEqual(self.run_cli("run"), (0, ""))
        self.assertEqual(instance.take_request(lock.dir, "settings"), "")


class AppBundleTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_bundle_layout_and_quoting(self):  # 子进程方式（Python 没有共享库时）
        project = self.dir / "My Project's \"Javis\""
        project.mkdir()
        dest = self.dir / "Applications" / "Javis.app"
        info = appbundle.build_app(dest, project=project, python=Path("/usr/bin/python3"), data_dir=self.dir / "data dir",
                                   config=project / "my config.toml", icon=False, sounds=False, register=False,
                                   embed=False)
        self.assertEqual(info["path"], str(dest))
        self.assertIn(info["launcher"], ("compiled", "script"))
        with open(dest / "Contents" / "Info.plist", "rb") as f:
            plist = plistlib.load(f)
        self.assertEqual((plist["CFBundleIdentifier"], plist["CFBundleExecutable"], plist["LSUIElement"]),
                         ("local.javis.desktop", "Javis", True))
        self.assertEqual(plist["JavisProjectDir"], str(project))
        self.assertIn("NSMicrophoneUsageDescription", plist)
        self.assertTrue(os.access(dest / "Contents" / "MacOS" / "Javis", os.X_OK))
        script_path = dest / "Contents" / "Resources" / "launch.sh"
        script = script_path.read_text()
        self.assertIn("export JAVIS_APP=1", script)
        self.assertIn(f"cd {shlex.quote(str(project))} || exit 1", script)
        self.assertIn(f"-m javis -c {shlex.quote(str(project / 'my config.toml'))} run >> "
                      f"{shlex.quote(str(self.dir / 'data dir' / 'app.log'))} 2>&1", script)
        self.assertEqual(subprocess.run(["/bin/zsh", "-n", str(script_path)]).returncode, 0)
        self.assertFalse((dest.parent / ".Javis.app.building").exists())
        st = appbundle.app_status(dest)
        self.assertEqual((st["installed"], st["project"], st["current"]), (True, str(project), False))
        appbundle.build_app(dest, python=Path("/usr/bin/python3"), data_dir=self.dir, icon=False, sounds=False,
                            register=False, embed=False)
        self.assertTrue(appbundle.app_status(dest)["current"])  # 重新安装覆盖旧的
        self.assertEqual(appbundle.app_status(self.dir / "none.app"),
                         {"installed": False, "path": str(self.dir / "none.app")})

    def test_launcher_runs_script_and_forwards_signals(self):
        dest = self.dir / "Javis.app"
        if appbundle.build_app(dest, python=Path("/usr/bin/python3"), data_dir=self.dir, icon=False, sounds=False,
                               register=False, embed=False)["launcher"] != "compiled":
            self.skipTest("没有 C 编译器")
        exe = dest / "Contents" / "MacOS" / "Javis"
        script = dest / "Contents" / "Resources" / "launch.sh"
        out = self.dir / "out.txt"
        script.write_text(f'#!/bin/zsh\necho "ran:$0" > {shlex.quote(str(out))}\nexit 7\n')
        self.assertEqual(subprocess.run([str(exe)], timeout=10).returncode, 7)  # 子进程的退出码原样返回
        ran = out.read_text().strip()
        self.assertTrue(ran.startswith("ran:"), ran)
        self.assertEqual(Path(ran[4:]).resolve(), script.resolve())
        script.write_text(f"#!/bin/zsh\ntrap 'echo term > {shlex.quote(str(out))}; exit 0' TERM\n"
                          f"echo ready > {shlex.quote(str(out))}\nwhile true; do sleep 0.05; done\n")
        proc = subprocess.Popen([str(exe)])
        for _ in range(100):
            if out.exists() and out.read_text().strip() == "ready":
                break
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)  # 退出 Javis.app 时，启动器把信号转给 Javis
        self.assertEqual(proc.wait(timeout=10), 0)
        self.assertEqual(out.read_text().strip(), "term")

    def test_c_string_escapes_everything_unusual(self):
        self.assertEqual(appbundle.c_string('a"b\\c?d 中1'), '"a\\042b\\134c\\077d \\344\\270\\2551"')
        self.assertEqual(appbundle.c_string(""), '""')

    def test_embedded_app_runs_project_python_inside_the_bundle(self):
        """App 主程序在自己的进程里运行项目 .venv 的 Python：主程序包是 Javis.app，用的是项目的虚拟环境。"""
        python = Path(sys.executable)
        if appbundle.python_library(python) is None:
            self.skipTest("当前 Python 没有共享库")
        project = self.dir / "My Project's \"Javis\" 项目"
        (project / "javis").mkdir(parents=True)
        (project / "javis" / "__init__.py").write_text("")
        (project / "javis" / "__main__.py").write_text(
            "import json, os, sys\n"
            "try:\n"
            "    from Foundation import NSBundle\n"
            "    bundle = NSBundle.mainBundle().bundleIdentifier()\n"
            "except ImportError:\n"
            "    bundle = None\n"
            "print('hello from javis')\n"
            "keys = ('JAVIS_APP', 'JAVIS_APP_EXECUTABLE', 'PYTHONUNBUFFERED', '__PYVENV_LAUNCHER__')\n"
            "json.dump({'argv': sys.argv[1:], 'orig': sys.orig_argv, 'prefix': sys.prefix, 'exe': sys.executable,\n"
            "           'cwd': os.getcwd(), 'bundle': bundle, 'env': {k: os.environ.get(k) for k in keys}},\n"
            "          open(os.environ['JAVIS_TEST_OUT'], 'w'))\n"
            "sys.exit(7)\n")
        data = self.dir / "data dir" / "新"
        dest = self.dir / "Javis.app"
        config = project / "my config.toml"
        info = appbundle.build_app(dest, project=project, python=python, data_dir=data, config=config, icon=False,
                                   sounds=False, register=False)
        if info["launcher"] != "embedded":
            self.skipTest("没有 C 编译器")
        self.assertFalse((dest / "Contents" / "Resources" / "launch.sh").exists())
        exe = dest / "Contents" / "MacOS" / "Javis"
        out = self.dir / "out.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "__PYVENV"))}
        r = subprocess.run([str(exe)], env={**env, "JAVIS_TEST_OUT": str(out)}, timeout=60)
        self.assertEqual(r.returncode, 7)  # Python 的退出码原样返回
        got = json.loads(out.read_text())
        self.assertEqual(got["argv"], ["-c", str(config), "run"])
        self.assertEqual(got["orig"][1:3], ["-m", "javis"])
        self.assertEqual(Path(got["cwd"]).resolve(), project.resolve())
        self.assertEqual((got["prefix"], got["exe"]), (sys.prefix, str(python)))  # 项目的虚拟环境
        self.assertEqual(got["env"], {"JAVIS_APP": "1", "JAVIS_APP_EXECUTABLE": str(exe.resolve()),
                                      "PYTHONUNBUFFERED": "1", "__PYVENV_LAUNCHER__": None})
        if got["bundle"] is not None:
            self.assertEqual(got["bundle"], appbundle.BUNDLE_ID)  # 通知、权限都记在 Javis 名下
        self.assertIn("hello from javis", (data / "app.log").read_text())
        # 没有配置文件参数、项目目录不存在时：说明原因并退出
        appbundle.build_app(dest, project=self.dir / "gone", python=python, data_dir=data, icon=False, sounds=False,
                            register=False)
        self.assertEqual(subprocess.run([str(exe)], env=env, timeout=60).returncode, 1)
        self.assertIn("python -m javis install-app", (data / "app.log").read_text())

    def test_bundle_carries_alert_sounds(self):
        dest = self.dir / "Javis.app"
        appbundle.build_app(dest, python=Path("/usr/bin/python3"), data_dir=self.dir, icon=False, register=False,
                            embed=False)
        res = dest / "Contents" / "Resources"
        for name, _ in sa.SOUNDS:  # 设置里能选的提示音都在 App 包里（通知中心只在 App 包里找声音文件）
            self.assertTrue((res / f"{name}.aiff").is_file(), name)

    def test_icon_png(self):
        png = self.dir / "icon.png"
        appbundle.draw_icon(64, png)
        head = png.read_bytes()[:24]
        self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual((int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")), (64, 64))

    def test_launch_agent(self):
        agent = self.dir / "LaunchAgents" / "local.javis.desktop.plist"
        with mock.patch.object(system, "launch_agent_path", return_value=agent):
            self.assertFalse(system.login_item_enabled())
            self.assertEqual(system.set_login_item(Path("/Applications/Javis.app"), True), "")
            with open(agent, "rb") as f:
                data = plistlib.load(f)
            self.assertEqual(data["ProgramArguments"], ["/Applications/Javis.app/Contents/MacOS/Javis"])
            self.assertTrue(data["RunAtLoad"])
            self.assertTrue(system.login_item_enabled())
            self.assertEqual(system.set_login_item(Path("/Applications/Javis.app"), False), "")
            self.assertFalse(system.login_item_enabled())


class PageContractTest(Base):
    """settings.html 调用的每个方法、打开的目标和链接，后端都有对应实现；页面不加载外部资源。"""

    html = (ROOT / "javis" / "ui" / "web" / "settings.html").read_text(encoding="utf-8")

    def test_methods_targets_links_pages(self):
        methods = set(re.findall(r'\bcall\("([a-z_]+)"', self.html))
        self.assertGreater(len(methods), 15)
        for m in methods:
            self.assertTrue(callable(getattr(SettingsAPI, f"api_{m}", None)), m)
        with mock.patch.object(system, "open_path") as opened:
            for target in set(re.findall(r'openTarget\("([a-z_]+)"\)', self.html)):
                try:
                    self.api.dispatch("open", {"target": target})
                except SettingsError as e:
                    self.assertTrue(str(e).startswith("还没有生成"), (target, e))
            self.assertTrue(opened.called)
        for name in re.findall(r'openLink\(("[a-z_]+"|linkName)\)', self.html):
            if name != "linkName":
                self.assertIn(name.strip('"'), sa.LINKS)
        self.assertEqual(re.findall(r"^  (\w+): \{desc:", self.html, re.M), [p["id"] for p in sa.PAGES])

    def test_no_remote_content(self):
        self.assertIn("Content-Security-Policy", self.html)
        self.assertIsNone(re.search(r'(src|href)\s*=\s*"https?:', self.html))
        self.assertNotIn("innerHTML =", self.html.replace('el.innerHTML = `<svg viewBox="0 0 16 16">${v}</svg>`', ""))


if __name__ == "__main__":
    unittest.main()
