# 会话恢复、任务排队与运行中调整：实现与数据流

> 日期：2026-10-27。状态与最终测试统计见本次报告 `learning_eval/reports/session-control-20261027/README.md`。
> 这是本项目参考 Codex 交互思路的实现，不代表复刻了 Codex 未公开的内部调度系统。

## 学习目标与生活例子

把 Agent 当作正在做饭的厨师。**恢复**是接着刚才做到的工序；**排队**是把下一道菜写进待办；**调整**是告诉厨师“这道菜现在不要放盐”。已经放进去的盐不能通过修改待办自动拿走；还没开始的旧动作可以阻止。

本课学习：为什么“记住聊天内容”不等于恢复执行；为什么 job、attempt、run、子任务、笔记要用不同编号；为什么队列、图快照、工具回执和业务成果分别持久化；为什么修改要求后必须校验断点是否仍适用。

## 修改前后行为

| 场景 | 修改前实际路径 | 本次行为 |
|---|---|---|
| 运行中发文字 | `AppRuntime.submit` 检查 busy 后拒绝 | 独立输入先入 SQLite，auto 在安全边界判断 queue / steer |
| 点击原样恢复 | resume 被改成 followup，先建路由壳，通常按 fresh 方式续聊 | 直接认领原 job；要求和执行快照一致时恢复最新检查点 |
| 运行中修正 | 无持久输入控制通道 | 同 job 结束旧 attempt，等待已启动工具回执，再开新 attempt |
| 调整后再次中断 | fresh 图身份未成为可恢复的当前分支 | 保存每条 lane 的最新图身份，恢复接回该分支 |
| 重启、手动停止 | 缺少统一持久队列语义 | 待办 held，用户明确继续队列才恢复派发 |
| 新输入已被接收 | 容易把新提交误当成新回答轮次 | 仅 `start` 事件打开新轮次，HTTP 202 不替换正在流式输出的回答 |

原项目并非没有检查点：已有 LangGraph SQLite saver、监督者消息快照、任务管理器和工具回执。本次主要补齐**入口选择、执行身份、输入队列、停止收尾与最新要求的一致性**。

## 编号与数据库中的事实

| 身份/记录 | 含义 | 保存位置与用途 |
|---|---|---|
| session_id / thread_id | 用户可见会话 / Agent 对话流 | `sessions.sqlite` 与服务端工作区绑定 |
| job_id | 同一业务目标 | `sessions.jobs.sqlite` 的 `resume_jobs`，原要求、项目身份、revision、extra |
| attempt_id / run_id | 一次执行尝试 / 界面流式执行身份 | `resume_attempts`；调整保留 job，新增 attempt/run |
| command_id | 客户端动作去重 | 输入表与尝试表；重复请求返回原接受结果 |
| input_id | 一条还未开始的用户输入 | `conversation_inputs`；排队项预留为未来 run_id |
| task_id | 本次主 Agent 委派的子任务 | `manager` 快照与 `tasks.json`；不能拿 note_id / 历史 job_id 去 check_task |
| 工具 operation_id | 同一业务写入的稳定身份 | `tool:*` / `note:*` 回执及业务存储，用于防重和核对 |
| 图 thread_id | 一个 job 某条执行 lane 的检查点流 | `sessions.jobs.graphs.sqlite`，与聊天 thread_id 不同 |

文件名以 `SessionPaths` 配置推导为准。默认 sessions 库在项目 `data/`；用户更改会话库路径时，jobs/graphs 库随该路径推导。已登记项目的业务成果在项目自己的 notes/assets/outputs，内部记录在 `.companion`；兼容项目仍使用 Harness 工作区布局。本课的 Obsidian 目录只是教学同步目标，没有写入业务默认配置。

输入表保存 JSON body、mode、state、原始命令身份、目标 run/job、创建时间、错误原因及 resolved_mode。`target_run_id` 保留最初的调整对象，`waiting_run_id` 单独记录当前正在等待的执行者；后者随着队列转交而改变，前者不变，重复命令才能返回最初的接收身份。按 user_id 隔离，写入事务使用 `BEGIN IMMEDIATE`，同时间戳用 SQLite rowid 保证接收顺序。用户全局最多 32 个开放输入；完成/取消项释放容量。

## 修改前的数据流：为什么有快照仍然像重新执行

