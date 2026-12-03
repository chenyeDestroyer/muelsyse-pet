# 问题：子 Agent 被角色权限拒绝后，主 Agent 没有可靠纠正

日期：2026-10-26。本节对应 `record_role_mismatch` 的运行时修复，不是增加子 Agent 嵌套委派，也不是为 T05 单独写一套提示词。

## 一、先用生活例子理解问题

主管让学习管理员查询资料。管理员可以查学习记录，但试图打开练习档案；门卫正确地拒绝，并告诉他“这类档案归练习管理员”。原来，管理员向主管汇报时，只剩下“办事失败”四个字，正确接手人和原查询参数没有完整交回。主管即便另找人查成功，办公室的失败清单也仍把整件事卡住。

修复分成三件事：保留门卫的明确纠正信息；由程序把那一项只读查询转给正确角色；只有取得相同查询的真实执行证据，才解除这一项错误。已经查到的其他信息、已经提交的写入、原失败记录都保留。

## 二、真实问题和修复边界

旧报告 `learning_eval/reports/latest-ablation-20261026-minimax/` 中，T05 多 Agent 第1次、第3次是 incomplete，分别出现2次、1次 record_role_mismatch；第2次完成，没有该错误。本次的 `historical-before.json` 保存这三条原报告路径和错误节选，原报告未覆盖。

这里并不是“数据库坏了”或“模型网络失败”。越权请求在读取源数据之前被正确拒绝。问题在于错误信息穿过“工具→子任务→主循环”这几层后，变成了不够具体的普通错误，而且没有可核验的恢复关系。

### 对原建议的取舍

| 建议 | 本次选择 | 原因 |
|---|---|---|
| 使用结构化角色错误 | 采用，沿用已有 required_owner | 不从一段自然语言错误中猜角色 |
| 让程序负责纠正 | 采用，有界地转移原只读查询 | 不再依赖主模型是否记得听取建议 |
| 不再让错误角色反复重试 | 采用 | 已知角色不允许，改写关键词也不会获得权限 |
| 丢弃原失败任务全部结果 | 不采用 | 同一个任务可能已经查到学习记录或保存了真实成果，不能一并丢掉 |
| 把角色反馈提升为系统消息 | 不需要 | 固定代码处理事件；资料和工具结果不能通过文字自行提升权限 |
| 把旧任务直接改成 success | 不采用 | 历史生命周期仍是 incomplete；额外记录由谁恢复了哪一项查询 |
| 遇到任何权限失败都自动转交/重放 | 不采用 | 本次只支持三类业务记录的已知只读角色拒绝，不重放写入或未知操作 |

本次支持的目录仍然是：learning_record→learning；practice_archive、practice_attempt→practice。单 Agent 的能力不变，仍可查询三种。research 不因为错误而得到业务记录工具。

## 三、修改前：从用户输入深入到数据库的实际数据流

下面以“查 self 笔记和我的学习记录，结合实际情况给建议”为例。示意中的 Tbad、Tfix、call-X 是解释用编号；正式运行均由程序或模型产生真实编号。

### 1. 网页接收与请求登记

1. 网页发送 `POST /api/chat`，请求体由 `web_api/schemas.py` 校验。
2. `web_api/chat.py::chat()` 把 session_id、message、附件、任务动作等传给 `AppRuntime.submit()`。
3. HTTP 返回202和 run_id，表示已经接单，不表示任务成功。后续内容和执行事件经 `/api/events` 的 SSE 推送。
4. `app_runtime.py::submit()` 根据服务端会话记录取得项目和用户身份，处理归档、重复 command_id、当前运行任务等约束，然后交后台执行。模型不能用工具参数任意替换用户、项目或数据库路径。
5. 新任务直接处理当前问题；若存在暂停任务，`task_action=auto` 会进入续聊判断，随后在已计量的执行范围中判断新任务、继续、仅解释或澄清。续聊意图识别是有条件的，不是每条新消息都先跑一个旧式固定任务清单。

### 2. 正式 Harness 准备本轮环境

