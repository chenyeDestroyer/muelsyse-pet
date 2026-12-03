# 问题：计划参数错误被模糊反馈掩盖，Agent反复猜测与重试

日期：2026-10-26。对象：muelsyse-pet 当前工作区。本文记录真实源码链路；不把简历、外部回答或模型声称当实现证据。

## 先用生活例子理解

你去窗口提交表格，要求“填写几个笔记编号”，你却交了一个装着编号的盒子。窗口只说“办理失败，请检查表格、版本或服务”，你不知道该拆盒子，便不断换申请编号。正确做法是：表格写清楚格式，窗口指出哪一格错误，连续几次仍未修好就暂停办理；已经办好的其他事项不能被抹掉。

这里对应四件事：Schema定义形状，Validation校验结构，ToolMessage回传可行动的错误，运行时限制无进展重试。暂停不是模型在提示词中“答应不再重试”，而是程序不再准入后续调用。

## 问：原问题到底是什么？

用户提供的T13历史记录称：错误形如 `source_note_ids: {"item": ["py-self", "py-attr"]}`，应为 `["py-self", "py-attr"]`；一次运行7次创建参数错误、31次模型调用、236,400 Token仍未完成。这些数字是用户提供的历史诊断，本文没有用它们冒充本次复测结果。

本次源码确认：

1. `agent_core/tools.py` 原来声明 `stages: list[DocumentStage | dict | str]`。即使DocumentStage很严格，错误对象仍可从dict分支进入。对象是否结构正确，不会因为联合类型里“有一个严格模型”就得到保证。
2. `agent_core/plan_service.py::_stages()` 在来源字段不是list时抛普通ValueError；错误信息没有阶段下标。
3. `companion_harness/document_errors.py::tool_error()` 对普通ValueError只返回通用提示。直接回传所有异常正文也不合适，因为第三方异常和自定义校验器可能带输入、路径或服务内容。
4. 每次换operation_key会形成另一条工具错误身份。后来成功保存同一计划，如果没有准确解除旧的写前拒绝，主Agent仍会看到未解决错误。
5. 原有模型调用总预算、子Agent决策上限能兜底，但不能及时识别“同一个计划结构问题一直没修好”。

## 问：修改前，一条消息从意图到数据库怎样流动？

以下描述普通聊天建立计划的多Agent路径，真实路线按钮有单独分支。系统没有简历中“LLM+Embedding+Pattern三信号分类器”；不要为了讲项目而杜撰该模块。

### 1. 入口确定身份、保存原文

桌宠/网页由AppRuntime衔接Harness入口，`companion_harness/engine.py` 的会话适配通过 `workspace_for(repository, session_id)` 从可信仓库获得user_id、project_id、thread_id。模型不能用参数改成本人的其他项目或别人的身份。

`ProjectWorkspace` 装配笔记、计划、练习、学习记录、对话、资料、记忆仓库。`ProjectPaths` 负责路径：登记了自选项目目录时，计划业务库是 `<项目目录>/.companion/learning.sqlite`；兼容布局是 `<Harness根>/users/<用户身份哈希>/projects/<项目身份哈希>/learning.sqlite`。笔记正文在项目notes目录，用户记忆库是用户目录下memory.sqlite。Obsidian教学路径不是业务默认资料库。

适配器把真实UI消息编号作为message_id，导入所需历史。路线按钮先经过 `apply_ui_command`，可直接走经过授权的业务操作；普通聊天继续 `run_model_turn → run_turn`。`account_request` 分配request_id与UsageLedger，建立本轮请求目录与usage.jsonl。`AgentConversation.user` 保存用户原文。

### 2. 读当前事实，然后由主Agent理解请求与委派

`run_turn` 装配工具与TaskManager，载入角色、策略快照、记忆背景与知识候选。`run_saved_turn` 检查同一message_id是否已有完整回复，避免把已结束的消息当新请求重复执行。

