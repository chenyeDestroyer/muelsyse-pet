# lesson 158 练习保存成功后的错误恢复与真实模型验证

## 学习目标

学完后能够沿着用户原文、任务委派、工具参数、数据库事务、成功回执和结束检查定位状态不一致的问题；分清历史失败与当前阻塞、工具调用编号与业务操作编号、离线验证与真实模型验证。

## 本课关键概念

- 写前拒绝：程序在产生业务写入之前发现参数不合法。
- 成功回执：与实际业务数据一起提交的结果凭证。
- 错误恢复关联：证明某次真实成功完成了旧失败对应的工作，不篡改历史失败记录。
- 幂等：同一业务写入重复到达时复用原结果，而不是再次新增记录。
- 检查点重建：重新读取持久化记录，恢复当前仍需处理的状态。

以下正文包含逐文件职责、修改前后数据流、实际验证结果、动手练习和当前限制。笔记已保存不等于已经掌握，建议亲自追一轮回执。

# 问题2：练习已保存成功，为什么整轮仍显示未完成？

日期：2026-10-26。范围：Muelsyse 学习助手的练习创建错误恢复。本次使用隔离数据、真实 MiniMax 主子 Agent 和本地故障测试；没有迁移正式数据库，也没有修改默认模型配置。

## 1. 先用一个生活例子理解

你把申请表交给老师，老师说“缺少主题，请补上”。你补完后，老师已经收下表格，但登记册里仍留着“这份申请未完成”。现在需要做的是把这次成功收件与之前那次拒绝对应起来，让“当前待办”不再阻塞；不能把第一次的历史记录改成“当时就成功了”。

项目里的情况一样：第一次工具调用缺少 `topic`，数据库没有写入；第二次修正后，数据库已有题目与成功回执，但运行器仍保留旧错误，所以子任务返回 `incomplete`，主 Agent 最终也不能标记整轮完成。

**本次解决方式是：保留失败历史，依据同一业务目标的真实成功回执解除当前阻塞，并在恢复检查点时重建这一关联。不是把所有失败改成成功，也不是相信模型说“已经修好了”。**

## 2. 先分清几个编号

| 名称 | 在本项目中表示什么 | 补齐主题后是否必须不变 |
| --- | --- | --- |
| `user_id / project_id / thread_id` | 用户、项目、聊天会话 | 不跨这些范围解除错误 |
| `job_id`，简称 J | 一项可恢复业务任务 | 本次匹配在当前 J 中进行 |
| `attempt_id` | J 的一次执行尝试 | 恢复执行时可以变化 |
| `task_id`，简称 T | 主 Agent 委派的某个子任务 | 本次恢复规则限定在同一 T 的工具作用域 |
| `tool_call_id` | 模型这一次申请调用工具的编号 | 允许变化，失败调用 C1 与成功调用 C2分别保留 |
| 模型原始 `operation_key` | 模型声明的逻辑写入操作编号 | 本次主题修复要求保留，不自动把新编号猜成旧操作 |
| `DurableContext.operation_id` | 程序根据 J、工具名和实际业务参数计算的持久化操作指纹 | 主题变化会改变指纹，不要求与失败调用相同 |
| `archive_id` | 真正保存成功的练习档案编号 | 成功后由业务工具返回，用于回查数据库 |

这里最容易误解：**“同一次业务操作的参数修复”不等于“同一次工具调用”。** C1 和 C2当然不同；程序应关联它们，而不是要求调用编号相等。

## 3. 修改前的数据流：从用户输入一直追到数据库

### 第一步：界面接收原文，建立任务

正式桌宠/网页入口会走 `app_runtime.py` 的 `submit()`。程序先检查用户、会话、归档状态、重复 command 和当前是否已有执行者。它通过 `SessionConversation.user()` 把用户原文保存到公共聊天库，然后建立 J 和执行尝试。

默认路径由 `SessionPaths` 计算，可由既有配置覆盖：

| 存储 | 默认文件/位置 | 本问题涉及的主要内容 |
| --- | --- | --- |
| 公共聊天库 | `data/sessions.sqlite` | `session_messages` 中的用户与助手正文；`public_message_bindings` 中的消息关联与执行结果 |
| 任务库 | `data/sessions.jobs.sqlite` | `resume_jobs`、`resume_attempts`、`resume_checkpoints` |
| LangGraph 检查点 | `data/sessions.jobs.graphs.sqlite` | 子 Agent 图状态与消息，按图 thread_id 恢复 |
| 项目业务库 | `ProjectPaths.learning`，即项目内部目录的 `learning.sqlite` | 练习、学习计划、会话引用/沙箱正文、业务回执等表 |
| 请求审计目录 | 项目内部目录 `requests/<request_id>/` | 事件、模型用量和该请求结果等审计文件 |

