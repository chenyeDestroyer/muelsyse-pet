# lesson 210 面向 Agent 开发实习的源码学习目录

日期：2026-11-05。源码锚点：HEAD 86eec16，工作区存在大量未提交修改；本大纲以本机当前实现为准，特别是 request_pipeline.py 与 coordination.py 的新命名。提交号不能单独代表当前交付版本。

## 目标与使用方法

目标岗位：Python 后端方向的 Agent / LLM 应用开发实习。课程围绕请求、工具、协作、资料、记忆、业务保存和评测组织。按场景读取代表性函数，遇到调用再追下一层。每课为“大纲”，不表示学习者已掌握。Qt 渲染、OCR 模型内部、底层网络协议实现、全部历史兼容路径暂缓。

学习目标是独立解释、修改和验证。每课结束留下一张数据流图、一份运行证据和一个亲手完成的小修改；测试使用临时项目，真实模型费用由主动选择的运行产生。不要把读过源码等同于完成开发。

## 前置基础：和第 1～3 课同时补

- Python：列表/字典、可变对象、名称绑定、函数参数/返回值、类和实例、self、继承与组合、装饰器、闭包、异常、上下文管理器。
- 后端：JSON、HTTP 请求/响应、WebSocket、路由、参数校验、日志、SQLite CRUD/事务、Git diff 与回退。
- 异步：async def、await、create_task、Queue、Semaphore、取消、超时；事件循环与 Agent 决策循环分别理解。
- LLM：messages、角色、tool schema、tool_calls、工具结果、上下文长度、token/费用、流式输出。

## 第 1 课：用户的一句话如何进入 Agent（必修，大纲）

问题：哪些对象启动时创建？消息在哪一层转成业务调用？

主链：桌面发送消息 → RPC 网关 → chat → submit → 后台执行 → execute_request → 返回结果事件。忙碌时的排队/调整分支先知道入口。

阅读步骤：
1. `main.py:main`：输入配置，创建 AppRuntime/WebService，输出运行中的应用。
2. `web_api/rpc.py:RpcGateway.serve/dispatch`：输入 JSON-RPC，校验并转业务路由；只读接收、校验、分派段。
3. `web_api/chat.py:chat`：输入 ChatRequest/service，调用 runtime.submit，返回 run_id。
4. `conversation_control.py:ConversationControl.submit` → `app_runtime.py:_submit_now/_run`：输入用户消息，安排执行并调用 runner。
5. `companion_harness/request_pipeline.py:execute_request`：输入会话与原文，准备身份/资料并执行，返回结果字典。

验收：不看源码画出以上五步；在 chat 与 execute_request 断点看到同一用户正文。选读 `learning_eval/tests/test_rpc_transport.py`。暂缓 Uvicorn、Qt 和 ASGITransport 库内部实现。

## 第 2 课：模型如何提出工具调用并利用结果（必修，大纲）

问题：模型究竟输出什么，函数由谁执行，什么时候结束？

主链：查笔记 → 模型收到工具说明 → tool_calls → 参数校验/执行 → ToolMessage → 再次调用模型 → 最终答案或预算终止。

阅读步骤：
1. `agent_core/agents.py:load_model`：输入配置，输出模型客户端；区分创建客户端与请求模型。
2. `agent_core/single.py`：沿实际单 Agent 执行入口，跟踪消息、工具调用和终止分支。
3. `agent_core/tools.py` 中 search_notes/read_note → `notes_repository.py`：工具参数进入真实搜索/读取，返回内容和编号。
4. `agent_core/model_lifecycle.py`：观察客户端何时关闭。

验收：独立写一个包含两个只读工具、参数错误反馈和轮数上限的小 loop；用模拟模型验证“搜索→读取→回答”。选读单 Agent 相关回归测试，先确认当前断言是否仍适合当前契约。暂缓多 Agent，交给第 4 课。

## 第 3 课：工具如何安全、可靠地执行（必修，大纲）

问题：工具说明、参数校验、角色权限、真实保存证据各由谁负责？

主链：收到工具请求 → 选定工具菜单 → 校验参数和作用范围 → 调用仓库 → 返回结果或可处理错误。