构造TurnContext时，`PlanService.context(thread_id)` 调用snapshot：先查询 `study_plan_sessions WHERE user_id=? AND thread_id=?`，获得绑定plan_id；再按 `study_plans WHERE user_id=? AND plan_id=?` 读取JSON正文与revision。已有阶段、当前问题、用户自述与学习证据作为程序事实进入模型上下文，历史摘要仅作背景。

主Agent看到真实用户请求和角色工具目录，决定是否 `start_task(agent="learning", ...)`。TaskManager冻结本子任务的TurnContext。learning角色的Deep Agent循环获得study_plan等业务工具。研究笔记时，按需调用search_notes/read_note；这些来源读取不等于计划已经保存。

### 3. 工具申请经过权限检查，但宽泛dict放过错误形状

模型输出study_plan的JSON参数，例如action=create、goal、stages、operation_key。`ScopedTools.awrap_tool_call` 检查角色白名单和本轮写入权限，然后记录tool_started。存在持久化任务时走 `DurableContext.tool`，否则直接执行工具。

工具框架根据Pydantic生成的schema验证。原来DocumentStage不匹配后，dict分支仍然匹配，所以source_note_ids包装对象进入Python函数。study_plan把参数转交PlanService.operate。

### 4. 意图核对和幂等读取先发生，阶段形状检查较晚

PlanService先核对用户/会话、写入权限、operation_key，再计算操作指纹与event_id。对create通常是 `lab-plan:create:key:<operation_key>`，确认/推进等动作还有按真实message_id去重的规则。

仓库查询 `study_plan_events WHERE user_id=? AND thread_id=? AND event_id=?`，有相同已成功操作则复用回执。没有回执时，读取当前计划快照，`plan_intent.interpret` 把真实用户原文、候选动作、当前计划、已保存问答送给语义核对模型。该模型只解释授权和自述，不能决定跳过版本检查。

旧实现通过model.invoke同步调用。正式工具本身在线程中运行，所以普通无共享预算路径可以调用；但本项目的EpisodeBudget明确禁止同步模型路径。实际受预算保护的测试因此抛BudgetExceeded，随后又被通用工具异常包装，掩盖了真正停止原因。

在 `workspace.once` 的写锁内，save闭包重读当前计划与版本，构造候选草案；此时才调用 `_stages`。看到source_note_ids不是列表，抛ValueError，尚未进入计划commit。工具层只回通用提示，模型换写法、换编号继续。

### 5. 如果参数合法，真正的数据库提交是什么？

`StudyPlanRepository.commit` 开启 `BEGIN IMMEDIATE`，再次查询幂等事件并核对会话revision和计划revision。计划变更时向study_plans写入JSON data、新revision、更新时间；向study_plan_sessions写入当前计划绑定、mode、intake_active、新revision；向study_plan_events保存本次result。关联练习时另处理study_plan_practices和对应练习绑定。

这些SQL在同一个数据库事务中提交。之后workspace.once保存receipts.json作为外层操作回执。SQLite和JSON文件不是跨文件原子事务；不能把它讲成分布式事务或任何故障下都绝不重复。

成功工具回执包含saved、plan_id、status、revision、stage_index。ScopedTools收集实际回执，子任务交给主Agent，完成性检查区分completed/incomplete，最后对话正文和结构化执行结果保存。工具返回saved表示草案保存，status=draft不等于用户已经确认生效。

## 问：修改后的数据流哪里不同？

```text
真实用户请求
  → 可信工作区绑定、原文保存、读取会话/计划/历史
  → 主Agent理解请求并委派learning（single模式直接调用同套工具）
  → 模型依据PlanStage/StagePatch生成参数
  → 请求级修复预算检查
  → 角色与用户权限检查
  → study_plan完整输入schema预校验
       ├─ 错误：不进业务工具，不调意图模型，不提交计划
       │    → 安全字段路径反馈 → 共享失败计数+1
       │    → 未达3次：允许模型按提示修正
       │    → 达3次：停止本轮，incomplete/tool_repair_exhausted
       └─ 合法：进入工具函数，规范化明确字段
            → PlanService纯结构复核（保护绕过工具直接调用的入口）
            → 幂等事件查询、当前计划读取
            → 同步工具线程把意图模型请求提交回所属异步事件循环
            → model.ainvoke，共享预算准入与实际usage结算
            → 意图允许后，在写锁内重读与核对版本
            → 普通阶段规范化；PDF仍验证DocumentStage和真实资料依据
            → SQLite事务：计划 + 会话绑定 + 操作事件
            → 成功回执，清除同一目标已修复的前置拒绝
            → 主Agent汇总、完成性检查、保存本轮结构化结果
```