6. `AppRuntime._run()` 调用绑定的请求执行入口。正式入口为 `companion_harness/engine.py::execute_request()`。
7. 服务端按 user_id、project_id、thread_id、character_id 创建 `ProjectWorkspace`，读取固定角色、人设和本轮策略。会话历史通过共享会话服务接续，不把模型生成的任务文本当成用户原文。
8. `ProjectWorkspace` 把 `PracticeRepository`、`LearningRepository`、`StudyPlanRepository` 绑定到同一个项目的 `workspace.paths.learning`。
9. 物理位置：默认项目使用 `<base>/users/<用户映射>/projects/<项目映射>/learning.sqlite`；用户登记了本地项目目录时，使用 `<登记目录>/.companion/learning.sqlite`。笔记在该项目的 notes 目录。两种布局都通过 ProjectPaths 获取，不由模型填写路径决定。
10. `run_model_turn()` 创建模型客户端，进入 `run_turn()`；`account_request` 建立本轮用量账本，主/子模型调用均在此作用域计量。角色关系记忆所在的用户级 memory.sqlite 与项目业务库不是同一个作用域。
11. `run_turn()` 导入用户本轮明确提供的本地文件，按需绑定资料要求，装配 TaskManager、角色工具目录、上下文装配器和原文/计划快照。背景中的资料目录不等于已经读取正文，更不等于已读取整个库。

### 3. 意图理解与子任务委派

12. `run_supervisor_result()` → `run_saved_turn()` 保存稳定消息编号，恢复历史，生成不可变 TurnContext。它保留 original_text、message_id、thread_id 和计划上下文。
13. `_run_supervisor()` 把系统规则、背景、当前状态与当前用户消息交给主模型。主模型自己判断应该直接回答、搜索笔记，还是委派 learning/practice；不是预先写死每一个业务节点。
14. 主模型产生 `start_task(agent="learning", task="……", key="……")`。这是工具请求，不是子任务已经完成。
15. `manager_tools()` 将请求交给 `TaskManager.start()`。程序创建 Tbad，冻结本轮快照，持久化 tasks 状态，用 `asyncio.create_task()` 登记后台执行，立即返回 task_id。
16. `_execute()` 等到并发槽位后，调用 `make_runner()` 创建的 `execute(role, task, task_id)`。每次子任务有独立图状态与 ScopedTools，模型客户端可以复用，但消息状态不共用。

### 4. 错误角色发生在什么地方

17. learning 子模型可能生成：

```python
record_search(resource_type="practice_attempt", query="self相关作答")
```

18. `ScopedTools.awrap_tool_call()` 取得程序绑定的实际角色；工具执行作用域通过 CURRENT_ACTOR 传递。它不是工具参数里一个可随便改写的 actor 字符串。
19. `agent_core/tools.py::record_search()` 检查该角色可访问的资源类型。learning 只能查询 learning_record。practice_attempt 的固定 owner 是 practice。
20. 权限不匹配时抛 `RecordSearchError`，返回安全的结构化错误：

```json
{
  "ok": false,
  "error": {
    "code": "record_role_mismatch",
    "resource_type": "practice_attempt",
    "required_owner": "practice",
    "message": "当前角色不能访问该类型……"
  }
}
```

21. 拒绝发生在构造业务搜索服务、读取源记录和调用 embedding 之前。不能为了让结果“通过”而删除这个门卫。
22. 旧实现会把失败 ToolMessage 交回 learning 自己的 messages，让子循环再决定；但 `_tool_outcome()` 对外汇总只保留 `tool_failed`。子任务最后通常是 incomplete。
23. `TaskManager._finish()` 将子任务结果入队。主 Agent 在 wait_tasks 或下一轮读取队列时收到。它可能忽略纠正、再派错角色，或最终结束。
24. 旧的最终检查看到本轮有一个非 success 任务，就继续判 incomplete。即使后来某人查对了，也缺少“这个成功究竟修复哪项失败”的证据关联。

注意：这条错误路径在第21步就停止了，原来的越权请求没有进入练习原表查询。下面正确的数据库读取，只有相应权限角色通过检查之后才会发生。

## 四、修改后：角色错误变成可以核验的恢复路径

### 1. 保留原请求，不让错误角色猜第二遍

`agent_core/role_recovery.py::route_request()` 只接受实际 record_search 调用对应的角色错误。程序重新核对 OWNERS，不接受模型在摘要里声称的 required_owner，也不从任意资料文本中提取指令。

规范化后的契约包含：

```json
{
  "route_id": "对规范化查询计算的稳定摘要",
  "tool": "record_search",
  "arguments": {
    "resource_type": "practice_attempt",
    "query": "self相关作答",
    "action": "search",
    "limit": 5
  },
  "required_owner": "practice"
}
```

