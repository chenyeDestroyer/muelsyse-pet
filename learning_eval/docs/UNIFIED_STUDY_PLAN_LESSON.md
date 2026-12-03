# 学习计划统一执行：从用户原话到数据库，再到右侧路线

日期：2026-10-26。本次内容基于本轮实际代码与测试，不把设计建议当作已实现功能。

## 学习目标与生活类比

把学习计划想成一张课程表。数据库保存课程表，`stage_id` 是课程身份证，`stage_index` 是它现在排在第几行。会话像一个文件夹，里面保存“当前使用哪张课程表”。右侧面板负责把表画出来，主 Agent 像接待老师，learning 子 Agent 负责办理计划，practice 子 Agent 负责题目和批改。

重要区别：接待老师说“已经办好了”不等于办好。必须拿到工具写入数据库后的回执。跳到第 3 行也不等于前两行已经学完。

本课要能解释：自然语言与按钮如何进入同一服务；怎样先问清楚再生成草案；阶段跳转、修改、插入如何不弄错题目归属；模型看到的 message 是什么；刷新和重启后从哪里恢复。

## 修改前后

修改前，右侧按钮在 `companion_harness/ui_commands.py` 自己修改计划；聊天由 learning 调用 `PlanService`，还要经过较窄的固定文字确认规则。于是模型听懂“开始下一阶段”，后端仍可能拒绝。规划问答和网页选项组件已经存在，但旧问答执行器没有完整接到当前主子 Agent 路径。

修改后，当前网页的确认、完成、编辑、选项回答都调用同一个 `PlanService.operate()`。模型工具也调用它。自然语言先由主子 Agent 解释并选择工具，后端再用独立模型调用核对真实用户指令，随后执行确定性的版本、阶段、状态和事务检查。这里不是无限增加关键词规则，也不是让模型输出一句“用户同意”就直接写库。

本轮新增 ask、answer、jump、edit_stage、insert_stage，保留原有 begin、create、revise、confirm、advance 等操作。没有另建一份“网页计划数据库”。旧 `study_plan_service.handle_plan()` 保留给旧执行器兼容，当前默认主子 Agent 不再依赖它完成问答。

## 一、究竟保存在哪，新增了什么状态

`companion_harness/engine.workspace_for()` 根据当前用户、项目、会话建立 `ProjectWorkspace`。`companion_harness/project_storage.ProjectPaths.learning` 定位项目的 `learning.sqlite`。

- 已登记外部项目目录：通常是 `<项目目录>/.companion/learning.sqlite`。
- 内部项目：在应用数据根目录的 `users/<用户标识>/projects/<项目标识>/learning.sqlite`。
- 未分组会话使用自身的项目作用域，不因模型说“Python”就自动共享所有人的计划。

项目数据库内的关键表：

| 表 | 重要列 | 用途 |
|---|---|---|
| `study_plans` | user_id、plan_id、data、revision、updated_at | data 是 JSON 字符串，保存计划正文；revision 是真实数据库版本 |
| `study_plan_sessions` | user_id、thread_id、plan_id、mode、intake_active、revision | 当前会话绑定哪份计划，是否正在问答 |
| `study_plan_events` | user_id、thread_id、event_id、result | 计划操作回执，重试不能重复推进 |
| `study_plan_practices` | user_id、archive_id、plan_id、stage_index | 计划与习题的兼容关联列表 |
| `practice_archives` | archive_id、thread_id、question、topic、status 等 | 题目档案 |
| `practice_attempts` | archive_id、attempt_id、answer、feedback、assessment 等 | 同一道题的各次提交与批改 |
| `lab_practice_bindings` | archive_id、plan_id、stage_id、stage_index、plan_revision、reference_answer、rubric 等 | 习题创建时的计划归属与评分依据 |
| `lab_learning_events` | event_id、archive_id、attempt_id、plan_id、stage_id、stage_index、status 等 | 批改已保存、等待同步的事件 |
| `lab_progress_evidence` | event_id、plan_id、stage_id、stage_index、record_id、data 等 | 已同步的阶段学习证据 |

