"""感知层：前台窗口、空闲时长、截屏都直接调系统接口（这里用假的系统接口测试），出错时退回命令行。"""
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from javis.perception import macos, ocr
from javis.perception.snapshot import Sensor


class FakeURL:
    def __init__(self, name):
        self.name = name

    def lastPathComponent(self):
        return self.name


class FakeApp:
    def __init__(self, exe="企业微信", localized="WeCom", pid=42):
        self.exe, self.localized, self.pid = exe, localized, pid

    def executableURL(self):
        return FakeURL(self.exe) if self.exe else None

    def localizedName(self):
        return self.localized

    def processIdentifier(self):
        return self.pid


def workspace(app):
    ws = types.SimpleNamespace(frontmostApplication=lambda: app)
    return types.SimpleNamespace(sharedWorkspace=lambda: ws)


class FakeAX:
    kAXFocusedWindowAttribute = "AXFocusedWindow"
    kAXTitleAttribute = "AXTitle"

    def __init__(self, trusted=True, title="周报.docx"):
        self.trusted, self.title = trusted, title
        self.trust_checks = 0
        self.timeouts = []

    def AXIsProcessTrusted(self):
        self.trust_checks += 1
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return ("app", pid)

    def AXUIElementSetMessagingTimeout(self, element, seconds):
        self.timeouts.append(seconds)

    def AXUIElementCopyAttributeValue(self, element, attribute, _out):
        if attribute == self.kAXFocusedWindowAttribute:
            return (0, "window") if self.title is not None else (-25212, None)
        return 0, self.title


def fake_quartz(**extra):
    return types.SimpleNamespace(
        kCGWindowListOptionOnScreenOnly=1, kCGWindowListExcludeDesktopElements=16, kCGNullWindowID=0,
        kCGEventSourceStateHIDSystemState=1, kCGAnyInputEventType=0xFFFFFFFF, **extra)


class Base(unittest.TestCase):
    def setUp(self):
        macos._warned.clear()
        macos._ax_state.update(trusted=False, checked=float("-inf"))
        macos._screen_asked = False
        self.addCleanup(macos._warned.clear)
        self.addCleanup(macos._ax_state.update, trusted=False, checked=float("-inf"))