阅读步骤：
1. `agent_core/tool_catalog.py:build_tool_catalog/task_tools`：输入角色能力与任务范围，输出可用工具。
2. `agent_core/agents.py:ScopedTools`：跟踪工具调用包装和回执记录。
3. `agent_core/tools.py` 与 `companion_harness/tools.py:build_extra_tools`：输入绑定工作区，产出业务工具函数。
4. 沿 read_note 跟进 `notes_repository.py` 的读取；沿一个保存工具跟进实际仓库校验。

验收：亲手加一个只读工具，跑通有效参数、错误参数、无权限三种情况；解释 JSON 合法与业务操作成功各自如何判断。选读 `learning_eval/tests/test_tool_contracts.py`、`test_task_contract.py`。暂缓全部业务工具穷举。

## 第 4 课：多 Agent 怎样派发、并发和交付（必修，大纲）

问题：主模型怎样选择角色？子任务为什么能并发？部分失败怎样反馈？

主链：用户同时查笔记与学习记录 → 主模型提出 start_task → manager.start → _execute → runner → 子 Agent 工具循环 → _finish → queue → 主模型汇总。

阅读步骤：
1. `companion_harness/request_pipeline.py:run_turn`：输入本轮配置，创建 TaskManager 并用 make_runner 注入执行函数。
2. `agent_core/coordination.py:manager_tools/_run_supervisor`：模型看到调度工具，程序处理返回调用。
3. 同文件 `TaskManager.start/_execute/_finish/wait`：记录任务、等待依赖和并发名额、收集结果。
4. `agent_core/agents.py:make_runner` 内的 execute：输入角色/任务/id，创建 Deep Agent 状态，返回结构化交付。
5. `agent_core/task_contract.py`、`task_dependencies.py`、`task_handoff.py`：选择一项部分完成案例追踪交付要求与依据。

验收：能画出 model、manager、workspace、runner 的引用关系；日志证明两个独立任务执行时间重叠；解释串行依赖、单任务失败、预算耗尽。选读 `learning_eval/tests/test_task_dependencies.py`、`test_task_handoff.py`。性能优劣在第 8 课测量。

## 第 5 课：记忆怎样进入下一轮，项目间如何隔离（必修，大纲）

问题：新建客户端/工作区后为何仍有历史？角色切换与项目记忆怎样区分？

主链：用户第二轮提问 → 会话与项目身份绑定 → 读取历史/结构化记忆 → 按预算组装输入 → 模型回答 → 按规则更新记忆。

阅读步骤：
1. `request_pipeline.py:workspace_for/run_turn`：输入可信会话身份，准备工作区和参考资料。
2. `session_memory.py:memory_context`：输入会话与问题，输出有界历史参考。
3. `companion_harness/memory.py:MemoryStore.context/learn`：查作用域、提取与更新逻辑。
4. `agent_core/context_assembly.py` → `context_compaction.py`：跟踪候选资料、输入预算、压缩和证据引用。

验收：临时项目 A 保存偏好，再在 A 和 B 查询，核对来源和范围；解释聊天历史、用户事实、学习状态的差别。选读 `learning_eval/memory_journey.py` 和相关测试。暂缓所有记忆维护策略。

## 第 6 课：资料如何变成可检索证据（必修，大纲）

问题：文档怎样分块？关键词/向量/RRF/rerank 各做什么？

主链：导入测试文档 → 解析/分块 → 索引 → knowledge_search → 混合检索 → 可选重排 → 返回来源证据 → 回答。

阅读步骤：
1. `companion_harness/document_tools.py`、`document_store.py`：跟踪一次资料准备和读取。
2. `knowledge_ingestion.py:index_prepared` → `knowledge_chunking.py`：输入解析内容，输出索引资料。
3. `knowledge.py:KnowledgeStore.search`：输入 query/范围/可选向量配置，输出有编号的分块；核对可选能力的实际配置。
4. `knowledge_scoring.py` 与 `knowledge_reranking.py`：追踪词项排名、融合和可选重排。