结构预校验不意味着“全请求没有任何数据库读取”：入口装配已读过会话和计划。准确说法是：错误结构不进入本次业务工具执行、不触发意图模型、不写入计划业务记录。

### 参数契约

普通stages使用 `list[PlanStage | ShortText]`（带1～12项限制），保留已有简单文字阶段；文字必须是1～200字的标题，不能把整段结构塞成长字符串绕过校验。PlanStage中的source_note_ids严格是最多20个非空字符串。StagePatch明确列出可局部修改字段，不再暴露任意dict。未知字段会拒绝。

仍保留对象/字符串联合类型，这是明确的兼容需求。问题不在anyOf本身，而在无字段约束的object逃生通道。PDF的day、source_sections、analysis_id、duration_days与已读章节、版本、覆盖范围验证继续由完整文档契约处理。

### 错误协议

```json
{
  "ok": false,
  "error": {
    "code": "invalid_parameters",
    "fields": [{
      "path": "stages[0].source_note_ids",
      "message": "必须是字符串列表，例如 [\"py-self\", \"py-attr\"]，不能是对象或裸字符串",
      "type": "list_type"
    }],
    "repair_budget": {"failures": 1, "limit": 3, "remaining": 2, "stopped": false}
  }
}
```

数组元素错误还会定位到 `stages[0].source_note_ids[1]`。对象分支已经给出内部错误时，过滤联合类型里无关的“整个stage必须是字符串”，避免两个方向相反的修正建议。未知底层异常仍保持通用安全提示。

框架默认ToolNode可能先把校验异常转成包含完整参数的文本，所以只修改tool_error不足够。ScopedTools在handler之前校验计划schema，捕获ValidationError后自己生成安全ToolMessage。

### 重试与停止

PlanRepairGuard挂在本请求TaskManager上，不挂在单个子Agent上。不同子任务、调用编号和operation_key共用计数；current/read、begin/ask及其他工具成功不清零。只有create/revise/edit_stage/insert_stage真正保存阶段内容，才清零未耗尽的连续计数。3次失败表示首次错误加两次修正机会。

目前计数范围明确是study_plan的invalid_parameters结构错误，不是所有失败、所有业务拒绝或所有工具的通用熔断。网络临时失败仍遵循原tool_policy；需要用户补信息的业务拒绝不冒充结构错误。

达到阈值后，在后续模型调用/工具调用前由程序抛ToolRepairLimit。single和multi入口都返回incomplete/tool_repair_exhausted。主Agent不再另花一轮模型调用决定要不要停止。已有成果回执保留。新的真实请求有新的修复预算；本次没有做跨进程、跨请求的永久封禁计数。

BudgetExceeded属于控制流异常，直接传播到预算停止处理器，不能转成“模型再猜一次参数”的反馈。

## 问：改了哪些文件，职责分别是什么？

