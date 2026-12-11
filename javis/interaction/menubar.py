"""菜单栏 App（需要 `pip install rumps`）。感知循环、定时任务、语音都跑在后台线程。"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import rumps  # type: ignore

from ..app import Javis
from ..auth.chatgpt import USAGE_URL, WELCOME_BODY, WELCOME_TITLE, AuthError
from ..instance import run_dir, take_request
from .appevents import install_reopen_handler
from .approver import dialog_approver

log = logging.getLogger(__name__)


class JavisMenuBar(rumps.App):
    def __init__(self, javis: Javis, config_path: Path | None = None):
        super().__init__("Javis", title="🤖", quit_button=None)
        self.javis = javis
        self.config_path = config_path
        self._run_dir = run_dir(javis.data_dir)
        self._settings_api = None
        self.status_item = rumps.MenuItem("状态：运行中")
        self.pause_item = rumps.MenuItem("暂停观察", callback=self.toggle_pause)
        self.voice_item = rumps.MenuItem("语音唤醒（Hey Jarvis）", callback=self.toggle_voice)
        self.last_item = rumps.MenuItem("最近消息：（暂无）", callback=self.show_last)
        self._last_message = ("", "")
        # ChatGPT 套餐（auth = "chatgpt"）：模型旁标出 Using ChatGPT plan，提供登录、用量、退出
        plan_items: list = []
        if javis.plan_mode:
            self.plan_item = rumps.MenuItem(f"模型：{javis.llm.model} · Using ChatGPT plan")
            self.login_item = rumps.MenuItem("Continue with ChatGPT…", callback=self.chatgpt_login)
            self.logout_item = rumps.MenuItem("退出 ChatGPT 登录", callback=self.chatgpt_logout)
            plan_items = [self.plan_item, self.login_item,
                          rumps.MenuItem("Manage usage", callback=lambda _: subprocess.run(["open", USAGE_URL])),
                          self.logout_item, None]
        self._signed_in: bool | None = None
        self._login_running = False
        # 模型还没配置好时，菜单顶部给一个入口；第一次运行时直接打开设置
        setup_items: list = []
        self._pending_settings: str | None = None  # 主线程定时器第一次运行时打开的设置页
        self._reopen_installed = False
        javis.notifier.on_click = lambda title, full: self._ui.append(("alert", title, full))  # 点了截短的通知：看全文
        first_run_marker = javis.data_dir / ".settings_intro"
        if not self._model_ready():
            setup_items = [rumps.MenuItem("⚠️ 模型还没配置好：点这里设置…", callback=lambda _: self.open_settings("model")),
                           None]
            if not first_run_marker.exists():
                first_run_marker.touch()
                self._pending_settings = "model"
        self.menu = [
            *setup_items,
            self.status_item,
            self.pause_item,
            None,
            *plan_items,
            rumps.MenuItem("🎙 按下说话", callback=self.push_to_talk),
            self.voice_item,
            rumps.MenuItem("💬 和 Javis 对话…", callback=self.chat),
            None,
            self.last_item,
            rumps.MenuItem("👍 上一条建议有用", callback=lambda _: self.feedback(1)),
            rumps.MenuItem("👎 上一条建议没用", callback=lambda _: self.feedback(-1)),
            None,
            rumps.MenuItem("☀️ 晨间简报", callback=self.briefing),
            rumps.MenuItem("📝 今日总结", callback=self.summary),
            rumps.MenuItem("⏰ 定时任务", callback=self.show_cron),
            None,
            rumps.MenuItem("打开记忆（MEMORY / USER）", callback=lambda _: self._open("memories")),
            rumps.MenuItem("打开技能库", callback=lambda _: self._open("skills")),
            rumps.MenuItem("编辑人格（SOUL.md）", callback=lambda _: self._open("SOUL.md")),
            None,
            rumps.MenuItem("⚙️ 设置…", callback=lambda _: self.open_settings(), key=","),
            rumps.MenuItem("退出 Javis", callback=self.quit),
        ]
        self.voice_item.state = 0
        # 后台线程不能直接改 UI：先放进队列，由主线程定时器取出更新
        self._ui: deque = deque()
        self._timer = rumps.Timer(self._drain_ui, 0.5)
        self._timer.start()
        javis.on_suggestion = lambda *_: self._ui.append(("dot", "", ""))
        javis.on_message = self._on_message
        self._thread = threading.Thread(target=javis.run_forever, daemon=True)
        self._thread.start()
        if os.environ.get("JAVIS_APP") == "1" and not os.environ.get("JAVIS_APP_EXECUTABLE"):
            threading.Thread(target=self._watch_parent, daemon=True, name="javis-parent-watch").start()

    def _model_ready(self) -> bool:
        try:
            from ..ui.settings_api import model_ready
        except ImportError:  # 没装设置界面的依赖时不提示
            return True
        try:
            return model_ready(self.javis.cfg, self.javis.chatgpt)[0]
        except Exception:  # noqa: BLE001
            return True

    def _watch_parent(self) -> None:
        """Javis.app 以子进程方式运行 Javis 时（Python 没有共享库）：启动器被强制退出，就跟着退出，不在菜单栏留下没人管的图标。"""
        parent = os.getppid()
        while True:
            time.sleep(3)
            if os.getppid() != parent:
                self._ui.append(("quit", "", ""))
                return

    # ---- 设置窗口 ----
    def open_settings(self, page: str | None = None) -> None:
        try:
            from ..ui.settings_api import SettingsAPI
            from ..ui.settings_window import SettingsWindow
        except ImportError as e:
            rumps.alert("设置窗口不可用", f"缺少依赖：{e}\n\n在项目目录运行：.venv/bin/pip install -r requirements.txt")
            return
        if self._settings_api is None:
            self._settings_api = SettingsAPI(self.config_path, restart=lambda page="": self._ui.append(("restart", page, "")))
        try:
            SettingsWindow.show(self._settings_api, page=page or None, menubar=True)
        except Exception as e:  # noqa: BLE001
            log.exception("打开设置窗口失败")
            rumps.alert("打开设置窗口失败", str(e))

    def restart(self, page: str = "") -> None:
        """保存设置后重启：停掉后台循环，用同样的参数重新执行本程序（单实例锁随旧进程映像释放），再打开设置。"""
        log.info("重启 Javis 以应用新设置")
        self.javis.stop()
        self._thread.join(timeout=10)
        os.environ["JAVIS_OPEN_SETTINGS"] = page or "general"
        logging.shutdown()
        sys.stdout.flush()
        sys.stderr.flush()
        exe = os.environ.get("JAVIS_APP_EXECUTABLE")
        if exe and os.access(exe, os.X_OK):  # Javis.app 自己运行 Python：重新执行 App，进程仍然是 Javis
            os.execv(exe, [exe])
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])

    def _on_message(self, title: str, message: str) -> None:
        self._ui.append(("message", title, message))

    def _drain_ui(self, _):
        if not self._reopen_installed:  # NSApplication 启动完才能装（它启动时会装自己的默认处理）
            self._reopen_installed = True
            install_reopen_handler(lambda: self.open_settings())  # Javis 运行时又打开了 Javis.app
        if self._pending_settings is not None:
            page, self._pending_settings = self._pending_settings, None
            self.open_settings(page)
        page = take_request(self._run_dir, "settings")  # 运行了 python -m javis settings，或又启动了一个 Javis
        if page is not None:
            self.open_settings(page)
        while self._ui:
            kind, title, message = self._ui.popleft()
            if kind == "restart":
                self.restart(title)
                return
            if kind == "quit":
                self.quit(None)
                return
            if kind == "login_ok":
                if self.javis.chatgpt.first_welcome():
                    rumps.alert(WELCOME_TITLE, WELCOME_BODY, ok="Got it")
                else:
                    self.javis.notifier.notify(f"已用 ChatGPT 账号登录：{message}")
                continue
            if kind == "alert":
                rumps.alert(title, message)
                continue
            if kind == "notify":
                self.javis.notifier.notify(message)
                continue
            if kind == "message":
                self._last_message = (title, message)
                short = message.replace("\n", " ")
                self.last_item.title = f"最近消息：{short[:26]}{'…' if len(short) > 26 else ''}"
            self.title = "🤖•"
        if self.javis.plan_mode:
            self._refresh_plan_items()
        voice = self.javis.voice
        self.voice_item.state = 1 if voice and voice.running else 0
        if voice and voice.error:
            err, voice.error = voice.error, ""
            rumps.alert("语音已停止", err)

    # ---- ChatGPT 登录 ----
    def _refresh_plan_items(self) -> None:
        signed_in = self.javis.chatgpt.creds_path.exists()  # 后台刷新失效时凭证会被删除，这里跟着变
        if signed_in == self._signed_in:
            return
        self._signed_in = signed_in
        st = self.javis.chatgpt.status() if signed_in else None
        if st:
            self.login_item.title = f"ChatGPT：{st['email'] or '已登录'}"
            self.login_item.set_callback(None)  # 已登录：只显示账号
            self.logout_item.set_callback(self.chatgpt_logout)
        else:
            self.login_item.title = "Continue with ChatGPT…"
            self.login_item.set_callback(self.chatgpt_login)
            self.logout_item.set_callback(None)

    def chatgpt_login(self, _):
        if self._login_running:
            return
        self._login_running = True

        def run():
            try:
                creds = self.javis.chatgpt.login(notify=lambda _msg: None)  # 授权链接里有 ID Token，不写日志
                self._ui.append(("login_ok", "", creds.get("email", "")))
            except AuthError as e:
                self._ui.append(("alert", "ChatGPT 登录没有完成", str(e)))
            finally:
                self._login_running = False
                self._signed_in = None  # 下次定时器刷新菜单
        threading.Thread(target=run, daemon=True, name="javis-chatgpt-login").start()

    def chatgpt_logout(self, _):
        def run():
            ok, msg = self.javis.chatgpt.logout()
            self._signed_in = None
            self._ui.append(("notify", "", msg) if ok else ("alert", "退出 ChatGPT 登录", msg))
        threading.Thread(target=run, daemon=True, name="javis-chatgpt-logout").start()

    def show_last(self, _):
        if self._last_message[1]:
            rumps.alert(self._last_message[0], self._last_message[1])
        self.title = "🤖"

    def toggle_pause(self, _):
        paused = self.javis.toggle_pause()
        self.pause_item.title = "继续观察" if paused else "暂停观察"
        self.status_item.title = "状态：已暂停" if paused else "状态：运行中"
        self.title = "💤" if paused else "🤖"

    def toggle_voice(self, _):
        try:
            voice = self.javis.ensure_voice()
            if voice.running:
                voice.stop()
                self.voice_item.state = 0
            else:
                voice.start()
                self.voice_item.state = 1
        except Exception as e:  # noqa: BLE001
            rumps.alert("语音不可用", f"{e}\n\n请先运行：python -m javis voice-setup")

    def push_to_talk(self, _):
        try:
            self.javis.ensure_voice().push_to_talk()
        except Exception as e:  # noqa: BLE001
            rumps.alert("语音不可用", f"{e}\n\n请先运行：python -m javis voice-setup")

    def feedback(self, value: int):
        if self.javis.feedback_last(value):
            self.javis.notifier.notify("收到反馈，我会据此调整开口频率。")
        self.title = "🤖"

    def chat(self, _):
        win = rumps.Window("想对 Javis 说什么？（支持 /技能名）", "和 Javis 对话", default_text="",
                           ok="发送", cancel="取消", dimensions=(380, 90))
        resp = win.run()
        if resp.clicked and resp.text.strip():
            threading.Thread(target=self._chat_bg, args=(resp.text.strip(),), daemon=True).start()

    def _chat_bg(self, text: str):
        reply = self.javis.assistant.chat(text, channel="menubar", approver=dialog_approver)
        self._on_message("Javis", reply)
        self.javis.notifier.notify(reply, title="Javis")

    def briefing(self, _):
        threading.Thread(target=self.javis.briefing, daemon=True).start()

    def summary(self, _):
        def run():
            text = self.javis.daily_summary()
            self._on_message("今日总结", text)
            self.javis.notifier.notify("今日总结已生成，点菜单栏「最近消息」查看", title="Javis")
        threading.Thread(target=run, daemon=True).start()

    def show_cron(self, _):
        jobs = self.javis.cron.list()
        rumps.alert("定时任务", "\n".join(self.javis.cron.describe(j) for j in jobs) or
                    "暂无定时任务。\n可以直接对 Javis 说：「每天早上 9 点提醒我看邮件」。")

    def _open(self, rel: str):
        subprocess.run(["open", str(self.javis.data_dir / rel)])

    def quit(self, _):
        self.javis.stop()
        self._thread.join(timeout=10)
        rumps.quit_application()


def run_menubar(javis: Javis, config_path: Path | None = None) -> None:
    try:  # 只在菜单栏显示（不占 Dock）；打开设置窗口时才临时出现在 Dock 和 ⌘Tab 里
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        from Foundation import NSBundle

        NSBundle.mainBundle().infoDictionary()["CFBundleName"] = "Javis"
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:  # noqa: BLE001
        pass
    app = JavisMenuBar(javis, config_path)
    reopen = os.environ.pop("JAVIS_OPEN_SETTINGS", None)  # 刚因为保存设置重启过：把设置窗口开回来
    if reopen is not None:
        app._pending_settings = reopen
    app.run()
