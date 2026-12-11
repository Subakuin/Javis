"""App 级别的系统事件（Apple Event）。

Javis 已经在运行时再次打开 Javis.app（双击、Spotlight、`open`），macOS 不会再启动一个进程，
而是给正在运行的那个发一个「重新打开」事件；Javis 收到后打开设置窗口。
只有进程本身就是 Javis.app 时（appbundle 的 embedded 方式）才收得到这个事件。

这个模块不依赖 javis 的其它代码，测试时可以单独载入。
"""
from __future__ import annotations

import logging
from typing import Callable

log = logging.getLogger(__name__)
K_CORE_EVENT_CLASS = int.from_bytes(b"aevt", "big")
K_AE_REOPEN_APPLICATION = int.from_bytes(b"rapp", "big")
_handler = None  # 系统不替我们持有 handler，要自己留着
_handler_cls = None


def _reopen_handler_class():
    global _handler_cls
    if _handler_cls is None:
        import objc
        from Foundation import NSObject

        class JavisReopenHandler(NSObject):
            @objc.typedSelector(b"v@:@@")
            def handleReopen_withReplyEvent_(self, _event, _reply):
                callback = getattr(self, "callback", None)
                if callback is None:
                    return
                try:
                    callback()
                except Exception:  # noqa: BLE001  异常不能传回系统的事件分发
                    log.exception("处理「重新打开」事件失败")

        _handler_cls = JavisReopenHandler
    return _handler_cls


def install_reopen_handler(callback: Callable[[], None]) -> bool:
    """再次打开 App 时调用 callback（在主线程）。

    要在 NSApplication 启动完成之后调用：它启动时会装上自己的默认处理，覆盖掉之前装的。返回是否装上。
    """
    global _handler
    try:
        from Foundation import NSAppleEventManager
    except ImportError:
        return False
    handler = _reopen_handler_class().alloc().init()
    handler.callback = callback
    NSAppleEventManager.sharedAppleEventManager().setEventHandler_andSelector_forEventClass_andEventID_(
        handler, b"handleReopen:withReplyEvent:", K_CORE_EVENT_CLASS, K_AE_REOPEN_APPLICATION)
    _handler = handler
    return True
