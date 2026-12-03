# lesson 152 新旧任务边界与 PDF 按需解析

日期：2026-10-26。

本课记录本次已实现的修改。验证采用脚本模型、隔离数据库、合成 PDF 和 Chromium；本次没有调用真实模型，也没有重新导入、删除或修改用户教材。

## 1. 学习目标：历史保留与继续执行是两件事

假设老师收到一张试卷，打印失败。你说：“试卷先不做了，讲讲概率基础。”老师应当保留试卷，但转去讲基础。如果老师听懂了你的话，后台却坚持先把试卷打印完，问题发生在后台流程。

本次就是这种情况：实际日志中，续聊模型已经返回 `action: new`，但聊天入口又从会话资料绑定文件中取出旧 PDF，并直接解析，失败后整轮退出。

本课需要理解：

- J（job）是一个业务任务，T 是派发给子 Agent 的任务，C 是具体工具调用。
- 恢复历史供模型参考，不等于立即执行历史中的操作。
- 用户停止一轮执行、明确放弃任务、切换话题，不能共用一种语义。
- 上下文装配器整理模型输入；实际工具执行由调度流程负责。
- 解析缓存属于资料成果，任务放弃不应删除缓存。

## 2. 修改前后

修改前存在一条绕过主子 Agent 派发的路径：

```text
用户新消息
→ prepare_followup 判断 new
→ bind_documents 自动取出旧会话资料
→ engine 直接 prepare_document
→ 解析失败，主 Agent 未开始回答
```

现在移除了聊天入口的这一段自动解析：

```text
用户新消息与附件简要信息
→ 有候选旧任务时，由原有 prepare_followup 理解意图
→ 按决定关联旧 J 或使用新 J
→ 组织本轮上下文
→ 主 Agent 根据最新要求决定是否委派
→ 子 Agent 在确需资料时调用现有资料工具
→ 工具准备解析结果，或执行读取、分析、入库
```

没有重写上下文装配器，没有更换主子 Agent 分工，也没有改 PDF 识别、AI 分块或向量算法。

## 3. 哪些文件改了，各负责什么

| 文件 | 本次职责 |
| --- | --- |
| `companion_harness/engine.py` | 移除正式对话前强制解析；只解释/澄清时不生成资料规划执行约束；增加按需使用资料的说明；为工具执行绑定解析事件回调 |
| `companion_harness/document_request.py` | 普通新问题不再无条件取历史资料绑定；历史绑定只为明确指向资料的计划请求提供候选；规划说明提示未准备好的 PDF 先调用现有准备工具 |
| `companion_harness/workspace.py` | 实际准备资料时发送解析开始、进度、成功或失败事件，使解析移入工具后仍可在网页追踪；原解析和缓存实现继续复用 |
| `agent_core/continuation.py` | 保留原四类意图，在同一次调用中增加 `abandon_job_ids`；校验候选、冲突与版本；落实明确放弃并记录事件 |
| `companion_harness/jobs.py` | 在现有 status 中增加 `abandoned`；事务内校验并更新旧 J；保存放弃原话；过滤默认候选；拒绝直接恢复已放弃 J |
| `app_runtime.py` | 从 JobStore 的统一候选方法取得可续聊任务 |
| `web/app.js` | 显示“用户已放弃”；不显示直接继续按钮；仍可修改后重跑 |
| `learning_eval/tests/test_task_document_boundary.py` | 新增正式 Agent 循环、SQLite 状态、工具执行边界测试 |
| `learning_eval/tests/test_task_recovery_drawer.py` | 新增 Chromium 中已放弃状态和按钮的测试 |

`document_prepare` 和 `knowledge_manage(import)` 原本已经存在，本次没有新增一套平行的解析工具。后者原本就在工具内部准备 PDF，再调用索引流程，本次保留并测试了这条路径。

## 4. 更新后的资料流程

