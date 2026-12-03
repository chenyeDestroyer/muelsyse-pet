# 问题：题还没生成，另一个 Agent 已保存了另一份题干

日期：2026-10-26。本课对应 muelsyse-pet 的实际主子 Agent 实现。正文解释本轮改动；末尾验证记录区分真实模型、受控测试和当前限制。

## 学习目标：先用一个生活例子理解

把 practice 想成命题老师，把 learning 想成资料管理员，把主 Agent 想成协调员。

错误的合作方式是：命题老师还在写题，协调员先凭自己的理解写一份题，叫管理员存起来。两个人都认真完成工作，但保存的并不是命题老师最后交付的题。

另一种错误是：等老师写好以后，协调员又手抄一遍，漏掉最后一句，再让管理员保存。

这两种错误不能只靠“请仔细抄写”解决。正确做法是：老师交出题库编号，管理员按编号取原件，程序复制。模型负责理解“要做什么”，程序负责保证“拿的就是这一份”。

学完本课应能解释：任务依赖、模型消息与工具消息、真实回执、数据库来源、逐字复制、幂等、防止半文件，以及为什么工具成功不等于整轮成功。

## 问题一：修改前到底怎样出错？

### 从用户原话到两条错误写入路径

1. 网页 `web/app.js` 的 `sendMessage` 把用户原话与会话编号发送到 `POST /api/chat`。
2. `web_api/chat.py` 的 `chat` 接收请求，调用 `AppRuntime.submit`。HTTP 先返回运行编号，完整执行过程通过 `/api/events` 的 SSE 推送。
3. `app_runtime.py` 负责登记用户消息、运行和可恢复任务，启动后台 `_run`。当前默认 Agent 后端调用 `companion_harness.engine.execute_request`；这里绑定用户、项目、会话对应的 `ProjectWorkspace`。
4. `engine.run_turn` 登记实际消息，构造冻结的 `TurnContext`。其中有 `message_id`、`thread_id`、真实用户原文、计划快照等。它创建任务管理器，装配主模型及各专业工具。
5. 主模型拿到系统提示、历史上下文、当前业务状态和本次 `HumanMessage`。它理解用户同时要求“生成练习、保存题干、记录待复习”，通过 `AIMessage.tool_calls` 申请 `start_task`。
6. 修改前已经有“有依赖的任务应等待”的提示，但调用参数没有明确的前置任务编号。`TaskManager.start` 收到每一条委派，就登记任务并 `asyncio.create_task` 启动后台子任务。调度器不知道一句自然语言里谁依赖谁。
7. 如果主模型同时启动 practice 和 learning，两个子任务就可以同时运行。每个子 Agent 收到程序提供的原用户要求、业务状态和自己的委派 `HumanMessage`。
8. practice 的工具调用是 `practice_records(action='create', question=真正生成的题干, ...)`。工具进入 `PracticeWorkflow.create`，写入题库。
9. learning 原来只有通用 `write_note(action='create', title=..., content=模型传入的文字, ...)`。其 `content` 可能是主模型提前编的题，也可能是后来手抄的题。
10. 通用笔记工具调用 `workspace.once` 做操作编号去重，再用 `NotesRepository.save` 写 Markdown。它只能确认“传来的这段文字保存成功”，不知道它与题库原题是否相同。
11. 两边分别返回 `saved=true`。中间件收集各自回执，主模型看到两个保存成功，很容易误以为整个目标已经完成。

原来的两个成功事实实际是：

```text
practice_archives.question = 题干 A
某篇 Markdown 正文       = 题干 B
```

当时没有程序证明 A=B。主模型就算改成串行，重新抄写仍可能得到“缺末句的 A”。这是依赖顺序与内容一致性两个独立问题。

## 问题二：这次选择什么改法，为什么不建一个庞大的工作流系统？

本轮保留现有主子 Agent 分工和任务管理器，新增一个小而明确的业务工具，并增强现有委派协议。

