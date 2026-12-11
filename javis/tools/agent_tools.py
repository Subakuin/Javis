"""Agent 自我管理工具（Hermes 式）：memory / session_search / skills_list / skill_view / skill_manage / cronjob。"""
from __future__ import annotations

from ..memory.curated import CuratedMemory
from ..memory.store import Store
from ..scheduler import CronManager
from ..skills import SkillLibrary
from .base import Tool, ToolContext, ToolResult

_OP = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["add", "patch", "remove"]},
        "content": {"type": "string", "description": "add 的新条目；patch 时替换 old_text 的新文本"},
        "old_text": {"type": "string", "description": "patch/remove 用来定位条目的唯一片段"},
    },
    "required": ["action"],
}


def memory_tool(mem: CuratedMemory) -> Tool:
    def handler(args: dict, ctx: ToolContext) -> ToolResult:
        ops = args.get("operations")
        if not ops:
            if not args.get("action"):
                return ToolResult.error("需要 action，或 operations 数组")
            ops = [{k: args[k] for k in ("action", "content", "old_text") if k in args}]
        result = mem.apply(args.get("target", ""), ops)
        return ToolResult.data(result, is_error=not result.get("success"))

    return Tool(
        name="memory",
        description=(
            "管理跨会话的长期记忆。target=memory：你自己的笔记（环境事实、约定、学到的经验）；"
            "target=user：用户画像（偏好、习惯、沟通风格、在推进的项目）。"
            "动作：add 新增条目；patch 用 old_text 定位唯一片段并替换为 content；remove 删除 old_text 所在条目。"
            "多个改动用 operations 一次提交（同一 target）。容量有上限：满了要在同一批里先删减/合并再添加，"
            "超过 80% 时主动合并。只记长期有用的信息，不记一次性任务细节；用户纠正你时要记下来。"
            "写入立即保存，下个会话进入提示词。"),
        parameters={
            "type": "object",
            "properties": {
                "target": {"type": "string", "enum": ["memory", "user"]},
                "action": {"type": "string", "enum": ["add", "patch", "remove"]},
                "content": {"type": "string"},
                "old_text": {"type": "string"},
                "operations": {"type": "array", "items": _OP, "description": "批量操作（同一 target）"},
            },
            "required": ["target"],
        },
        handler=handler,
    )


def session_search_tool(store: Store) -> Tool:
    def handler(args: dict, ctx: ToolContext) -> ToolResult:
        if sid := args.get("session_id"):
            rows = store.scroll_session(sid, args.get("around_id"))
            return ToolResult.data({"session_id": sid, "messages": rows}) if rows else ToolResult.error("该会话没有消息")
        query = (args.get("query") or "").strip()
        if not query:
            return ToolResult.error("需要 query 或 session_id")
        hits = store.search_messages(query, int(args.get("limit", 8)), exclude_session=ctx.session_id)
        return ToolResult.data({"query": query, "hits": hits,
                                "hint": "用 session_id + around_id 翻看命中消息的上下文"})

    return Tool(
        name="session_search",
        description=("检索过去所有会话的对话原文（全文检索，返回原始消息）。用户提到'上次/之前说过'时使用。"
                     "传 query 搜索；传 session_id（可加 around_id）翻看某次会话的前后消息。"),
        parameters={"type": "object", "properties": {
            "query": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            "session_id": {"type": "string"}, "around_id": {"type": "integer"}}},
        handler=handler,
    )


