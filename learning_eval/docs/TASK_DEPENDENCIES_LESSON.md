# 通用任务依赖：该等的等待，无关的并发

日期：2026-10-27。适用项目：muelsyse-pet。本课对应本次新增多前置任务调度，不替代上一课的原题复制机制。

## 1. 学习目标与生活例子

做饭时，切菜和洗米可以同时进行；炒菜要等菜切好。等待切菜的人不应该占着唯一的灶台，否则真正需要灶台的工作也被堵住了。

主 Agent 类似安排工作的人：理解用户目标、判断哪些工作需要先完成。调度程序类似任务看板：记录顺序，并确保后续工作不会提前开始。它不能靠看板自己理解所有自然语言。

本课要学会：区分数据依赖、状态依赖、用户要求的顺序；理解多前置等待与独立并发；追踪消息、任务、子 Agent 与真实回执；看懂测试能证明什么。

## 2. 先回答用户的问题

**修改前，并非所有有顺序的任务都自动安排了依赖。修改后，提供了通用的多前置执行机制，并要求主 Agent 按意图声明依赖；没有依赖的任务仍可并发。**

仍不能承诺“所有自然语言依赖永远识别正确”。严格执行依赖和正确识别依赖是两件事。

| 场景 | 本次处理方式 |
| --- | --- |
| 生成题目后复制同一题干 | 使用真实前置任务与 archive_id，保留之前的专用复制工具 |
| 查两份材料后综合处理 | 后续任务 depends_on 同时包含两个任务 ID |
| 修改学习阶段后再按当前阶段出题 | 声明状态依赖，后续首次开工时再读取计划快照 |
| 顺便查询无关的历史记录 | 不声明依赖，按并发额度独立执行 |
| 查不到才新建 | 先查、观察结果，再决定是否登记新建任务，不提前执行两个分支 |
| 草案需要用户确认后才能生效 | 等真实用户确认；前置任务成功不能替代授权 |
| 前置任务失败或被取消 | 后续不调用子 Agent，留下 incomplete 与具体前置状态 |

## 3. 修改前后行为

之前的 start_task 有 after_task_id，但它只接受一个已经 success 的前置任务。主 Agent 要先 wait_tasks，检查结果，再发后续委派。多个前置靠主模型自己记住并逐项核对。

现在新增 depends_on，可填多个已登记的任务编号，允许这些任务还在执行。后续任务先登记为 queued，调度器等全部 success 再开工。旧 after_task_id 保留原语义，兼容已有流程。

示意图中的 A/B/C 是阅读标签，实际工具参数必须填写程序返回的真实 task_id：

```mermaid
flowchart LR
  A[查材料 A] --> C[综合两个来源]
  B[查材料 B] --> C
  C --> D[保存综合成果]
  E[查询独立学习记录]
```

E 不需要等 C 或 D。并发仍受项目已有 concurrency、任务数与整轮预算约束，不是无限同时执行。

## 4. 实际执行与消息数据流

### 4.1 意图进入主 Agent

1. 正式请求仍经过 companion_harness/engine.py 的 run_turn，构建工作空间、本轮用户上下文与 TaskManager。
2. agent_core/runtime.py 的主循环装配 SystemMessage、历史消息、真实用户 HumanMessage 和程序状态。
3. MAIN_PROMPT 新增规则：识别数据依赖、状态依赖和显式顺序；独立部分并发；条件分支等实际结果后决定；缺必要信息先询问。
4. 这里没有额外训练分类器，也没有用中文关键词把所有任务强制串起来。主模型依旧结合用户原话与工具目录决定委派。

### 4.2 工具调用登记依赖

1. 主模型输出 AIMessage.tool_calls，调用 start_task，先登记前置任务。
2. manager_tools 暴露的工具契约校验参数，TaskManager.start 再核对角色、工具范围、稳定去重键、任务预算和引用归属。
3. 返回 ToolMessage，其中有真实 task_id 与 queued 状态。queued 只表示登记成功，不表示业务已完成。
4. 主模型拿到这些 ID 后再登记后续任务，例如 depends_on=[真实A编号, 真实B编号]。不能在尚无回执时编造 ID。
5. tool_scope 仍限制子任务可用工具和动作。增加依赖不会增加角色权限或用户授权。
6. normalize 校验编号是非空字符串、列表有界、引用存在且属于当前 request。去重排序后保存；同一 key 不能悄悄换依赖。

### 4.3 保存在哪里

任务节点保存在 TaskManager.tasks，其 JSON 字段增加 depends_on。TaskManager.persist 仍写运行目录下的 tasks.json；正式持久化运行时，还通过 CURRENT_JOB.save('manager', ...) 保存现有检查点。

没有新建业务数据库，也没有给题库或知识库增加列。

