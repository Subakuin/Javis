---
name: macos-automation
description: 在 Mac 上执行操作的方法与 AppleScript 速查：打开应用/网址、音量、音乐播放、深色模式、Finder、提醒事项、快捷指令。需要控制电脑但没有现成工具时使用。
version: 1.0.0
platforms: [macos]
metadata:
  javis:
    tags: [macos, applescript, automation]
---
# macOS 自动化

## When to Use
- 用户让你"打开/关闭/切换/调节"电脑上的东西
- 现成工具（open_app、open_url、set_volume、media_control、run_shortcut）覆盖不了时，才用 `run_applescript`

## Procedure
1. 优先用专用工具，它们不需要用户确认。
2. 必须用 AppleScript 时，先读 `references/applescript.md` 找现成写法，脚本保持最短。
3. `run_applescript` 会弹窗请用户确认：在调用前用一句话说明要做什么。

## Pitfalls
- 首次控制某个应用会触发系统"自动化"权限弹窗，告诉用户去允许。
- 不要用 AppleScript 输入密码或操作钥匙串。
- 删除文件一律移到废纸篓（Finder delete），不要用 rm。

## Verification
- 执行后用 `screen_look` 或应用状态确认效果，再告诉用户已完成。