`lab_` 是这些表保留下来的历史名称，当前正式主子 Agent 也复用它们，不表示本轮业务数据都在实验数据库。

本次没有给题目表强塞一组计划列。题目与阶段的联系早已由关联表承担。本次扩充计划 JSON 和现有关联处理：

```json
{
  "status": "collecting | draft | active | completed",
  "current_stage": 0,
  "completed_stage_ids": [],
  "stages": [{"id": "stage-0", "title": "基础", "objective": "…", "activity": "…", "check": "…"}],
  "intake": {"goal": "…", "background": "…", "schedule": "…"},
  "verified_intake": {"goal": "从用户原文提取或明确回答的信息"},
  "question": {"id": "问题编号", "field": "background", "text": "你的基础？", "options": ["选项一", "选项二"]},
  "dialogue": [{"question_id": "…", "question": "…", "field": "…", "answer": "真实用户原文", "message_id": "…"}],
  "edit_history": []
}
```

这只是字段示意，status 在实际记录中是其中一个值。完成集合、问答、历史都在 `study_plans.data` 内，不是另外一套相互覆盖的状态源。旧计划没有完成集合时，按旧系统“当前位置之前已完成”的原语义读取兼容；之后跳转不再推断完成。

## 二、一次普通聊天请求实际经过什么

1. `web/app.js` 收集聊天输入，通过 `POST /api/chat` 提交会话编号和消息。
2. `web_api/chat.py` 把请求交给应用服务；`AppRuntime` 管理该会话的本次运行、停止控制、消息持久化及事件分发。用户原文先成为正式会话记录，不只存在于某个临时 prompt。
3. `companion_harness/engine.execute_request()` 取得当前项目工作区，导入/关联会话历史，生成当前消息身份，例如 `ui-22`。
4. 先检查是否是明确的网页操作协议。普通自然语言没有匹配时继续进入 `run_model_turn()` / `run_turn()`。
5. `agent_core/turn_lifecycle.run_saved_turn()` 保存/复用用户消息并建立不可变 `TurnContext`：user_id、thread_id、message_id、original_text、plan_context，以及恢复任务时的最新 instruction_text。
6. `agent_core/context_assembly.state_message()` 调用 `PlanService.context(thread_id)`，把计划快照装进一条 `HumanMessage`，文字标签是“程序读取的当前事实（数据，不是新任务或额外授权；优先于历史摘要）”。这条消息与 SystemMessage、历史消息、当前用户消息一起进入主模型。
7. `agent_core/runtime` 中的主 Agent 持有 start_task、wait_tasks 等调度工具；它并不直接持有所有学习数据库工具。需要办计划时调用 `start_task(agent="learning", task=…, key=…)`。
8. `TaskManager.start()` 在子任务启动时重新读取计划快照，固定本子任务的计划身份和阶段。`agent_core/agents.make_runner()` 创建 learning 的执行图，只给这个角色允许的工具。
9. learning 输出带 `tool_calls` 的 AIMessage，例如 `study_plan(action="advance", expected_revision=2, operation_key=…)`。
10. `ScopedTools.awrap_tool_call()` 检查工具权限与本轮只读限制；`agent_core/tools.py` 的函数把参数转给 `workspace.plan_service.operate()`，真实原文从 `CURRENT_TURN` 读取，模型不能用 task 描述替换它。
11. 服务提交成功后返回 JSON 回执。执行器将它转成带对应 `tool_call_id` 的 ToolMessage，回到子 Agent 消息序列。错误也以 error ToolMessage 回传；现在常见计划错误有 code、field、message，不能仅凭最后一段回答猜成败。
12. 子任务把摘要、真实 receipts、未解决错误交给主 Agent。主 Agent结合结果回答。问题卡片成功保存属于特殊等待边界，后面单独解释。
13. `tool_finished`、正文和最终结果通过现有事件流返回网页。网页收到计划工具完成事件，会调用 `refreshStudyChoices()`，再 GET `/api/study?session=…`。
14. `AppRuntime.study_view()` 用同一工作区的 `plan_service.snapshot()` 读取数据库，再由 `study_plan_dialogue.public_view()` 提供计划、问题、完成集合等字段。`web/learning-route.js` 更新右侧，`web/app.js` 更新问题卡片。因此显示取决于落库后的状态，不取决于模型说了什么。

