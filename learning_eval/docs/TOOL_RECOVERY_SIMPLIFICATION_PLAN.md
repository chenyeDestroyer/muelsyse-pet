# 工具执行与恢复收敛实施计划

> For agentic workers: Execute inline task by task using the executing-plans workflow; request an independent code review before completion. 用户已批准三点设计，不再增加方案审批环节。

**Goal:** 保留所有业务存储、检查点格式与调用入口，集中工具安全策略、两阶段恢复材料和有限机械重试。

**Architecture:** 现有DurableContext仍负责执行登记和业务回执，ScopedTools仍负责权限/错误反馈。新增纯运行期策略模块；恢复路由先只读任务卡片，选定后才装载完整恢复记录。保留模型的continue/new/respond/clarify决定和未确认写入保护。

**Tech Stack:** Python asyncio、现有LangChain/Deep Agents/LangGraph、现有SQLite与PDF缓存；固定模型离线故障注入。无新数据库、表、列或检查点记录字段。

## 范围与文件

- Create `agent_core/tool_policy.py`：唯一写动作/写工具定义，按调用派生运行期策略；有限安全重试；识别结构化瞬时失败，不解析任意错误正文猜测。
- Modify `agent_core/evidence.py`：兼容转导旧WRITE_TOOLS/WRITE_ACTIONS导入。
- Modify `agent_core/durable.py`：核对/未知效果与工具执行使用同一策略；工具记录字段及key保持原状；失败返回不能登记成已提交进度。
- Modify `agent_core/agents.py`：无持久化模式也使用同一执行策略，保留权限检查、错误ToolMessage、来源与用量处理。
- Create `agent_core/recovery_view.py`：只读派生候选卡片，成功回执/未知写入/未解决错误按预算保留摘要；不携带工具大正文或监督者长历史。
- Modify `agent_core/continuation.py`：候选job仅生成卡片；continue只对选中job调用recovery_record；respond/clarify按只读说明保留必要错误信息；new不加载旧执行详情。重查revision后绑定，旧协议不变。
- Create `learning_eval/tests/test_tool_recovery_simplification.py`：真实临时SQLite/文件、故障注入、模型路由与旧schema兼容。
- Create `learning_eval/tool_recovery_probe.py`：可复现的合成材料体积和存储只读性对照。
- Create `docs/lessons/lesson 142 工具策略收敛与两阶段断点恢复.md`并同步Obsidian，最终同步前重查编号。

## Task 1：先固定行为与存储合同

- [x] 保存本批5个现有文件快照，运行resume_execution/light_continuation/recovery_context基线。
- [x] 新测试：同一读取遇到TimeoutError后成功，只登记一个调用身份；参数错误不机械重试；未知写入只调用一次。
- [x] 新测试：工具返回错误ToolMessage时不把progress.status记为committed；同一done错误读取允许安全重新尝试。
- [x] 新测试：重启后write_note与practice_records相同参数、不同call_id不重复保存；不修改sqlite_master表结构。

实现接口示例：

```python
policy = tool_policy(call['name'], call.get('args', {}))
result = await execute_tool(call, execute, check=control.check, on_retry=observer)
```

测试命令：`.venv-deepagents/Scripts/python.exe -B -m unittest learning_eval.tests.test_tool_recovery_simplification -q`。先观察缺失能力失败，再实现。

## Task 2：集中策略与机械重试

- [x] 将原有WRITE_ACTIONS/WRITE_TOOLS原值移至策略模块，旧evidence导入保持可用。
- [x] 策略区分只读、可重建派生处理、支持核对的业务写入、未知效果业务写入；动态action优先，未知工具默认不机械重试。
- [x] 总尝试数最多2；只有登记为可重试的非业务写工具、明确瞬时异常/结构化瞬时错误才重试；校验错误/权限拒绝/JobConflict/取消不重试。
- [x] 不重跑整个Agent；持久化调用仍一次登记、最终一次保存；新日志只含安全的类型/次数与调用身份。
- [x] 保留写入operation_id、note提交协议、SQL业务幂等回执和停止时shield现有语义。

## Task 3：两阶段恢复视图

- [x] 新测试：两个候选分别有很长正文时，路由输入不含正文，但保留目标、状态、成功回执标识、失败码及未知写入提示。
- [x] 新测试：continue只装载选中任务详细记录；new不装载；respond/clarify不恢复旧执行且能解释已保存错误。
- [x] 卡片按结构裁剪后再JSON序列化，确保原始记录不改；标记省略，不把省略当不存在。总卡片预算不按首个大任务硬切字符串。
- [x] 保留当前用户原文、旧任务版本验证、归属与原始约束；未知写入即使不在卡片详情内，也在configure全量核对。
- [x] PDF卡片可只读提取已绑定document_id的元数据进度，不解析、不触发视觉或新写入，不跨项目读取。

## Task 4：验证、审查与课程

- [x] 新增本地PDF中批失败后重入测试，验证已成功批次复用；与现有逐页转写缓存测试合跑。
- [x] 跑新合同及resume进程终止、单/多Agent继续、只读约束、附件归属、输入压缩等相关回归。
- [x] 按requesting-code-review技能请求只读独立审查，修复重要问题，再跑最终相关与完整离线回归。
- [x] 留存真实SQLite schema前后比较、故障注入实际结果与源码指纹；本次全量未复现旧HTTP连接错误；如实区分阶段全量与最终定向覆盖。
- [x] lesson含初学者概念、前后行为、逐文件职责、数据流、测试结果、限制与面试官追问。同步Obsidian并校验SHA256。

## 验收底线

不读写真实用户业务数据、不覆盖其他工作区改动、不迁移表或检查点格式。自动重试不是所有工具都“恰好执行一次”；效果未知的写入仍需核对。固定模型与真实文件/SQLite测试不等于新的真实模型能力验证。显式resume仍保留现有意图判断，避免忽略用户新要求。

## 实际验证

基线29项通过；中间相关52项通过；最终定向82项通过（含本批24项及四次真实子进程终止恢复）。全量阶段474项运行、473通过、1跳过，无失败；全量开始后补的分析前置拒绝分类由最终82项覆盖。材料对照24035→1169字符，schema与检查点哈希不变。详细日志、源码指纹与限制见 reports/tool-recovery-verification.json。lesson 142已新增至Obsidian，项目副本与Obsidian副本SHA256一致，核对值见验证报告。