def skill_tools(lib: SkillLibrary) -> list[Tool]:
    def list_handler(args, ctx):
        return ToolResult.data({"skills": lib.list(args.get("category"))})

    def view_handler(args, ctx):
        try:
            return ToolResult(lib.view(args["name"], args.get("path")))
        except (KeyError, FileNotFoundError) as e:
            return ToolResult.error(str(e).strip("'\""))

    def manage_handler(args, ctx):
        action = args.get("action", "")
        kw = {k: args.get(k) for k in ("name", "content", "category", "old_string", "new_string",
                                       "file_path", "file_content")}
        result = lib.manage(action, **kw)
        return ToolResult.data(result, is_error=not result.get("success"))

    return [
        Tool("skills_list", "列出可用技能（名称、描述、分类）。系统提示词里已有索引，一般无需调用。",
             {"type": "object", "properties": {"category": {"type": "string"}}}, list_handler),
        Tool("skill_view",
             "加载技能的完整内容（Level 1）；带 path 读取技能里的参考文件（Level 2）。执行任务前，若有相关技能先加载它。",
             {"type": "object", "properties": {"name": {"type": "string"}, "path": {"type": "string"}},
              "required": ["name"]}, view_handler),
        Tool("skill_manage",
             ("创建或改进技能（程序性记忆）。完成 5 次以上工具调用的任务、踩坑后找到正确方法、被用户纠正、"
              "或发现可复用流程后使用。动作：create(name, content, category?)；patch(name, old_string, new_string) "
              "或 patch(name, content) 整体重写；delete(name)；write_file(name, file_path, file_content)；"
              "remove_file(name, file_path)。每个动作只接受自己的参数。content 必须是带 frontmatter"
              "（name、description）的 SKILL.md，正文含 When to Use / Procedure / Pitfalls / Verification。"),
             {"type": "object", "properties": {
                 "action": {"type": "string", "enum": ["create", "patch", "delete", "write_file", "remove_file"]},
                 "name": {"type": "string"}, "content": {"type": "string"}, "category": {"type": "string"},
                 "old_string": {"type": "string"}, "new_string": {"type": "string"},
                 "file_path": {"type": "string", "description": "references/ templates/ scripts/ examples/ assets/ 下的相对路径"},
                 "file_content": {"type": "string"}},
              "required": ["action", "name"]}, manage_handler),
    ]


def cron_tool(cron: CronManager) -> Tool:
    def handler(args: dict, ctx: ToolContext) -> ToolResult:
        action = args.get("action")
        try:
            if action == "create":
                job = cron.create(args.get("name", ""), args.get("schedule", ""), args.get("prompt", ""),
                                  args.get("deliver", "notify"), args.get("skills"), args.get("repeat"))
                return ToolResult(f"已创建：{cron.describe(job)}")
            if action == "list":
                jobs = cron.list()
                return ToolResult("\n".join(cron.describe(j) for j in jobs) or "暂无定时任务")
            ref = args.get("job") or ""
            if not ref:
                return ToolResult.error("需要 job（任务 id 或名称）")
            if action == "update":
                job = cron.update(ref, **{k: args.get(k) for k in ("schedule", "name", "prompt", "deliver", "skills")})
            elif action in ("pause", "resume"):
                job = cron.update(ref, enabled=(action == "resume"))
            elif action == "remove":
                job = cron.remove(ref)
                return ToolResult(f"已删除：{job['name']}")
            elif action == "run":
                cron.run_now(ref)
                return ToolResult("已开始执行，结果会按投递方式送达")
            else:
                return ToolResult.error(f"未知 action：{action}")
            return ToolResult(f"已更新：{cron.describe(job)}")
        except (KeyError, ValueError, RuntimeError) as e:
            return ToolResult.error(str(e).strip("'\""))

    return Tool(
        name="cronjob",
        toolset="schedule",
        description=(
            "管理定时任务：到点后 Javis 会在全新会话里执行 prompt，并按 deliver 投递（notify 通知 / voice 语音 / "
            "both / local 只存档）。schedule 支持：in 30m、30分钟后、every 2h、每30分钟、daily at 7am、每天 7:30、"
            "工作日 9点、every monday 9am、cron 表达式（0 9 * * 1-5）、ISO 时间。"
            "prompt 要写成完整、独立的指令（执行时没有当前对话的上下文）。"
            "action：create / list / update / pause / resume / run / remove（后几个用 job 指定 id 或名称）。"),
        parameters={"type": "object", "properties": {
            "action": {"type": "string", "enum": ["create", "list", "update", "pause", "resume", "run", "remove"]},
            "job": {"type": "string"}, "name": {"type": "string"}, "schedule": {"type": "string"},
            "prompt": {"type": "string"}, "deliver": {"type": "string", "enum": ["notify", "voice", "both", "local"]},
            "skills": {"type": "array", "items": {"type": "string"}, "description": "执行时预加载的技能"},
            "repeat": {"type": "integer", "description": "最多执行次数（不填则一直重复）"}},
            "required": ["action"]},
        handler=handler,
    )