```text
网页/桌宠发送 → /api/chat → ChatRequest → AppRuntime.submit
  → 校验会话、参数、command_id
  → busy：直接抛 BusyError，没有待办记录
  → 空闲且有旧任务：收集 followup_candidates
  → 即使显式 resume，也改成 followup
  → 建临时 resume_jobs 路由工作 + resume_attempts，取得用户执行锁
  → 写 UI 用户消息，执行 execute_request
  → 构造 ProjectWorkspace，导入附件/会话参考
  → run_turn → UsageLedger → prepare_followup
  → 读旧 job、manager、supervisor、工具回执，装配候选摘要和近期聊天
  → 主模型 resolve_followup 选择旧 job / 新任务 / 解释 / 澄清
  → continue_claim 把当前 attempt 绑定旧 job
  → fresh_continuation=True，按新输入继续规划
  → 主 Agent 再 start_task / check_task / wait_tasks
  → 专业 Agent → 工具参数与权限校验 → 业务数据库/文件
```

问题不是“装配器里有未完成任务就一定错”，而是**原样恢复与改变要求后续聊走了同一种入口**。历史编号、当前子任务编号和真正可执行的状态容易混在恢复材料里。只优化提示词、忽略所有 dispatch_error，都不能建立可靠的执行归属。

## 修改后的详细数据流一：原要求不变，从断点恢复

1. 网页原样恢复或 HTTP 明确传 `task_action=resume, job_id, expected_revision, command_id`。自然语言恢复则由已计费用量的 `resolve_followup` 在候选范围内选择 `resume`。用户无需手输 job 编号；模型输出的编号由服务端核验。
2. `ConversationControl.submit` 校验归档状态、消息大小和动作；原样恢复不接受新附件，避免暗中改变要求。同一 command 返回原 run。同一正在运行 job 的重复恢复不会启动第二份执行。
3. `_submit_now` 查询 `resume_jobs`，核对 user/session/project/thread/revision，取得 `ExecutionOwner`，`JobStore.claim` 新增 attempt。**不新建业务 job**。UI 仍记录用户真实的“继续”，执行原文来自 job.original_text 加 SQLite 中已接受的 user_updates。
4. `execute_request → DurableContext.configure` 先核对配置、计划版本、笔记版本和未知写入。若已有未核对的不可安全重放写入，返回未完成；不会为了续跑跳过安全检查。
5. `run_turn` 进入原有 `account_request`、模型客户端资源作用域与用量采集。恢复资料绑定到选定 job；附件编号查询 `attachment_map.json`，索引提供 document_id/file_ref，实际正文仍由原资料工具按需读。
6. 选择执行器。single 从 `resume_checkpoints['graph-thread:single']` 取最新图身份；multi 从 `supervisor` 取消息、phase、step、dispatch/consumed，从 `manager` 取任务、键和冻结的 TurnContext。
7. 核验要求指纹：快照包含当前要求才允许原样执行。若用户更新刚落库、最新快照尚未产生，先以最新要求重新规划，旧工具批次仅作为历史证据；不会恢复旧权限下的子任务。
8. 图身份为 `job:lane` 或调整后的 `job:lane:input:attempt`。读 SQLite saver 的 `state.values/state.next`：有待执行节点就 `ainvoke(None)`；已有完成状态则复用或依真实失败回执继续处理。不是重放完整聊天后让模型猜“做到哪里”。
9. 多 Agent 仅重启当前快照 request 的可恢复未完成子任务；历史请求的中断任务仍保留核对，不自动复活。已经成功的结果交回主 Agent，不伪造新的 start_task。
10. 工具再次经过原参数契约、角色 scope、只读限制、版本检查、预算与重复保护。`DurableContext.tool` 查询稳定 operation 身份/回执，已确认写入直接复用，结果未知则阻止盲重试。最终结果写入 attempt/job，再由 SSE 投影到界面。

### 主/子Agent拿到的上下文如何真正读到业务数据

这部分继续复用本项目已有业务链路，不能把“恢复包里提到一个文件”当作文件已读取：

