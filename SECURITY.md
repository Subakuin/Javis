# 安全策略

Javis 会接触屏幕内容、窗口标题、日历、API Key 和 ChatGPT 登录令牌，安全问题我们会优先处理。

## 报告漏洞

**请不要通过公开的 Issue 或 Pull Request 报告安全漏洞。**

请使用 GitHub 的私密漏洞报告：打开仓库的 **Security** 页，点 **Report a vulnerability**
（或直接打开 <https://github.com/Subakuin/Javis/security/advisories/new>），写明：

- 问题和影响：比如能读到哪些数据、能执行什么操作
- 复现步骤或概念验证
- 受影响的版本或提交
- 修复建议（可选）

报告里请不要附上真实的 API Key、令牌或个人数据。

维护者收到后会尽快确认并评估。修复发布之前请不要公开细节；修复发布后，会在安全公告里致谢报告者（如果你愿意署名）。

## 支持的版本

Javis 还在快速迭代，只为 `main` 分支的最新代码提供安全修复。

## 重点关注

- API Key、ChatGPT 令牌（`~/.javis/auth/`）或钥匙串里的内容被泄露
- 截图、OCR 文字、窗口标题、记忆等本地数据被发送到没有说明的地方
- 绕过工具审批，比如未经确认就执行 shell 命令、AppleScript 或快捷指令
- 网页、文件或屏幕上的内容通过提示词注入，让 Javis 做出越权操作
- 恶意指令绕过安全扫描，被写进记忆或技能

## 不在范围内

- 前提是攻击者已经完全控制了你的 macOS 账户的问题
- 第三方服务（Anthropic、OpenAI、Open-Meteo 等）本身的漏洞，请直接报告给相应的厂商