| 字段 | 用途 |
| --- | --- |
| task_id | 程序生成的任务身份 |
| request_id | 防止错引用其他请求中的任务 |
| key 对应的 keys 索引 | 同一委派重试去重 |
| depends_on | 新增的多个直接前置任务编号 |
| after_task_id / requested_after_task_id | 保留旧单前置与回执补关联的兼容行为 |
| waiting_for | 当前仍需等待的前置编号，属于过程状态 |
| status / result | 真实生命周期与最终结果 |
| dependency_wait_ms | 等待前置所用时间 |
| dependency_context_bound | 已在依赖满足后冻结运行上下文的标志 |

dependency_wait_ms 是 queue_wait_ms 的一部分，不应把二者相加当总耗时；等待没有额外模型调用，前置任务自己的调用仍按原账本记录。

### 4.4 等待与并发槽

1. start 返回后，asyncio.create_task 启动 _execute。
2. _execute 首先调用 task_dependencies.wait_for_parents。
3. 校验依赖图。不允许不存在、跨请求或循环的执行依赖；恢复快照也检查，不能无限互等。
4. 只要还有 queued/running 前置，就使用 asyncio.wait 挂起等待它们的真实协程事件，不调用模型轮询。
5. 等待发生在 semaphore 之外。等待任务不占并发执行槽，也不提前开始子 Agent 的执行超时额度。
6. 所有前置 success 后才申请执行槽。失败、超时、取消或 incomplete 前置都会阻止后续开工。
7. 失败时返回 dependency_not_succeeded，明确列出 task_id 和状态。子任务未执行，不能把它说成“保存成功”。
8. 取消等待者不会连带取消它等待的生产者；取消生产者则会让依赖它的后续任务被阻断。整轮取消仍由现有控制流程管理。

没有引入新的 blocked 生命周期，使用现有 incomplete，并通过错误码说明依赖阻塞。

### 4.5 上下文交给子 Agent

1. 依赖满足且获取执行槽后，bind_dependency_context 为新依赖任务首次读取最新计划上下文。
2. 保留该任务绑定的用户、会话、原始消息；只更新 plan_context，避免执行时仍使用登记任务那一刻的旧计划。
3. 标记 dependency_context_bound 并持久化。恢复已经开工的任务不会再次任意改变其计划快照。
4. dependency_context 生成交接数据：前置 task_id、角色、成功状态、已保存回执中的资源编号、模型摘要。
5. 每个摘要最多1600字符，单个前置最多16项保存回执；总体交接控制在12000字符内。截断或省略均有显式字段。
6. summary_is_model_generated=true 明确提示摘要是模型报告，不是数据库原文或保存证明。
7. _execute 将这份交接作为参考数据附加到委派内容。agent_core/agents.py 的 make_runner 把委派内容装成带来源标记的 HumanMessage，交给对应子 Agent。
8. 子 Agent 继续以 AIMessage.tool_calls 调用其范围内的业务工具，接收 ToolMessage，最终提交结构化结果。不会把主 Agent 的工具权限直接交给它。

注意：本次通用交接不是完整工具正文传送通道。读取类任务会带前置摘要，精确内容仍需要按资源编号读取。若接收角色不能读取该来源，或摘要不足，主 Agent 应安排有能力的角色补读或等结果后明确传递必要资料，不能让接收者猜测。

### 4.6 原样保存为什么仍要专用工具

depends_on 解决“什么时候开工”，save_practice_note 解决“复制哪一份、是否逐字一致”。不能互相替代。

practice 提交题库事务后返回 archive_id。learning 的 save_practice_note 不接受题干正文，程序按当前用户、项目读取 practice_archives.question，再执行既有字节保存和哈希核对。新加入的多前置场景还核对来源属于声明的练习前置回执；不能拿无关任务的题目替换。

多个练习前置可以分别提供不同 archive_id，不把第一次复制的来源错误地锁死为唯一来源。旧的省略依赖时按成功练习回执补关联仍保留；它是专门的补救规则，不是对所有业务关系的自动推断。

### 4.7 完成、失败与恢复

_finish 保存结果、产生 task_completed、送入主任务队列。wait_tasks 返回已到达事件与仍未完成任务；它只等首批完成事件，不代表全部任务已完成。最终 task_outcomes 也返回 depends_on 和依赖等待耗时。

网页 trace-view.js 新增“正在等待前置任务完成”的事件翻译。用户可以看到等待原因属于执行流程，而不是模型毫无进展地重复思考。

自动恢复旧检查点时，即使子任务记录排在前置前面，也能在单执行槽下等待成功后继续。用户发送新意图的 fresh_continuation 路径仍先把旧在途任务标为 interrupted，等待主模型理解新消息，不会在理解新消息之前盲目重放旧任务。

已核对复用的成功任务不要求重新启动它历史上的所有祖先。尚待执行的依赖图仍严格检查当前请求引用与循环。

本次没有实现自动替换失败前置并自动续跑整个下游图。失败后保留未完成结果，主 Agent 可以核对后补派；已经阻断的原任务不会因另一任务成功就自动改成 success。特别给 dependency_not_succeeded / dependency_invalid 加了限制，不能用一条无关读取证据把未执行的依赖任务豁免为完成。需要自动闭合整个失败图，是后续单独设计的范围。