| 文件 | 本次职责 |
|---|---|
| agent_core/plan_schema.py | 普通阶段与局部修改的类型契约、服务入口纯结构复核 |
| agent_core/tools.py | 工具公开schema替换宽泛dict、类型对象转业务字典 |
| agent_core/plan_service.py | 在意图模型前执行结构复核 |
| companion_harness/document_errors.py | 安全字段路径、固定说明、去掉联合类型无关分支错误 |
| agent_core/tool_repair.py | 请求共享结构错误预算、停止结果与实际回执 |
| agent_core/agents.py | 预校验、安全反馈、计数、修复旧错误、预算异常传播 |
| agent_core/runtime.py、single.py | 主子执行入口响应修复预算停止 |
| agent_core/plan_intent.py | 同步工具线程通过所属异步循环调用意图模型，共享预算 |
| learning_eval/tests/test_plan_parameter_repair.py | 结构、反馈、真实临时库、单/多Agent脚本流程、预算边界回归 |
| learning_eval/tests/test_plan_agent_flow.py | 脚本模型支持异步意图调用，仍为模拟验证 |
| learning_eval/tests/test_unified_study_plan.py | 测试替身补齐TaskManager的tasks属性，适配当前运行时 |
| learning_eval/plan_parameter_probe.py | 真实MiniMax、合成资料、故障注入、逐轮真实库快照与用量 |

工作区已有大量其他修改；本次未重置它们。练习工具等并行发生的其他改动不能全部归功于本次计划参数修复。

## 问：怎样验证？

