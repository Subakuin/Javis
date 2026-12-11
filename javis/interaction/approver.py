"""高风险工具的审批方式：终端问答 / 系统对话框（任意线程可用，语音与菜单栏场景使用）。"""
from __future__ import annotations

import subprocess


def cli_approver(tool: str, summary: str) -> bool:
    try:
        ans = input(f"\n⚠️  Javis 请求执行 {tool}：{summary}\n   允许吗？[y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return False
    return ans in ("y", "yes", "是", "好")


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def dialog_approver(tool: str, summary: str, timeout: int = 60) -> bool:
    script = (f'display dialog "Javis 请求执行 {_esc(tool)}：\n\n{_esc(summary)}" with title "Javis 需要你的确认" '
              f'buttons {{"拒绝", "允许"}} default button "拒绝" cancel button "拒绝" '
              f'with icon caution giving up after {timeout}')
    out = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return "button returned:允许" in out.stdout and "gave up:true" not in out.stdout
