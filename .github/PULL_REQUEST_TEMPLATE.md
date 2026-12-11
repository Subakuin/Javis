## 改了什么

<!-- 这个 PR 做了什么、为什么要改。有关联的 Issue 就写上，例如 Fixes 加 Issue 编号。 -->

## 怎么验证的

<!-- 跑了哪些测试，手动试了哪些场景（macOS 版本、启动方式）。 -->

## 检查清单

- [ ] 本地跑过 `.venv/bin/python -m unittest discover -s tests`，全部通过
- [ ] 改了行为的地方补了测试
- [ ] 改了用法或配置项时，同步更新了 README 和 `config.example.toml`
- [ ] 新增依赖、模型或在线服务时，更新了 `requirements*.txt` 和 `THIRD_PARTY_NOTICES.md`
- [ ] 没有提交 `config.toml`、密钥、令牌或个人数据
- [ ] 涉及隐私的改动（新的观察数据、会发到外部的内容）已经在上面说明