离线回归使用临时SQLite和真实工具/图执行，模型响应由脚本控制；不能把它称为真实模型表现。真实探针使用配置中的MiniMax API，主Agent、子Agent、意图核对均走实际模型，发送的是评测合成资料，不发送真实用户笔记。

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_plan_parameter_repair
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.plan_parameter_probe --live --case repair-single
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.plan_parameter_probe --live --case persistent-multi
```

自然T13使用原始四轮；故障专项额外明确基础和字段要求，在工具边界把一次或持续的正确/候选调用改成错误对象。它检验真实模型收到错误后的恢复与运行时停止，不表示MiniMax自然产生了三次同样错误。每组有独立数据库、模型调用上限、Token上限和时间上限。

实际结果见本文末尾“本次验证记录”，以保留下来的report.json、events和数据库快照为依据。

## 问：面试时怎样讲取舍？

不要说“给提示词加了严格要求，问题就解决了”。可以说：我沿工具schema、服务层、异常协议和调度器追踪一个计划创建失败，发现宽泛dict绕过了嵌套校验，异常转换丢失字段路径。把检查提前到模型意图调用之前，用结构化安全错误闭合修复反馈，并在请求级设置三次结构错误上限。通过真实MiniMax故障注入检查能否修复和能否停止，而不是靠延长超时。

新增的异步意图桥接解决了预算与旧同步调用不兼容的问题。它保留同步业务仓库，没有为此重写整个计划服务，也没有引入Redis、队列或额外Agent。

本次不宣称找到统计意义上“最优阈值”；3次是明确而保守的工程选择。小规模单次真实运行只用于发现问题和验证行为，不能推出准确率或稳定Token节省百分比。

## 学习目标与自己动手

学习目标：能区分schema与业务授权，能解释为什么错误结构不应该消耗意图模型调用，能从实际回执证明保存而非相信助手文字。

1. 在隔离测试里把source_note_ids依次换成对象、裸字符串、含整数的列表，预测错误路径再运行。
2. 让脚本模型连续三次换operation_key，中间插入current，观察为何没有重置计数。
3. 第一次错误后修正为字符串列表，读study_plans和study_plan_events，检查是否只有一次真正创建。
4. 找到原文、TurnContext、plan_intent payload、study_plan_events中的指纹与result，沿同一个request_id解释一次实际执行。
5. 区分draft保存成功、confirmed/active生效、学习阶段完成、知识掌握四个不同结论。

当前限制：没有通用业务无进展检测；跨请求继续会重置错误预算；普通字符串阶段仍保留兼容；PDF来源内容真实性由原有资料核验负责；SQLite与外层JSON回执不是跨介质事务；不能通过本次测试证明所有学习流程、模型和并发场景都已可靠。

## 本次验证记录

### 真实MiniMax结果

模型：MiniMax-M3.1-Flash。下表是实际请求账本记录的调用与Token总量，包含路由、子Agent、意图核对等调用；不是金额。每组只跑一次，不构成准确率或统计显著的成本对比。

| 测试 | 实际结果 | 模型调用 | Token |
|---|---|---:|---:|
| 最后一批：single，一次结构错误注入 | 指出字段后修正，真实数据库保存draft，completed | 6 | 53,368 |
| 最后一批：multi，一次结构错误注入 | 结构已修正；后续意图核对拒绝，达到14万Token准入预算，incomplete | 19 | 129,992 |
| 最后一批：multi，持续结构错误注入 | 3次拒绝后tool_repair_exhausted，无draft写入，符合停止预期 | 9 | 66,588 |
| 自然原始T13，多Agent四轮尝试 | 前两轮完成；第三轮触发24万Token准入预算，未运行第四轮 | 30 | 231,773 |
| 自然原始T13，单Agent四轮尝试 | 草案保存；第二轮确认已生效，但练习阶段关联失败，未继续后两轮 | 17 | 180,726 |

最后一批报告：`E:\LangChain\muelsyse-pet\learning_eval\reports\plan-parameters-20261026-175748-7ed670\summary.json`。各子目录report.json包含逐轮输入、输出、事件、真实数据库快照、用量及源文件哈希。此批之后仅补充了“成功编辑另一个stage_id不能解除原阶段失败”的恢复匹配约束，该边界由离线测试验证，没有额外宣称真实模型已覆盖。

自然多Agent和中间版本报告：`learning_eval/reports/plan-parameters-20261026-174656-58d964/`。其中一次错误single成功为10次/77,578 Token，持续错误multi停止为11次/95,571 Token。自然single报告：`learning_eval/reports/plan-parameters-20261026-175101-764487/`。

最初一批在同步意图模型调用与共享预算不兼容时被主动停止，控制台证据保留于 `learning_eval/reports/plan-parameter-live-console.txt`，不能当成完整验收，也没有据此放宽预算。

最后两批的数字差异受生成随机性、内容长度、工具选择等影响。不能声称仅过滤了一条错误信息就稳定节省了固定百分比Token。实际证据支持的是：明确反馈可帮助修复；程序能够硬停止持续结构错误；所有正常学习流程并未因此全部通过。

### 两个独立的数据流缺口

1. 多Agent的一次错误专项中，模型已经生成合法source_note_ids列表，但 `plan_intent` 收到的是候选参数、用户原文、当前计划和问答，没有完整的可信读取证据。它把候选笔记ID和内容当成未经确认的信息拒绝。建议下一步把“用户是否授权规划”与“来源是否实际读过”分工：前者由语义核对解释，后者使用程序已有读取回执校验。此处仅为设计建议，本次没有简单放行所有来源。
2. 自然single T13第二轮，计划confirm已写成active，但后续练习工具仍报plan_not_active，最后link_practice又失败。这说明同一轮内确认后的最新计划与练习阶段判定存在需要继续追踪的状态传递问题。不能因最终回答说“已确认”就将整轮标成完成。本次未修改练习阶段状态流。

因此，本次推荐保留的最小改动是：明确schema、结构前置、安全反馈、请求级停止、正确传播预算停止、让意图调用进入已有异步预算。没有换框架、增加Agent、放宽超时或改项目默认执行模式。

### 离线验证

先观察失败再修复：四项初始参数/反馈失败、两项重试流程失败、两项异步意图/预算传播失败，以及联合类型噪声、长字符串绕过、begin清零和跨stage错误解除的专门失败均已复现；随后做针对性回归。

最终针对性回归：68项全部通过，实际耗时35.612秒。包括新增参数修复、计划主子流程、统一计划、工具恢复与原结构修复回归。命令输出保留于 `E:\LangChain\muelsyse-pet\learning_eval\reports\plan-parameter-targeted-final.txt`。这68项是离线验证，不是68个真实MiniMax用例。

较宽关联回归曾运行114项，出现1项练习工具错误field期望为topic但实际为question的失败，证据在 `learning_eval/reports/plan-parameter-final-regression.txt`。该测试及练习恢复模块在共享工作区中另有改动；本文不把它算作计划参数修复通过，也不宣称全仓测试全绿。此前的中间回归结果保留在同目录相应txt中。
