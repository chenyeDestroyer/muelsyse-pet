# 从自动转交，改成主 Agent 基于部分成果重新决策

## 学习目标

理解“一个任务没有全部做完”为什么不等于“它做的所有工作都没用”；理解模型负责重新分工、程序负责记录和核验的边界。

生活中的例子：让同事整理学习记录和最近成绩。同事能查学习记录，但没有成绩系统权限。他应把已经查到的记录交回来，同时说明成绩没查到、缺什么能力。负责人决定让哪位同事补查，最后合并两份成果。不能把第一份工作扔掉，也不能把“没权限查”说成“没有成绩”。

## 修改前后

旧实现只识别 record_search 的 record_role_mismatch。程序根据固定归属自动 start 一个正确角色的任务，还替这个角色生成第一次查询调用。它能兜住已知错误，但不代表主模型学会了纠错。

当前实现不再自动转交这类错误，不再生成那次固定查询。子 Agent 返回部分成果和结构化缺口；主模型收到真实事件之后，自行决定补派、复用已有结果、澄清，或者报告无法完成。

```text
修改前
用户 → 主模型委派 → 子模型遇到特定权限错误
    → 程序选定接手角色 → 程序创建任务 → 程序发起固定查询
    → 子模型汇总 → 主模型汇总

修改后
用户 → 主模型委派 → 子模型调用自己可用的业务工具
    → submit_task_result(summary, completion, gaps)
    → 程序把真实回执、查询证据、实际错误与交卷合并
    → TaskManager 完成事件进入队列
    → wait_tasks 的 ToolMessage，或下一轮前的后台事件消息
    → 主模型阅读已完成内容和缺口
    → 自己发 start_task(agent=..., resolves=[gap_id])
    → 接手子模型自主选择业务工具并交卷
    → 相同请求的实际成功证据关联缺口
       或主模型用 resolve_task_gap 说明替代读取为何足够
    → 检查仍未完成的要求 → 汇总/继续/如实停止
```

## 交接单的字段

下面是便于阅读的示意，不是伪造的真实回执：

```json
{
  "status": "incomplete",
  "summary": "已查询学习记录；最近成绩尚未查询。",
  "receipts": [],
  "source_checks": {"learning_records": {"status": "queried"}},
  "successful_operations": [],
  "handoff": {
    "version": 1,
    "completed_fields": ["summary", "receipts", "source_checks"],
    "gaps": [{
      "gap_id": "原任务编号:缺口指纹",
      "code": "reported_gap",
      "description": "最近三次已批改成绩需要练习角色查询",
      "request": {"tool": "practice_records", "arguments": {"record_type": "attempts"}},
      "role_candidates": ["practice"],
      "status": "open"
    }]
  }
}
```

- `task_id`：一整项委派的编号。
- `gap_id`：这一项委派内某个未完成部分的编号；一项委派可以有多个缺口。
- `tool_call_id`：某一次实际工具调用的编号，不能与前两者混用。
- `summary`：模型的总结，可能存在事实或理解错误。
- `receipts`、`source_checks`：程序采集的写入回执、查询证据。
- `successful_operations`：真实成功调用的请求身份和调用编号，供验收引用；模型不能直接填写这个账本。
- `role_candidates`：从当前实际工具目录计算的候选角色。不是模型自报一个 owner 就获得权限。
- `completed_fields`：说明已有成果在同级哪些字段。没有重复复制完整摘要和证据，避免增加主模型上下文。

## 三个接口分别是谁使用

### 子 Agent：submit_task_result

这是统一的最终交卷入口，不是一个新子 Agent。它不读数据库、不派任务，也不授予其他角色的工具权限。

子模型必须提交摘要，以及 `completed` 或 `partial`。partial 要逐项列出缺口；completed 的自报缺口必须为空。真实工具错误仍会使结果保持 incomplete，模型不能借 completed 抹掉失败。

没有触发工具错误也可以报告缺口。例如 practice 发现题目所需的笔记正文尚未提供，可以直接提交 partial，说明需要 research 读取资料，不必先尝试越权。

若模型只在文字中声称“已交卷”，程序给一次结构化交卷的纠正机会；仍不提交则保留 `missing_task_report`。遇到明确能力拒绝，或者接近子任务决策上限时，留出交卷机会，只提供交卷工具，不替主模型选择角色。已有计划问答的“问题已保存，等待用户”终止路径保留。

### 主 Agent：start_task 增加 resolves

```python
start_task(
    agent="practice",
    task="只查询缺少的最近三次已批改成绩，不重复学习记录查询。",
    key="practice-attempts",
    resolves=["原任务编号:缺口指纹"],
)
```

