"""系统通知。语音播报统一走 javis.voice.tts。

从 Javis.app 启动时走 macOS 的通知中心（UserNotifications）：通知显示 Javis 的名字和图标；
文字太长被截短时，点一下通知可以看全文。第一次发通知前 macOS 会问一次是否允许 Javis 发送通知，
以后在「系统设置 › 通知 › Javis」里改。

在终端里直接运行时，进程不属于 Javis.app，只能退回 osascript：macOS 会把这种通知记在
「脚本编辑器」名下，点开会打开脚本编辑器。
"""
from __future__ import annotations

import logging
import subprocess
import threading
import uuid
from collections import deque
from typing import Callable

log = logging.getLogger(__name__)
SHOWN_CHARS = 240   # 通知里最多显示多少字，超出的点开通知看全文
KEPT_CHARS = 4000   # 随通知保存的全文上限
UN_ERROR_NOT_ALLOWED = 1  # UNErrorCodeNotificationsNotAllowed
_AUTO = object()


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def shorten(text: str, limit: int = SHOWN_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _describe(error) -> str:
    try:
        return f"{error.localizedDescription()}（{error.domain()} {error.code()}）"
    except Exception:  # noqa: BLE001
        return str(error)


class SystemNotifications:
    """macOS 通知中心（UNUserNotificationCenter）。

    系统的回调都在后台队列里执行：这里只记状态、转交回调，不碰界面。
    状态：pending（等用户回答授权）→ granted / denied（用户关掉了 Javis 的通知：照办，不改用别的方式）
    / unavailable（系统不让这个程序发通知：改用 osascript）。
    """

    def __init__(self, un, fallback: Callable[[str, str, str, str], None], clicked: Callable[[str, str], None]):
        self.un = un
        self.fallback = fallback  # (标题, 副标题, 正文, 提示音)
        self.clicked = clicked    # (标题, 全文)
        self.state = "pending"
        self._waiting: deque = deque(maxlen=5)  # 等用户回答授权期间的通知
        self._lock = threading.Lock()
        self.center = un.UNUserNotificationCenter.currentNotificationCenter()
        self._delegate = delegate_class(un).alloc().init()  # 通知中心只弱引用 delegate，要自己留着
        self._delegate.owner = self
        self.center.setDelegate_(self._delegate)
        self.center.requestAuthorizationWithOptions_completionHandler_(
            un.UNAuthorizationOptionAlert | un.UNAuthorizationOptionSound,
            lambda granted, error: self._authorized(granted, error))

    # ---- 授权 ----
    def _authorized(self, granted, error) -> None:
        with self._lock:
            if granted:
                self.state = "granted"
            elif error is not None:
                self.state = "unavailable"
            else:
                self.state = "denied"
            waiting = list(self._waiting)
            self._waiting.clear()
        if self.state == "unavailable":
            log.warning("系统不让 Javis 发通知（%s），改用 osascript", _describe(error))
        elif self.state == "denied":
            log.info("Javis 的通知被关掉了，可以在「系统设置 › 通知 › Javis」里打开")
        for item in waiting:
            self.post(*item)

    def _recheck(self, settings, item: tuple) -> None:
        """用户关掉过通知：每次要发时看一眼是不是又打开了。"""
        try:
            status = settings.authorizationStatus()
        except Exception:  # noqa: BLE001
            return
        if status in (self.un.UNAuthorizationStatusAuthorized, self.un.UNAuthorizationStatusProvisional):
            with self._lock:
                self.state = "granted"
            self._add(*item)

    # ---- 发送 ----
    def post(self, title: str, subtitle: str, body: str, full: str, sound: str) -> None:
        item = (title, subtitle, body, full, sound)
        with self._lock:
            state = self.state
            if state == "pending":
                self._waiting.append(item)
                return
        if state == "granted":
            self._add(*item)
        elif state == "unavailable":
            self.fallback(title, subtitle, body, sound)
        else:
            self.center.getNotificationSettingsWithCompletionHandler_(lambda settings: self._recheck(settings, item))

    def _add(self, title: str, subtitle: str, body: str, full: str, sound: str) -> None:
        import objc

        un = self.un
        item = (title, subtitle, body, full, sound)
        with objc.autorelease_pool():
            content = un.UNMutableNotificationContent.alloc().init()
            content.setTitle_(title)
            if subtitle:
                content.setSubtitle_(subtitle)
            content.setBody_(body)
            if sound:  # 系统提示音随 Javis.app 打包在 Contents/Resources 里
                content.setSound_(un.UNNotificationSound.soundNamed_(f"{sound}.aiff"))
            if full != body:
                content.setUserInfo_({"title": title, "full": full})
            request = un.UNNotificationRequest.requestWithIdentifier_content_trigger_(
                f"javis-{uuid.uuid4()}", content, None)
            self.center.addNotificationRequest_withCompletionHandler_(
                request, lambda error: self._added(error, item))

    def _added(self, error, item: tuple) -> None:
        if error is None:
            return
        if error.code() == UN_ERROR_NOT_ALLOWED:  # 运行中被用户关掉了
            with self._lock:
                self.state = "denied"
            log.info("Javis 的通知被关掉了，可以在「系统设置 › 通知 › Javis」里打开")
            return
        log.warning("发送通知失败（%s），改用 osascript", _describe(error))
        title, subtitle, body, _full, sound = item
        self.fallback(title, subtitle, body, sound)

    def _clicked(self, info) -> None:
        if not info:
            return
        title, full = info.get("title"), info.get("full")
        if title is not None and full is not None:
            self.clicked(str(title), str(full))


_delegate_cls = None


def delegate_class(un):
    """通知中心的 delegate（Objective-C 类只能定义一次）。"""
    global _delegate_cls
    if _delegate_cls is None:
        import objc
        from Foundation import NSObject

        try:  # 协议声明了系统回调的参数类型（完成回调是 block）；框架载入后才查得到
            import UserNotifications  # noqa: F401

            protocols = [objc.protocolNamed("UNUserNotificationCenterDelegate")]
        except (ImportError, objc.ProtocolError):
            protocols = []
        show = (un.UNNotificationPresentationOptionBanner | un.UNNotificationPresentationOptionList
                | un.UNNotificationPresentationOptionSound)

        class JavisNotificationDelegate(NSObject, protocols=protocols):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, _center, _note, handler):
                handler(show)  # Javis 在前台（比如开着设置窗口）时也照常显示

            def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, _c, response, handler):
                try:
                    owner = getattr(self, "owner", None)
                    if owner is not None:
                        owner._clicked(response.notification().request().content().userInfo())
                except Exception:  # noqa: BLE001
                    log.exception("处理通知点击失败")
                finally:
                    handler()

        _delegate_cls = JavisNotificationDelegate
    return _delegate_cls


