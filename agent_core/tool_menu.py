"""单 Agent 的按需工具目录。权限已由 turn_tools 收窄，扩容仅影响下一次调用。"""
from langchain_core.tools import StructuredTool

BASE = {"read_compacted_receipt", "search_notes", "read_note", "activate_tools"}
GROUPS = {
    "笔记管理": {"list_notes", "write_note", "note_delete"},
    "练习": {"practice_records", "save_practice_note", "record_search"},
    "学习计划和进度": {"study_plan", "learning_progress", "learning_records", "record_search", "memory_profile"},
    "资料和检索": {"read_attachment", "inspect_image", "web_search"},
}


class ToolMenu:
    def __init__(self, tools, durable, manager):
        self.manager = manager
        self.durable = durable
        names = {tool.name for tool in tools}
        self.groups = {group: members & names for group, members in GROUPS.items()}
        for name in names - BASE - set().union(*self.groups.values()):
            group = "资料和检索" if name.startswith(("document_", "knowledge_")) else "项目工作台"
            self.groups.setdefault(group, set()).add(name)
        self.groups = {k: v for k, v in self.groups.items() if v}
        self.active = (BASE & names) | {"activate_tools"}
        self.offered = set(self.active)
        if durable and not durable.fresh_continuation:
            saved = durable.load("single_tool_menu", {})
            self.active.update(names.intersection(saved.get("active", [])))
            self.offered.update(self.active.intersection(saved.get("offered", [])))

    def persist(self):
        if self.durable:
            self.durable.save("single_tool_menu", {"active": sorted(self.active), "offered": sorted(self.offered)})

    def select(self, tools):
        selected = [tool for tool in tools if tool.name in self.active]
        self.offered = {tool.name for tool in selected}
        self.persist()
        return selected

    def control_tool(self):
        async def activate_tools(group: str) -> dict:
            if group not in self.groups:
                return {"ok": False, "error": {"code": "unknown_tool_group"}, "groups": list(self.groups)}
            added = sorted(self.groups[group] - self.active)
            self.active.update(added)
            self.persist()
            self.manager.log("tools_activated", agent="single", group=group, added=added)
            return {"group": group, "added": added, "visible_next_call": sorted(self.active)}
        return StructuredTool.from_function(coroutine=activate_tools, name="activate_tools",
            description="按当前任务选择一个能力组，下一轮可以使用新增工具。可选组：" + "、".join(self.groups))