这些参数由主模型生成。程序验证 gap_id 属于当前请求、该角色具备所需工具、没有重复运行的接手任务，且补派预算未耗尽。每个缺口最多两次补派，还受整体时间、模型调用、token 和子任务数预算限制。

接手者会收到原任务的有效摘要、回执、查询证据，以及待补缺口。它仍有自己的消息列表和工具循环；不会被迫重做整张原任务单。

### 主 Agent：resolve_task_gap

原查询和实际成功查询完全一致时，程序可直接关联证据。如果接手者采用另一种正确读取方式，主模型可以引用实际 tool_call_id，解释它为什么满足原需求。

例如原缺口建议 record_search，但 practice 已知道真实 archive_id，于是直接 practice_records 查询。没有必要为了形式再重复搜索一遍。

这种验收明确标记 `supervisor_assessment_with_tool_evidence`：程序核对证据存在、属于当前请求、角色有能力，主模型负责判断语义是否充分。**它不是一个独立的事实评分器，也不保证模型的判断总是正确。**

本轮已有任务的成功读取也能复用，包括“整体部分完成，但某一次读取成功”的任务。引用这条成功证据，不会清除该任务的其他错误。写失败与未知副作用不能通过一句解释豁免，仍须实际回执和专用核验。

## 深入到数据库的数据流

1. 网页/桌宠仍走现有正式请求入口，装配用户、项目、会话、角色、策略和授权快照。此改动没有另建业务数据库，也没有替换正式入口。
2. 主循环将当前问题与调度工具交给模型。模型用 start_task 创建任务，TaskManager 冻结本轮上下文并调度子协程。
3. `make_runner` 依据角色目录创建独立 Deep Agents 图。子模型只看到该角色的业务工具，加一个交卷工具。
4. 例如 learning 调用 learning_records。工具先检查本轮作用域和参数，再通过工作区绑定的 repository 查询当前用户的 learning_records 表；不是让模型自行选择任意数据库文件。
5. ScopedTools 接到结果，记录真实 source_checks、成功调用身份和写入回执。若失败，保留失败请求、错误码和公开反馈。
6. 子模型交卷。`_finish` 将实际证据与交卷合并为 handoff，并记录 task_completed；不在这里创建新任务。
7. 主模型看到 learning 的已完成记录与成绩缺口，选择 practice，发起带 resolves 的 start_task。程序只做权限、关联和预算检查。
8. practice 自行调用 practice_records。工具通过绑定的练习仓库读取 practice_archives / practice_attempts，用户、题目、状态与排序条件仍由现有后端校验；这次实际测试按 archive_id、assessed、desc、limit=3 查询。
9. practice 的成功查询生成真实调用编号和 source_checks。它提交结构化结果，进入同一完成队列。
10. 主模型合并学习记录和成绩，必要时用真实调用编号验收替代方案。原 learning 任务仍是 incomplete，表示它自己没有完成全部委派；相应 gap 可是 resolved，表示整轮已被其他任务补足。两个状态不冲突。
11. 最后检查本轮其他错误、写入、缺口和既有业务完成条件。仍有缺口时不会把整轮标成 completed。

部分任务在返回前超时/异常时，已收集的真实回执和查询证据会保留。恢复已有部分完成任务时不会盲目重放整项工作。历史的自动转交字段可继续阅读，但不会触发旧的自动改派。

## 修改文件与职责

| 文件 | 作用 |
|---|---|
| agent_core/task_gaps.py | 通用交卷、缺口编号、候选能力、补派关联、证据验收、预算 |
| agent_core/agents.py | 子模型交卷工具与边界；采集实际成功/失败；保留部分成果 |
| agent_core/runtime.py | 主模型工具新增参数/验收；完成事件；最终缺口检查；恢复不盲目重放 |
| agent_core/role_recovery.py | 历史错误字段兼容，移除自动选角色、自动启动、固定查询 |
| agent_core/results.py | 最终结果带上缺口与补派关系，原生命周期仍保留 |
| web/trace-view.js、learning_eval/presentation.py | 展示“主模型补派”“有证据的验收”“仍未完成”等事件 |
| learning_eval/tests/test_task_gaps.py | 通用协议与完整主循环的离线回归 |
| learning_eval/tests/test_role_routing.py | 保留权限边界测试，原自动转交测试归档到本次报告目录 |
| learning_eval/tests/test_core_ablation.py、test_task_handoff.py | 将专业Agent的旧脚本最终文本适配为新交卷协议；单Agent保持原路径 |
| learning_eval/task_gap_probe.py | 真实MiniMax故障注入验证入口 |
| learning_eval/role_routing_probe.py | 旧自动转交测试入口给出停用说明；保留历史报告和自然任务测试 |