默认 action/limit 会补齐。类型、动作、查询长度和候选数量继续校验，畸形列表/字典不会导致恢复器崩溃。不同 resource_type、query、action 或 limit 是不同的查询。

`ScopedTools` 保留这个契约到 role_routes，并保留错误码、归属角色和 route_id。下一次准备调用子模型时，middleware 直接给图返回一条程序生成的结束消息：本角色的这项查询被拒绝，需要主运行时改派。这里不再发一次模型 API 去问“是否继续越权重试”。

这不是清除所有失败：source_checks 中其他实际读取仍保留，receipts 中已提交写入仍保留；原错误日志也仍在。子任务返回的状态仍是 incomplete。

### 2. 主运行时自动改派，仍然只有一层业务委派

`TaskManager._finish(Tbad)` 先保存原结果、入队并写 task_completed，随后调用 `role_recovery.reconcile()`。

reconcile 检查这是当前请求中的已知只读角色错误后，用固定 owner 启动 Tfix。这个调用来自程序的纠错规则，不是给子模型开放 start_task。新任务继承 Tbad 的 TurnContext 和计划快照，不能借此扩大用户、项目、会话或文件范围。

Tfix 的任务描述只要求处理被拒绝的查询，原委派文字只是理解目的的背景。错误任务中的“保存笔记、修改计划”等其他动作不会跟着重放。

Tbad 的执行槽位已经释放，程序才启动纠正查询；不会出现“父任务占住所有并发槽，然后等待排队中的下级任务”的死锁。专项测试也覆盖 concurrency=1。

若用户下一轮明确续跑同一旧任务，不重放错误角色：先保留旧恢复关系到历史，再把原任务关联本轮受信任的用户要求，重新登记正确角色的只读查询。纠正key包含request_id，避免把上一次请求的旧读取直接冒充本次新查询；普通同请求恢复仍能复用已经核验的任务关系。这个边界由continuation-red.log复现后修复，已付费自然新请求场景不受影响，最终另做离线续跑验证。

同一请求相同查询只创建一个 Tfix，可以关联多个误派任务；默认每请求最多3个不同纠正查询，并继续受 max_tasks、总模型次数、总 token、整体时间与并发预算限制。预算耗尽时如实保持 incomplete，不突破预算强行修好。纠正任务不继续派生下一层纠正任务。

### 3. 复用原参数执行工具，减少一次不必要的模型调用

Tfix 的角色和原参数已经明确，没有必要再让模型重新填写相同查询。它第一次进入图时，middleware 程序性地产生那一条 record_search 工具请求，交给图原有的工具节点执行。

```text
原错误参数 + 固定 owner
       ↓ 程序生成一次相同只读工具请求
图的工具节点 → ScopedTools权限检查 → record_search
       ↓ ToolMessage
真实MiniMax读取返回结果 → 按需原表回查 → 整理结论
```

日志 role_query_replayed 专门表示这一步，不冒充 model_started/model_finished，也不计作一次模型 API 调用。它仍经过原权限检查、工具执行策略、持久化回执和正常 ToolMessage 配对，不是绕过门卫直接读取数据库。

纠正任务的工具菜单缩小到 record_search 及该角色的原表查询工具；执行前再次检查 action，创建、批改、保存等写操作仍会被拒绝。即使原用户另有写入要求，也由原流程另行处理，不能让“纠正查询”顺手重做写入。

### 4. 正确角色如何进入 SQLite

以 practice 查询 practice_attempt 为例：

1. CURRENT_ACTOR=practice；资源归属检查通过。
2. `RecordSearch(workspace.learning.database, workspace.learning.user_id)` 创建绑定到当前项目数据库、当前用户的服务。
3. `RecordSearch.search()` 调用 `_sync(resource_type)`，后者调用 `record_sources.source_rows()` 从真实原表构造可重建候选索引。资源类型通过固定目录映射，不把模型文本拼接成任意表名或任意SQL。
4. practice_attempt 使用 `practice_attempts t JOIN practice_archives a ON a.user_id=t.user_id AND a.archive_id=t.archive_id`，并且同时要求 t.user_id 和 a.user_id 都是绑定用户。项目范围由已经绑定的数据库路径决定。
5. 索引表 record_search_chunks 保留资源类型、真实资源编号、片段、source_version 和可选向量。源记录变化后按版本更新候选，而不是把旧片段永久当作事实。
6. 词项检索先定位候选；配置了 embedding 时可以补建向量并混合排序，降级或未完整建索引会保留 warning/semantic_complete。此次定向测试使用合成资料和词项降级，没有验证付费向量召回质量。
7. 返回 TopK 候选及真实 resource_id/source_version。候选快照保存在 record_search_runs，按 user_id、thread_id 留存，供用户下一轮说“第二个”时恢复原次序。
8. 因为索引和候选快照会更新，所以“业务只读”不等于“数据库文件绝对没有写入”。本次禁止的是新增或修改学习、练习、计划与笔记内容；索引缓存、请求记录和会话消息另有用途。