默认未登记独立存储目录的项目，内部路径是 `data/harness/users/<用户标识>/projects/<项目标识>/`；登记了项目存储目录时，内部目录通常是该目录下 `.companion/`。应通过 `ProjectPaths` 获取，不应在功能代码里另拼一套路径。

### 第二步：意图识别并不总是一个额外模型调用

没有待续任务时，入口按新任务创建 J，主 Agent 在理解用户原文时决定如何委派。不能把这条路径描述成“所有问题先调用一个独立意图模型”。

有未完成任务候选，或用户选择继续任务时，入口标记为 `followup`。`engine.run_turn()` 先确保用户原文已登记，再调用 `continuation.prepare_followup()`：

1. 从任务库重新读候选 J，检查用户/会话归属和 revision。
2. 读近期聊天和任务进度卡片。
3. 把真实候选与本次用户原文装配给模型，让其输出 `continue/new/respond/clarify`。
4. 只有选择了合法候选并通过程序校验，才会继续旧 J，读取该 J 的监督者状态、错误和已完成成果。
5. 新任务不会因为“上一轮刚好失败过”就自动继承旧任务错误。

本次 MiniMax 定向测试从一个全新 J 开始，**没有评测自然语言续聊路由选 J 的准确率**；这一段流程来自源码核对。

### 第三步：登记会话、读取背景、组装主 Agent 输入

`companion_harness/engine.py::run_turn()` 是真实执行入口。外层请求记账器建立 `UsageLedger`，为这一轮收集模型调用用量。入口读已有记忆、资料索引、相关知识片段和记录检索候选，建立 `TaskManager` 与 `RequestContext`。

`turn_lifecycle.run_saved_turn()` 再按稳定消息编号检查有没有已经保存的回复与结果：已有结果时直接重放，不重新调用会写入的工具；没有结果时，建立 `TurnContext`，其中有用户原文、原始消息编号、会话和冻结计划上下文。

正式应用通过 `PublicTranscript` 把项目会话账本绑定公共聊天正文：项目 `lab_conversation_messages.source_json` 保存可校验引用，正文不再额外复制。独立沙箱没有这个绑定，因此完整原文直接写进沙箱 `learning.sqlite` 的 `lab_conversation_messages`。

装配器接收历史和来源信息，在每次模型调用前做容量、角色范围和来源筛选；它不凭空提前运行一个子 Agent。主 Agent 真正开始执行后，后续工具结果才会作为已发生的证据加入装配材料。

### 第四步：主 Agent 委派，子 Agent 执行

用户要求“创建并保存一道摄影曝光练习”，主 Agent 调用 `start_task(agent='practice', task=..., key=...)`。`TaskManager.start()` 分配 T，冻结本子任务的 `TurnContext`，在并发限制内启动专业执行器。

`agents.make_runner()` 创建 `ScopedTools`，配置 practice 角色可用工具，然后创建 Deep Agents 图。子 Agent 获得本次用户原文、冻结业务状态、当前委派任务和装配器选出的背景。它不直接访问任意数据库，而是申请调用 `practice_records`。

如果当前绑定了 `DurableContext`，子图通过 `AsyncSqliteSaver` 保存到图检查点库，常规 thread_id 为 `J:T`；明确的新续聊输入还可能附带 attempt 后缀。这是图执行状态，与业务库中的题目记录是两层不同的保存。

### 第五步：首次工具调用缺少主题

例如 C1：

```json
{
  "name": "practice_records",
  "args": {
    "action": "create",
    "operation_key": "exposure-one",
    "mode": "standalone",
    "question": "快门从1/100秒改成1/50秒，其他条件不变，进光量如何变化？"
  }
}
```

`ScopedTools.awrap_tool_call()` 先检查角色权限与本轮写入授权，记录 `tool_started`。`DurableContext.tool()` 在任务库 `resume_checkpoints` 写入一个 key 为 `tool:T:C1` 的记录。其 value 是 JSON，已有字段包括：