```text
主 Agent 理解用户要求
  ↓ start_task(practice)
practice → practice_records(create) → SQLite事务提交
  ↓ 真实archive_id与保存回执
主 Agent wait_tasks读取实际完成事件
  ↓ start_task(learning, after_task_id=出题任务编号)
程序核验前置任务、补充真实成果编号
  ↓
learning → save_practice_note(archive_id, operation_key)
  ↓ 程序读取 practice_archives.question
原文UTF-8字节 → Markdown文件 → 读回比较 → 保存来源与哈希回执
  ↓ ToolMessage → 子任务结果 → 主模型 → SSE → 用户
```

没有新建一套练习数据库，没有把主 Agent 改为直接保存，也没有让 learning 获得查询所有练习成绩的权限。learning 只得到一个“按明确练习编号复制题干”的窄入口。

`save_practice_note` 只接受：

```json
{"archive_id":"实际练习编号","operation_key":"本次复制的稳定操作编号"}
```

它不接受 `content`、题干摘要或模型修改后的正文。这是最关键的结构变化：不再把“原样保存”建立在模型长文本抄写能力上。

## 问题三：意图识别、等待和主子消息具体怎么走？

### 1. 意图仍由主模型理解，没有增加关键词分类器

用户不需要说固定口令。主模型结合原话、上下文、角色目录和工具参数理解任务。`agent_core/runtime.py` 的主提示增加了明确的生产者—消费者流程：先创建，再等待真实编号，最后按编号复制。

例如用户说“帮我练一题，并把这道题留成笔记”，主模型可以解释、出题、保存；但不得自己先写另一份题干交给 learning。

这里必须区分：提示词引导模型选择工具；工具和数据库保证被选择的复制操作不会重新编正文。程序没有因此获得对所有自然语言意图的绝对理解。

### 2. 主 Agent 发出出题申请

主模型返回的 `AIMessage` 大致如下，内容只作协议示例，编号不是固定值：

```json
{"tool_calls":[{"name":"start_task","args":{
  "agent":"practice","task":"创建一题独立情景练习，返回真实保存回执，不公布答案",
  "key":"create-scenario"
}}]}
```

`manager_tools` 暴露的是 LangChain 工具适配器。它调用 `TaskManager.start`，登记 `task_id`、请求编号、角色、任务正文、排队状态等，保存 `tasks.json`；正式可恢复运行还会保存 manager 检查点。函数立即返回任务编号，并不是等题目生成结束。

主循环把工具结果包装为 `ToolMessage`，其 `tool_call_id` 对应刚才的模型调用编号。这样模型知道“任务已提交”，而不能据此声称“题已保存”。

### 3. 子 Agent 拿到什么消息？

`agents.make_runner` 为该子任务创建独立 Deep Agent 图。它使用 practice 的系统提示和真实工具集合。

子消息序列包括：

- `context_assembly.state_message(..., include_original=True)`：程序读取的事实，包括原用户要求、计划快照、当前原题等；标明这是数据和约束。
- 当前委派的 `HumanMessage`：说明这个子任务具体负责什么，附有 `context_origin.kind='delegated_task'` 和子任务编号。
- 执行后追加的模型 `AIMessage` 与工具 `ToolMessage`。

主子 Agent 没有共享同一条不断变长的消息列表。子任务的完整工具往返留在自己的执行记录中，主 Agent 主要接收完成事件、摘要和程序收集的真实回执。

本轮补充了子提示：原用户完整请求不是每个子 Agent 的全部待办；只执行自己的委派部分。否则 practice 可能看到“同时查学习记录”就去做 learning 的工作。

### 4. practice 真正创建题目

practice 返回 `AIMessage.tool_calls`，调用 `practice_records(create)`。`ScopedTools` 检查角色白名单和用户写入限制，记录 `tool_started`；工具适配器从 `CURRENT_TURN` 读取程序绑定的原请求，不让模型替换用户身份。

`PracticeWorkflow.create` 校验原消息、操作编号、题干与主题长度、练习模式。普通题是 `standalone`；只有明确的阶段练习才用 `stage` 并校验计划快照。

数据库事务中主要完成：