这条链路中，主 Agent 每轮可以读取最新计划；子任务启动快照用于防止运行一半串阶段。同一子任务刚修改了计划时，应以工具新回执或 current/read 的结果取得新版本。修改后要按新阶段出题，主 Agent 应再委派新的 practice 任务，让它获得新快照。

## 三、自然语言推进阶段：不是仅靠关键词

例子只是说明，不是固定支持的口令：“这部分完成了，接着往下学。”

1. 原话经上述链路进入主 Agent，主 Agent 委派 learning。
2. learning 读取 current/read，知道当前 plan_id、revision、stage_index、阶段目标，再选择 advance。
3. `PlanService.operate()` 先检查只读限制、操作编号、已提交回执。如果同一真实消息已成功推进，直接复用回执，不再加一。
4. 明确的按钮协议或已有准确确认命令可走确定性校验。其他自然语言调用 `agent_core/plan_intent.interpret()`。
5. `run_turn()` 的 `plan_model_scope` 已把当前模型解释器绑定到本请求 ContextVar。这里使用同一配置模型的一次独立调用，输入真实用户指令、当前阶段目录、已保存问答、已验证自述和候选动作。没有把完整聊天或教材另塞进去。
6. 模型只返回结构化判定：allowed、reason、target_stage_id、intake。否定、预览、引述、假设不能被当作推进授权；含糊时返回需澄清，learning 可 ask。
7. 模型判定允许后，程序仍检查计划是否 active、当前会话是否绑定该计划、版本和启动阶段是否仍一致。网络判定在 SQLite 事务之外；提交前再次核对状态，防止另一会话在判断期间改了计划。
8. 将当前阶段的稳定 ID 加入 `completed_stage_ids`。优先寻找后面的未完成阶段；如果前面有跳过的未完成阶段，则回到那些阶段。只有所有阶段都明确完成才设 completed。
9. `StudyPlanRepository.commit()` 用 `BEGIN IMMEDIATE` 开短事务，保存计划、增加版本、保存会话绑定与操作回执，一起提交。失败就回滚。
10. 工具回执进入 ToolMessage，网页刷新同一计划。原来的“自然语言听懂了但固定口令不匹配”不再是唯一判断路径。

语义判定也有费用，调用标签是 `usage:plan_intent`，进入已有用量账本；失败请求同样按提供商返回的用量计入。语义理解不是绝对正确，因此仍保留确定性按钮、版本校验和可追查回执。

## 四、右侧“结束当前阶段”为什么现在与聊天一致

1. `LearningRoutePanel.actionButton()` 在绘制按钮时绑定 plan_id、revision、当前 stage_index，避免按钮显示后状态变化却操作了另一阶段。
2. 点击发送 `/plan-action {operation:"next",plan_id:…,revision:…,stage_index:…}`。它仍通过 `/api/chat` 进入运行入口，并有真实用户消息编号。
3. `apply_ui_command()` 解析协议、拒绝过期版本，然后构造真实 TurnContext，把 next 映射成 `PlanService.operate("advance", …)`。
4. `plan_ui.trusted_action()` 检查协议确实来自用户原文，且计划、版本、阶段匹配。它不接受模型参数自行声明“用户点过按钮”。
5. 后续完成集合更新、SQLite 事务与回执，都与聊天走同一个服务。按钮不需要额外模型调用。
6. 开始当前阶段按钮只开始讲解，不标为完成；确认草案按钮映射 confirm；编辑表单映射 edit_stage。

本次统一的是当前正式入口的业务动作。模式切换仍是轻量会话设置，并没有为它多调用模型。

## 五、跳转到某个阶段

“先跳到函数部分，循环以后再看”应该使用 jump，不应该用多次 advance。

