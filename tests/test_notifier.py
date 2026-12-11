"""通知：Javis.app 里走系统通知中心（用假的通知中心测试，不会真的弹通知或授权框），终端里退回 osascript。"""
import types
import unittest
from unittest import mock

from javis.interaction import notifier as nt


class FakeError:
    def __init__(self, code):
        self._code = code

    def code(self):
        return self._code

    def domain(self):
        return "UNErrorDomain"

    def localizedDescription(self):
        return f"error {self._code}"


class FakeContent:
    def __init__(self):
        self.title = self.subtitle = self.body = self.sound = None
        self.user_info = None

    @classmethod
    def alloc(cls):
        return cls()

    def init(self):
        return self

    def setTitle_(self, v):
        self.title = v

    def setSubtitle_(self, v):
        self.subtitle = v

    def setBody_(self, v):
        self.body = v

    def setSound_(self, v):
        self.sound = v

    def setUserInfo_(self, v):
        self.user_info = v


class FakeRequest:
    @staticmethod
    def requestWithIdentifier_content_trigger_(ident, content, trigger):
        return types.SimpleNamespace(ident=ident, content=content, trigger=trigger)


class FakeSettings:
    def __init__(self, status):
        self.status = status

    def authorizationStatus(self):
        return self.status


class FakeCenter:
    def __init__(self):
        self.delegate = None
        self.auth_handler = None
        self.options = None
        self.added = []      # [(request, completion)]
        self.status = 1      # denied

    def setDelegate_(self, d):
        self.delegate = d

    def requestAuthorizationWithOptions_completionHandler_(self, options, handler):
        self.options, self.auth_handler = options, handler

    def addNotificationRequest_withCompletionHandler_(self, request, handler):
        self.added.append((request, handler))

    def getNotificationSettingsWithCompletionHandler_(self, handler):
        handler(FakeSettings(self.status))


def fake_un(center):
    return types.SimpleNamespace(
        UNUserNotificationCenter=types.SimpleNamespace(currentNotificationCenter=lambda: center),
        UNMutableNotificationContent=FakeContent, UNNotificationRequest=FakeRequest,
        UNNotificationSound=types.SimpleNamespace(soundNamed_=lambda name: f"sound:{name}"),
        UNAuthorizationOptionAlert=4, UNAuthorizationOptionSound=2,
        UNAuthorizationStatusAuthorized=2, UNAuthorizationStatusProvisional=3,
        UNNotificationPresentationOptionBanner=16, UNNotificationPresentationOptionList=8,
        UNNotificationPresentationOptionSound=2)