1. `BEGIN IMMEDIATE`，检查 `lab_workflow_receipts` 是否已有同一操作。
2. 依据现有业务语义处理同会话旧活动练习状态。
3. 向 `practice_archives` 插入原题，`question` 是完整题干。
4. 向 `practice_entries` 插入题干条目，保留问答档案。
5. 向 `lab_practice_bindings` 写入来源消息、模式和参考答案/评分依据；阶段练习另关联计划。
6. 在同一 SQLite 事务里保存创建回执，包含 `saved`、`archive_id`、`question`、模式和阶段信息。
7. 提交事务后工具才返回成功。

注意：模型不公布答案与数据库内部保存参考答案是两回事。复制笔记工具只取 `question`，不会把 `reference_answer` 或 `rubric` 拼进笔记。

### 5. 为什么要等任务成功？

`ScopedTools` 从真实工具返回中收集 `saved=true` 回执；子模型的“我已经保存”不能代替回执。子图结束后 `make_runner` 返回摘要、回执、错误；`TaskManager._finish` 保存任务状态并把完成事件放入队列。

主模型调用 `wait_tasks` 取得队列事件。这个工具是“等待下一批已完成事件”，不是“自动等待所有任务结束”。如果学习记录查询先完成，主模型仍要等待 practice，不能拿查询完成当作题目完成。

主模型收到的 `ToolMessage` 中，会有真实 practice 任务状态和回执。之后再调用：

```json
{"agent":"learning","task":"按真实练习编号将原题保存为笔记，不抄写正文",
 "key":"copy-question","after_task_id":"真实practice任务编号"}
```

### 6. 新的前置任务参数怎样执行？

`TaskManager.start(..., after_task_id=...)` 在登记新任务前调用 `dependency`：

- 前置编号必须存在；
- 必须属于当前请求；
- 必须为 `success`；
- 未成功则返回 `dependency_not_ready`，本次不会创建消费者任务。

它不是后台自动排一个依赖 DAG，也不让消费者占着并发槽等老师交卷。主模型收到具体错误后应等待或修复前置任务。

真正执行消费者时，程序再次核对依赖，把前置回执里的 `archive_id` 等必要编号补到委派消息。不注入前置模型的自由摘要，不把长题干再抄一遍。依赖编号纳入去重比较，同一个委派键不能偷换前置任务。

实测出现过模型顺序正确却漏填 `after_task_id`。为此增加 `resolve_copy_dependency`：在复制工具执行前，按它申请的 archive_id 匹配本轮成功 practice 任务的真实保存回执，自动补记这条依赖，并写 `task_dependency_resolved` 事件。它不通过标题、最近一题或摘要相似度猜测。

任务记录区分 `requested_after_task_id`（模型当时传入的参数）与 `after_task_id`（实际依赖）。程序补关系后，同一委派键的原参数重试仍复用原任务，不能把程序补充的事实误判成用户换了任务。该边界也有专项测试。

如果复制的是旧练习，没有本轮生产者，允许按项目内真实编号复制，不伪造本轮依赖。若已经声明了依赖，复制编号必须属于该前置任务真实回执，不能拿另一道有效题替换。

## 问题四：程序按 archive_id 读数据库，究竟读什么？

`tools.py` 的 `save_practice_note` 只是模型接口，真正工作在 `agent_core/practice_notes.py`。

执行顺序是：

1. 从 `CURRENT_TURN` 取得真实请求上下文，检查当前原话是否禁止笔记写入。
2. 检查 archive_id 和 operation_key；编号缺失或不存在就失败，不能退回模型猜题。
3. 使用当前 `ProjectWorkspace.practice` 建立 SQLite 连接。这个仓库已经绑定当前项目路径和当前用户。
4. 调用 `PracticeRepository._get`。核心查询是参数化 SQL：

```sql
SELECT * FROM practice_archives
WHERE user_id = ? AND archive_id = ?;
```