1. 主 Agent 委派 learning 读取阶段列表，按用户描述定位真实 stage_id。两个阶段同名或指代含糊，先 ask(field="clarification")。
2. learning 调用 `study_plan(action="jump",stage_id="真实ID",expected_revision=…,operation_key=…)`。
3. 独立语义判定返回用户真正指向的 target_stage_id。程序把它与工具目标比较，不一致则拒绝。
4. `plan_changes.mutate_stage()` 检查目标存在、计划已确认，再更新 current_stage，并清除旧 current_focus 展示摘要。
5. completed_stage_ids 保持不变。右侧不再用“序号小于当前位置”画完成勾，而是读取完成集合。
6. 事务提交、回执、网页刷新按公共链路执行。下次出题时，新的 practice 任务冻结跳转后的阶段。

已完成路线可以跳回某阶段复习；其历史完成记录仍保留，跳回本身不代表历史完成记录被撤销。当前没有新增“撤销已完成认证”的动作。

## 六、修改某个阶段内容

例如：“把循环这一节的练习改成猜数字，其他内容保留。”

1. learning 读取真实阶段，选择 edit_stage，传 stage_id、expected_revision 和局部 `stage` 字段，比如 `{activity:"编写猜数字程序…"}`。
2. 语义核对同时查看候选修改内容：候选字段不能扩大用户要求。程序也禁止直接修改阶段 id。
3. `mutate_stage()` 把旧阶段列表、原版本、操作和位置加入 edit_history；在原阶段对象上合并局部字段，再用原有规范化函数检查字段。
4. 原阶段稳定 ID 不变，练习仍然属于原阶段。已完成阶段保留历史，不允许直接覆盖，建议新增复习阶段。
5. 如果计划有文档依据，继续调用 `documents.validate_plan()` 核验已保存分析和来源章节；不会因为编辑走新入口就绕过来源检查。
6. 草案里改阶段，状态仍 draft；活动计划里改未完成阶段，仍 active。模型不能把修改自动当成“用户确认草案”。
7. 保存和回执后，网页重新读计划，显示更新标题/目标/活动/检查方法。右侧表单保存也是同一个 edit_stage。

若“改好一点”无法确定是目标、难度、活动还是时长，应该先展示澄清问题，不应静默重写全部课程。

## 七、新增一个阶段，如何保证旧题不串位置

1. learning 读完整计划，把“在循环前插入一节”“在末尾加复习”换成插入位置 stage_index。程序索引从 0 开始，插入末尾时等于原阶段数量。
2. 调用 insert_stage，附阶段标题、目标、活动、检查方法。语义核对返回插入点前的阶段 ID，末尾返回 end，程序比较。
3. `mutate_stage()` 给新阶段分配新稳定 ID，例如 `stage-随机编号`。旧阶段 ID 原样保留，不按新排序重新编号。
4. 如果插入在当前阶段前面，current_stage 加一，保持“仍在学原来的那节课”。保存旧版本到 edit_history。
5. 提交事务里，兼容表 study_plan_practices 的 stage_index 按旧 ID→新位置映射调整；使用 SQL CASE 一次更新，避免先移动一行再移动另一行造成二次偏移。
6. lab_practice_bindings、lab_learning_events、lab_progress_evidence 保存的稳定 stage_id 不改；其中历史 stage_index 是当时的序号，不伪装成今天的新序号。
7. `PracticeWorkflow.evidence(plan_id,stage_index)` 先把今天的阶段序号解析成稳定 ID，再按 stage_id 查证据。不能直接用旧历史序号筛选。
8. 文档按天计划插入后重新编号 day、调整 duration_days，再检查所有 source_sections。当前上限仍为 12 个阶段，不无限扩展。

例如原顺序 A、B、C，B 有一道题；插入 X 后变成 A、X、B、C。B 从第 2 行变成第 3 行，但身份证没变，那道题仍属于 B。

## 八、用户提供习题，或让 AI 出题，如何关联当前阶段

这里由 practice 子 Agent 执行题目操作，不把出题职责塞给 learning。

### 创建时就关联