```text
name             工具名
original_args    模型原始参数，保留逻辑 operation_key
args             程序实际送给工具的参数
operation_id     J + 工具名 + 参数计算出的操作指纹
fingerprint      本次实际工具参数指纹
is_write         是否写操作
status           dispatched / done / error / unknown 等状态
message          实际 ToolMessage 的序列化内容
```

对有 `operation_key` 的写入，durable 层把实际执行参数里的 key 换成程序算出的 `operation_id`，但保留 `original_args`。因此后面做“这是哪个逻辑操作的修正”时，不能只拿替换后的 key 比较。

业务工具进入 `PracticeWorkflow.create()`：

1. 按 `user_id + thread_id + message_id` 读取真实用户原文，核对角色确为 user、正文确实一致，并检查本轮授权。
2. 检查操作编号、题干、主题、参考答案、评分标准与 mode。
3. 缺少 topic 时抛出 `PracticeValidationError('invalid_question', ...)`。

**这个异常在写事务开始之前发生。** 因此此时 `practice_archives` 没有新增题目，`lab_workflow_receipts` 也没有新增成功回执。确定“没有写进去”的依据是程序执行位置，不是错误文字看起来像失败。

### 第六步：错误反馈进入模型上下文，也进入当前阻塞状态

中间件捕获已知业务校验错误，把它变成 `ToolMessage(status='error')` 返给子 Agent。此前反馈把 topic 与 question 的要求合写，`field` 一律写 question，容易让模型误解修正位置。

同一失败被登记在运行期的两份检查数据里：`tool_errors` 和 `write_errors`。任务库保留 C1 的错误消息，执行事件保留 `tool_failed` 和结构化反馈。这些不同记录分别承担模型反馈、结束检查、断点恢复和审计职责，不是每一份都应该“改为成功”。

子图下一次调用模型时，C1 对应的 AI 工具申请和 ToolMessage 会留在该子图消息序列里；装配器更新背景，但不会用背景文本替代这组调用关系。模型因此有机会看到错误并生成 C2。

### 第七步：第二次调用修好参数，真正保存

C2 保留原逻辑操作编号与题干，补上 `topic='摄影曝光'`。其他校验通过后，业务层计算：

```text
业务 operation = create: + identifier(thread_id, 原始消息编号, 实际 operation_key)
内容 fingerprint = identifier(topic, question, reference_answer, rubric, plan_id)
archive_id = identifier(user_id, thread_id, operation)
```

随后在同一个 `BEGIN IMMEDIATE` 短事务中：

1. 查 `lab_workflow_receipts WHERE user_id=? AND operation_id=?`。已有相同指纹回执就直接复用；同操作内容冲突则拒绝。
2. 读取会话绑定与计划状态；阶段练习还核对实际计划 revision、当前阶段等。本例为独立题，不建立计划绑定。
3. 按已有业务规则结束同会话上一道待答/已批改练习的活动状态。
4. 插入 `practice_archives`：user_id、archive_id、thread_id、source_key、question、topic、status、时间等。
5. 插入 `practice_entries` 的原题条目。
6. 插入 `lab_practice_bindings`，保留原消息编号、参考答案、评分标准和计划/阶段信息。
7. 阶段题才另外写 `study_plan_practices`。
8. 把 `{saved: true, archive_id, question, mode, plan_id, stage_id, stage_index}` 写入 `lab_workflow_receipts`。
9. 一起提交；异常时一起回滚。事务里不调用模型。

此后成功 ToolMessage 回到 durable 层，记录 `tool:T:C2` 的结果，子 Agent 和主 Agent 才能获得实际 archive_id。

### 第八步：旧逻辑为什么仍判失败

旧写错误身份包括 `operation_key + mode + topic`。失败时 topic 为空，成功时 topic 为“摄影曝光”。用新调用的身份清除旧错误，清除的是另一个键，旧错误继续存在。

```text
C1：topic="" → 写前拒绝 → write_errors 中留下错误 E1
C2：topic="摄影曝光" → 数据库提交成功 → 尝试清除 E2
E2 != E1 → E1 仍存在
子 Agent 摘要说“已保存” → unresolved_errors 仍不为空
子任务 incomplete → 主 Agent 的结束检查仍认为本轮未完成
```

反过来，如果只按工具名或太少的字段判断，一道别的题保存成功，也可能误清掉原题错误。因此“去掉 topic”不是充分修复方案。

## 4. 修改后的数据流：成功证据如何解除旧阻塞

前面的消息入库、任务分派、授权检查、事务性保存流程均沿用。变化集中在错误身份、反馈和恢复关联。

### 4.1 工具明确指出修哪个字段