验收：做一个小检索集，包含精确词、同义表达、无答案；区分检索召回失败、上下文选取失败和回答失真。测 Recall@k、引用支持情况及延迟。选读 `learning_eval/retrieval_teaching_experiment.py`；暂缓 OCR 模型内部与全部 PDF 修复分支。

## 第 7 课：学习任务如何真实保存与恢复（必修选一条深入，大纲）

问题：保存回执怎样核验？重试为什么不会重复建题？job 与子任务有什么区别？

主链：用户要求一道题 → practice 工具 → 工作流校验 → 仓库保存 → 返回真实编号；重复/失败/继续执行走相应分支。

阅读步骤：
1. `agent_core/tools.py:practice_records` → `practice_workflow.py`：输入用户任务参数，校验并保存业务数据。
2. `practice_repository.py`：查看实际 SQLite 数据与保存方法。
3. `agent_core/plan_service.py`：了解题目怎样关联计划；先关注普通练习与计划练习边界。
4. `companion_harness/jobs.py`、`agent_core/durable.py`：沿一次恢复执行观察 job、尝试、检查点与幂等记录。

验收：在隔离数据中重放同一保存操作，核对条目数量、编号和状态；取消后核对已提交写入。选读 `learning_eval/tests/test_resume_execution.py`。暂缓全部恢复 UI 与数据库迁移。

## 第 8 课：怎样证明架构效果（必修，大纲）

问题：为什么需要多 Agent？何时单 Agent 更合算？

主链：选择同一案例 → 复制同样初始资料 → 单/多串行/多并行执行 → 保存轨迹和业务状态 → 独立评分 → 比较质量、成本和延迟。

阅读步骤：
1. `learning_eval/ablation.py:arm_specs/prepare_pair`：输入配置和案例，输出隔离实验分组。
2. 同文件 `_run_pair/run_pair`：观察各组怎样进入相同正式能力。
3. `business_snapshot/compare_states` → `benchmark_scoring.py:hard_checks/judge_answer`：分别核验业务事实与回答质量。
4. `agent_core/usage.py`、`usage_journal.py`：核对请求与子任务用量如何归集。

验收：固定模型/资料/预算做配对重复测量；分简单任务、独立并行任务、顺序依赖任务看结果。报告成功率、质量、耗时、token 与估算费用；没有可核验改进就如实写“收益尚未证实”。选读当前报告及失败轨迹，不把旧报告当作当前版本证明。

## 第 9 课：Agent Skills 如何渐进加载（加分；简历写了就必修）

问题：为什么不能把所有流程说明都塞进提示词？Skill 怎样匹配、加载、约束任务、参与恢复和成本归因？

主链：启动只扫描 Skill 元数据 → 主 Agent 根据任务选择 0～2 项 → 按需读取完整 `SKILL.md` → 将 `skill_id` 绑定到 `start_task` → 子 Agent 只得到绑定 Skill → 检查点锁定版本和内容哈希 → usage 按 Skill 归集调用与 Token。

阅读步骤：
1. `agent_core/skill_registry.py`：跟踪 `SKILL.md` 元数据、版本、内容哈希和安全资源路径。
2. `agent_core/skill_runtime.py`：观察激活上限、重复激活、角色与工具范围校验。
3. `agent_core/coordination.py`、`agents.py`、`single.py`：分别核对任务绑定、多 Agent 定向加载与单 Agent 按需加载。
4. `agent_core/skill_metrics.py`、`usage.py`：核对调用开始时如何冻结 Skill 归因，以及失败、取消和中断怎样保留账本。
5. `learning_eval/skill_pilot.py`：理解同模型、同输入、同预算的开关对照。

验收：普通解释任务不应误触发 Skill；学习计划正例应命中 `learning-plan`；未绑定子 Agent 不能读取其他 Skill；恢复时版本或哈希漂移必须阻止继续；共享主 Agent 调用不能重复计费。当前 62 项相关离线回归通过；一次 MiniMax pilot 验证了零误触发和正确命中，但计划案例两组都因预算耗尽未完整交付，因此不能声称 Skill 已提升成功率。

## 投递门槛与进度

现在即可搜集岗位并整理简历草稿。优先读 1～4、6、8 课；能独立完成以下事项后，可以开始有针对性的应用开发实习投递，同时继续学习 5、7、9。