1. 用户明确说“围绕当前阶段出题”或“把这道题存为当前阶段练习”。主 Agent 先读取当前业务事实，委派 practice；图片题需要先完成必要的图像理解，拿到真实题干，不能把看不清的内容编造进题库。
2. TaskManager 启动 practice 时冻结当前计划的 plan_id、revision、stage_index、stage.id。不是 practice 根据题目关键词猜属于哪一阶段。
3. practice 调用 `practice_records(action="create",mode="stage",topic=…,question=…,reference_answer=…,rubric=…,operation_key=…)`。
4. `PracticeWorkflow.create()` 核对 TurnContext 与已保存用户原文，检查真实用户身份、只读限制和参数。
5. 它用 SQLite 查当前会话绑定的计划，确认 active、版本与子任务快照一致、当前阶段没有在出题期间变化。草案状态下的阶段练习会被拒绝；普通独立练习可以用 standalone，不必逼用户确认计划。
6. 同一个事务内写 practice_archives 的题干、练习消息记录、lab_practice_bindings 的稳定阶段归属/版本/参考答案/评分依据，以及 study_plan_practices 的关联行。
7. 同一事务保存 lab_workflow_receipts。重复提交复用 archive_id，不能生成两道相同操作的题。
8. 用户以后作答时，`assess()` 按题目原 binding 取归属，保存 practice_attempts。即使当前学习位置已经变了，也不会把旧题成绩记到新阶段。
9. 有计划且启用跟踪的题，会写 lab_learning_events；learning 用 learning_progress(read/sync) 同步，把学习记录、lab_progress_evidence 与事件 synced 状态一起提交。批改正确不自动标记阶段完成。

### 已经保存为独立题，后来要求关联

1. learning 先读取真实题目编号与计划，调用 `study_plan(action="link_practice",archive_id=…,stage_index=…,expected_revision=…,operation_key=…)`。
2. 检查计划已经确认、题目属于当前会话、题目没有绑定其他计划/阶段。
3. 本轮修复了旧路径只写兼容关联表的问题：现在关联提交同时更新/补建 lab_practice_bindings 和 study_plan_practices，并与计划操作回执一起提交。
4. 后续批改会生成关联阶段的学习事件。已经发生的旧批改不会自动倒填成当时就属于该计划，避免改写历史事实。

所以答案是：**主要通过关联表实现，不是简单给题库加一个“当前阶段”列。**只存一个阶段序号不够，因为不同计划都可能有第 2 阶段，插入阶段也会改变序号。

## 九、信息不足：选项和“自己填写”完整链路

1. 用户明确请求规划，主 Agent 委派 learning。普通“怎么入门”先给建议，不默认保存长期计划。
2. learning 读取 current，没有可继续收集的计划时调用 begin。PlanService 保存 collecting 记录并绑定当前会话，原计划不会被覆盖成新计划。
3. 模型从原文识别已有信息。真实提取的信息记入 verified_intake；旧模型推测、未经确认的时间安排不能因为写在 intake 里就当成用户事实。
4. 缺少会影响路线的目标、基础或时间，learning 调用 ask。例如 field=background，question=“你目前学过哪些内容？”，options 为 2～4 个建议答案。选项只是候选，不等于用户选过。
5. 服务生成独立 question.id，保存 question 和会话 intake_active，增加版本，返回 needs_user_input=true。问题卡片是持久数据，重启后仍能读取。
6. 子 Agent 的 ScopedTools 看到已保存的问题回执，在下一次模型决策前直接生成等待交付消息；不再多调用模型去决定“要不要继续问”。
7. 主循环 `completion.plan_question_delivery()` 确认本轮任务都成功、没有其他未完成任务、问题仍是数据库当前问题，就返回该问题并用 stop_reason=awaiting_plan_answer 结束本轮。completed 表示“本轮提问成功交付”，不是“整份计划已完成”。
8. 网页 GET /api/study 取得 question，显示问题、选项，以及明确的“自己填写”文本框和提交按钮。输入框不预填答案，不自动提交默认选项。
9. 点击选项/提交自由填写，网页发送 `/plan-answer`，携带 plan_id、revision、question_id、value。用户选择和自由文字共用一条后端协议。
10. `apply_ui_command()` 检查问题与版本，调用同一 PlanService 的 answer。`plan_changes.interview()` 从真实消息协议读取 value，保存 question_id、问题正文、原回答和 message_id 到 dialogue，并更新对应 intake/verified_intake。
11. 当前 question 清空，回执保存；返回 continue_model=true，engine 不在这里结束请求，而是继续主子 Agent。这时原用户消息、已保存答案和更新后的状态一起进入下一轮决策。
12. learning 依据问答决定再 ask 一问，还是 create。也可以直接在普通聊天框回答：learning 调用 answer(question_id)，实际存下的是 TurnContext 中的用户原文，不接受模型另传一个改写后的答案。
13. 如果回答其实是换话题或取消规划，主 Agent 应处理新的要求，不应强行把任何消息都当成选项答案。