@unittest.skipUnless(macos._NATIVE, "需要 PyObjC")
class FrontWindowTest(Base):
    def test_app_name_is_the_executable_name_and_title_comes_from_accessibility(self):
        ax = FakeAX(trusted=True)
        listing = mock.Mock(return_value=[])
        with mock.patch.object(macos, "NSWorkspace", workspace(FakeApp())), mock.patch.object(macos, "_AX", ax), \
                mock.patch.object(macos, "Quartz", fake_quartz(CGWindowListCopyWindowInfo=listing)):
            self.assertEqual(macos.frontmost_window(), ("企业微信", "周报.docx"))  # 和以前 System Events 给的名字一样
        self.assertEqual(ax.timeouts, [0.5])  # 前台应用卡住时不会一直等
        listing.assert_not_called()

    def test_title_from_window_list_without_accessibility(self):
        windows = [
            {"kCGWindowOwnerPID": 7, "kCGWindowLayer": 0, "kCGWindowName": "别的应用"},
            {"kCGWindowOwnerPID": 42, "kCGWindowLayer": 3, "kCGWindowName": "浮动面板"},
            {"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0, "kCGWindowName": " 收件箱 "},
            {"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0, "kCGWindowName": "后面的窗口"},
        ]
        q = fake_quartz(CGWindowListCopyWindowInfo=lambda opts, wid: windows)
        with mock.patch.object(macos, "NSWorkspace", workspace(FakeApp())), \
                mock.patch.object(macos, "_AX", FakeAX(trusted=False)), mock.patch.object(macos, "Quartz", q):
            self.assertEqual(macos.frontmost_window(), ("企业微信", "收件箱"))
        # 没有屏幕录制权限时窗口列表里没有标题
        q = fake_quartz(CGWindowListCopyWindowInfo=lambda opts, wid: [{"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0}])
        with mock.patch.object(macos, "NSWorkspace", workspace(FakeApp())), \
                mock.patch.object(macos, "_AX", None), mock.patch.object(macos, "Quartz", q):
            self.assertEqual(macos.frontmost_window(), ("企业微信", ""))

    def test_accessibility_without_title_falls_back_to_window_list(self):
        q = fake_quartz(CGWindowListCopyWindowInfo=lambda o, w: [{"kCGWindowOwnerPID": 42, "kCGWindowLayer": 0,
                                                                   "kCGWindowName": "从列表读"}])
        with mock.patch.object(macos, "NSWorkspace", workspace(FakeApp())), \
                mock.patch.object(macos, "_AX", FakeAX(trusted=True, title=None)), mock.patch.object(macos, "Quartz", q):
            self.assertEqual(macos.frontmost_window(), ("企业微信", "从列表读"))

    def test_localized_name_when_there_is_no_executable_and_no_front_app(self):
        q = fake_quartz(CGWindowListCopyWindowInfo=lambda o, w: [])
        with mock.patch.object(macos, "NSWorkspace", workspace(FakeApp(exe=None))), \
                mock.patch.object(macos, "_AX", None), mock.patch.object(macos, "Quartz", q):
            self.assertEqual(macos.frontmost_window(), ("WeCom", ""))
        with mock.patch.object(macos, "NSWorkspace", workspace(None)):
            self.assertEqual(macos.frontmost_window(), ("", ""))

    def test_accessibility_permission_is_rechecked_every_30_seconds(self):
        ax = FakeAX(trusted=False)
        with mock.patch.object(macos, "_AX", ax), mock.patch.object(macos.time, "monotonic", side_effect=[100, 110, 131]):
            self.assertFalse(macos._ax_trusted())
            ax.trusted = True  # 用户刚在系统设置里打开
            self.assertFalse(macos._ax_trusted())  # 10 秒内用缓存
            self.assertTrue(macos._ax_trusted())
        self.assertEqual(ax.trust_checks, 2)

    def test_system_api_errors_fall_back_to_osascript(self):
        broken = types.SimpleNamespace(sharedWorkspace=mock.Mock(side_effect=RuntimeError("boom")))
        with mock.patch.object(macos, "NSWorkspace", broken), \
                mock.patch.object(macos, "_run", return_value="Safari\n首页\n") as run, \
                self.assertLogs(macos.log, "WARNING"):
            self.assertEqual(macos.frontmost_window(), ("Safari", "首页"))
        self.assertEqual(run.call_args.args[0][0], "osascript")

    def test_without_pyobjc_uses_osascript(self):
        with mock.patch.object(macos, "_NATIVE", False), mock.patch.object(macos, "_run", return_value="Finder\n\n"):
            self.assertEqual(macos.frontmost_window(), ("Finder", ""))


class IdleTest(Base):
    @unittest.skipUnless(macos._NATIVE, "需要 PyObjC")
    def test_idle_from_the_system_and_fallback(self):
        got = []
        q = fake_quartz(CGEventSourceSecondsSinceLastEventType=lambda state, kind: got.append((state, kind)) or 12.5)
        with mock.patch.object(macos, "Quartz", q):
            self.assertEqual(macos.idle_seconds(), 12.5)
        self.assertEqual(got, [(1, 0xFFFFFFFF)])  # 硬件输入、任何类型的事件（和 ioreg 的 HIDIdleTime 一致）
        q = fake_quartz(CGEventSourceSecondsSinceLastEventType=mock.Mock(side_effect=ValueError))
        with mock.patch.object(macos, "Quartz", q), self.assertLogs(macos.log, "WARNING"), \
                mock.patch.object(macos, "_run", return_value='| "HIDIdleTime" = 3000000000\n'):
            self.assertEqual(macos.idle_seconds(), 3.0)

    def test_ioreg_without_output(self):
        with mock.patch.object(macos, "_NATIVE", False), mock.patch.object(macos, "_run", return_value=None):
            self.assertEqual(macos.idle_seconds(), 0.0)


class ScreenshotTest(Base):
    def setUp(self):
        super().setUp()
        self.dir = Path(tempfile.mkdtemp())
        self.path = self.dir / "day" / "1.jpg"

    def permission(self, allowed):
        self.requests = []
        return fake_quartz(CGPreflightScreenCaptureAccess=lambda: allowed,
                           CGRequestScreenCaptureAccess=lambda: self.requests.append(1))

    @unittest.skipUnless(macos._NATIVE, "需要 PyObjC")
    def test_without_permission_asks_once_and_skips(self):
        cli = mock.Mock(return_value=True)
        with mock.patch.object(macos, "Quartz", self.permission(False)), mock.patch.object(macos, "_capture_cli", cli):
            self.assertEqual(macos.screenshot(self.path), (False, None))
            self.assertEqual(macos.screenshot(self.path), (False, None))
        self.assertEqual(self.requests, [1])  # 只请系统问一次
        cli.assert_not_called()  # 截出来只有桌面背景，就不截了
        self.assertTrue(self.path.parent.is_dir())

    @unittest.skipUnless(macos._NATIVE, "需要 PyObjC")
    def test_in_memory_capture(self):
        sck = types.SimpleNamespace(SCScreenshotManager=object())
        with mock.patch.object(macos, "Quartz", self.permission(True)), mock.patch.object(macos, "_SCK", sck), \
                mock.patch.object(macos, "_sck_capture", return_value="IMAGE") as capture, \
                mock.patch.object(macos, "_write_jpeg", return_value=True) as write, \
                mock.patch.object(macos, "_capture_cli") as cli:
            self.assertEqual(macos.screenshot(self.path, 960), (True, "IMAGE"))
            self.assertTrue(macos.capture_screen(self.path))
        self.assertEqual(capture.call_args_list, [mock.call(960), mock.call(1280)])  # 截成要的宽度
        self.assertEqual(write.call_args.args, ("IMAGE", self.path))
        cli.assert_not_called()

    @unittest.skipUnless(macos._NATIVE, "需要 PyObjC")
    def test_falls_back_to_screencapture(self):
        sck = types.SimpleNamespace(SCScreenshotManager=object())
        q = self.permission(True)
        for capture in (mock.Mock(return_value=None), mock.Mock(side_effect=RuntimeError("boom"))):
            with mock.patch.object(macos, "Quartz", q), mock.patch.object(macos, "_SCK", sck), \
                    mock.patch.object(macos, "_sck_capture", capture), \
                    mock.patch.object(macos, "_capture_cli", return_value=True) as cli, \
                    self.assertLogs(macos.log, "WARNING") if capture.side_effect else _quiet():
                self.assertEqual(macos.screenshot(self.path), (True, None))
            cli.assert_called_once_with(self.path, 1280)
        with mock.patch.object(macos, "Quartz", q), mock.patch.object(macos, "_SCK", None), \
                mock.patch.object(macos, "_capture_cli", return_value=False) as cli:  # macOS 13：没有 ScreenCaptureKit
            self.assertEqual(macos.screenshot(self.path), (False, None))
            cli.assert_called_once()

    def test_without_pyobjc_uses_screencapture_and_sips(self):
        calls = []

        def run(cmd, timeout=3.0):
            calls.append(cmd[0])
            if cmd[0] == "screencapture":
                Path(cmd[-1]).write_bytes(b"jpg")
            return ""

        with mock.patch.object(macos, "_NATIVE", False), mock.patch.object(macos, "_run", side_effect=run):
            self.assertEqual(macos.screenshot(self.path), (True, None))
        self.assertEqual(calls, ["screencapture", "sips"])


class _quiet:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class SensorTest(Base):
    def sensor(self, **cfg):
        return Sensor({"screenshot": True, "ocr": True, "app_blacklist": ["1Password"], **cfg}, Path(tempfile.mkdtemp()))

    def test_ocr_reads_the_image_in_memory(self):
        s = self.sensor()
        with mock.patch.object(macos, "frontmost_window", return_value=("Safari", "首页")), \
                mock.patch.object(macos, "idle_seconds", return_value=1.0), \
                mock.patch.object(macos, "screenshot", return_value=(True, "IMAGE")) as shot, \
                mock.patch.object(ocr, "available", return_value=True), \
                mock.patch.object(ocr, "recognize_image", return_value="屏幕文字") as from_memory, \
                mock.patch.object(ocr, "recognize_text") as from_file:
            snap = s.sample()
        self.assertEqual((snap.app, snap.title, snap.screen_text), ("Safari", "首页", "屏幕文字"))
        self.assertEqual(snap.screenshot, str(shot.call_args.args[0]))
        from_memory.assert_called_once_with("IMAGE")
        from_file.assert_not_called()

    def test_ocr_reads_the_file_after_command_line_capture(self):
        s = self.sensor()
        with mock.patch.object(macos, "frontmost_window", return_value=("Safari", "首页")), \
                mock.patch.object(macos, "idle_seconds", return_value=1.0), \
                mock.patch.object(macos, "screenshot", return_value=(True, None)), \
                mock.patch.object(ocr, "available", return_value=True), \
                mock.patch.object(ocr, "recognize_text", return_value="文件里的字") as from_file:
            self.assertEqual(s.sample().screen_text, "文件里的字")
        from_file.assert_called_once()

    def test_blacklisted_app_is_not_captured(self):
        s = self.sensor()
        with mock.patch.object(macos, "frontmost_window", return_value=("1Password", "密码库")), \
                mock.patch.object(macos, "idle_seconds", return_value=1.0), \
                mock.patch.object(macos, "screenshot") as shot:
            snap = s.sample()
        self.assertEqual((snap.title, snap.blocked), ("", True))
        shot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