```text
用户发送原话，可附带 PDF
 ↓
有附件则保存原件和资料编号，向模型提供简要信息
不因附件存在就自动解析，不把整本正文直接塞入模型
 ↓
如果存在候选旧任务，进入 prepare_followup
读取简短卡片＋近期聊天＋用户本次原话
 ↓
continue / new / respond / clarify
同时输出用户明确放弃的候选旧任务编号，可为空
 ↓
程序校验决定并维护任务状态
 ↓
组织主 Agent 上下文，保留最新原话的优先级
 ↓
主 Agent 决定当前任务是否需要资料
 │
 ├─ 不需要资料 → 直接回答或派发其他任务
 │
 ├─ 只问旧错误 → 依据记录解释，不由聊天入口重试解析
 │
 └─ 确实需要资料 → 委派对应子 Agent
      │
      ├─ 阅读/分析
      │   → 查询目录和解析状态
      │   → 尚未准备好时调用 document_prepare
      │   → 复用有效解析缓存或执行解析
      │   → document_outline / document_read_sections 等按需读取
      │   → 回答或提交分析，不因阅读而新授予知识库写入要求
      │
      └─ 明确入库
          → knowledge_manage(import)
          → 工具内部准备 PDF
          → 复用或生成分块、向量及来源记录
          → 返回实际回执
          → 若还需讲解，再读取或检索相关内容
 ↓
保存本轮结果、费用账本中的可用数据、耗时与错误记录
下一条消息再次按其意图处理
```

这里的“按需”首先是指由当前任务触发；不意味着本次新增了任意范围的逐页解析接口。当前 `document_prepare` 仍按现有实现准备文档、复用成功页缓存。阅读范围则由后续读取工具决定。

资料解析后生成 JSON/Markdown/原页图，仍不等于入库。知识库内部的分块、向量、版本复用规则，本次没有改写。

## 5. 明确放弃不是删除任务

示例路由结果：

```json
{
  "action": "new",
  "job_id": "",
  "abandon_job_ids": ["J1"]
}
```

这表示开始新任务，同时用户明确放弃 J1。它不是根据“继续”“不要”几个字做关键词判断；由现有主模型的输入理解阶段判断，程序负责校验和落盘。

为兼容已有调用，`abandon_job_ids` 缺省时按空数组处理。模型应遵循说明在明确放弃时填写它；本次离线验证不能保证真实模型每次都遵守。

| 用户意图 | 旧任务处理 |
| --- | --- |
| 点击停止，稍后再做 | 保留原中断/取消状态，可待续 |
| 插一句无关问题 | 新任务执行，旧任务仍可待续 |
| 明确不做旧任务了 | 旧 J 的 status 变为 abandoned |
| 放弃后又想做 | 通过修改后重跑建立新 J，可复用仍有效的资料成果 |

存储变化：

```text
resume_jobs
  status = abandoned
  revision 加 1

resume_checkpoints
  key = abandonment
  value = 用户原话、消息编号、本轮任务编号、时间

resume_attempts
  已结束尝试的结果与用量不改写
  若留有崩溃前的 running，在持有执行锁后标记为 interrupted
```

批量放弃时在同一数据库事务中核对每个目标。目标必须属于当前用户、会话、项目和线程，并且版本相符。任一目标校验失败，整批不修改。

同一 J 不能在一个决定里同时继续和放弃；澄清分支不允许同时放弃。已放弃的任务不进入默认续聊候选。历史查询仍能看到相应记录，原件、缓存、工具回执和已写入的笔记继续保留。

## 6. 上下文和断点能力保留了什么

`prepare_followup` 不是每条消息必调：自然输入存在可恢复候选时才进入。没有候选时直接走新任务。

继续原 J 时，程序读取那个 J 的详细恢复材料，给主 Agent 最新要求与已确认成果。自然语言续聊路径仍然先让主 Agent 阅读新消息，再安排剩余任务；不能把它理解成无条件从原子 Agent 的某个节点机械重放。

上下文装配器依旧负责整理材料、预算和来源标记。本次没有把它改成一个新的任务分类器。

解析进度的回调通过 ContextVar 随本轮执行上下文传到工具线程。它只把实际发生的解析事件写回当前运行记录，不主动启动解析。工具结束后，主 Agent 仍需依据真实回执报告结果。