5. 取实际行的 `question`。没有通过“取最近20题再找”，没有用关键词或向量检索，也没有读取某个子 Agent 的摘要。
6. 把题干编码为 UTF-8 字节。公式的美元符号、反斜杠、Markdown表格、空行、末句、Unicode字符均从数据库原值复制。
7. 从 `topic` 生成一个笔记标题。标题是外层展示，不参与改写题干。
8. 构造文件字节：`标题前缀 + 原题字节`。不会 strip 题干、不会额外补题干末尾换行、不会通过操作系统文本写入把 CRLF/LF 再转换。

### 存到哪个文件？有没有新增数据库列？

沿用现有 `ProjectPaths`：

| 内容 | 默认布局 | 已登记到用户目录的项目 |
|---|---|---|
| 练习数据库 | 项目内部目录/learning.sqlite | 项目目录/.companion/learning.sqlite |
| 笔记文件 | 项目目录/notes/ | 项目目录/notes/ |
| 普通业务回执 | 项目内部目录/receipts.json | 项目目录/.companion/receipts.json |

默认项目目录由应用数据根目录、用户身份和项目身份定位，用户指定目录的项目则按登记路径与项目标记核验。不要把测试目录误认为你的正式项目目录。

这次没有给练习表增加新列，也没有新增专门的复制关系表。题库仍使用现有字段：`user_id`、`archive_id`、`thread_id`、`source_key`、`question`、`topic`、`status`、时间等。

新增的来源证明存在复制回执中：

| 回执字段 | 意义 |
|---|---|
| note_id | 真实Markdown笔记编号 |
| source_archive_id | 来源练习编号 |
| source_field | 固定为practice_archives.question |
| source_thread_id | 原题所属会话 |
| content_sha256 | 原题正文UTF-8字节哈希 |
| file_sha256 | 标题和正文组成的完整文件哈希 |
| body_offset_bytes | 正文在文件中的字节起始位置 |
| characters | 原题字符数，不是Token数 |
| exact_match | 保存后程序逐字节核对成功 |

笔记是 Markdown 文件；题库是 SQLite；这些笔记不会因为本操作自动变成 knowledge.sqlite 的向量知识块。没有调用 embedding，也没有额外模型转写。

## 问题五：“原样”怎么证明？文件有标题是不是就不一致？

我们把两个对象分清楚：整篇笔记有一个程序添加的标题；**标题之后的题干部分与数据库 question 逐字节相等**。

程序和测试使用的判定是：

```python
raw = note_path.read_bytes()
assert raw[receipt['body_offset_bytes']:] == question.encode('utf-8')
```

同时保存正文和整文件的 SHA-256。哈希像文件指纹，适合核对是否被改动；它不是模型评分，也不能证明题目的知识内容正确。

这里故意不用旧的 `NotesRepository.save`：它会 strip 正文，再加标题和末尾换行。通用笔记这样处理可以，但不符合精确复制契约。普通笔记原功能继续保留，新入口单独按二进制保存和读回。

如果原题已有错字或错误公式，新工具也会原样复制。它保证不再改坏，并不负责修正原题。

## 问题六：重复调用、取消和进程退出后会不会再存一份？

### 稳定身份

复制笔记编号由程序按用户、会话、原消息、operation_key生成稳定哈希，形式为 `practice-…`，不是每次生成一个随机文件名。

`workspace.once` 保存操作指纹与结果；相同操作同参数重试复用回执，相同键换成另一道题会拒绝。正式可恢复任务还会在 `DurableContext.tool` 中规范化写操作身份，把同一业务任务的等价写入关联起来。

这不是“全项目同一题永远只能一篇笔记”。新请求或明确不同操作仍可能创建新的副本。去重范围是同一操作的重试。

### 文件发布

复制服务先写同目录临时文件，flush并fsync；完整写好之后通过 `os.link` 排他发布确定的正式文件名。若目标已存在，只做字节核对，不覆盖。最后删除临时文件名。

这依赖支持硬链接的本地文件系统。本次Windows/NTFS实测通过；不支持硬链接的文件系统会报错，不会悄悄改用覆盖写入。这里不宣称抵御所有磁盘损坏或断电情形。

### 关键中断窗口

