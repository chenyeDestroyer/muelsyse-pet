# 计划参数修复：让模型看懂错误，并及时停止无效尝试

日期：2026-10-26。完整问题分析见 Obsidian 同目录下 `面试问题/遇到的一系列问题——以问题-解决形式.md`；项目副本为 `E:\LangChain\muelsyse-pet\learning_eval\docs\PLAN_PARAMETER_REPAIR.md`。

## 学习目标

像填写申请表一样理解工具参数：窗口应指出“第一个阶段的笔记编号这一格必须是一串编号”，而不是只说“失败”。学习完成后，应能沿源码说明错误参数为什么不该进入模型意图核对，修正后如何证明数据库确实保存，以及何时必须停止。

新增文件不代表你已经理解这些知识；请完成下面的手动练习。

## 修改前后行为

之前：stages中的宽泛dict放过包装对象，业务层抛ValueError，反馈被简化成通用错误；模型换operation_key继续猜，最后可能耗尽调用或时间预算。同步意图调用在共享预算下也会被拒绝，却被误报成可纠参错误。

现在：普通阶段与局部修改具有明确schema，source_note_ids严格是字符串列表；错误在调用意图模型前拒绝。反馈给出stages[0].source_note_ids或具体数组下标。三个结构错误触发本请求硬停止。读取、换编号、另派子任务、begin保存收集状态都不能清零；真正保存阶段内容才算进展。已有成果保留。

修正成功后，只解除同一目标的已知前置拒绝；编辑另一个stage_id成功不能掩盖原阶段失败。

## 修改文件与职责

| 文件 | 为什么修改 |
|---|---|
| agent_core/plan_schema.py | 新增PlanStage、StagePatch、Stages与服务侧校验，限制列表和旧文字阶段长度 |
| agent_core/tools.py | 对模型公开明确字段，转成服务使用的字典 |
| agent_core/plan_service.py | 把形状检查提前到意图核对前 |
| companion_harness/document_errors.py | 返回安全路径与固定说明，过滤联合类型无关分支错误 |
| agent_core/tool_repair.py | 同一请求主子Agent共享三次结构错误预算 |
| agent_core/agents.py | 框架handler之前预校验，记录反馈和预算，匹配真实成功修复 |
| agent_core/runtime.py | 主Agent停止并收齐已有成果回执 |
| agent_core/single.py | 单Agent返回相同的结构化停止状态 |
| agent_core/plan_intent.py | 从同步业务线程提交异步模型请求，共享调用预算 |
| learning_eval/tests/test_plan_parameter_repair.py | 错误路径、无写入、先于意图模型、停止、恢复与跨阶段边界测试 |
| learning_eval/tests/test_plan_agent_flow.py | 更新脚本模型，使其响应异步意图调用 |
| learning_eval/tests/test_unified_study_plan.py | 给运行时测试替身补齐tasks字段 |
| learning_eval/plan_parameter_probe.py | 独立合成数据上的MiniMax真实流程与错误注入 |
| learning_eval/docs/PLAN_PARAMETER_REPAIR.md | 逐层数据流、数据库事务、实测、限制和面试解释 |
| learning_eval/docs/PLAN_PARAMETER_REPAIR_LESSON.md | 本课程项目副本 |

没有重置工作区原有修改。练习恢复等其他并行改动不属于本课的实现成果。

## 执行与数据流

修改前：用户原文 → 可信会话身份 → 读取会话和计划快照 → 主Agent判断并派learning → 宽泛schema通过 → 计划服务查幂等事件和版本 → 同步意图模型 → 阶段字段检查失败 → 通用错误 → 模型再猜。

修改后：用户原文 → 同样的可信身份和快照读取 → 主Agent派learning或single直接执行 → 明确工具schema → 结构错误则返回字段路径并计数 → 合法参数才进入意图模型异步预算 → 业务授权/版本/资料核验 → BEGIN IMMEDIATE事务写study_plans、study_plan_sessions、study_plan_events → 收集saved回执 → 检查真实完成 → 保存回答和结构化状态。

错误结构不再触发意图模型，也不写计划；但入口原本读取的会话和历史仍存在，不能说整个请求没有数据库访问。

## 关键概念

- Schema：表格允许哪些字段、每格什么类型；不等于用户授权。
- Validation：检查实际输入是否符合表格；数组外面多一个item对象也是错误。
- 幂等：重复同一已保存操作时复用结果；不是让模型随意更换编号。
- 请求级预算：主子Agent共用，不允许另派任务刷新次数。
- 真实回执：只有数据库操作成功才产生saved；模型说“已保存”不算证据。
- 控制流异常：BudgetExceeded要求停止，不能当成普通参数错误交给模型修正。
- 联合类型：对象或短文字可以是明确的兼容合同；任意dict才使具体字段约束失效。

## 验证步骤与实际结果

离线验证先复现失败，再修改；最终68项针对性回归通过。报告：`E:\LangChain\muelsyse-pet\learning_eval\reports\plan-parameter-targeted-final.txt`。模型由脚本控制，数据库和工具是真实临时实例。

真实MiniMax-M3.1-Flash最终专项：

| 场景 | 结果 | 模型调用/Token |
|---|---|---|
| single一次故障注入 | 修复并保存草案 | 6 / 53,368 |
| multi一次故障注入 | 结构修好，但独立意图判断拒绝；预算停止 | 19 / 129,992 |
| multi持续故障注入 | 第三次结构错误后停止，无草案写入 | 9 / 66,588 |

报告目录：`E:\LangChain\muelsyse-pet\learning_eval\reports\plan-parameters-20261026-175748-7ed670`。该批后补充的跨stage恢复匹配约束由离线测试覆盖，没有额外真实模型覆盖声明。

自然原始T13没有四轮全通过：multi第三轮触发24万Token预算；single第二轮的确认成功后，练习阶段关联仍失败。更宽114项关联回归曾有1项练习错误字段反馈失败；不能宣称全仓全绿。

运行：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_plan_parameter_repair
# 以下是真实付费模型调用，使用评测合成数据和独立目录
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.plan_parameter_probe --live --case repairs
```

## 自己动手

1. 预测列表、对象、裸字符串和混入整数分别会在哪个字段失败，再运行测试验证。
2. 阅读一次失败ToolMessage，找出code、path、remaining，解释下一步应如何修正。
3. 在脚本测试里插入current和不同operation_key，确认第三次错误仍停止。
4. 修正一次后查看SQLite中的study_plan_events，确认是否实际只保存一次草案。
5. 沿用户原文、TurnContext、意图核对payload、计划事务、回执解释一次完整执行；不要把draft、active和知识掌握混成一件事。

## 当前限制与下一步建议

本次已实现的是参数契约和结构错误恢复边界。尚未实现通用业务无进展检测、跨请求持久化失败计数，也未解决原始T13所有步骤。

意图核对没有完整可信读取证据、同一轮确认后的计划状态没有正确传到某些练习判断，是实测暴露的下一步调查方向；仅记录建议，未借机放松授权或编造依据。三次阈值是保守工程选择，单次实验不能证明统计最优。