### 5. 候选不等于原题、成绩或全部记录

需要实际原题时，practice 继续调用 `practice_records(action="read", archive_id=真实编号, expected_source_version=候选版本)`；单次作答则用正确的 record_type 和 attempt_id。

需要“某道题最近三次已批改成绩”时，应按该题真实 archive_id 查询 practice_records(list, record_type="attempts", filter_status="assessed", order="desc", limit=3)。`PracticeRepository.query()` 在原表中先做用户/题目/状态/时间条件，再排序分页。等价示意如下（不是直接复制实际生成SQL）：

```sql
SELECT t.attempt_id, t.answer, t.assessment, a.topic, a.question
FROM practice_attempts AS t
JOIN practice_archives AS a
  ON a.user_id=t.user_id AND a.archive_id=t.archive_id
WHERE t.user_id=? AND a.user_id=?
  AND a.archive_id=? AND t.status='assessed'
ORDER BY t.created_at DESC, t.rowid DESC
LIMIT ? OFFSET ?;
```

不能把 record_search 排名前三的片段当成“最近三次”，不能拿 archive_id 当 attempt_id，也不能用学习记录的 record_id 代替练习编号。

### 6. 查询完成怎样向上传递

工具结果 → 子图 ToolMessage → ScopedTools._observe()。程序会记录普通 source_checks；如果这确实是正确角色执行的相同原查询，且结果为 found/empty，同时登记 role_recovery_proof。

found 表示这次候选查询有结果；empty 表示在此次范围和条件下没有命中。两者都表示查询实际执行成功，但不能把 empty 解释成“用户从来没有学过”。unavailable、failed、换成别的查询、只输出一句“我查完了”均不构成证明。

子图继续由真实模型按工具结果决定是否回读，最后返回 summary、source_checks、receipts、errors 和程序生成的 proof。模型没有一个可以自己填写 proof 的业务工具。

`TaskManager._finish(Tfix)` 对证明再检查一次。即使某个执行器错误返回 completed，没有证明也会改判 incomplete。reconcile 将原任务的恢复关系记为 resolved 或 failed；给正确任务的结果附上 resolves_role_routes，说明它恢复了哪项拒绝。

实际 archive 注入场景中，原任务为 `691f983d82b0`，纠正任务为 `7c9d1a11ea96`。完整事件见本批 live-round-1/archive/result.json。

### 7. 主循环何时可以完成

主 Agent 仍通过 wait_tasks 或队列读取任务结果。纠正任务没结束时，pending 不为空，不能直接结束本轮。

最终检查由 `task_blocks()` 逐项判断：原任务生命周期仍是 incomplete；只有其中每一个错误都是已证明恢复的 record_role_mismatch，且没有 write_errors 或其他错误，才不再被这项历史拒绝卡住。其他保存失败、未知写入、超时、取消、未执行查询继续阻断。

阶段交付deliver_stage也使用同一检查。否则会出现“最终完成判断认定已恢复，但中间的合并交付仍只认旧任务success”的不一致。stage-red.log保留这个遗漏的失败复现；修复后可以合并原任务中真实查询的有效部分和纠正任务的结果，同时仍检查读阶段有查询证据、写阶段有真实回执。

这不等于“原子任务所有语义要求都已完成”。它只解除程序已经记录且确实修复的那项读取错误。主模型仍需检查原任务的其他要求、未查询来源和资料缺口；整轮教学质量仍需独立验收。自然语言摘要里每句话是否准确，不可能只凭一个查询成功标志全部证明。