若正式文件已发布、JSON回执还没写入，进程突然退出：下次仍算出同一个笔记编号，看到已有文件，就核对它是否与原题一致。一致则补回执，不一致则停止并保留用户文件。

这不是跨 SQLite、Markdown、JSON 的单一原子事务，而是稳定身份、排他发布、读回验证和重试核对组合。测试中既做了删除回执模拟，也启动真实子进程，在文件发布后、回执保存前 `os._exit(23)` 强制退出，随后重开工作区恢复。

`DurableContext.tool` 返回缓存成功回执前，也会再次检查复制结果的实际文件。用户后来编辑或删除笔记，不能只凭旧回执又声称目前仍逐字一致。

任务取消不会撤销已经提交的练习或笔记。继续时应核对已有成果；本轮没有实现“恢复模型生成到半句话的Token位置”。

## 问题七：为什么实测还暴露了几个协作错误？

### 1. 缺操作编号，补齐后仍显示失败

MiniMax曾在 `learning_records(record)` 中漏填operation_key。旧路径只报通用ValueError，后来保存成功了，旧错误还留在未完成集合。

现在写前返回明确的 `operation_key_required`。只有同一主题、同一状态、同一备注的真实成功回执，才解除该次拒绝。另一主题成功不能掩盖它。历史失败事件和用量保留，另记恢复事件，不删日志。

### 2. 出题缺主题，补齐后仍被阻塞

另一次模型传了完整题干、答案、评分规则和操作编号，唯独漏topic。数据库没有写入；补上topic后出题成功，但旧失败身份曾使子任务仍判未完成。

本轮验证了这种修复：必须是同一题干和可关联的原操作，才把补字段视为原尝试的修复。当前工作区同时存在更一般的练习参数拒绝/恢复逻辑，本课不把这些其他改动都算作复制工具新增功能；测试以当前真实实现为准。

### 3. 子 Agent 看到不属于自己的搜索类型

原来learning和practice的record_search都暴露三种资源参数，随后才在后端拒绝错误类型。提示词提醒后，极端并发场景仍出现误选。

新增 `tool_catalog.specialist_tools`，只在构建专业图时复制并收窄schema：

- practice只看到practice_archive、practice_attempt；
- learning只看到learning_record；
- 单Agent仍使用原完整工具并集，不丢失原有能力。

原绑定函数与后台身份检查不变。如果模型仍强行传非法类型，中间件保留结构化 `record_role_mismatch/required_owner`，兼容工作区现有角色恢复器，不能退化成不知该改派谁的普通参数错误。

### 4. 任务失败不等于文件没存

一次子任务可能先保存练习成功，再因额外查询失败而整体incomplete。必须分别查看“已提交成果”和“剩余错误”。专用复制工具解决的是拿错题和重抄漏字；不能把所有整轮失败都改为成功，否则会掩盖真正未完成的要求。

## 问题八：保存后的结果如何回到网页？

1. 复制服务先完成字节核对，再返回包含来源的结构化回执。
2. LangChain把回执装入与调用ID匹配的ToolMessage，交给learning。
3. `ScopedTools`把真实saved回执放入receipts，并记录tool_finished。模型最后的总结不会替换这些证据。
4. learning结束，`TaskManager._finish`保存状态、记录task_completed并入队。
5. 主Agent在wait_tasks的ToolMessage里取得结果，可以告诉用户笔记编号与保存状态。主模型不需要读回全文重新验证每个字，程序已经比较。
6. `engine`将模型文本、任务事件和最终状态交给emit；`AppRuntime`更新运行记录，通过SSE发到网页。
7. `web/app.js`显示回答、过程与用量；`web/trace-view.js`把新工具显示为“按原题保存笔记”，成功时显示笔记已保存。
8. 已有任务交接模块保留note_id与source_archive_id，并识别新的practice-笔记编号，后续继续时能定位实际成果。

不新增一条模型调用来“判断复制是否一致”。复制与哈希核对在本地执行；主子Agent生成、规划、解释仍产生模型调用和Token。

## 修改文件与职责

