# 参与贡献

感谢你愿意改进 Javis！提 Issue、修正文档、修 Bug、做新功能都欢迎。

## 准备开发环境

需要 macOS（Javis 用到 macOS 的窗口、截屏、OCR、钥匙串和通知）和 Python 3.11 以上（CI 在 3.11 和 3.14 上测试）。

```bash
git clone https://github.com/<你的用户名>/Javis.git   # 先在 GitHub 上 Fork
cd Javis
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install -r requirements-voice.txt     # 只在改语音相关代码时需要
```

- 第一次运行会从 `config.example.toml` 生成你自己的 `config.toml`。开发时可以把其中 `[llm]` 的 `provider` 改成 `"mock"`，不需要任何凭证就能跑通主动建议、对话和定时任务的流程。
- 不要提交 `config.toml`、`config.toml.bak`，它们已经在 `.gitignore` 里；用 `git add -f` 时请格外留意。
- 也不要把 `~/.javis/` 里的数据（记忆、截图、数据库、登录凭证）放进仓库或贴到 Issue 里。

## 运行测试

```bash
.venv/bin/python -m unittest discover -s tests
```

- 测试不发真实的网络请求、不录音、不打开窗口，也不会读写你的钥匙串、`~/Applications` 或你的 `config.toml`。
- 没装语音依赖时，语音相关的测试会自动跳过。
- 终端里设置了 `ANTHROPIC_API_KEY` 之类的变量时，可以这样排除干扰：
  `env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN .venv/bin/python -m unittest discover -s tests`
- 每次推送和 Pull Request 都会在 GitHub Actions 上（macOS，Python 3.11 和 3.14）跑同样的测试。

## 动手之前

- 大的改动（新功能、调整架构、增加依赖）请先开 Issue 讨论，免得做了白做。
- 一个 Pull Request 只做一件事。改了行为就补测试；改了用法或配置项，就同步更新 README 和 `config.example.toml`。
- 增加第三方依赖、模型或在线服务时，同时更新 `requirements*.txt` 和 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)，写明许可证。
  模型的许可证可能和代码不同，比如 openWakeWord 的预训练模型不允许商用。
- 涉及隐私的改动（新的观察数据、会发到外部的内容）请在 PR 里说明，并更新 README 的「隐私」一节。

## 代码约定

- 跟随现有代码的风格：优先用标准库，可选依赖在用到时再导入；注释和面向用户的文字用中文。
- 不要在日志、错误信息或 URL 里输出密钥、令牌和个人信息。
- 会执行操作的新工具（运行命令、控制应用、发送内容）默认需要用户确认。

## 提交 Pull Request

1. Fork 本仓库，新建分支，例如 `fix/notification-sound`。
2. 在本地跑通测试。
3. 提交信息写清楚改了什么、为什么改。
4. 打开 Pull Request，按模板填写。CI 通过、维护者审阅后合并。

## 报告安全问题

请不要公开提 Issue，按 [SECURITY.md](SECURITY.md) 私下报告。

## 许可证

提交贡献即表示你同意你的代码按本项目的 [MIT 许可证](LICENSE) 发布。