```text
job/session中的可信身份
  → ProjectWorkspace(user,project,thread,character)
  → 绑定learning.sqlite中的ConversationStore / StudyPlanRepository / PracticeRepository
  → conversation.context按user_id/thread_id查询lab_conversation_summaries与lab_conversation_messages
  → 计划服务读取study_plan_sessions与study_plans，冻结为TurnContext.plan_context
  → references汇集记忆事实、资料目录、知识摘录与会话参考
  → RequestContext._load把内容标为memory/material_index/knowledge_excerpt等来源
  → ContextAssembler按角色、当前请求、容量和来源装配，记录manifest
  → 主Agent看到当前要求和可用工具，按真实需求派发子任务
  → TaskManager为子任务绑定当前TurnContext + 最小tool_scope
  → 子Agent模型只能申请该scope允许的工具
```

以读取/保存笔记为例：`list_notes/search_notes` 仅产生当前项目目录/摘录 → 模型取得真实note_id → `read_note` 验证编号并从 `NotesRepository` 的项目Markdown读正文 → 返回内容及version → 回执入图消息、`tool:*`及`guard:note:*`。笔记正文并不是存在 `resume_jobs` 表里。

写入时：冻结原文/补充要求 → `ensure_write_allowed`、角色工具scope、参数契约 → `DurableContext.tool` 查询旧回执与operation身份 → `commit_note`/原项目业务服务校验 → 写项目notes下的Markdown并核对版本 → 保存真实saved/note_id/version回执 → 子Agent `submit_task_result` → manager保存结构化结果与来源 → 主Agent汇总 → `agent_turn_results`及 `lab_conversation_messages` 保存交付 → AppRuntime写UI消息与执行记录 → SSE回显。恢复时复用这份成果与回执，不从模型摘要制造成功状态。

练习、计划、文档等仍走原业务Repository/DocumentStore。当前改动没有把所有成果迁入一张恢复表，也没有把历史资料提升为新授权。

## 修改后的详细数据流二：运行中加入后续任务

```text
用户新文字 → POST /api/chat（默认 input_mode=auto）
  → AppRuntime/ConversationControl 在 RLock 下检查身份和当前 run
  → InputStore.enqueue 事务插入 conversation_inputs
      pending + 原始body + command_id + target_run_id/target_job_id
  → 发布 input_queued → HTTP 202
      当前历史/正文/trace不清空，也不提前写入下一轮UI用户消息
  → RunControl.notify_input 唤醒 wait_tasks
  → 下一模型/工具安全边界串行调用 resolve_live_input
      输入：当前真实要求 + 新用户消息；输出仅 queue 或 steer
      调用沿原模型/预算/UsageCallback，标签 usage:input_control
  → queue：CAS pending→queued，旧执行继续
  → 旧worker真正结束、工具/子任务收尾、归还ExecutionOwner
  → 公开done/空闲前先_settle_inputs处理旧run残余pending及停止保留
  → _after_worker幂等收尾并调用_dispatch_input
  → FIFO选队头，CAS→dispatching，按预留input_id启动新run
  → 此时才写UI用户消息、认领job/attempt、发布start
  → 输入running，后续输入等待关系绑定此run
  → 新任务结束，输入done，再派下一项
```

显式 `input_mode=queue` 不调用控制模型分类。跨会话新消息默认排队，不能修改别的会话的活动任务。停止当前队列中的第二项时，后续项也必须 held；不能仍绑定第一项旧 run 而在以后偷偷启动。首项启动失败时它变 blocked，余项 held，界面允许核对后继续或取消。

显式 `task_action=new/resume/restart` 优先于自动关系判断：忙时按动作排队，不再让控制模型把“新任务不要保存”解释成修改当前任务。待办状态保存故障时，运行会释放busy并暂停自动派发，明确继续或重启核对前不会被后续聊天带着执行。

存储恢复后，即使上一轮未能把数据库中的queued/pending改成held，空闲界面也提供“继续队列”。显式继续将未决pending交给后续正常输入理解，不把它丢在旧run上永久等待。

重启恢复将 pending/queued/steer/dispatching/running 都置 held。可能已经开始过的输入会核对原 command 对应 attempt；完成过的直接标 done，未完成的要求恢复对应 job，不能冒充全新任务再执行一次。

## 修改后的详细数据流三：运行中改变要求

