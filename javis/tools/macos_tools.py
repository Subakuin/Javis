"""Mac 控制类工具。高风险操作（任意 AppleScript / Shell / 非白名单快捷指令）每次都要用户确认。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime

from ..perception import macos
from .base import Tool, ToolContext, ToolResult


def _run(cmd: list[str], timeout: float = 20, input_text: str | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, input=input_text)
    except subprocess.TimeoutExpired:
        return 124, f"超时（{timeout}s）"
    except FileNotFoundError:
        return 127, f"命令不存在：{cmd[0]}"
    return p.returncode, (p.stdout or "") + (("\n" + p.stderr) if p.returncode and p.stderr else "")


def osa(script: str, timeout: float = 20) -> tuple[int, str]:
    return _run(["osascript", "-e", script], timeout)


def _q(s: str) -> str:
    """转义为 AppleScript 字符串字面量。"""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _clip(text: str, n: int = 4000) -> str:
    return text if len(text) <= n else text[:n] + f"\n…（已截断，共 {len(text)} 字符）"


# ---- 系统状态 ------------------------------------------------------------------
def battery() -> tuple[int | None, str]:
    code, out = _run(["pmset", "-g", "batt"], 5)
    m = re.search(r"(\d+)%;\s*([\w ]+)", out or "")
    return (int(m.group(1)), m.group(2).strip()) if m else (None, "无电池信息")


def system_status() -> dict:
    status: dict = {}
    pct, state = battery()
    if pct is not None:
        status["电量"] = f"{pct}%（{state}）"
    status["负载(1/5/15分钟)"] = "/".join(f"{x:.2f}" for x in os.getloadavg())
    _, mp = _run(["memory_pressure", "-Q"], 5)
    if m := re.search(r"free percentage:\s*(\d+)%", mp or ""):
        status["内存空闲"] = f"{m.group(1)}%"
    du = shutil.disk_usage("/")
    status["磁盘可用"] = f"{du.free / 1e9:.0f} GB / {du.total / 1e9:.0f} GB"
    _, bt = _run(["sysctl", "-n", "kern.boottime"], 5)
    if m := re.search(r"sec = (\d+)", bt or ""):
        hours = (time.time() - int(m.group(1))) / 3600
        status["已开机"] = f"{hours / 24:.1f} 天" if hours > 48 else f"{hours:.1f} 小时"
    app, title = macos.frontmost_window()
    if app:
        status["前台应用"] = app
    return status


def build_macos_tools(cfg: dict, notify) -> list[Tool]:
    safe_shortcuts = set(cfg.get("safe_shortcuts", []))
    tools: list[Tool] = []

    def t(name, desc, params, handler, **kw):
        tools.append(Tool(name, desc, {"type": "object", **params}, handler, toolset=kw.pop("toolset", "mac"), **kw))

    def h_open_app(a, ctx):
        code, out = _run(["open", "-a", a["name"]], 15)
        return ToolResult(f"已打开 {a['name']}") if code == 0 else ToolResult.error(out.strip() or "打开失败")
    t("open_app", "打开（或切换到）一个 Mac 应用，如 Safari、微信、Visual Studio Code。",
      {"properties": {"name": {"type": "string"}}, "required": ["name"]}, h_open_app)

    def h_open_url(a, ctx):
        url = a["url"].strip()
        if not re.match(r"^https?://", url):
            return ToolResult.error("只允许打开 http/https 链接")
        code, out = _run(["open", url], 15)
        return ToolResult(f"已在浏览器打开 {url}") if code == 0 else ToolResult.error(out)
    t("open_url", "在默认浏览器中打开网址。",
      {"properties": {"url": {"type": "string"}}, "required": ["url"]}, h_open_url)

    def h_volume(a, ctx):
        if "mute" in a:
            code, out = osa(f"set volume output muted {'true' if a['mute'] else 'false'}")
        else:
            level = max(0, min(100, int(a.get("level", 50))))
            code, out = osa(f"set volume output volume {level}")
        return ToolResult("已调整音量") if code == 0 else ToolResult.error(out)
    t("set_volume", "调节系统音量（level 0-100）或静音（mute=true/false）。",
      {"properties": {"level": {"type": "integer", "minimum": 0, "maximum": 100}, "mute": {"type": "boolean"}}},
      h_volume)

    def h_media(a, ctx):
        app = a.get("app", "Music")
        cmds = {"play": "play", "pause": "pause", "toggle": "playpause", "next": "next track",
                "previous": "previous track"}
        if a["action"] == "now_playing":
            code, out = osa(f'tell application {_q(app)} to get (name of current track) & " — " & (artist of current track)')
        else:
            code, out = osa(f"tell application {_q(app)} to {cmds[a['action']]}")
        return ToolResult(out.strip() or "好的") if code == 0 else ToolResult.error(out or "操作失败")
    t("media_control", "控制音乐播放（Music 或 Spotify）：play / pause / toggle / next / previous / now_playing。",
      {"properties": {"action": {"type": "string", "enum": ["play", "pause", "toggle", "next", "previous", "now_playing"]},
                      "app": {"type": "string", "enum": ["Music", "Spotify"]}}, "required": ["action"]}, h_media)

    def h_status(a, ctx):
        return ToolResult.data(system_status())
    t("system_status", "查看电脑状态：电量、负载、内存、磁盘、开机时长、前台应用。",
      {"properties": {}}, h_status, toolset="info")

    def h_list_shortcuts(a, ctx):
        code, out = _run(["shortcuts", "list"], 20)
        return ToolResult(_clip(out.strip()) or "没有快捷指令") if code == 0 else ToolResult.error(out)
    t("list_shortcuts", "列出用户的快捷指令（Shortcuts）。", {"properties": {}}, h_list_shortcuts)

    def h_run_shortcut(a, ctx):
        cmd = ["shortcuts", "run", a["name"]]
        tmp = None
        if a.get("input"):
            fd, tmp = tempfile.mkstemp(suffix=".txt")
            with os.fdopen(fd, "w") as f:
                f.write(a["input"])
            cmd += ["--input-path", tmp]
        try:
            code, out = _run(cmd, 120)
        finally:
            if tmp:
                os.unlink(tmp)
        return ToolResult(_clip(out.strip()) or "已运行") if code == 0 else ToolResult.error(out or "运行失败")
    t("run_shortcut", "运行一个快捷指令（可传文本 input）。不在白名单里的快捷指令需要用户确认。",
      {"properties": {"name": {"type": "string"}, "input": {"type": "string"}}, "required": ["name"]},
      h_run_shortcut, approval=lambda a: a.get("name") not in safe_shortcuts)

    def h_clipboard(a, ctx):
        code, out = _run(["pbpaste"], 5)
        return ToolResult(_clip(out) or "（剪贴板为空）")
    t("clipboard_read", "读取剪贴板中的文本（仅在用户在场时可用）。", {"properties": {}}, h_clipboard,
      interactive_only=True)

    def h_applescript(a, ctx):
        code, out = osa(a["script"], 30)
        return ToolResult(_clip(out.strip()) or "已执行") if code == 0 else ToolResult.error(_clip(out))
    t("run_applescript", "执行一段 AppleScript（每次都需要用户确认）。先查 macos-automation 技能里的写法。",
      {"properties": {"script": {"type": "string"}}, "required": ["script"]}, h_applescript, approval=True)

    if cfg.get("allow_shell"):
        def h_shell(a, ctx):
            code, out = _run(["/bin/zsh", "-lc", a["command"]], float(a.get("timeout", 60)))
            return ToolResult(f"exit={code}\n{_clip(out)}", is_error=code != 0)
        t("run_shell", "执行 Shell 命令（每次都需要用户确认）。",
          {"properties": {"command": {"type": "string"}, "timeout": {"type": "integer"}}, "required": ["command"]},
          h_shell, approval=True)

    def h_notify(a, ctx):
        notify(a["message"], a.get("title") or "Javis")
        return ToolResult("已发送通知")
    t("notify", "给用户发一条系统通知。", {"properties": {"message": {"type": "string"}, "title": {"type": "string"}},
                                   "required": ["message"]}, h_notify, toolset="info")

    def h_reminder(a, ctx):
        lines = ['tell application "Reminders"', f"set r to make new reminder with properties {{name:{_q(a['title'])}}}"]
        if a.get("due"):
            try:
                d = datetime.strptime(a["due"], "%Y-%m-%d %H:%M")
            except ValueError:
                return ToolResult.error("due 格式应为 YYYY-MM-DD HH:MM")
            lines += ["set d to current date", "set day of d to 1", f"set year of d to {d.year}",
                      f"set month of d to {d.month}", f"set day of d to {d.day}", f"set hours of d to {d.hour}",
                      f"set minutes of d to {d.minute}", "set seconds of d to 0", "set due date of r to d",
                      "set remind me date of r to d"]
        lines.append("end tell")
        code, out = osa("\n".join(lines), 20)
        return ToolResult(f"已添加提醒：{a['title']}") if code == 0 else ToolResult.error(out or "添加失败")
    t("reminders_add", "在「提醒事项」里新建提醒，可设到期时间 due（YYYY-MM-DD HH:MM）。",
      {"properties": {"title": {"type": "string"}, "due": {"type": "string"}}, "required": ["title"]},
      h_reminder, toolset="info")

    return tools
