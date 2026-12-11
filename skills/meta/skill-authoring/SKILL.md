---
name: skill-authoring
description: 如何把一次成功的复杂任务沉淀成高质量技能（SKILL.md）。准备调用 skill_manage 创建或修改技能前使用。
version: 1.0.0
metadata:
  javis:
    tags: [meta, skills]
---
# 编写技能

## When to Use
- 完成了需要 5 次以上工具调用的任务
- 踩坑后找到了正确做法
- 用户纠正了你的做法
- 发现了不显而易见、以后还会用到的流程

## Procedure
1. 先 `skills_list` 看是否已有相近技能：有就 `patch` 改进，不要重复创建。
2. frontmatter 必填 `name`（小写-连字符，与目录名一致）和 `description`（写清"做什么 + 什么时候用"）。
3. 正文四段：When to Use / Procedure / Pitfalls / Verification。
4. 记录可泛化的方法，不要写成某一次的流水账（避免具体时间、"这次""刚才"）。
5. 超过一屏的细节（命令清单、模板）放进 `references/` 或 `templates/`，用 `write_file` 写入。

## Pitfalls
- 不要把密钥、密码、个人隐私写进技能。
- 技能是"怎么做"，记忆是"是什么"：用户偏好与事实写进 memory，不要写进技能。

## Verification
- `skill_view(name)` 读回来，确认步骤自洽、可直接照做。
