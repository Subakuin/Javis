# AppleScript 速查

- 深色模式切换：`tell application "System Events" to tell appearance preferences to set dark mode to not dark mode`
- 静音 / 取消：`set volume output muted true` / `set volume output muted false`
- 屏幕亮度没有原生 AppleScript，可用快捷指令实现
- 音乐：`tell application "Music" to playpause` / `next track` / `previous track`
- 当前播放：`tell application "Music" to get {name, artist} of current track`
- 新建提醒：`tell application "Reminders" to make new reminder with properties {name:"标题"}`
- 显示桌面文件：`tell application "Finder" to get name of every item of desktop`
- 移到废纸篓：`tell application "Finder" to delete POSIX file "/path/to/file"`
- 锁屏：`tell application "System Events" to keystroke "q" using {control down, command down}`
- 退出应用：`tell application "Safari" to quit`