问题编号和版本的作用：用户在另一个标签页回答过后，旧选项再点击不会污染新问题；重复发送同一消息复用回执。未填写的内容不会被当成用户已经同意。

## 十、何时生成草案，何时真正执行

1. create 的语义核对从真实原文、verified_intake、已保存 dialogue 提取 goal、background、schedule。
2. 三项仍有缺失时，返回 intake_required，要求先追问，而不是由模型自动补“零基础、每周三次”。
3. 用户明确说“时间不确定，你先建议”“先按零基础安排”也是有效规划输入，记录为用户允许的暂定安排；不是必须答出精准数值。
4. 用户从一开始就给全目标、基础和时间，可以直接生成草案，不机械地再问三轮。
5. create 复用 collecting 计划编号，写入完整阶段、总体目标等，状态改为 draft，问题清空。网页随即显示草案和确认按钮。
6. 用户确认后再执行 confirm。还有未回答问题时不允许激活；确认后 status=active，才允许阶段练习。
7. 本轮没有把旧访谈“最多五问后强制出草案”直接搬过来。新路径优先看信息是否足够；问题已回答就不重复问，用户允许暂定时可以形成带假设的草案。

## 十一、自然语言修改草案并在网页显示

1. 用户说“每天半小时太多，改成二十分钟，并减少第一周内容”。原文进入主 Agent，委派 learning。
2. learning 用 current/read 取得草案全部阶段、版本和已有用户输入。要修改用户自述，可 update_intake；要改完整草案，用 revise；只改一节也可 edit_stage。
3. 模型依据原草案生成修改后的阶段参数，后端语义核对这是否符合用户真实修改要求。必要时先 ask 澄清，不直接确认。
4. revise 只允许待确认草案。结构和文档来源检查通过后，以真实版本提交。它不会因为模型说“那就按新方案执行”而将 status 改成 active。
5. 数据库写入成功，返回 saved、plan_id、revision、stage_index 等回执。ToolMessage 回到 learning，主 Agent说明实际改动。
6. 网页收到 study_plan 的 tool_finished 事件，重新请求 /api/study；public_view 输出新阶段，LearningRoutePanel 重新渲染。因此不用用户刷新整个网页才能看见自然语言修改。
7. 用户满意后再确认；右侧按钮带新版本。如果还开着旧草案页面，旧确认版本会被拒绝，不能确认一份自己没看到的更新。

已确认活动计划的完整重写不是 revise 的职责；本轮提供的是未完成单阶段编辑和阶段插入。已完成阶段仍保留，未增加删除/任意重排功能。

## 十二、错误、重复操作、停止与恢复

- `expected_revision`：像表格的版本号，旧版本请求不覆盖新内容。
- `operation_key`：像本次办理业务的流水号，相同操作重试复用；新操作换编号。不能同编号换题目或换修改内容。
- `message_id`：真实消息身份。confirm/advance/jump/answer 等动作还有每条真实消息的回执去重，避免模型换一个操作键就重复推进。
- `question_id`：哪一道规划问题的回答，不只依赖它恰好排在第几轮。
- `stage_id`：阶段身份证。`stage_index` 是排序位置，两者不能混用。
- SQLite 事务：计划、会话绑定和回执一起成功或一起回滚。新增阶段时的兼容关联位置调整也在同一事务中。
- 停止/进程中断：未提交事务不生效；已经提交的问题、回答、修改与回执保留。重开后从数据库读取，不能仅看最后一段聊天文本判断成功。
- 修正错误：缺 operation_key 或版本被拒绝后，同一问题补齐参数成功，可以清除该问题的未解决错误；历史失败事件仍保留。不同问题不能相互“洗掉”失败。
- 真实模型测试发现，仅靠提示词写“问完停下”还不够，所以主、子两层都增加了问题交付后的等待边界。没有把实际未成功写入的操作伪装为成功。