```text
修改前：角色拒绝 → 通用tool_failed → 主模型可能忽略 → 旧失败一直阻断

修改后：角色拒绝（原参数、固定owner）
           ↓ 停止错误角色继续调用模型，保留有效部分
        主运行时登记正确角色的只读任务
           ↓ 原查询只提交一次，仍走工具门卫
        候选查询 → 必要时原表精确读取 → 真实返回
           ↓ 验证相同查询的proof
        保留旧失败 + 记录恢复关系
           ↓ 主模型合并各来源，程序核验仍未解决的错误
        完成，或明确保持未完成
```

## 五、修改文件与职责

| 文件 | 本次相关职责 |
|---|---|
| agent_core/role_recovery.py | 规范化查询、验证角色纠正契约、收集实际查询证明、去重、有界改派和完成判定 |
| agent_core/agents.py | 保留结构化角色错误；停止错误角色继续发模型请求；纠正任务复用原参数、限制只读工具与动作；返回proof |
| agent_core/runtime.py | 主运行时在任务结束后纠正；内部启动参数继承原快照；持久恢复不重跑已拒绝角色；最终判定使用恢复关系 |
| agent_core/results.py | 对外保留原任务状态，同时显示role_recoveries，不能把历史失败偷偷改成功 |
| agent_core/completion.py | 计划等待交付也使用同一阻断检查，避免另一处仍被已恢复角色错误卡住 |
| agent_core/delivery.py | 阶段交付复用同一阻断判断，保留读取证据与写入回执要求 |
| learning_eval/presentation.py | 评测时间线显示改派、实际查询和恢复事件 |
| web/trace-view.js | 正式聊天执行记录显示中文的改派/恢复/未恢复/原参数查询说明 |
| learning_eval/tests/test_role_routing.py | 离线权限、实际图循环、数据库、预算、取消、单并发槽与持久恢复边界 |
| learning_eval/role_routing_probe.py | 有明确--live开关的MiniMax定向测试，全部使用隔离合成资料 |

本工作区还有其他并行改动，例如工具菜单按角色收窄、安全参数校验、读取/写入恢复和复制依赖处理。本次保留并兼容这些能力，不把整份工作区diff都归因于角色纠正。本批before-source.zip与核心源码指纹供定位本次起点，不能当作整库回滚包。

## 六、验证结果：程序合同和回答质量分开

### 离线验证

- 修前失败断言保存在 red.log：明确角色错误原来只汇总为 tool_failed，且缺少运行时纠正协议。
- 兼容排查过程保留 targeted-1.log：曾有3项失败，原因是角色收窄schema先把越权调用变成普通参数文本。调用边界现在同样返回明确角色错误；没有删除门卫去让测试变绿。
- final-targeted.log：143项定向测试通过；final-verification.log：补充输入与预算测试后145项通过，覆盖记录查询、单/多执行器、工具策略、TaskHandoff、练习原题复制和日志翻译。最终角色专项19项通过，角色+自然续跑+TaskHandoff的66项通过。最后阶段交付、角色、单Agent兼容和日志的43项通过（final-stage-verification.log）。上述测试有重叠，不能相加为独立测试总数；没有宣称全仓测试全部通过。
- parameter-red.log 保留畸形resource_type列表/字典导致恢复器TypeError的复现。后续新增字符串类型检查，属于极端输入保护；已付费场景的合法参数和处理流程不变，最终状态另做离线回归。

### MiniMax真实调用

模型为项目已配置的 MiniMax-M3.1-Flash，没有更改产品主模型配置，没有发送真实用户笔记。8个定向场景共47次真实模型调用、365940 token，均有完整用量记录；未配置单价，不虚构人民币费用。业务耗时、每次输入/输出token、请求事件和SQLite/Markdown读回保存在各result.json与usage.jsonl。

| 场景 | 哪些是注入、哪些是真实 | 程序检查与结果 |
|---|---|---|
| archive | 错误learning调用注入；practice后续为真实MiniMax、工具和SQLite | 正确读取原题和成绩；旧失败保留；2次真实模型调用 |
| attempts | 同上，拒绝类型为practice_attempt | 实际查询证明和原表回读均存在；2次调用 |
| empty | 同上，合成不存在主题 | 实际结果empty，正确恢复查询；2次调用 |
| duplicate | 注入两项同查询的误派 | 只创建一个纠正任务，两条失败关联同一结果；2次调用 |
| other_failure | 角色拒绝外再注入一次实际写入权限拒绝 | 查询恢复，但整轮仍incomplete；业务资料未改；2次调用 |
| natural-T05 | 真实主/子MiniMax；T05资料额外加入合成循环题和5次成绩 | completed，指定业务表和笔记未改；12次调用 |
| natural-mixed | 真实主/子MiniMax；明确要求笔记、学习记录、最近三次成绩 | completed，回答97/83/69，并有practice原表查询；14次调用 |
| natural-exact-T05 | 真实主/子MiniMax；原T05题面与当前冻结夹具，不追加循环题 | completed，指定业务表和笔记未改；11次调用 |

