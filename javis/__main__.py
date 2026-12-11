"""命令行入口：python -m javis <command>"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

from .config import apply_runtime_env, auth_dir, config_path, load_config

HELP_CHAT = """命令：/new 新会话  /memory 查看记忆  /skills 技能列表  /cron 定时任务  /help 帮助  /exit 退出
技能：输入 /技能名 [内容] 直接调用技能（如 /morning-briefing）"""


def _setup_logging(level: str, data_dir: str, quiet: bool = False) -> None:
    d = Path(data_dir).expanduser()
    d.mkdir(parents=True, exist_ok=True)
    handlers: list[logging.Handler] = [logging.FileHandler(d / "javis.log", encoding="utf-8")]
    if not quiet:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", datefmt="%H:%M:%S")


def _ok(flag: bool, good: str, bad: str) -> None:
    print(("✅ " + good) if flag else ("⚠️  " + bad))


def cmd_doctor(cfg: dict) -> int:
    """检查权限、凭证与可选依赖。"""
    import importlib.util
    import shutil
    import tempfile

    from .perception import macos, ocr

    print("== 感知 ==")
    app, title = macos.frontmost_window()
    _ok(bool(app), f"前台窗口：{app} — {title or '(标题为空：需授予「辅助功能」或「屏幕录制」权限)'}",
        "无法读取前台应用：没装 PyObjC 时要用 System Events，到 系统设置 → 隐私与安全性 → 自动化 里允许你的终端")
    print(f"✅ 空闲时长：{macos.idle_seconds():.1f}s")
    p = Path(tempfile.gettempdir()) / "javis_doctor.jpg"
    _ok(macos.capture_screen(p) and p.stat().st_size > 50_000, "截屏正常",
        "截屏失败或画面为空：系统设置 → 隐私与安全性 → 屏幕录制，允许你的终端（从 Javis.app 启动时是 Javis）")
    _ok(ocr.available(), "OCR 可用（Apple Vision）", "OCR 未启用：pip install pyobjc-framework-Vision pyobjc-framework-Quartz")

    print("\n== 模型 ==")
    llm = cfg["llm"]
    print(f"ℹ️  provider={llm['provider']} model={llm.get('model', '-')} effort={llm.get('effort', '默认')}")
    if llm["provider"] == "anthropic":
        _ok(importlib.util.find_spec("anthropic") is not None, "anthropic SDK 已安装", "未安装：pip install anthropic")
        has_key = bool(os.environ.get("ANTHROPIC_API_KEY") or llm.get("api_key"))
        has_profile = (Path.home() / ".config" / "anthropic").exists()
        _ok(has_key or has_profile, "找到 Claude 凭证（API Key 或 ant 登录态）",
            "未找到 Claude 凭证：在「设置 → 模型」里保存 API Key（存进钥匙串），或运行 `ant auth login`")
    elif llm["provider"] == "openai_responses" and llm.get("auth") == "chatgpt":
        from .auth.chatgpt import get_auth

        st = get_auth(auth_dir(cfg)).status()
        print("ℹ️  计费：Using ChatGPT plan（用 ChatGPT 套餐额度，不用 API Key）")
        _ok(bool(st), f"已用 ChatGPT 账号登录：{(st or {}).get('email') or '（无邮箱）'}",
            "还没有用 ChatGPT 账号登录：python -m javis login")
        if st and not st["refreshable"]:
            print("⚠️  登录信息里没有 refresh token：1 小时后需要重新登录")
    elif llm["provider"] in ("openai_responses", "openai_compat"):
        env = llm.get("api_key_env", "OPENAI_API_KEY")
        print(f"ℹ️  接口：{llm.get('base_url', 'https://api.openai.com/v1')}")
        _ok(bool(llm.get("api_key") or os.environ.get(env)), f"找到 API Key（{env}）",
            f"未设置 {env}：在「设置 → 模型」里保存（存进钥匙串），或 export {env}=...")

    print("\n== 语音 ==")
    vcfg = cfg["voice"]
    for mod, hint in [("sounddevice", "麦克风"), ("numpy", "音频处理"), ("webrtcvad", "VAD"),
                      ("openwakeword", "唤醒词 Hey Jarvis"), ("sherpa_onnx", "SenseVoice 识别"), ("edge_tts", "Edge 语音")]:
        _ok(importlib.util.find_spec(mod) is not None, f"{hint}（{mod}）", f"{hint} 未安装：pip install -r requirements-voice.txt")
    if vcfg.get("stt") == "sensevoice":
        from .voice.stt import find_sensevoice
        _ok(bool(find_sensevoice(Path(cfg["general"]["data_dir"]).expanduser() / "models" / "sensevoice")),
            "SenseVoice 模型已下载", "SenseVoice 模型未下载：python -m javis voice-setup")
    if importlib.util.find_spec("sounddevice"):
        import sounddevice as sd
        try:
            dev = sd.query_devices(kind="input")
            print(f"✅ 默认输入设备：{dev['name']}")
        except Exception:  # noqa: BLE001
            print("⚠️  没有可用的麦克风：台式机（如 Mac mini）需外接 USB 麦克风、带麦耳机或 AirPods；语音播报不受影响")
    print(f"ℹ️  唤醒词={vcfg.get('wake_word')} 识别={vcfg.get('stt')} 合成={vcfg.get('tts')}")

    print("\n== 其他 ==")
    _ok(importlib.util.find_spec("rumps") is not None, "菜单栏模式可用（rumps）", "菜单栏未启用：pip install rumps")
    _ok(bool(shutil.which("icalBuddy")), "icalBuddy 可用（日程读取更快）", "可选：brew install ical-buddy（否则用 AppleScript 读日历）")
    _ok(bool(cfg["jarvis"].get("city")), f"天气城市：{cfg['jarvis'].get('city')}", "未设置天气城市：设置 → 通用 → 天气城市")
    from .ui.appbundle import app_status

    app_st = app_status()
    _ok(app_st["installed"], f"已安装 {app_st['path']}" + ("" if app_st.get("current") else "（指向另一个项目目录，建议重新安装）"),
        "可选：python -m javis install-app，装成双击启动的 Javis.app")
    return 0


def cmd_settings(cfg: dict, args) -> int:
    """打开设置窗口。菜单栏里已有 Javis 在运行时，请它打开（这样保存后可以直接重启生效）。"""
    from . import instance

    data_dir = Path(cfg["general"]["data_dir"]).expanduser()
    test_mode = args.selftest or bool(args.snapshot)
    owner = None if test_mode else instance.running(data_dir)
    if owner and owner.get("mode") == "menubar":
        req = instance.send_request(instance.run_dir(data_dir), "settings", args.page or "")
        if instance.wait_taken(req, 3):
            print("已在正在运行的 Javis 里打开设置窗口")
            return 0
        req.unlink(missing_ok=True)
    try:
        from .ui.settings_api import SettingsAPI
        from .ui.settings_window import run_standalone
    except ImportError as e:
        print(f"设置窗口缺少依赖（{e}）：.venv/bin/pip install -r requirements.txt")
        return 1
    return run_standalone(SettingsAPI(config_path(args.config)), page=args.page, selftest=test_mode,
                          snapshot=Path(args.snapshot).expanduser() if args.snapshot else None, dark=args.dark)


def cmd_install_app(cfg: dict, args) -> int:
    from .ui import appbundle

    if args.remove:
        if appbundle.remove_app():
            print(f"✅ 已把 {appbundle.APP_PATH} 移到废纸篓，并取消开机启动")
        else:
            print(f"没有找到 {appbundle.APP_PATH}")
        return 0
    cfg_file = config_path(args.config)
    info = appbundle.build_app(data_dir=Path(cfg["general"]["data_dir"]).expanduser(),
                               config=None if cfg_file == config_path() else cfg_file)
    print(f"✅ 已安装：{info['path']}")
    if info["launcher"] == "compiled":
        print("⚠️  这个 Python 没有共享库（Python.framework 或 libpython），Javis.app 只能以子进程方式运行：\n"
              "    通知会显示为「脚本编辑器」，Javis 运行时再次打开 App 也不会弹出设置窗口（用菜单栏 🤖 →「设置…」）。\n"
              "    用 python.org 或 Homebrew 的 Python 重建 .venv 可以解决。")
    elif info["launcher"] == "script":
        print("⚠️  没有找到 C 编译器（xcode-select --install），改用脚本启动：通知和 macOS 权限会记在 Python 名下")
    if not info["icon"]:
        print("⚠️  图标没有生成（不影响使用）")
    print("打开方式：Spotlight（⌘ 空格）搜索 Javis，或运行 open ~/Applications/Javis.app。它只在菜单栏显示，\n"
          "模型、开机启动和权限都在菜单栏 →「设置…」里；Javis 运行时再打开 App 也会弹出设置窗口。\n"
          "首次启动时 macOS 会询问是否允许 Javis 发送通知，用到屏幕录制、辅助功能等权限时也会为 Javis 重新询问。")
    from . import instance

    if instance.running(cfg["general"]["data_dir"]):
        print("⚠️  Javis 正在运行旧版本：在菜单栏 🤖 →「退出 Javis」，再打开 Javis.app，才会用上新安装的版本。")
    return 0


def cmd_voice_setup(cfg: dict) -> int:
    from .voice.stt import download_sensevoice, find_sensevoice
    from .voice.wakeword import ensure_oww_model

    data_dir = Path(cfg["general"]["data_dir"]).expanduser()
    vcfg = cfg["voice"]
    if vcfg.get("wake_word") == "openwakeword":
        print("下载唤醒词模型（约 9MB，来自 openWakeWord 的 GitHub Release）…")
        ensure_oww_model(vcfg.get("wake_model", "hey_jarvis"))
        print("✅ 唤醒词模型就绪")
    if vcfg.get("stt") == "sensevoice":
        target = data_dir / "models" / "sensevoice"
        if find_sensevoice(target):
            print("✅ SenseVoice 模型已存在")
        else:
            download_sensevoice(target)
            print("✅ SenseVoice 模型就绪" if find_sensevoice(target) else "❌ 解压后未找到模型文件")
    print("完成。首次使用麦克风时，系统会请求麦克风权限。")
    return 0


def cmd_login(cfg: dict, args) -> int:
    """用 ChatGPT 账号登录：在浏览器里授权，GPT-6.2 Sol 等模型走 ChatGPT 套餐额度。"""
    import webbrowser

    from .auth.chatgpt import WELCOME_BODY, WELCOME_TITLE, AuthError, get_auth

    auth = get_auth(auth_dir(cfg))
    if not args.status:
        try:
            creds = auth.login(open_browser=(lambda _url: None) if args.no_browser else webbrowser.open,
                               switch_account=args.switch)
        except AuthError as e:
            print(f"❌ 登录失败：{e}")
            return 1
        except KeyboardInterrupt:
            print("\n已取消登录")
            return 130
        print(f"\n✅ 已用 ChatGPT 账号登录：{creds.get('email') or creds['subject']}")
        if auth.first_welcome():
            print(f"\n—— {WELCOME_TITLE} ——\n{WELCOME_BODY}\n（Got it）")
        llm = cfg["llm"]
        if not (llm.get("provider") == "openai_responses" and llm.get("auth") == "chatgpt"):
            print('\n还差一步：把 config.toml 的 [llm] 改成下面这样，Javis 才会用 ChatGPT 套餐：\n'
                  '  provider = "openai_responses"\n  auth = "chatgpt"\n  model = "gpt-6.2-sol"')
    st = auth.status()
    if not st:
        print("还没有用 ChatGPT 账号登录：python -m javis login")
        return 1
    if args.status:
        print(f"已用 ChatGPT 账号登录：{st['email'] or '（无邮箱）'}")
    try:
        models = auth.list_models()
    except AuthError as e:
        print(f"⚠️  没能取到可用模型列表：{e}")
        return 0 if not args.status else 1
    if models:
        print("\n这个账号能用的模型（填到 config.toml 的 model）：")
        for m in models:
            print(f"  - {m['slug']}" + (f"（{m['name']}）" if m["name"] != m["slug"] else ""))
    return 0


def cmd_logout(cfg: dict) -> int:
    from .auth.chatgpt import get_auth

    ok, msg = get_auth(auth_dir(cfg)).logout()
    print(("✅ " if ok else "⚠️  ") + msg)
    return 0 if ok else 1


def _print_tool(name: str, args: dict) -> None:
    brief = json.dumps(args, ensure_ascii=False)
    print(f"  🔧 {name} {brief[:120]}{'…' if len(brief) > 120 else ''}")


def cmd_chat(javis) -> int:
    from .interaction.approver import cli_approver

    print(f"和 {javis.cfg['agent'].get('persona_name', 'Javis')} 对话（/help 查看命令，/exit 退出）")
    if getattr(javis.llm, "chatgpt", None) is not None:
        from .auth.chatgpt import USAGE_URL

        print(f"模型：{javis.llm.model} · Using ChatGPT plan（Manage usage：{USAGE_URL}）")
        if not javis.chatgpt.status():
            print("⚠️  还没有用 ChatGPT 账号登录：先运行 python -m javis login")
    while True:
        try:
            text = input("你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text in ("/exit", "/quit", "exit", "quit"):
            break
        if text == "/help":
            print(HELP_CHAT)
        elif text == "/new":
            javis.assistant.reset("cli")
            print("（已开始新会话：记忆与技能的最新状态会进入提示词）")
        elif text == "/memory":
            print(javis.memory.snapshot())
        elif text == "/skills":
            print(javis.skills.index_text())
        elif text == "/cron":
            print("\n".join(javis.cron.describe(j) for j in javis.cron.list()) or "暂无定时任务")
        else:
            reply = javis.assistant.chat(text, channel="cli", approver=cli_approver, on_tool=_print_tool)
            print(f"Javis > {reply}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="javis", description="Javis —— 主动式桌面 Agent")
    ap.add_argument("-c", "--config", help="配置文件路径（默认项目根目录 config.toml）")
    sub = ap.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="启动（默认菜单栏模式，没装 rumps 则终端模式）")
    r.add_argument("--headless", action="store_true", help="强制终端模式")
    sub.add_parser("chat", help="在终端里和 Javis 对话（带工具、记忆、技能）")
    v = sub.add_parser("voice", help="语音对话（唤醒词 + 识别 + 播报）")
    v.add_argument("--once", action="store_true", help="不等唤醒词，直接说一句")
    sub.add_parser("voice-setup", help="下载语音模型（唤醒词约 9MB，SenseVoice 约 166MB）")
    sub.add_parser("briefing", help="立即生成晨间简报")
    sub.add_parser("summary", help="生成今日总结（并据此更新用户画像）")
    sub.add_parser("status", help="查看最近活动与建议")
    sub.add_parser("doctor", help="检查权限、凭证与依赖")
    lg = sub.add_parser("login", help="用 ChatGPT 账号登录（GPT-6.2 Sol 走 ChatGPT 套餐额度）")
    lg.add_argument("--switch", action="store_true", help="换一个 ChatGPT 账号")
    lg.add_argument("--no-browser", action="store_true", help="不自动打开浏览器，只打印授权链接")
    lg.add_argument("--status", action="store_true", help="查看登录状态和这个账号能用的模型")
    sub.add_parser("logout", help="退出 ChatGPT 登录并撤销授权")
    st = sub.add_parser("settings", help="打开设置窗口（模型、主动建议、语音、权限、Javis.app…）")
    st.add_argument("--page", help="直接打开某一页：general / model / proactive / perception / voice / memory / "
                                   "permissions / about")
    st.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)  # 开发用：隐藏窗口里加载页面并自检
    st.add_argument("--snapshot", metavar="PNG", help=argparse.SUPPRESS)  # 开发用：把页面渲染成图片
    st.add_argument("--dark", action="store_true", help=argparse.SUPPRESS)  # 开发用：深色外观
    ia = sub.add_parser("install-app", help="安装 ~/Applications/Javis.app（双击启动，可设为开机启动）")
    ia.add_argument("--remove", action="store_true", help="移到废纸篓，并取消开机启动")
    sk = sub.add_parser("skills", help="技能库：list / show NAME / sync")
    sk.add_argument("action", nargs="?", default="list", choices=["list", "show", "sync"])
    sk.add_argument("name", nargs="?")
    sub.add_parser("memory", help="查看长期记忆（MEMORY.md / USER.md）")
    cr = sub.add_parser("cron", help="定时任务：list / run ID / remove ID")
    cr.add_argument("action", nargs="?", default="list", choices=["list", "run", "remove"])
    cr.add_argument("job", nargs="?")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    apply_runtime_env(cfg)  # 代理 + 钥匙串里的 API Key（从 Javis.app 启动时没有终端的环境变量）
    if args.cmd == "doctor":
        return cmd_doctor(cfg)
    if args.cmd == "voice-setup":
        return cmd_voice_setup(cfg)
    if args.cmd == "login":
        return cmd_login(cfg, args)
    if args.cmd == "logout":
        return cmd_logout(cfg)
    if args.cmd == "install-app":
        return cmd_install_app(cfg, args)
    in_app = os.environ.get("JAVIS_APP") == "1"  # 由 Javis.app 启动：输出已重定向到 app.log，日志只写 javis.log
    _setup_logging(cfg["general"]["log_level"], cfg["general"]["data_dir"], quiet=args.cmd in ("chat",) or in_app)
    if args.cmd == "settings":
        return cmd_settings(cfg, args)

    cmd = args.cmd or "run"
    lock = None
    if cmd == "run":
        from . import instance

        lock = instance.InstanceLock(cfg["general"]["data_dir"])
        if not lock.acquire("starting"):
            owner = lock.owner()
            if in_app and owner.get("mode") == "menubar":  # 又双击了 Javis.app：请正在运行的那个打开设置
                instance.send_request(lock.dir, "settings")
                return 0
            print(f"Javis 已经在运行（PID {owner.get('pid') or '?'}）：先在菜单栏里退出它，或直接用它")
            return 1

    from .app import Javis

    javis = Javis(cfg)

    if cmd == "run":
        if not args.headless:
            try:
                from .interaction.menubar import run_menubar
            except ImportError:
                logging.info("未安装 rumps，以终端模式运行（Ctrl+C 退出）")
            else:
                lock.update("menubar")
                run_menubar(javis, config_path(args.config))
                return 0
        lock.update("headless")
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: javis.stop())
        javis.run_forever()
        return 0

    if cmd == "chat":
        return cmd_chat(javis)

    if cmd == "voice":
        voice = javis.ensure_voice()
        try:
            voice.preflight()
        except RuntimeError as e:
            print(f"语音不可用：{e}")
            return 1
        if args.once:
            voice._one_shot()
            return 0
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: voice.stop())
        print("语音模式（Ctrl+C 退出）")
        voice.run_forever()
        return 0

    if cmd == "briefing":
        print(javis.briefing(deliver=False))
        return 0

    if cmd == "summary":
        print(javis.daily_summary())
        time.sleep(0.5)
        return 0

    if cmd == "skills":
        if args.action == "sync":
            print("已同步：" + ("、".join(javis.skills.sync_bundled()) or "无变化"))
        elif args.action == "show" and args.name:
            print(javis.skills.view(args.name))
        else:
            print(javis.skills.index_text())
        return 0

    if cmd == "memory":
        print(javis.memory.snapshot())
        print(f"\n文件位置：{javis.memory.root}")
        return 0

    if cmd == "cron":
        if args.action == "list" or not args.job:
            print("\n".join(javis.cron.describe(j) for j in javis.cron.list()) or "暂无定时任务")
        elif args.action == "run":
            print(javis.cron.run_now(args.job, wait=True))
        elif args.action == "remove":
            print("已删除：" + javis.cron.remove(args.job)["name"])
        return 0

    if cmd == "status":
        from .memory.digest import activity_digest, app_usage, start_of_today

        print("== 最近 1 小时活动 ==")
        print(activity_digest(javis.store, 3600, 20))
        print("\n== 今日应用时长 Top 5 ==")
        start = start_of_today()
        for app, d in app_usage(javis.store, time.time() - start)[:5]:
            print(f"- {app}: {d / 60:.0f} 分钟")
        print("\n== 今日主动建议 ==")
        for s in javis.store.delivered_since(start):
            fb = {1: "👍", -1: "👎"}.get(s["feedback"], "")
            print(f"- {time.strftime('%H:%M', time.localtime(s['ts']))} [{s['trigger']}] {s['message']} {fb}")
        print("\n== 定时任务 ==")
        print("\n".join(javis.cron.describe(j) for j in javis.cron.list()) or "暂无")
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