## 5. 本次修改文件与职责

| 文件 | 本次职责 |
| --- | --- |
| agent_core/task_dependencies.py | 新增依赖归一化、恢复图校验、非占槽等待、上下文绑定、有界交接 |
| agent_core/runtime.py | start_task参数、稳定身份、等待接入、提示词、原题来源约束、持久化及日志 |
| agent_core/tool_contracts.py | depends_on列表数量和字符串成员的模型可见契约 |
| agent_core/results.py | 最终任务结果显示依赖与等待耗时 |
| agent_core/task_gaps.py | 禁止用普通只读解释解除依赖未执行错误 |
| web/trace-view.js | 将等待依赖事件翻译为中文 |
| learning_eval/tests/test_task_dependencies.py | 新增14项确定性调度测试 |
| learning_eval/tests/test_practice_note_copy.py | 两项旧断言对齐现有参数拒绝协议，保留拒绝记录与成功保存的断言 |
| learning_eval/docs/TASK_DEPENDENCIES_LESSON.md | 本课项目副本，正式课程同步至Obsidian |

最后两条旧测试的变化不是为新依赖逻辑放宽错误检查。当前 agents.py 本来就把参数不足且未执行的请求记为 rejected，不再生成 recovered_errors。本次测试改为检查 operation_outcomes 中 rejected 与 saved 同时保留，避免用旧协议误报。

## 6. 验证步骤与实际结果

测试先在缺少 depends_on 的实现上失败，确认能暴露缺少功能。期间误用旧 .venv 的 Python3.10，触发项目原有 asyncio.timeout 不存在；正式结果使用 .venv-deepagents 的 Python3.11.9，没有为了测试修改业务超时机制。

新增14项测试：多前置全部完成才开工；独立工作并发；单槽恢复且子节点在前；失败级联阻断；取消等待者不取消前置；取消前置阻断后续；引用及去重校验；损坏循环退出；读取摘要与资源编号交接；计划快照更新；模型可见契约；多练习来源限制；交接截断标记；真实工具包装的 ToolMessage 参数链；成功产物的历史祖先无需重放。其中部分行为合并在同一个测试方法中。

最终相关回归集73项通过。报告：learning_eval/reports/task-dependencies-regression-final.log。覆盖新调度器、原题复制、调度预算、缺口处理、恢复执行、工具契约与网页事件翻译。新增边界测试报告：learning_eval/reports/task-dependencies-edge-final.log。它们有重叠，不能把通过数相加。

验证性质：本地真实调度器与工具包装；部分集成测试使用临时业务数据、固定模型替身。没有在这轮新增调用 MiniMax 等服务商，不把离线 runner 的成功率当真实模型意图理解准确率。本次恢复验证是检查点恢复与相关恢复回归，不声称新做了一次针对整个依赖图的操作系统强杀实验。

可复跑：

```powershell
Set-Location E:\LangChain\muelsyse-pet
$env:PYTHONIOENCODING='utf-8'
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_task_dependencies -v
```

网页 JavaScript 通过 node --check；本次文件通过 git diff --check。没有自动重启用户当前正在运行的服务；服务加载新代码后才能使用新增参数和提示词。

## 7. 用户自己动手观察

1. 重启项目服务，提出包含“查两份材料、结合结果处理、顺便查一项独立记录”的请求。使用你确实拥有的资料，不必逐字套模板。
2. 查看 start_task 工具调用：后续 depends_on 应引用实际返回的编号；独立查询应为空。
3. 对比 task_started 与 task_running：登记可以早，开工必须晚于全部前置成功。不要只看聊天里的“已安排”。
4. 查看 tasks.json 中依赖、状态和结果；网页观察“等待前置任务完成”。
5. 在测试环境取消一个前置，确认后续没有真实业务调用，并留下 dependency_not_succeeded。无关任务可继续。
6. 如果后续是复制原题，继续直接比对数据库题干和笔记正文。顺序正确并不能证明内容逐字一致。

如果看到模型没有填 depends_on，却写着“等另一个任务完成后再做”，这是需要记录和改进的意图规划失败：文字指令不能替代程序依赖字段。不要把一句提示词当成百分百保证。

## 8. 当前限制与下一步建议

已经实现：通用多前置执行、独立并发、状态与失败落盘、取消隔离、恢复图校验、有界交接、计划快照刷新、旧原题复制兼容。

仍有限制：模型可能漏判；语义摘要可能不充分；没有通用资源冲突自动锁；依赖不等于事务；前置success表示执行协议成功，不等于知识完全正确；失败图不自动替换修复；用户确认与条件分支必须实际等待相应输入。

后续建议：用真实模型跑一组混合意图案例，分别统计依赖识别召回率、错误串行率、下游提前执行次数和最终业务结果。应将“模型有没有规划对”与“调度器有没有遵守规划”分开计分，才能判断问题出在模型、提示词还是程序。