1. auto 由 `resolve_live_input` 判断 steer，或调用方明确 `input_mode=steer`；可带 expected_run_id 防止界面过期时修改另一轮。只有当前同会话活动工作可被调整。
2. 输入持久化后 `RunControl.stop('steer')`。边界包括主 Agent 模型前后、调度工具前、专业 Agent 模型前后及业务工具前。**模型刚返回的旧写入批次也要重新过边界**。
3. 尚未开始的旧指令不会执行。已经开始的写工具继续沿原 `asyncio.shield` 等到真实回执落盘；manager.close 等子任务退出。取消不能把正在写文件的线程遗留在执行锁外。
4. 旧 attempt 记 cancelled，成果/回执保留；所有权归还后，steer 输入优先于普通 queued。重新 claim 同 job，新增 attempt/run，持久化 user_updates 和新增附件/图片引用。
5. 连续多条 steer 先登记全部限制；中间 attempt 预 stop，快捷学习模式/计划按钮入口同样先检查停止信号，因此不会抢先执行业务。
6. `prepare_followup` 对已固定目标的 steer 不再向模型询问 job。恢复包读取真实 supervisor/manager/tool 回执，新要求进入冻结 TurnContext.instruction_text；旧消息仅提供证据。
7. fresh graph 使用新分支，最新指针持久化；supervisor/manager 快照保存要求指纹。以后再恢复，跟进最新分支；若更新已落库但新快照尚缺失，先按更新重新规划。
8. 写入仍必须经过原业务校验。新要求“不保存”会约束后续写入，但不撤销先前已经完成的笔记；`write_outcome_unknown` 仍先核对、不能换 call_id 绕过。

## 修改文件与职责

| 文件 | 本次职责 |
|---|---|
| `companion_harness/input_store.py`（新增） | 输入持久队列、事务/CAS、去重、容量、用户隔离、重启恢复 |
| `conversation_control.py`（新增） | 繁忙输入接收、queue/steer派发、取消、held继续、worker收尾 |
| `app_runtime.py` | 拆分立即启动；保持job绑定；流式事件归属；接入队列生命周期 |
| `companion_harness/jobs.py` | 预留run_id；同job追加资料绑定，保留原revision/执行锁 |
| `agent_core/run_control.py` | 输入唤醒与串行安全边界，取消语义与事件不丢失 |
| `agent_core/live_inputs.py`（新增） | 窄权限语义关系判断；失败保留输入并暂停 |
| `agent_core/continuation.py` | resume/continue区分、steer固定目标、来源恢复及共同放弃收尾 |
| `agent_core/durable.py` | 累积要求、最新图分支、快照与要求兼容性；复用原写入回执保护 |
| `agent_core/runtime.py` | 主Agent边界、等待唤醒、当前request恢复、监督者/manager快照标记 |
| `agent_core/agents.py` | 专业Agent模型/工具边界，阻止过期模型响应直接写入 |
| `companion_harness/engine.py` | 在原正式执行入口装配恢复；快捷业务入口也检查停止 |
| `web_api/schemas.py`, `web_api/chat.py` | 输入模式/过期run参数，队列查询/取消/继续HTTP接口 |
| `web_api/security.py` | 拒绝请求后有限收尾小正文/分块流，避免Windows连接重置吞掉原错误响应；保留鉴权与体积限制 |
| `web/app.js`, `web/styles.css` | 忙时发文字、待办状态；start与旧done竞态处理 |
| `ui/pet_composer.py`, `ui/pet_composer_controller.py`, `ui/compact_chat.py`, `ui/runtime_bridge.py` | 桌宠忙时输入与发送防重入；引导完整网页操作队列 |
| `learning_eval/tests/test_session_control*.py`（新增） | 真实SQLite/HTTP/图/界面结合脚本模型的专项与极端测试 |
| `learning_eval/session_control_probe.py`（新增） | 三个真实模型分类冒烟样例；预算、日志与失败记录完整保留 |
| `learning_eval/verify_session_control.py`（新增） | 统一离线回归命令，输出完整日志与机器可读统计 |
| `learning_eval/sync_session_control_notes.py`（新增） | 核对下一课程编号并同步指定Obsidian；保存原面试笔记备份与校验哈希 |
| 相关既有测试夹具 | 适配后台完成事件及新queue行为，不降低正式工具安全规则 |

## 关键概念

- **幂等**：同一动作重发不会重复落地。command_id 去重输入；业务 operation 身份去重成果，两层用途不同。
- **CAS**：只有状态仍等于预期才更新。例如分类模型等待期间用户取消了输入，迟到的分类不能再停止主任务。
- **检查点**：可供执行器继续的状态，而非说明性摘要。本项目按图/调度/回执边界保存，不采用统一“每5至10步”计数。
- **安全边界**：允许重新判断下一步的时机，不能保证撤回已经发送给外部系统的操作。
- **要求指纹**：对已持久化要求计算SHA256，判断快照是否包含最新要求；它不是用户语义的智能理解或加密权限机制。
- **事件与事实**：HTTP 202 表示接收；SSE done 表示本轮结束；job.status/真实回执才说明业务是否完成。

