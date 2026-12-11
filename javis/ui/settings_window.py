"""设置窗口：原生 NSWindow + WKWebView，界面是 web/settings.html。

页面通过 window.webkit.messageHandlers.javis.postMessage(JSON) 调用 SettingsAPI，
Python 在后台线程执行，再回到主线程用 window.__javisReply(id, ok, data) 把结果交回页面。
没有本地 HTTP 服务、不加载任何网络内容；页面里的外部链接交给默认浏览器打开。
"""
from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable

import objc
from AppKit import (NSAppearance, NSAppearanceNameAqua, NSAppearanceNameDarkAqua, NSApplication,
                    NSApplicationActivationPolicyAccessory, NSApplicationActivationPolicyRegular, NSBackingStoreBuffered,
                    NSBitmapImageRep, NSColor, NSColorSpace, NSEventModifierFlagCommand, NSEventModifierFlagShift,
                    NSImage, NSMenu, NSMenuItem, NSPNGFileType, NSViewHeightSizable, NSViewWidthSizable, NSWindow,
                    NSWindowStyleMaskClosable, NSWindowStyleMaskResizable, NSWindowStyleMaskTitled, NSWindowZoomButton,
                    NSWorkspace)
from Foundation import NSURL, NSBundle, NSKeyValueObservingOptionNew, NSMakeRect, NSObject, NSUserDefaults
from PyObjCTools import AppHelper
from WebKit import (WKNavigationActionPolicyAllow, WKNavigationActionPolicyCancel, WKWebView,
                    WKWebViewConfiguration)

from .settings_api import SettingsAPI, SettingsError

log = logging.getLogger(__name__)
WEB_DIR = Path(__file__).resolve().parent / "web"
# ⌘+ / ⌘- 缩放页面（WCAG 1.4.4：文字能放大到 200%）；放大后页面按窄窗口重新排版
ZOOM_STEPS = (0.85, 1.0, 1.15, 1.25, 1.5, 1.75, 2.0)
ZOOM_KEY = "JavisSettingsZoom"


class _ScriptHandler(NSObject, protocols=[objc.protocolNamed("WKScriptMessageHandler")]):
    def userContentController_didReceiveScriptMessage_(self, controller, message):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner._on_message(message.body())


class _NavigationDelegate(NSObject):
    # 不声明 protocols=[WKNavigationDelegate]：声明后 PyObjC 用协议里的签名，丢了 decisionHandler 这个 block 的参数信息，
    # 调用它会崩；不声明时用 pyobjc-framework-WebKit 自带的元数据。WebKit 只检查 respondsToSelector:。
    def webView_decidePolicyForNavigationAction_decisionHandler_(self, webview, action, handler):
        url = action.request().URL()
        if url is not None and url.isFileURL():
            handler(WKNavigationActionPolicyAllow)
            return
        if url is not None and url.scheme() in ("http", "https"):
            NSWorkspace.sharedWorkspace().openURL_(url)  # 外部链接用默认浏览器打开
        handler(WKNavigationActionPolicyCancel)


class _WindowDelegate(NSObject, protocols=[objc.protocolNamed("NSWindowDelegate")]):
    def windowShouldClose_(self, sender):
        owner = getattr(self, "owner", None)
        return owner.should_close() if owner is not None else True

    def windowWillClose_(self, notification):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner._on_close()


class _TitleObserver(NSObject):
    """页面换页时会改 document.title，这里把它同步到窗口标题（HIG：设置窗口的标题反映当前页面）。"""

    def observeValueForKeyPath_ofObject_change_context_(self, path, obj, change, context):
        owner = getattr(self, "owner", None)
        if owner is not None:
            owner._sync_title()


class _ViewMenuTarget(NSObject):
    """「显示」菜单的放大、缩小、实际大小：作用于当前打开的设置窗口。"""

    def javisZoomIn_(self, sender):
        if SettingsWindow.current is not None:
            SettingsWindow.current.zoom(1)

    def javisZoomOut_(self, sender):
        if SettingsWindow.current is not None:
            SettingsWindow.current.zoom(-1)

    def javisActualSize_(self, sender):
        if SettingsWindow.current is not None:
            SettingsWindow.current.zoom(0)

    def validateMenuItem_(self, item):
        return SettingsWindow.current is not None and SettingsWindow.current.webview is not None


_VIEW_TARGET = _ViewMenuTarget.alloc().init()