`PracticeWorkflow.create()` 现在分别检查 question 与 topic。主题错误的反馈明确指出 `field='topic'`，告诉模型“尚未写入”，并要求保留原 operation_key、question、mode，仅修正主题。

这样做有真实测试依据：中间版本中 MiniMax 曾把编号追加 `-v2`，虽然题目最终保存了，程序无法将它可靠认定为原操作的修复。与其降低匹配要求，不如把工具反馈讲准确。

### 4.2 失败身份要能区分题目，也允许修正评分依据

`write_recovery.practice_write_identity()` 为练习创建提供统一身份：

```text
原逻辑 operation_key + mode + topic + 题干指纹
```

两份错误检查都使用这一规则。题干指纹避免另一道题因误用了同一编号而清掉原错误。指纹不包含参考答案和 rubric，以保留“同一题的评分依据在校验失败后修正”的已有行为。这不是数据库的幂等指纹；它只用于运行期错误归属。

### 4.3 明确登记可关联的写前拒绝

中间件从真实结构化错误读取稳定错误码，保存原调用快照，包括原操作编号、题干、模式和 C1。普通超时、未知异常、模型自称失败，都不会被当作“确定没有写入的 topic 校验拒绝”。

已知拒绝可以来自 Python 业务异常转换后的反馈，也可以是工具直接返回的结构化失败。顶层 `ok=false`、消息 status=error 等使用已有 `result_failure()` 协议统一判断。正文里出现“error”这个单词，不等于工具失败。

### 4.4 只让确切的成功回执解除对应拒绝

后续 C2 执行完后，`topic_repair_matches()` 要同时检查：

- 当前 `ScopedTools` 所管理的同一子任务；恢复读取也限定同一 J、同一 lane。
- 两次都是 `practice_records.create`。
- 旧错误是 `invalid_question`，旧题干本身合法，旧主题确实为空、纯空白或超过200字符。
- 新旧原逻辑 operation_key 相同且非空；题干逐字相同；mode 相同。
- 新 topic 满足长度和非空要求。
- 工具没有顶层失败标记；回执的 `saved` 必须是布尔值 true，而不是字符串 `"true"`。
- 回执有非空 archive_id，且回执中的题干、mode 与本次成功调用一致。

实际回执来自可信业务工具的事务提交路径，不接受模型在回答中手写一个 JSON 就当成功。测试另外独立读取数据库核验，而不是只检查模型回答。

匹配成功后，中间件**用 C1 的旧身份**从当前 `tool_errors/write_errors` 中解除对应错误，追加 `tool_recovered`，包含 old/new tool_call_id、archive_id、`practice_topic_recovered`。其他题、其他操作、其他子任务的错误保持原状。

```text
C1 写前拒绝 → 历史失败保留 + 当前阻塞登记
           ↓ 模型看到准确字段反馈
C2 修正主题 → 真实工具事务提交 → saved 回执
           ↓ 检查同操作/同题/同模式/真实结果
找到 C1 → 移除当前阻塞 → 追加恢复关联事件
           ↓
子任务根据实际剩余错误计算状态
           ↓
主 Agent 检查本轮所有任务及调度/交付要求
           ↓
其他要求也满足时，整轮 completed，正文与结果保存
```

它不会直接把整个 J 标成成功。即使练习修好了，如果同轮还有一个笔记保存失败，主 Agent 仍应返回未全部完成。

### 4.5 恢复检查点时重新建立关联

旧实现读到历史 ToolMessage 后只是重新登记错误与成功，没有完整重建这次“补主题”的修复关系；而 `JobStore.items()` 按 key 排序，不保证按真实执行时间返回。C2 字典序排在 C1 前面时，逐条清除更容易重新留下旧错误。

现在 `ScopedTools` 初始化分两段处理：

1. 从当前 J 的 `tool:<lane>:` 记录重建原调用、失败与成功回执，读取 `original_args`，不把 durable 改写后的 operation_key 当作模型逻辑编号。
2. 收齐记录后，对真实成功回执重新应用同一条 topic 修复规则。确定属于同一题的前置拒绝才解除。

所以即使成功编号 `a-success` 排在失败编号 `z-failure` 前面，也能恢复出“失败发生过，但该阻塞已经解决”。本次包含新 Python 进程从真实 SQLite 读取的测试；它证明跨进程重建这段错误视图，不等于已经完成所有进程崩溃时点的全系统测试。

