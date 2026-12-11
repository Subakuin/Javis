---
name: focus-session
description: 帮用户开始一段专注时间（番茄钟）：确认任务与时长、设定结束提醒、期间少打扰、结束后简短复盘。用户说"我要专注/开个番茄钟/45分钟别打扰我"时使用。
version: 1.0.0
metadata:
  javis:
    tags: [focus, pomodoro, schedule]
requires_tools: [cronjob]
---
# 专注时段

## When to Use
- 用户要求开始专注、番茄钟、"X 分钟内别打扰我"

## Procedure
1. 确认两件事（用户已说明就不要再问）：要做的任务、时长（默认 25 分钟）。
2. 用 `cronjob` 创建一次性提醒：`schedule` 用 "in 25m"，`deliver` 用 "both"，
   prompt 写"专注时段结束，问问用户 <任务> 进展如何，并建议休息 5 分钟"。
3. 告诉用户提醒已设好；如果用户希望开启系统专注模式，可以用 `run_shortcut`（需用户确认）。
4. 用 `memory` 记录用户偏好的专注时长（如果和之前不同）。

## Pitfalls
- 不要在专注期间主动打扰；主动建议的冷却由 Javis 自动处理。
- 一次性任务创建后不需要再删除，执行后会自动停用。

## Verification
- `cronjob(action="list")` 能看到这条提醒，且下次运行时间正确。