def saved_zoom() -> float:
    z = NSUserDefaults.standardUserDefaults().doubleForKey_(ZOOM_KEY)
    return min(ZOOM_STEPS, key=lambda s: abs(s - z)) if z else 1.0


def accent_query() -> str:
    """系统强调色（浅色、深色外观下各一个），作为页面参数传给设置页；读不到就返回空串，页面用默认蓝色。"""
    values = {}
    try:
        for key, name in (("accent", NSAppearanceNameAqua), ("accent_dark", NSAppearanceNameDarkAqua)):
            def grab(key=key):
                c = NSColor.controlAccentColor().colorUsingColorSpace_(NSColorSpace.sRGBColorSpace())
                values[key] = "".join(f"{round(min(max(v, 0.0), 1.0) * 255):02x}"
                                      for v in (c.redComponent(), c.greenComponent(), c.blueComponent()))
            NSAppearance.appearanceNamed_(name).performAsCurrentDrawingAppearance_(grab)
    except Exception:  # noqa: BLE001
        log.debug("读不到系统强调色", exc_info=True)
    return "&".join(f"{k}={v}" for k, v in values.items())


def ensure_main_menu(quit_item: bool) -> None:
    """菜单栏 App 默认没有「编辑」菜单，⌘C / ⌘V / ⌘A 在输入框里就不起作用：补一个（不可见也有效）。
    再加一个「显示」菜单：⌘+ 放大、⌘- 缩小、⌘0 实际大小。"""
    app = NSApplication.sharedApplication()
    main = app.mainMenu()
    if main is not None and main.itemWithTitle_("显示") is not None:
        return
    main = NSMenu.alloc().init()
    app_item = NSMenuItem.alloc().init()
    main.addItem_(app_item)
    app_menu = NSMenu.alloc().init()
    app_menu.addItemWithTitle_action_keyEquivalent_("关闭窗口", "performClose:", "w")
    if quit_item:
        app_menu.addItemWithTitle_action_keyEquivalent_("退出", "terminate:", "q")
    app_item.setSubmenu_(app_menu)
    edit_item = NSMenuItem.alloc().init()
    edit_item.setTitle_("编辑")
    main.addItem_(edit_item)
    edit = NSMenu.alloc().initWithTitle_("编辑")
    items = (("撤销", "undo:", "z", False), ("重做", "redo:", "z", True), (None, None, None, False),
             ("剪切", "cut:", "x", False), ("拷贝", "copy:", "c", False), ("粘贴", "paste:", "v", False),
             ("全选", "selectAll:", "a", False))
    for title, action, key, shift in items:
        if title is None:
            edit.addItem_(NSMenuItem.separatorItem())
            continue
        item = edit.addItemWithTitle_action_keyEquivalent_(title, action, key)
        if shift:
            item.setKeyEquivalentModifierMask_(NSEventModifierFlagCommand | NSEventModifierFlagShift)
    edit_item.setSubmenu_(edit)
    view_item = NSMenuItem.alloc().init()
    view_item.setTitle_("显示")
    main.addItem_(view_item)
    view = NSMenu.alloc().initWithTitle_("显示")
    for title, action, key, hidden in (("实际大小", "javisActualSize:", "0", False), ("放大", "javisZoomIn:", "+", False),
                                       ("放大", "javisZoomIn:", "=", True), ("缩小", "javisZoomOut:", "-", False)):
        item = view.addItemWithTitle_action_keyEquivalent_(title, action, key)
        item.setTarget_(_VIEW_TARGET)
        if hidden:  # 美式键盘上 + 要按 Shift：⌘= 也算放大，这一项不显示
            item.setHidden_(True)
            item.setAllowsKeyEquivalentWhenHidden_(True)
    view_item.setSubmenu_(view)
    app.setMainMenu_(main)


def app_icon() -> NSImage | None:
    from .appbundle import APP_PATH, draw_icon

    icns = APP_PATH / "Contents" / "Resources" / "Javis.icns"
    if icns.exists():
        return NSImage.alloc().initWithContentsOfFile_(str(icns))
    try:
        png = Path(tempfile.gettempdir()) / "javis-icon-256.png"
        if not png.exists():
            draw_icon(256, png)
        return NSImage.alloc().initWithContentsOfFile_(str(png))
    except Exception:  # noqa: BLE001
        return None