**没有修改旧失败 ToolMessage，没有把旧 status=error 改为 success，也没有迁移表结构。** 这条规则不会替用户重写历史失败回合的旧回答；新执行/恢复时重新计算当前状态。

## 5. 为什么不采用更简单的三个方案

| 方案 | 主要问题 | 本次选择 |
| --- | --- | --- |
| 子 Agent 说“已成功”就清空错误 | 可能没写入，或者说的是另一项成果 | 不采用 |
| 某个写工具成功就清除该工具全部错误 | 同时创建两道题时容易互相冒充修复 | 不采用 |
| 完全按照每次参数哈希匹配 | 参数需要修正时哈希必然变化，容易永远无法解除 | 区分执行指纹与业务修复关联 |
| 原操作、原题、已知写前拒绝，加真实成功回执 | 能解释哪个失败被哪次成功解决，保留审计 | 本次实现 |

这不是一个“让 AI 再判断失败是否已经解决”的裁判模型。对这些可以确定核验的业务事实，Python 规则与真实存储证据更直接，也不额外消耗模型 token。

## 6. 修改文件与职责

| 文件 | 本次改动 |
| --- | --- |
| `agent_core/write_recovery.py` | 练习错误身份和补主题修复匹配的纯函数 |
| `agent_core/agents.py` | 接入错误身份、真实失败判定、旧调用关联、恢复事件和检查点重建；保留同期其他功能 |
| `agent_core/practice_workflow.py` | 拆开 topic/question 校验，明确写前拒绝与同编号修正提示；事务与表结构不变 |
| `learning_eval/tests/test_write_error_recovery.py` | 用真实临时业务库验证修复、误清风险、极端长度、隔离、重复写入和进程恢复 |
| `learning_eval/write_recovery_probe.py` | MiniMax真实主子链路故障注入对照，保存输入、回执、业务表与用量 |
| 本文与对应 lesson | 解释设计、数据流、证据及边界 |

## 7. 验证记录

每个真实案例使用新工作区、独立项目数据和独立 jobs/graph 数据库，不使用正式用户题目。案例使用相同合成用户标识，但物理数据库互相隔离。

离线测试覆盖：缺失/空白/超长 topic，12,000字符题干边界，超长或空题干不能被另一题冒充修复，同题参考答案修正，不同操作编号/不同题/不同mode/不同T/不同J/不同用户，摘要假报成功，超时不冒充已知参数拒绝，结构化失败、矛盾回执、30次重复拒绝、重复成功写入、数据库schema未变、检查点顺序颠倒、新进程重读。

真实测试用 `MiniMax-M3.1-Flash`，主 Agent、practice 子 Agent、模型修正参数、实际工具、SQLite与图检查点均真实执行。故障由评测中间件在第一次 create 前移除 topic 注入；后续如何修正由真实模型决定。

对照只回退 `_tool_outcome`、`_write_outcome`、`_recover_practice_key` 三处相关逻辑，其余组件共用本批进程版本和相同反馈。它测的是本问题的恢复能力，不是“整个新版本比所有旧版本强”。模型有随机性，三次小样本不能推断总体学习任务成功率。

保留全部试验过程：最早直接加载完整旧类受到新增角色字段不兼容的干扰，已排除；中间版本确实有模型换 operation_key 导致的失败，也没有删掉。之后补准确反馈再重复测试。原始目录统一位于 `learning_eval/reports/write-recovery-20261026/`。

## 8. 自己动手观察

在项目目录运行：

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_write_error_recovery -v
```

要真实调用已配置的 MiniMax：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.write_recovery_probe --live --repetitions 1
```

第二条会产生模型用量。默认是独立报告目录，禁止把报告中的合成数据导入正式业务库。测试脚本使用本批保存的 baseline 源码；报告被清理后需通过 `--baseline` 指向保留的基线文件。

推荐看每轮 `audit.json`、`tool-records.json`、`model-inputs.json`：先找到第一次错误，再找到第二次成功，核对两个 original_args 的 operation_key 与 question；随后查看 recovered 事件和业务库是否确实只有一题。

思考练习：把第二次调用的 question 改成另一道题，为什么应该仍未完成？把第二次 operation_key 改为新编号，为什么当前方案宁可不关联？如果希望换编号也能关联，需要额外什么可信信息？一个可考虑的下一步是显式 retry_of 或程序生成的业务意图编号，但本次没有新增该协议。

## 9. 当前限制与面试回答

