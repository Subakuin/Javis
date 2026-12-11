"""示例配置：首次运行从 config.example.toml 生成 config.toml，以及仓库里那份示例本身的检查。

只在临时目录里建文件，不碰项目里真实的 config.toml。
"""
import stat
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from javis import config
from javis.ui import settings_api as sa

EXAMPLE_TEXT = '# 示例\n[agent]\nuser_title = "先生"   # 注释要原样保留\n'


class EnsureConfigTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / config.EXAMPLE_NAME).write_text(EXAMPLE_TEXT, encoding="utf-8")
        for target in (config, sa):  # settings_api 导入时就拿到了 ROOT，两处都换成临时目录
            patcher = mock.patch.object(target, "ROOT", self.root)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.target = self.root / "config.toml"

    def test_first_run_copies_example_privately(self):
        self.assertTrue(config.ensure_config())
        self.assertEqual(self.target.read_text(encoding="utf-8"), EXAMPLE_TEXT)  # 连注释一起复制
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)       # 个人设置只给自己读
        self.assertFalse(config.ensure_config())                               # 第二次什么也不做

    def test_never_overwrites_existing_config(self):
        self.target.write_text("# 我自己的配置\n", encoding="utf-8")
        self.assertFalse(config.ensure_config())
        self.assertEqual(self.target.read_text(encoding="utf-8"), "# 我自己的配置\n")

    def test_explicit_other_path_is_not_created(self):
        other = self.root / "elsewhere.toml"
        self.assertFalse(config.ensure_config(other))
        cfg = config.load_config(other)  # 缺文件时照旧用内置默认值
        self.assertFalse(other.exists())
        self.assertFalse(self.target.exists())
        self.assertEqual(cfg["llm"]["provider"], "mock")

    def test_load_config_bootstraps_default_location(self):
        cfg = config.load_config()
        self.assertTrue(self.target.exists())
        self.assertEqual(cfg["agent"]["user_title"], "先生")

    def test_settings_window_bootstraps_before_first_save(self):
        api = sa.SettingsAPI()
        self.assertEqual(api.path, self.target)
        self.assertTrue(self.target.exists())
        sa.write_config(api.path, [("agent", "user_title", "老板")])
        text = self.target.read_text(encoding="utf-8")
        self.assertIn('user_title = "老板"', text)
        self.assertIn("# 注释要原样保留", text)  # 保存时保留示例里的注释

    def test_missing_example_creates_nothing(self):
        (self.root / config.EXAMPLE_NAME).unlink()
        self.assertFalse(config.ensure_config())
        self.assertFalse(self.target.exists())

    def test_read_only_folder_falls_back_to_defaults(self):
        self.root.chmod(0o500)
        self.addCleanup(self.root.chmod, 0o700)
        self.assertFalse(config.ensure_config())  # 建不了文件也不报错
        self.assertEqual(config.load_config()["llm"]["provider"], "mock")
        self.assertFalse(self.target.exists())


class ShippedExampleTest(unittest.TestCase):
    """仓库里的 config.example.toml：能解析，默认用 Claude，不带任何个人设置。"""

    def setUp(self):
        path = Path(config.__file__).resolve().parent.parent / config.EXAMPLE_NAME
        self.data = tomllib.loads(path.read_text(encoding="utf-8"))

    def test_model_defaults(self):
        llm = self.data["llm"]
        self.assertEqual((llm["provider"], llm["model"]), ("anthropic", "claude-opus-5-5"))
        self.assertNotIn("auth", llm)                      # ChatGPT 登录是个人选择，只留在注释里
        self.assertNotIn("model", self.data["llm_judge"])  # 评审模型沿用主模型

    def test_no_personal_settings(self):
        defaults = config.DEFAULTS
        self.assertEqual(self.data["general"]["data_dir"], defaults["general"]["data_dir"])
        self.assertFalse(self.data["general"].get("proxy"))
        self.assertEqual(self.data["agent"]["user_title"], defaults["agent"]["user_title"])
        self.assertEqual(self.data["jarvis"]["city"], "")
        self.assertEqual(self.data["agent"]["context_files"], [])

    def test_known_sections_only(self):
        unknown = set(self.data) - set(config.DEFAULTS)
        self.assertEqual(unknown, set(), f"示例里有代码不认识的段：{unknown}")


if __name__ == "__main__":
    unittest.main()