class SettingsWindow:
    """同一时间只开一个设置窗口。"""

    current: "SettingsWindow | None" = None

    @classmethod
    def show(cls, api: SettingsAPI, *, page: str | None = None, menubar: bool = True,
             on_close: Callable[[], None] | None = None) -> "SettingsWindow":
        if cls.current is not None:
            cls.current.focus(page)
            return cls.current
        cls.current = cls(api, page=page, menubar=menubar, on_close=on_close)
        return cls.current

    def __init__(self, api: SettingsAPI, *, page: str | None = None, menubar: bool = True,
                 on_close: Callable[[], None] | None = None, hidden: bool = False, query: str = "",
                 dark: bool = False):
        self.api, self.menubar, self.on_close = api, menubar, on_close
        self.selftest: Callable[[dict], None] | None = None
        self.unsaved, self.force_close = 0, False  # 页面上还没保存的改动数；关窗时据此先问一句
        config = WKWebViewConfiguration.alloc().init()
        self.controller = config.userContentController()
        self.handler = _ScriptHandler.alloc().init()
        self.handler.owner = self
        self.controller.addScriptMessageHandler_name_(self.handler, "javis")

        # HIG：设置窗口的最小化和缩放按钮置灰（⌘, 随时能打开它；不需要最小化或全屏）
        style = NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable
        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 900, 640), style, NSBackingStoreBuffered, False)
        if (zoom := self.window.standardWindowButton_(NSWindowZoomButton)) is not None:
            zoom.setEnabled_(False)
        self.window.setTitle_("Javis 设置")
        self.window.setMinSize_((780, 540))
        self.window.setReleasedWhenClosed_(False)
        self.window.center()
        self.window.setFrameAutosaveName_("JavisSettings")
        self.webview = WKWebView.alloc().initWithFrame_configuration_(self.window.contentView().bounds(), config)
        self.webview.setAutoresizingMask_(NSViewWidthSizable | NSViewHeightSizable)
        self.webview.setPageZoom_(saved_zoom())
        self.navigation = _NavigationDelegate.alloc().init()
        self.webview.setNavigationDelegate_(self.navigation)
        self.title_observer = _TitleObserver.alloc().init()
        self.title_observer.owner = self
        self.webview.addObserver_forKeyPath_options_context_(self.title_observer, "title", NSKeyValueObservingOptionNew, None)
        self.window.setContentView_(self.webview)
        self.window_delegate = _WindowDelegate.alloc().init()
        self.window_delegate.owner = self
        self.window.setDelegate_(self.window_delegate)
        if dark:
            self.window.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameDarkAqua))

        page_url = NSURL.fileURLWithPath_(str(WEB_DIR / "settings.html"))
        query = "&".join(q for q in (query, accent_query()) if q)
        if page or query:
            rel = "settings.html" + (f"?{query}" if query else "") + (f"#{page}" if page else "")
            page_url = NSURL.URLWithString_relativeToURL_(rel, page_url)
        self.webview.loadFileURL_allowingReadAccessToURL_(page_url, NSURL.fileURLWithPath_(str(WEB_DIR)))

        app = NSApplication.sharedApplication()
        ensure_main_menu(quit_item=not menubar)
        if hidden:  # 自检：窗口透明、不抢焦点
            self.window.setAlphaValue_(0.0)
            self.window.setIgnoresMouseEvents_(True)
            self.window.orderFrontRegardless()
            return
        app.setActivationPolicy_(NSApplicationActivationPolicyRegular)  # 打开设置时出现在 Dock 和 ⌘Tab
        if icon := app_icon():
            app.setApplicationIconImage_(icon)
        app.activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    def _sync_title(self) -> None:
        title = self.webview.title() if self.webview is not None else None
        if title:
            self.window.setTitle_(str(title))

    def zoom(self, step: int) -> None:
        """step = 1 放大一档，-1 缩小一档，0 回到实际大小；记住选择，下次打开沿用。"""
        if self.webview is None:
            return
        now = self.webview.pageZoom()
        i = min(range(len(ZOOM_STEPS)), key=lambda k: abs(ZOOM_STEPS[k] - now))
        z = 1.0 if step == 0 else ZOOM_STEPS[max(0, min(len(ZOOM_STEPS) - 1, i + step))]
        self.webview.setPageZoom_(z)
        NSUserDefaults.standardUserDefaults().setDouble_forKey_(z, ZOOM_KEY)

    def should_close(self) -> bool:
        """有没保存的改动时不直接关：让页面弹出「保存 / 不保存 / 取消」，选完再关（HIG：别让改动悄悄丢掉）。"""
        if self.force_close or not self.unsaved or self.webview is None:
            return True
        self.emit("close-request", self.unsaved)
        return False

    def focus(self, page: str | None = None) -> None:
        if page:
            self.emit("page", page)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        self.window.makeKeyAndOrderFront_(None)

    # ---- JS 桥 ----
    def _on_message(self, body) -> None:
        try:
            msg = json.loads(str(body))
            mid, method, params = int(msg["id"]), str(msg["method"]), msg.get("params") or {}
        except (ValueError, KeyError, TypeError):
            log.warning("设置页发来无法解析的消息")
            return
        if method == "selftest":
            if self.selftest is not None:
                self.selftest(params)
            return
        if method == "unsaved":  # 页面上还有几项改动没保存
            try:
                self.unsaved = max(0, int(params.get("count") or 0))
            except (TypeError, ValueError):
                self.unsaved = 0
            return
        if method == "close":  # 关窗对话框里选了「不保存」，或者保存成功了
            self.force_close = True
            self.window.close()
            return
        # 每个请求一个后台线程（守护线程：关窗或退出时不会被还没结束的登录、测试连接拖住）
        threading.Thread(target=self._run, args=(mid, method, params), daemon=True,
                         name=f"javis-settings-{method}").start()

    def _run(self, mid: int, method: str, params: dict) -> None:
        try:
            result, ok = self.api.dispatch(method, params), True
        except SettingsError as e:
            result, ok = str(e), False
        except Exception as e:  # noqa: BLE001
            log.exception("设置操作 %s 出错", method)
            result, ok = f"出错了：{e}", False
        AppHelper.callAfter(self._reply, mid, ok, result)

    def _js(self, code: str) -> None:
        if self.webview is not None:
            self.webview.evaluateJavaScript_completionHandler_(code, None)

    def _reply(self, mid: int, ok: bool, result) -> None:
        self._js(f"window.__javisReply({mid}, {json.dumps(ok)}, {json.dumps(result, ensure_ascii=True, default=str)})")

    def emit(self, name: str, payload=None) -> None:
        self._js(f"window.__javisEvent({json.dumps(name)}, {json.dumps(payload, ensure_ascii=True, default=str)})")

    def snapshot(self, path: Path, done: Callable[[bool], None]) -> None:
        """把页面渲染成 PNG（不需要屏幕录制权限，开发自检用）。"""
        def handler(image, error):
            ok = False
            if image is not None:
                rep = NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
                data = rep.representationUsingType_properties_(NSPNGFileType, {})
                ok = bool(data.writeToFile_atomically_(str(path), True))
            done(ok)
        self.webview.takeSnapshotWithConfiguration_completionHandler_(None, handler)

    def _on_close(self) -> None:
        self.api.api_chatgpt_cancel()  # 关窗时取消还在等浏览器授权的登录，释放本机回调端口
        self.controller.removeScriptMessageHandlerForName_("javis")  # 断开引用环
        self.handler.owner = None
        self.window_delegate.owner = None
        if self.webview is not None:
            self.webview.removeObserver_forKeyPath_(self.title_observer, "title")
        self.title_observer.owner = None
        self.webview = None
        if SettingsWindow.current is self:
            SettingsWindow.current = None
        if self.menubar:
            NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        if self.on_close:
            self.on_close()