class SystemNotificationsTest(unittest.TestCase):
    def setUp(self):
        self.center = FakeCenter()
        self.fallbacks, self.clicks = [], []
        self.system = nt.SystemNotifications(fake_un(self.center), lambda *a: self.fallbacks.append(a),
                                             lambda *a: self.clicks.append(a))
        self.notifier = nt.Notifier({"sound": "Glass"}, system=self.system)
        self.notifier.on_click = lambda title, full: self.clicks.append((title, full))

    def test_asks_permission_once_and_keeps_its_delegate(self):
        self.assertEqual(self.center.options, 4 | 2)  # 横幅 + 声音
        self.assertIs(self.center.delegate, self.system._delegate)  # 系统只弱引用 delegate，自己要留着

    def test_waits_for_the_answer_then_sends(self):
        self.notifier.notify("第一条")
        self.notifier.notify("第二条", title="Javis · 晨间简报", subtitle="主动建议")
        self.assertEqual(self.center.added, [])  # 用户还没回答授权
        self.center.auth_handler(True, None)
        self.assertEqual(self.system.state, "granted")
        first, second = (req.content for req, _ in self.center.added)
        self.assertEqual((first.title, first.body, first.subtitle, first.sound), ("Javis", "第一条", None, "sound:Glass.aiff"))
        self.assertEqual((second.title, second.subtitle), ("Javis · 晨间简报", "主动建议"))
        self.assertIsNone(first.user_info)  # 没被截短，不用存全文
        self.assertTrue(self.center.added[0][0].ident.startswith("javis-"))
        self.notifier.notify("第三条")
        self.assertEqual(len(self.center.added), 3)
        self.assertEqual(self.fallbacks, [])

    def test_long_text_is_shortened_and_click_shows_all_of_it(self):
        self.center.auth_handler(True, None)
        text = "长" * 1000
        self.notifier.notify(text, title="Javis · 定时任务")
        content = self.center.added[0][0].content
        self.assertEqual(len(content.body), nt.SHOWN_CHARS)
        self.assertTrue(content.body.endswith("…"))
        self.assertEqual(content.user_info, {"title": "Javis · 定时任务", "full": text})
        response = types.SimpleNamespace(notification=lambda: types.SimpleNamespace(
            request=lambda: types.SimpleNamespace(content=lambda: types.SimpleNamespace(userInfo=lambda: content.user_info))))
        done = []
        self.center.delegate.userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(
            self.center, response, lambda: done.append(1))
        self.assertEqual(self.clicks, [("Javis · 定时任务", text)])
        self.assertEqual(done, [1])  # 系统的完成回调一定要调用

    def test_click_on_short_notification_does_nothing(self):
        done = []
        click = self.system._delegate.userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_
        response = types.SimpleNamespace(notification=lambda: types.SimpleNamespace(
            request=lambda: types.SimpleNamespace(content=lambda: types.SimpleNamespace(userInfo=lambda: None))))
        click(self.center, response, lambda: done.append(1))
        with self.assertLogs(nt.log, "ERROR"):
            click(self.center, None, lambda: done.append(2))  # 出错也要调用完成回调
        self.assertEqual((self.clicks, done), ([], [1, 2]))

    def test_shows_banner_even_when_javis_is_in_front(self):
        got = []
        self.system._delegate.userNotificationCenter_willPresentNotification_withCompletionHandler_(
            self.center, None, got.append)
        self.assertEqual(got, [16 | 8 | 2])

    def test_user_turned_notifications_off(self):
        self.notifier.notify("等待中")
        self.center.auth_handler(False, None)
        self.assertEqual(self.system.state, "denied")
        self.notifier.notify("又一条")
        self.assertEqual((self.center.added, self.fallbacks), ([], []))  # 照用户的选择办，不改用 osascript
        self.center.status = 2  # 用户在系统设置里重新打开了
        self.notifier.notify("打开以后")
        self.assertEqual(self.system.state, "granted")
        self.assertEqual([req.content.body for req, _ in self.center.added], ["打开以后"])

    def test_system_refuses_falls_back_to_osascript(self):
        self.notifier.notify("等待中")
        with self.assertLogs(nt.log, "WARNING"):
            self.center.auth_handler(False, FakeError(1))
        self.assertEqual(self.system.state, "unavailable")
        self.notifier.notify("之后", title="T", subtitle="S")
        self.assertEqual(self.fallbacks, [("Javis", "", "等待中", "Glass"), ("T", "S", "之后", "Glass")])

    def test_errors_after_sending(self):
        self.center.auth_handler(True, None)
        self.notifier.notify("一")
        self.center.added[0][1](None)  # 成功
        with self.assertLogs(nt.log, "WARNING"):
            self.center.added[0][1](FakeError(9))  # 别的错误：这一条改用 osascript
        self.assertEqual(self.fallbacks, [("Javis", "", "一", "Glass")])
        self.assertEqual(self.system.state, "granted")
        self.center.added[0][1](FakeError(nt.UN_ERROR_NOT_ALLOWED))  # 运行中被用户关掉了
        self.assertEqual(self.system.state, "denied")

    def test_no_sound(self):
        notifier = nt.Notifier({"sound": ""}, system=self.system)
        self.center.auth_handler(True, None)
        notifier.notify("静音")
        self.assertIsNone(self.center.added[0][0].content.sound)


class OsascriptTest(unittest.TestCase):
    def test_outside_the_app_uses_osascript(self):
        n = nt.Notifier({"sound": "Ping"}, system=None)
        with mock.patch.object(nt.subprocess, "run") as run:
            n.notify('说 "你好" \\ 再见', title="Javis", subtitle="主动建议")
        script = run.call_args.args[0][2]
        self.assertEqual(run.call_args.args[0][:2], ["osascript", "-e"])
        self.assertIn('display notification "说 \\"你好\\" \\\\ 再见" with title "Javis"', script)
        self.assertIn('subtitle "主动建议"', script)
        self.assertIn('sound name "Ping"', script)

    def test_only_javis_app_uses_the_notification_center(self):
        # 测试进程的主程序包是 Python，不是 Javis.app：不能用通知中心（否则通知会记在 Python 名下）
        self.assertIsNone(nt.system_notifications(lambda *a: None, lambda *a: None))
        self.assertIsNone(nt.Notifier({}).system)

    def test_shorten(self):
        self.assertEqual(nt.shorten("abc", 5), "abc")
        self.assertEqual(nt.shorten("abcdefgh", 5), "abcd…")


if __name__ == "__main__":
    unittest.main()