- [ ] 5 分钟讲清一条请求、一次工具循环、一个子任务交接。
- [ ] 独立写小 loop，新增工具并验证错误输入。
- [ ] 跟踪 SQL/文件核对一次真实读取或保存。
- [ ] 解释检索链，并定位一次未命中。
- [ ] 看日志定位模型、工具、权限、状态或存储问题，亲手修复一项。
- [ ] 公平对比单/多 Agent，说明适用条件与成本，承认未证实的结论。
- [ ] 项目中自己设计、修改、测试的部分有清楚记录；AI 辅助生成与个人贡献能区分。

这些是准备度检查，不能保证录用。岗位的年级、可实习天数、地点等另外核对。Python、SQL、Git、基本数据结构/算法和 LLM 基础需要项目之外练习。算法研究岗通常还需更强机器学习/训练或论文能力。

## 岗位参考及范围

2026-11-05 检索到的小红书官方 AI Agent 研发实习生页面提到 Tool Calling、RAG、Workflow：https://job.xiaohongshu.com/campus/position/21231 。数势科技官方算法实习页面包含 Agent/RAG 应用、Python、数据处理与测试：https://www.digitforce.com/jobinfo/12 。它们只是学习方向参考，职位状态与具体要求以投递时页面为准。

研究型参照：上海人工智能实验室 Agent 算法研究实习要求还涉及论文、机器学习和实验能力：https://www.shlab.org.cn/joinus/detail/7674925567683250474?mode=campus&subject=7538649065812363566 。据此，本路线优先匹配工程应用型目标，不能推导成已满足研究型岗位。

## 本次改动与验证

本目录后来补入了 Agent Skills 实现与验证入口。当前已经完成注册、渐进加载、任务绑定、权限隔离、恢复哈希校验和 Skill 级账本；62 项相关离线回归通过。真实 MiniMax pilot 属于小样本功能验证，不等于质量提升证明。

所有章节当前为大纲，后续可以逐课展开。遇到文件或原理看不懂时继续提问；每次先选一条场景主链，不同时打开全部辅助模块。

## 简历定向阅读补充：第一版 muelsyse-pet 项目

本补充最初依据《李承叶_Agent开发实习生_第一版.docx》定位项目证据；本轮以优化版为底稿另存 Agent Skills 版本，不覆盖原文件。这里只定位本仓库的 muelsyse-pet 项目；第二个 Agent Runtime Harness 项目尚未定位其独立仓库，不能用本仓库同名概念代替它的实现证据。

### 简历第 1 条：多 Agent 协作与工具治理

沿第 4 课学习 `coordination.py:manager_tools/TaskManager.start/_execute/_finish/wait` → `agents.py:make_runner/ScopedTools` → `tool_catalog.py` → `task_dependencies.py` 和 `task_handoff.py`。

然后专项阅读 `agent_core/tool_repeat.py:ReadSingleFlight.run/ExactReadRepeatGuard.admit`，以及 `agents.py:ScopedTools.awrap_tool_call` 中 read_flights 的接入。当前 Single-flight 只合并同一轮相同笔记的重叠 read_note，key 包含请求编号、读取代际、笔记版本戳和参数。不能泛化为所有只读工具均合并。任务结束移出 pending；shield 对等待者取消与共享执行有区别。另读 `tool_repair.py` 与 `execution_limits.py`，区分模型纠正参数、重试、重复调用拦截与总预算。

自测：两个 research 同时读同一笔记，底层执行几次？一方取消怎么办？为什么不能把写入工具直接套进同一机制？只读共享与长久缓存有什么区别？

### 简历第 2 条：学习记忆与上下文管理

阅读 `learning_observations.py` → `learning_repository.py` → `record_search.py` → `record_sources.py`，跟踪来源原文、纠正与学习状态；阅读 `practice_repository.py`、`agent_core/practice_workflow.py`，对应原题、作答、批改记录。再读 `companion_harness/memory.py`、`session_memory.py`、`agent_core/context_assembly.py`、`context_compaction.py`，对应长期记忆和模型输入装配。