def system_notifications(fallback, clicked) -> SystemNotifications | None:
    """进程本身是 Javis.app 时才用通知中心：别的进程（终端里的 Python）用它，通知会记在 Python 名下。"""
    try:
        from Foundation import NSBundle

        from ..ui.appbundle import BUNDLE_ID

        if NSBundle.mainBundle().bundleIdentifier() != BUNDLE_ID:
            return None
        import UserNotifications
    except ImportError:
        return None
    try:
        return SystemNotifications(UserNotifications, fallback, clicked)
    except Exception:  # noqa: BLE001
        log.exception("通知中心不可用，改用 osascript")
        return None


class Notifier:
    def __init__(self, cfg: dict, system=_AUTO):
        self.sound = cfg.get("sound", "Glass")
        self.on_click: Callable[[str, str], None] | None = None  # 点了被截短的通知：(标题, 全文)，菜单栏 App 用来显示全文
        self.system = system_notifications(self._osascript, self._clicked) if system is _AUTO else system

    def notify(self, message: str, title: str = "Javis", subtitle: str = "") -> None:
        full = message.strip()[:KEPT_CHARS]
        body = shorten(full)
        if self.system is not None:
            self.system.post(title, subtitle, body, full, self.sound)
        else:
            self._osascript(title, subtitle, body, self.sound)

    def _clicked(self, title: str, full: str) -> None:
        if self.on_click:
            self.on_click(title, full)

    @staticmethod
    def _osascript(title: str, subtitle: str, body: str, sound: str) -> None:
        script = f'display notification "{_esc(body)}" with title "{_esc(title)}"'
        if subtitle:
            script += f' subtitle "{_esc(subtitle)}"'
        if sound:
            script += f' sound name "{_esc(sound)}"'
        subprocess.run(["osascript", "-e", script], capture_output=True)