停止不撤销已完成写入，模型已产生的消耗也不能撤回。原有检查点与回执核验机制继续保留；这次没有新增完整的跨服务“任意节点精确续跑”系统。

## 7. 验证步骤与实际结果

先运行新回归用例，确认旧实现会错误重试 PDF，也没有 abandoned 状态。随后修改并执行下列两组检查。

第一组命令：

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_task_document_boundary.DocumentBoundaryTests learning_eval.tests.test_light_continuation learning_eval.tests.test_resume_execution learning_eval.tests.test_run_control -q
```

结果：47 项通过，88.083 秒。报告：`learning_eval/reports/task_document_boundary.log`。

包含：用户原句换任务、只解释失败、新附件先放着、主 Agent 委派 research 调用准备工具、knowledge_manage 内部准备 PDF、放弃后保留回执、错误目标不产生部分放弃、原有修改要求续聊、停止后恢复、未知写入拒绝盲目重试等。

第二组命令：

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_task_recovery_drawer.TaskRecoveryDrawerTests.test_abandoned_job_is_history_without_resume_button learning_eval.tests.test_long_pdf learning_eval.tests.test_trace_translation -q
```

结果：33 项通过，33.552 秒。报告：`learning_eval/reports/task_document_tools_ui.log`。

包含：真实 Chromium 加载正式渲染函数后，显示“用户已放弃”，没有“继续原任务”，仍能点击修改重跑；合成 PDF 分批缓存、入库及重复导入；解析进度翻译。

两组合计 80 项通过。真实浏览器使用隔离页面；并非连接用户正在运行的桌宠完成全链路实测。模型用脚本固定输出，不是 DeepSeek 等真实服务的语义分类测评。Windows 沙箱内 asyncio 创建本地 socketpair 阻塞，取得权限后在沙箱外运行这些离线检查，未因此调用真实模型服务。

## 8. 自己动手验证

先重启项目后端，让 Python 进程加载新代码，再刷新网页。建议用测试会话：

1. 让一份测试 PDF 处于解析失败或停止状态，记住它的资料编号。
2. 发送：“这件事先不做了，现在讲讲随机变量。”
3. 查看本轮日志：应先出现意图理解；若判定放弃，可见 `followup_resolved.abandoned_job_ids`。入口不应自动出现旧 PDF 的 `document_parse_started`。
4. 查看任务记录：旧 J 显示用户已放弃。检查原件与缓存仍然存在。
5. 在另一个待续任务中仅发送“先解释失败原因”，检查不因历史绑定自动重试。
6. 明确要求处理资料，观察主 Agent 派发与工具调用，再出现解析进度。成功缓存可复用。
7. 要重新处理已放弃任务，选择修改后重跑，核对新 J 与原 J 的关系，以及原成果仍可用。

如果模型错误地选择了意图，或主动调用了不需要的工具，应保留本轮 `followup_resolved` 和工具轨迹。要区分“入口硬编码自动执行”与“模型主动选错工具”，不要只凭最终错误文字判断原因。

## 9. 当前限制与后续建议

- 本次修复的是聊天入口自动解析旧 PDF 的程序路径；不能承诺真实模型永远不会误解意图或选错工具。
- 原有资料规划绑定仍包含规则判断，本次仅收紧无关历史绑定，并让只解释/澄清分支跳过规划约束；没有重写整套学习计划语义识别。
- 上传前端或用户已经勾选的工作台入库要求有其既有流程。这里不宣称所有历史授权都因新任务而被抹掉。
- 本次没有提高 OCR 或公式识别准确率。JSON 中的错误正文不会因为任务边界正确而自动修复。
- 放弃不删除历史，也不撤销已完成的外部操作。
- 全局“每次自然语言切换都能正确处理所有复合意图”仍需真实模型案例积累；这次只验证确定的程序边界与既有恢复能力。

参考：Codex 公开 App Server 区分 thread/resume、turn/start、turn/interrupt 和 turn/steer，可用于理解会话与执行的边界。本项目保留自己的 J/T/C 结构，并非复制 Codex 内部实现：https://learn.chatgpt.com/docs/app-server