| 文件 | 本轮相关职责 |
|---|---|
| agent_core/practice_notes.py | 新增按数据库原题复制、稳定笔记身份、原子发布、读回核对 |
| agent_core/tools.py | 暴露save_practice_note；学习记录缺操作编号的明确拒绝 |
| agent_core/roles.py | learning拥有复制工具，practice返回真实来源编号 |
| agent_core/runtime.py | after_task_id门禁、真实成果编号交接、回执补依赖、主提示 |
| agent_core/agents.py | 子任务边界、复制来源核对、参数修复、专业schema接入 |
| agent_core/tool_catalog.py | 专业搜索schema收窄，保持单Agent并集 |
| agent_core/tool_policy.py | 登记复制为可核对的业务写入、明确缺操作编号错误 |
| agent_core/permissions.py | 复制归类为笔记写入，遵守只读约束 |
| agent_core/durable.py | 重放复制回执前核验文件 |
| agent_core/task_handoff.py | 交接中保留复制来源与新笔记编号 |
| companion_harness/rsi/evaluation.py | 只读评测把复制也认作写操作 |
| web/trace-view.js | 新工具中文过程描述 |
| learning_eval/tests/test_practice_note_copy.py | 专项字节、依赖、进程退出、隔离、权限与恢复测试 |
| learning_eval/tests/test_structural_fixes.py | 旧计划测试夹具用正式objective字段，保留原版本校验断言 |
| learning_eval/practice_note_probe.py | MiniMax真实流程与数据库/文件硬核验，逐例落盘 |

## 你可以自己动手验证

1. 重启Python服务并刷新网页，输入“创建一道有多个条件的独立情景题，把实际题干原样保存为笔记，不给答案”。
2. 打开执行记录：应看到practice创建成功，之后learning调用save_practice_note；查看archive_id和note_id。
3. 在对应项目learning.sqlite运行只读SQL，按真实编号查question：

```sql
SELECT archive_id, thread_id, topic, question
FROM practice_archives WHERE archive_id = '替换成真实编号';
```

4. 打开对应notes/practice-….md，核对标题之后的末句。真正验收用字节比较与回执中的body_offset_bytes，不能只看屏幕上排版相似。
5. 运行专项测试：`.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_practice_note_copy -q`。它使用临时目录，不改正式教材和学习计划。
6. 想复跑真实模型，先确认MiniMax配置和费用，再执行：`.venv-deepagents\Scripts\python.exe -m learning_eval.practice_note_probe --live --cases T17-manual parallel-manual`。不要用服务商网页聊天结果替代项目真实工具链测试。

## 当前限制和面试时不能夸大的地方

- 不是把所有自然语言任务都改为预定义流水线；主模型仍负责判断用户要保存原题还是总结笔记。
- 通用write_note保留用于正常创作/修改笔记。模型若完全选错工具，不能声称本轮机制能理解并拦住所有语义错误；专项评测必须核对真正调用了哪个工具。
- 专用工具确保选定archive_id对应正文不被重抄；多个旧练习该选哪一道仍依赖正确定位，含糊时需要澄清。
- after_task_id当前是一个前置任务；多个依赖仍需主模型等待全部必要成果，没有新增完整DAG引擎。
- 回执补依赖只接受本轮成功practice的真实成果；没有证据时不会猜。已有正式成果可保留，但不以此抹除其他失败。
- hash一致证明内容相同，不证明数学公式本身正确。PDF/OCR质量是上游问题。
- 题干目前仍受练习工具12000字符上限约束；本轮不扩大题库容量，也不解决所有网络超时。
- 没有把整份用户教材、个人资料发给服务商；本轮真实测试只使用合成题目与隔离夹具。

## 验证结果与运行记录

### 离线与真实程序验证