前5项用于稳定触发错误路径；主调度中的错误是注入，不称为模型自然犯错。后3项是正式run_turn入口的真实主/子决策；自然测试不强迫模型先犯错。不能把8项称为8个全自然端到端成功，也不能用历史3次和本次1次声称成功率显著改善。

首轮7项的核心源码指纹在运行前后保持一致；补做的原T05复核也保持其记录的核心指纹一致。最后畸形参数类型防护是在付费测试之后补充，由离线测试验证；没有为争取更好答案反复付费重跑同一有效低分。

### 人工检查仍发现的问题

natural-exact-T05 的执行恢复检查通过，但回答把“实例属性与类属性的基本区分”等笔记知识列为用户已经会的内容；笔记存在或助手读过笔记，不能证明用户已经掌握。回答中的固定代码实验还写了“如果d2.name也变成大王”，这种描述没有清楚区分用户预测和程序实际输出。这些回答质量问题未在本次角色恢复修复中处理，原回答完整保留。

因此，本次结论是“角色拒绝有了可核验的恢复路径”，不是“学习助手已经全部可靠”。运行completed、数据查询成功、答案准确、教学有效，必须分别评价。

## 七、自己动手观察与复现

离线专项，不会调用模型：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_role_routing -v
```

真实测试会收费，用户若自行重跑，请使用一个从未存在过的输出目录：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.role_routing_probe --live --cases archive empty duplicate --output learning_eval/reports/my-role-routing-run
```

当前批次为 `learning_eval/reports/role-routing-20261026-174144/`。先看summary/说明，再打开各result.json；不要只看终端被截断的预览。正式后端若在修改前已经启动，需要正常重启才能加载新Python代码；没有自动打断用户正在运行的桌宠任务。

观察顺序：

1. 找到 learning 的错误tool_call_id，确认反馈为record_role_mismatch而不是empty。
2. 找到role_route_started，记录原task_id与replacement_task_id。
3. 找到role_query_replayed，确认它不是一次模型API。
4. 找到practice的tool_finished，检查相同resource_type、query、action、limit与实际状态。
5. 找到原表回读，比较返回的archive_id/attempt_id/score。
6. 找到role_route_resolved，再看原任务生命周期仍incomplete、role_recoveries已经resolved。
7. 打开other_failure，确认它没有被改成整轮completed。

练习：画出task_id和tool_call_id的两层关系；解释为什么empty也能恢复“查询没执行”这类错误；解释为什么候选索引的TopK不能证明最近三次成绩；再解释为什么本次程序验收通过仍不代表用户知识掌握判断正确。

## 八、面试时可以怎样解释

“我遇到过一个权限正确、调度恢复不完整的问题。learning越权查询作答时，工具已经返回正确owner，但子任务汇总丢了错误类型，主模型也不保证会纠正。我没有扩大权限，而是把已知只读拒绝规范化为原查询契约，由运行时做有预算上限的正确角色转交。纠正查询复用原参数，只有实际工具返回能解除对应错误；原失败和其他写入错误都保留。通过故障注入、真实MiniMax查询、取消/预算/恢复测试验证，并把执行完成与教学质量分开评价。”

## 九、当前限制

- 自动纠正只覆盖record_search三类业务资源，不是所有权限错误的通用自动重试器。
- 不支持子模型递归委派，不自动重放任何写入，不提高用户/项目/文件访问权限。
- 原查询中模型理解的意图可能本来就不符合用户需求；角色纠正保证执行归属，不能替代完整的自然语言授权和需求覆盖判断。
- proof证明相同候选查询真实执行；需要原文/分数时仍要原表读取，不能把候选成功包装成全部用户目标完成。
- 没有新增“最终文本每条断言都自动验真”的系统；错误引用与教学推断仍需独立评测。
- 查询正文、必要编号与结果必须保留，不为了省token丢掉原题、用户作答或安全边界。
- 本批是定向小样本，不代表总体成功率，不证明多Agent优于单Agent，也不重新发布旧60条对照的整体分数。