def run_standalone(api: SettingsAPI, *, page: str | None = None, selftest: bool = False,
                   snapshot: Path | None = None, dark: bool = False) -> int:
    """单独打开设置窗口（python -m javis settings），关窗即退出。"""
    try:
        NSBundle.mainBundle().infoDictionary()["CFBundleName"] = "Javis"  # 菜单栏里显示 Javis 而不是 Python
    except Exception:  # noqa: BLE001
        pass
    app = NSApplication.sharedApplication()
    if selftest:
        app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
        win = SettingsWindow(api, page=page, menubar=False, hidden=True, query="selftest=1", dark=dark)

        def finish(report: dict) -> None:
            def exit_with(extra: dict) -> None:
                print(json.dumps({**report, **extra}, ensure_ascii=False))
                sys.stdout.flush()
                os._exit(0 if report.get("ok") else 1)
            if snapshot:
                win.snapshot(snapshot, lambda ok: exit_with({"snapshot": ok}))
            else:
                exit_with({})
        win.selftest = finish
        threading.Timer(30, lambda: (print('{"ok": false, "error": "timeout"}'), sys.stdout.flush(),
                                     os._exit(2))).start()
    else:
        SettingsWindow.show(api, page=page, menubar=False, on_close=AppHelper.stopEventLoop)
    AppHelper.runEventLoop()
    return 0