浏览器测试还实际撞到知识库初始化竞争：两个请求同时查表结构后 ALTER 同一列，出现 duplicate column。`KnowledgeStore.__init__` 现在在读取待迁移列之前开启 BEGIN IMMEDIATE，使检查与迁移串行。它是让计划网页稳定启动所需的相邻修复，不是改变 RAG 检索算法。

## 十三、修改文件与职责

| 文件 | 本轮职责 |
|---|---|
| agent_core/plan_intent.py | 请求内语义核对器，真实原文、结构化输出、独立用量 |
| agent_core/plan_changes.py | 跳转、编辑、插入、问答的纯数据检查与变更 |
| agent_core/plan_ui.py | 核对用户按钮/回答协议 |
| agent_core/plan_service.py | 统一操作入口、语义与版本检查、草案门槛、保存回执 |
| study_plan_repository.py | 事务保存；插入时兼容关联位置调整；旧题关联事务 |
| agent_core/practice_workflow.py | 阶段证据按稳定 stage_id 查询 |
| companion_harness/ui_commands.py | 按钮转为同一计划服务操作；回答保存后继续模型流程 |
| companion_harness/engine.py | 绑定请求内解释器；区分回答后继续与按钮直接结束 |
| agent_core/tools.py、roles.py、runtime.py | 工具动作与参数、主子 Agent 职责、问答与修改提示 |
| agent_core/agents.py、completion.py | 已保存问题的主子等待边界；同一问题参数修复的错误恢复 |
| agent_core/tool_policy.py、permissions.py | 新动作的写入、只读、失败与恢复分类 |
| study_plan_dialogue.py、study_plan_service.py | 问题与完成集合展示；历史渲染兼容 |
| web/app.js、index.html、styles.css | 问题可见、选项与自由填写、绑定问题身份、即时刷新 |
| web/learning-route.js、study.js | 显式完成集合展示与只读阶段判断 |
| companion_harness/knowledge.py | 并发初始化时的数据库迁移事务 |
| learning_eval/tests/test_unified_study_plan.py | 计划、问答、习题关联、错误恢复的真实数据库测试 |
| learning_eval/tests/test_plan_agent_flow.py | 脚本模型驱动真实主子 Agent 与 ToolMessage 链路 |
| learning_eval/tests/test_plan_browser.py | 本机 HTTP/SSE、Chromium、自由回答与右侧路线测试 |
| learning_eval/tests/test_knowledge_init_race.py | 同库并发初始化 |
| learning_eval/plan_intent_probe.py、plan_agent_probe.py | 真实服务抽样，独立隔离数据与报告 |

## 十四、验证、自己动手与限制

测试结果在文末追加最终数值。离线与真实模型必须区分：脚本模型通过证明消息和数据库链路通了，不证明自然语言理解永远正确；真实模型少量抽样通过，也不代表覆盖所有表达。

你自己可在测试项目依次操作：

1. 请求制定一个信息不完整的计划，确认出现问题、2～4个选项和自己填写栏，暂时没有 active 计划。
2. 自己填写真实情况，刷新网页，检查问题/回答与右侧状态。补全后应显示 draft，而不是直接进入学习。
3. 用自然语言修改草案的一节，检查右侧内容改变且仍待确认。
4. 确认后说“这一节学完了，继续下一节”，检查 current_stage 和 completed_stage_ids。
5. 跳到后面的阶段，看前面未学阶段没有被自动勾选。
6. 在当前阶段之前插入新阶段，核对原当前阶段身份和历史练习归属。
7. 保存一道当前阶段练习，提交答案后查看绑定表、批改事件和进度证据；再切阶段，不应改变旧题归属。
8. 同时打开两个标签页，在其中一个修改计划后，另一个旧按钮应提示版本变化。