- 相关完整回归138项通过，日志：`learning_eval/reports/practice-note-final-all.log`。
- 之后补查“自动补依赖后，同一委派键重试”的幂等边界，修正参数身份与实际状态的区分；受影响的54项测试再次全部通过，日志：`learning_eval/reports/practice-note-final-idempotency.log`。这些不是额外54个互不重复案例。
- 专项测试文件现有15项，包含真实SQLite、UTF-8字节比较、公式/表格/末句、错误或跨项目编号、只读权限、同键换来源、文件被用户修改、6线程同操作复制、丢失回执重开、真实子进程强制退出、持久化缓存核对、明确/自动依赖，以及专业schema和参数修复。
- Python编译检查、`node --check web/trace-view.js`、相关差异空白检查通过。浏览器测试覆盖中文日志展示；没有声称重新人工点击了所有桌宠界面。

### MiniMax真实验证

实际使用已配置的 **MiniMax-M3.1-Flash**，走项目 `engine.run_turn → 主Agent → 专业Agent → 真实工具 → SQLite/Markdown`。关闭无关网络搜索、视觉与记忆提取，使用隔离合成材料，没有修改正式学习计划。

最后一批报告：[5291dc56/report.json](E:/LangChain/muelsyse-pet/learning_eval/reports/practice-note-live/5291dc56/report.json)。

| 案例 | 整轮状态与硬检查 | 题干字符 | 调用数 | 服务商回报Token |
|---|---|---:|---:|---:|
| T17-final：旧计划背景下出独立情景题、原样保存、登记review | 全部通过，旧计划未改 | 335 | 11 | 73,912 |
| parallel-final：并行查学习记录，同时出题，之后保存原题 | 全部通过，真实依赖与内容一致 | 292 | 14 | 109,220 |

早期长题案例也真实通过：2123字符，包含条件、公式和表格，要求的最后一句保留。报告：[4550c693/report.json](E:/LangChain/muelsyse-pet/learning_eval/reports/practice-note-live/4550c693/report.json)。实际生成笔记：[长题原样副本](E:/LangChain/muelsyse-pet/learning_eval/reports/practice-note-live/4550c693/long/workspace/users/6ef5545087b0cbe26bdc77ca/projects/b3cc0475bb78a5026098858e/notes/practice-e508ab97caafaf39e492ef2a63898a05.md)。

这不是只报两次成功：迭代期间共运行15个真实案例，14次生成了原题笔记，14份均与对应数据库题干字节一致；另1次长题生成连续遇到模型服务超时，没有生成原题或笔记。不能把这一次说成复制成功。

原始报告的整轮严格通过为9/15，保留所有中间结果。未通过原因包括缺字段修正后错误未解除、跨角色查询、模型超时，以及一次虽然真实先生成再保存、但没有声明显式依赖而未满足当时严格验收条件。后者对应后来新增的程序回执补依赖。旧报告没有改写成绿色。

五批原始记录目录：`4550c693`、`61abe182`、`e618214f`、`2ca0e36b`、`5291dc56`，都在 `learning_eval/reports/practice-note-live/`。每个案例有 `result.json`、真实工作区、数据库、笔记和执行事件，可按task_id/archive_id/note_id追踪。

包含失败尝试的累计账本为206次调用、**已知**1,480,859 Token；有一个超时案例usage不完整，因此这个Token合计不能冒充完整账单。最终两例的usage均完整，合计25次调用、183,132 Token。未从Token直接猜金额，实际费用还取决于服务商价格、缓存与未返回的用量。

最后的委派幂等细节修正经过上述54项离线回归，没有为了这一处再付费重跑整批模型。真实验证证明所测路径，不保证所有模型、所有自然语言表达永远不会选错工具。

### 面试时可以这样回答

“我们发现问题不仅是多Agent并发顺序错误，还有跨Agent传递时重新生成文本导致内容漂移。主Agent负责理解意图并安排依赖，practice提交题库事务后返回真实archive_id。learning调用不接收正文的复制工具，程序按当前项目和用户读取practice_archives.question，按原字节保存Markdown并比较哈希。调度器校验前置任务，模型漏传关系时按成功回执补关联。写入用稳定操作身份、排他文件发布和回执核对恢复，避免进程退出后重复保存。验证既看整轮状态，也直接比对数据库题干与文件正文，失败模型调用同样保留账本。”