## 实际验证，而不是只看示意代码

报告目录：`E:\LangChain\muelsyse-pet\learning_eval\reports\model-gap-recovery-20261026`。

离线验证使用脚本模型控制决策，真实工具图/权限/部分SQLite链路执行，不能算真实模型能力验证。相关范围111项回归通过；最后调度关联变更后，28项定向复核通过，见 final-gap-verification.log。两者有重叠，不相加。覆盖跨角色、同角色重试、替代工具证据、假回执、缺口预算、跨请求、部分成果保留、恢复、单Agent兼容、日志展示等。中间版本有脚本协议适配失败，以及一次新进程恢复用例失败；失败日志均保留，后者单独复测和最终整组复测均通过，未据此修改业务实现。

真实模型是 MiniMax-M3.1-Flash，只发送合成数据。为了必然进入纠错场景，测试程序注入首次错误委派；后续委派、工具选择与验收由真实模型生成。live-2/3/4还在注入阶段等待第一份部分结果，避免主模型在缺口出现前抢先补派。**这些是故障注入测试，不是无引导的自然任务成功率对照。**

| 记录 | 结果 | 记录的tokens | 说明 |
|---|---|---:|---|
| live-1 | 协议检查未通过 | 43,595 | 答案正确，但子模型只在文字中声称报告缺口，没有真实报告调用；推动改成必须结构化交卷 |
| live-2 | 通过 | 128,882 | 主模型真实补派并验收，但重复错误增加了验收开销 |
| live-3 | 预算停止 | 104,348 | 记录用量不完整；子任务没有留出交卷机会，补派链耗尽调用预算 |
| live-4 | 通过 | 57,123 | 9次真实调用；原learning部分完成，practice补查；无程序自动转交；数据库和笔记业务内容不变 |

live-4真实任务编号：learning为351f9b48fae2，practice为43c0e1acf267。缺口351f9b48fae2:0ca598055ffbfd700729由主模型写入start_task.resolves。实际取得最近三次成绩97、83、69。最后通过resolve_task_gap引用practice实际调用证据验收。

最后微调了调度失败的关联键：同一个gap换了角色、任务去重键或证据任务，仍应视为纠正同一个缺口。此项由离线测试核验，没有为这几行变更再次付费重跑。

四轮实现与测试控制存在变化，不能据此计算稳定成功率，也不能据此断言节省了固定比例的token。live-3用量缺失，不能将上述数字直接当成精确账单总额。没有配置单价，不推算金额。

## 自己测试

重启后端以加载Python修改，刷新网页以加载日志翻译。不需要改数据库。

正常问：只读查询我的学习记录及某题最近三次成绩。主模型可能第一次就正确拆分，因此不一定出现补派，这是合理的。

如需稳定观察错误恢复，在项目根目录运行（真实付费，报告目录须是新目录）：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.task_gap_probe --live --output learning_eval/reports/我自己的缺口测试
```

按顺序看events.jsonl：test_fault_injected → learning的业务工具 → submit_task_result(partial) → task_completed → supervisor的model_finished里start_task(resolves) → task_gap_delegated → practice业务工具 → submit_task_result → task_gap_resolved。

动手练习：找出三个不同编号task_id/gap_id/tool_call_id；查看哪个字段是模型声明、哪个字段来自程序证据；解释为什么原任务incomplete但整轮可以completed。

## 当前限制

- 已实现的是通用反馈与补派协议，覆盖真实工具错误和主动报告的缺能力/缺资料，不是只针对一道T05或一个record_search错误。
- 模型仍可能错误理解需求、漏报未完成项、误判替代证据是否充分。结构化交卷能暴露状态，不会自动让模型变聪明。
- 未提供明确工具参数的语义缺口，必须由主模型结合实际资料判断；程序没有通用的“任何任务成功证明器”。
- 本次没有训练模型权重，没有证明多Agent优于单Agent。下一步应固定版本，重复独立任务评测，统计首次委派正确率、补派恢复率、未完成误报率和恢复成本。
- 未知写入结果不能自动重放或口头豁免。已有业务幂等与权限检查继续生效。
- 这次没有独立模型评分器检查教学内容的正确性，不能把程序验收通过当作回答满分。
- 正式项目中其他既有流程（例如计划练习的进度同步）不属于这次缺口自动转交的替换范围。

这些是已实现的代码和实际验证，不表示读者已经掌握。可从task_gaps.py的attach_handoff、runtime.py的start_task、task_gaps.py的resolve_with_evidence三个位置逐步读起。