这是针对练习创建 topic 前置校验失败的确定性恢复，不是所有写工具的通用事务协调器。笔记有版本和文件提交协议，计划有 revision，批改有原题与原消息关联；不能因为一个工具修好了，就替其他工具清错。

模型如果改了逻辑操作编号、改了原题、换了mode，当前明确关联不会通过。结果未知的写入仍走已有核对/恢复规则，不从“应该没写入”推断安全。新T与旧T之间的交接沿用既有任务交接机制，本次不跨T擅自清除错误。历史所有类型错误的顺序恢复也不是这次改动的覆盖范围。

可以向面试官这样说：

> 我遇到过数据库已经保存成功，但 Agent 仍报告失败的问题。排查发现，程序把可修正的 topic 放进错误身份，修正后找不到旧错误。我保留原失败日志，在同一子任务内根据原操作编号、原题和真实保存回执关联修复，再解除当前阻塞。工具反馈也明确写前失败及应该修正的字段，减少模型换编号重试。恢复时从SQLite收齐失败和成功回执再重建关联，避免按记录键排序导致旧错复活。我用真实数据库检查保存数量，注入缺字段、重复调用和跨作用域情况，再用MiniMax真实主子链路验证；这些测试只证明指定恢复场景，不代表整个系统永不失败。

## 10. 最终实际结果与复查入口

最终离线回归：**66项通过**，其中26项是本次专门的写入恢复/边界测试，另外40项为相关工具恢复、计划流程与参数修正回归。真实本地数据库与新进程恢复属于离线验证，不冒充真实模型能力。

最终真实模型：**MiniMax-M3.1-Flash**。在同一批进程中，旧错误关联三处逻辑和最终逻辑各重复3次，另做1次无故障控制，共7次真实请求。

| 配置 | 程序验收通过 | 耗时中位数 | 平均业务总Token |
| --- | --- | --- | --- |
| 旧错误关联逻辑，注入首次缺topic | 0/3 | 48.765秒 | 87,821.3 |
| 最终修复逻辑，同样注入 | 3/3 | 17.859秒 | 34,677.3 |
| 最终逻辑，无故障控制 | 1/1 | 15.828秒 | 27,564 |

这一批合计69次模型调用、395,060个已报告Token，各调用用量均完整。它是**最终7次请求的用量**，不是整个调试过程的全部消耗。记忆学习与显式会话摘要在这个定向测试中关闭；主子模型实际用量由既有记账器/预算账本收集。没有换用别的模型或修改产品默认设置。

验收同时检查：整轮完成、仅1条练习、仅1条对应业务提交回执、题干逐字一致、故障确实注入、失败ToolMessage仍在、存在明确恢复关联。最终基线三次都没有额外的AttributeError干扰，实际失败仍是旧写错误导致未完成。

证据路径：

- 最终真实报告：`E:/LangChain/muelsyse-pet/learning_eval/reports/write-recovery-20261026/live-cd56f9e8/report.json`
- 最终回归日志：`E:/LangChain/muelsyse-pet/learning_eval/reports/write-recovery-20261026/verified-regression.log`
- 每个案例子目录中：`audit.json`、`result.json`、`tool-records.json`、`model-inputs.json`、`events.jsonl`、真实业务/任务/图数据库。
- 最终报告保存了本次涉及的5个关键源码文件起止哈希及源码副本，起止一致；这不代表整个共享仓库没有其他并行修改。
- 中间失败批次：`live-d41277e4`，未补准反馈时修复组只有1/3通过，两次模型换了逻辑操作编号；它是设计迭代证据，不并入最终版本统计。
- 早期诊断批次 `live-90a44657` 直接加载旧完整类受到新字段不兼容干扰，未完成运行也有明确停止记录，不纳入成功率。
- 后续中间批次 `live-03ee7b02` 已有3/3补主题修复成功，之后又通过离线回归发现并修正参考答案指纹过严问题，最终数据以 `live-cd56f9e8` 为准。

例如最终 patched-1 的恢复事件，旧调用 `call_01a177aaf709764a8947c1a9` 对应新调用 `call_01a177ab06af7678a1462c6d`，真实档案为 `39a9bcd66678a01070bca4fb`。这些只是隔离测试编号，可以在该轮记录和业务数据库中一一对应。

对结果的正确解读：修复了一个可复现的“业务已经提交，状态却仍阻塞”的错误，并通过指定故障场景验证。三次重复仍是小样本，不应把本表改写成“所有学习任务100%成功”或“多Agent总体优于单Agent”。