## 验证方式与实际结果

最终统一回归：**273项全部通过，0失败、0错误、0跳过**，包含30项极端测试与真实SQLite/HTTP/SSE/Chromium/Qt验证。统一命令含21个测试模块，总耗时约208秒（以JSON统计为准）。Python编译、JavaScript语法与限定文件差异检查退出码均为0。

测试统一写在 `learning_eval/`，使用 `.venv-deepagents/Scripts/python.exe`。临时数据库和临时文件验证真实存取，不碰用户正式资料。Windows受限环境中部分asyncio/socketpair及原子文件替换受阻，使用获准的同机隔离测试运行，不能把环境挂起当成业务通过。

复现命令（项目根目录）：`./.venv-deepagents/Scripts/python.exe -m learning_eval.verify_session_control`。这条命令包括本批专项、浏览器/Qt、原恢复、工具协议、任务交接、预算与HTTP回归。真实分类单独运行：`python -m learning_eval.session_control_probe --live --fallback --output learning_eval/reports/另一个新目录`，避免覆盖旧失败证据。

已保留初始失败、针对性红测、修复后的完整日志；最终通过数量及任何残余失败以本次报告为准。脚本模型用来确定性制造“响应刚返回”“写入已开始”“done回调重入”等窗口；真实Chromium/HTTP/SSE和真实SQLite不等于真实模型语义正确率。

真实模型定向结果：当前主模型 `deepseek-flash` 三次请求均以 APIStatusError 失败，usage缺失，不能把显示的0 tokens当作免费或没有消耗。直接选用已配置备用模型的同三条queue/steer样例全部通过，完整usage为输入1604、输出153、合计1757 tokens，3次调用；没有执行业务工具。这只是语义分类冒烟，不是端到端真实模型任务评测，也不改变应用默认模型配置。

历史失败均保留：初始36项基线有2项失败；中途旧完成事件/工具scope/结构化交卷夹具不匹配也有失败；首轮271项有1项旧长步骤夹具失败。修复的是夹具与真实协议的对应关系，没有为了绿色结果删除原完成/成果断言。长步骤夹具改为15个不同查询，既能验证16次决策，也不会把15次相同读取当作合理业务去绕过精确重复限制。

长步骤夹具还明确由具有search_notes权限的research执行，不把learning角色的权限拒绝当成调度失败。该测试继续保持16次子模型调用、任务completed及笔记库无写入的原验证目标。

## 自己动手练习

1. 先运行 `python -m unittest learning_eval.tests.test_session_control -v`，跟踪一条 queued 输入从SQL到真正start的变化。
2. 在临时夹具里排A、B、C，停止自动启动的B；检查C为held，再发D验证C没有偷偷执行。
3. 阅读 `test_session_control_graph.py`，说明为什么写工具前和模型返回后都需要边界检查。
4. 在临时job写入新user_updates但保留旧supervisor，解释为什么恢复要重新规划，而不能执行旧model_done批次。
5. 对照 `tool:*` 的dispatched/done/unknown与实际笔记文件，说明“中断”为什么不代表“未执行”。

## 当前限制与后续建议

本次已实现的是会话层队列、最新安全检查点恢复与同job安全调整。调整通过安全停止和新attempt完成，并非暂停模型的内存后原地热修改。语义路由仍依赖模型，失败会保留输入等待明确处理，不能承诺任意表达都判断正确。

还未实现跨job任意依赖DAG、指定历史任意阶段的语义跳转、自动撤销已提交写入、强杀进程下所有外部副作用的精确一次语义。网页/桌宠忙时附件仍保留草稿，等待结束后发送；HTTP支持受控资料补充。完整队列管理在网页，桌宠提供状态和入口。

只问一句新问题不会默认授权恢复所有旧任务；重启和手动停止后也不擅自启动待办。模糊的多job选择继续沿有界候选、服务端校验和澄清路径。增加本课不代表你已经掌握这些概念，建议先完成上述临时工作区练习，再讨论更复杂的语义调度。