只读查看数据库时可使用 SQLite 工具。以下查询不修改数据：

```sql
SELECT plan_id, revision, json_extract(data,'$.status') AS status,
       json_extract(data,'$.current_stage') AS current_stage,
       json_extract(data,'$.completed_stage_ids') AS completed
FROM study_plans;
SELECT thread_id, plan_id, intake_active FROM study_plan_sessions;
SELECT archive_id, plan_id, stage_id, stage_index, plan_revision
FROM lab_practice_bindings;
SELECT event_id, plan_id, stage_id, stage_index FROM lab_progress_evidence;
```

当前限制：语义判定依赖模型服务，异常时不降级成猜测执行；阶段最多12个；已完成阶段不可直接覆盖；本轮没有删除、任意重排、撤销完成操作；旧历史推测不会自动变成用户事实；旧题关联后不自动补造先前批改的阶段证据。当前主要验证网页，未对独立桌宠原生问答组件做完整交互回归。

此外，计划业务状态恢复与“从任意模型生成中间 token 精确续写”不是同一件事。本轮保证已提交业务状态和回执可读可复用，没有声称重启后能从任意 token 原地继续。

## 十五、本轮实际验证结果

### 离线代码与浏览器

- 最终相关回归 **72 项通过，44.610 秒**。包括真实临时 SQLite、主子 Agent 图与 ToolMessage、错误恢复、既有任务边界、知识库检视和并发初始化。
- Chromium 真实页面验证：请求计划 → 看到选项与自己填写栏 → 提交自由文字 → 草案出现 → 点击确认（不额外请求模型）→ 自然语言推进 → 右侧更新 → 刷新后状态保持。浏览器无 pageerror。
- 该浏览器测试的模型是脚本替身；网页、HTTP、事件流、Agent 调度、工具和数据库是真实代码。
- `node --check` 检查 app.js、learning-route.js、study.js 通过；新增计划模块 Python 编译检查通过。
- 回归日志：`E:/LangChain/muelsyse-pet/learning_eval/reports/unified_plan_final.log`。
- 页面截图：`E:/LangChain/muelsyse-pet/learning_eval/reports/plan-question-options.png`、`plan-stage-advanced.png`。

### 真实模型：意图与一次完整访谈启动

使用当前配置的 **deepseek-flash**，只发送合成摄影场景，未发送用户教材或正式会话历史。

1. 9 条意图抽样全部通过：完成后继续、仅预览、引述未完成、跳转、修改、插入、缺失信息、完整信息和修改后再确认。9 次调用，共 **7,588 tokens**。报告：`learning_eval/reports/plan_intent_live/report.json`。
2. 完整主子 Agent 访谈启动第一次、第二次暴露了真实问题：模型缺参数后修正成功却残留错误；问题保存后又继续发第二问。这两次不是通过结果，失败报告原样保留。
3. 修复等待边界和同一问题的错误恢复后，第三次真实运行通过：主 Agent → learning → current/begin/ask → SQLite保存问题 → 主子共同等待。最终 status=completed、stop_reason=awaiting_plan_answer，耗时 **21.906 秒**；本次 **12 次模型调用、70,239 tokens**。成功报告：`learning_eval/reports/plan_agent_live/16ab8553/report.json`。
4. 三次完整访谈尝试连同 9 条意图抽样，共 **47 次真实模型调用、242,005 tokens**，包含失败尝试。没有凭空填写费用金额；实际费用取决于服务计价与缓存计费，报告保留提供商用量。

真实验证只覆盖意图抽样和访谈启动；完整的多轮回答、确认、推进和网页过程由脚本模型端到端测试覆盖。本轮没有声称真实模型已自动跑完所有计划操作、所有资料类型或所有中文表达。

### 生效方式

重启项目 Python 服务，使新的工具 schema、提示词和服务逻辑加载；刷新网页加载新版前端。原项目计划保留，不要求删库。本轮所有测试写入隔离测试项目，没有替用户推进原 Python 学习计划。