自测：用户问过等于掌握吗？用户改口后如何防止旧记忆继续生效？同名多个记录怎样定位？压缩后的正文如何回查，tool_call_id 的配对怎样保持？长只读内容的压缩与整轮历史摘要分别在哪里？

验证入口：`learning_eval/memory_journey.py`，结合 `tests/test_memory_journey.py`、`test_learning_observations.py`、`test_context_compaction_safety.py` 阅读。先看一项纠正案例的输入、数据库变化、实际引用与评分，再看所有案例。

### 简历第 3 条：混合检索与重排

主链：`knowledge_ingestion.py` → `knowledge.py:KnowledgeStore.search` → `knowledge_scoring.py` → `knowledge_reranking.py:rerank/_order`。补读 `learning_eval/retrieval_teaching_rank.py`、`retrieval_teaching_diagnostics.py:frozen_cases`、`retrieval_teaching_dedicated.py`。

自测：BM25 为什么能匹配关键词？向量负责哪类语义匹配？RRF 融合的是名次还是原始分数？reranker 的输入输出是什么？漏召回能否靠重排补救？超时如何退回？开关关闭与未配置时实际使用哪条路径？

数字核验：已读到 `learning_eval/reports/retrieval-teaching-qwen8b-20261027-v1/report.md`，追加 12 题 original_rrf/bm25_rrf 首条命中 50%，Qwen 专用重排为 83.3%，即 6/12 → 10/12。简历写 11/12，目前未找到支持该数字的原始报告。应找到其他对应批次再引用，或将简历对齐已核验报告。首批 18 题原检索已全部命中，追加 12 题属于探索性复杂问法；不能推广成整体业务准确率。该报告记录真实服务调用回执后的诊断，对“离线诊断”一词应说明具体实验环境与服务调用方式。

### 简历第 4 条：Agent Skills 渐进式能力加载

沿第 9 课阅读 `skill_registry.py` → `skill_runtime.py` → `coordination.py:start_task/TaskManager` → `agents.py` 和 `single.py` → `skill_metrics.py` 与 `usage.py`。三个代表性 Skill 位于 `skills/material-ingestion`、`skills/learning-plan`、`skills/practice-feedback-loop`。

自测：为什么启动时只读取元数据？什么时候才加载正文？`skill_id` 为什么不能扩大角色权限？子 Agent 怎样只得到绑定 Skill？暂停后为什么要校验版本和内容哈希？路由、独占与共享调用如何避免重复计费？一次 pilot 能证明功能可运行，但为什么不能证明成功率提升？

### 简历第 5 条：业务评测与验证

优先读 `learning_eval/memory_journey.py:evaluate/journey_check` → `benchmark_scoring.py:hard_checks/judge_answer` → `judge_protocol.py`；对照实验读 `ablation.py`；用量读 `agent_core/usage.py` 与 `usage_journal.py`。评委输出必须结合可核验事件、来源和业务状态。

自测：模拟测试、真实模型测试分别证明什么？程序完成状态与业务质量评分如何分开？自动评委可能怎样误判？费用是否包含子 Agent、记忆提取和重排？重复次数及失败样本如何展示？

“119 项相关本地回归”需要对应测试命令、报告、日期、版本和通过/跳过/失败数量。本轮针对当前报告目录的定向检索尚未定位该汇总，保持待核验。不要拿最近其他批次的测试数字替代。

### 简历范围校准

当前产品已采用桌面窗口承载前端及 WebSocket JSON-RPC，简历中的“桌宠和网页”适合说明前端技术来源；描述当前交付形态时可用“桌宠与桌面应用界面”。

优先顺序：基础与一条请求 → 单 loop/工具 → 多 Agent → Single-flight/预算 → RAG 与重排指标 → 学习记忆/上下文 → 配对评测 → Agent Skills 渐进加载。Agent Skills 已写入新版简历，面试前需要达到第 9 课及本补充的解释标准。

本补充最初是源码阅读路线；本轮已补做 Agent Skills 离线回归和一次真实 MiniMax pilot。pilot 证明了普通问答零误触发、计划正例正确命中，但两个计划实验臂都因预算耗尽失败，不能据此宣称质量或成功率提升。
