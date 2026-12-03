# 缺口关联、主模型审核与依赖恢复

日期：2026-10-27。本课对应本次代码修改；不是已经学习掌握的记录。

## 学习目标

把子任务理解成一位员工收到的工作单：工作单要求查资料，员工完成后却说“我不会保存计划”，主管应对照工作单审核，而不是让整个流程停止。主管也不能把真正没有取得资料的情况随意忽略。

理解四个概念：交付要求、缺口、证据审核、依赖恢复。它们不要求恢复一个预先排完所有步骤的任务清单；主模型仍动态调用 start_task。

## 修改前后

之前已有 task/expected_output、真实工具证据、缺口编号、补派和 resolve_task_gap。它们没有被重新造一遍。

原问题有两处：缺口不必说明影响哪项交付；依赖检查只认原始 success。即使缺口后来解决，之前因依赖失败而停止的下游也不一定恢复。

现在：缺口引用交付要求，主模型可以审核无关自报缺口；统一用 dependency_ready 判断能否继续；审核后恢复本轮原先已声明但从未执行的下游。

**不修改前置任务原始 status，不删除其 errors，不把所有 partial 放行。**

## 修改文件和职责

| 文件 | 本次职责 |
|---|---|
| agent_core/task_gaps.py | 缺口关联字段、结构化交卷必填契约、真实证据摘要、无关缺口审核、已审核状态校验 |
| agent_core/task_dependencies.py | dependency_ready 统一判断、恢复未执行下游、交接时明确交付已通过检查 |
| agent_core/runtime.py | 主模型增加 dismiss_task_gap；旧单依赖和复制来源也使用统一入口；记录是否已开工；关闭期间禁止恢复 |
| web/trace-view.js | 中文显示无关缺口审核与依赖恢复事件 |
| learning_eval/presentation.py | 评测日志的对应中文标签 |
| learning_eval/tests/test_gap_review_dependencies.py | 本轮边界及完整主循环的离线测试 |
| learning_eval/tests/test_task_contract.py | 已有脚本模型用例补齐新缺口字段，保留真实缺失测试 |

## 第一层已有，本次从缺口关联开始

示例工作单：

```json
{
  "task": "读取指定笔记",
  "expected_output": "返回两篇笔记的正文和真实来源"
}
```

如果第二篇没读到，交卷应说明：

```json
{
  "summary": "第一篇已读取，第二篇尚未取得",
  "completion": "partial",
  "gaps": [{
    "description": "第二篇正文缺失",
    "requirement": "返回两篇笔记的正文和真实来源",
    "impact": "无法交付完整的两篇分析依据"
  }]
}
```

requirement 必须逐字引用当前 expected_output 的相关文本，impact 解释为什么阻碍交付。程序只检查引用确实属于工作单、字段不为空、长度合法；并不能由此证明语义正确。

新委派的模型可见工具 Schema 将这两个字段列为必填。旧 Python 调用/历史任务没有 expected_output 时仍可交卷，但没有明确交付合同的旧任务不能使用无关缺口豁免。

handoff 同时带回 objective、expected_output、requirement 和 impact。原 summary、receipts、source_checks 继续复用，未复制另一套业务数据。

## 第二步：主模型的明确审核动作

新增主模型工具：

```python
dismiss_task_gap(
    gap_id="完成事件里的真实缺口编号",
    requirement="返回笔记正文和来源",
    tool_call_ids=["原任务实际成功的读取调用编号"],
    explanation="正文与来源已取得，保存计划不属于该委派。",
)
```

这是主模型主动生成的工具调用，程序不会自动根据文字匹配“保存计划”并忽略缺口。

程序检查：

1. 缺口属于当前请求中已返回且未取消的任务。
2. 它必须是子模型主动报告的 reported_gap，不能是实际工具失败、权限错误、超时或未交卷。
3. requirement 来自该任务的 expected_output。
4. 证据编号来自该任务真实 successful_operations，不能引用伪造编号或其他任务。
5. 证据是已登记的成功读取或保存回执；empty/unavailable 等不能冒充取得资料。
6. 仍有真实 write_errors 时禁止此通道豁免。

通过后记录 not_applicable，以及原交付要求快照、证据编号、解释和审核方式。原始 partial/errors 仍在。

另一个已有工具 resolve_task_gap 用于“缺口确实存在，但已通过其他真实结果补齐”，可以引用本轮其他任务的实际读取。两者不能混淆。

| 状态 | 含义 |
|---|---|
| open | 仍然缺失，不能声称完成 |
| resolved | 通过实际结果补齐 |
| not_applicable | 主模型基于合同和证据认为不属于当前委派 |

程序不会证明主模型解释一定正确。用无关资料硬说“够了”仍是语义评测需要发现的问题。

## 第三步：统一依赖入口

```python
dependency_ready(manager, task)
```

输入任务记录，返回布尔值：这份交付是否可以供依赖者使用。

它检查当前请求归属、是否明确取消，再调用统一的 task_blocks 核对原结果和缺口。不是看到某个字符串就直接放行：错误与缺口编号必须对应；不适用审核须有原合同快照和真实证据；损坏记录或合同变化不能放行。

正常 success 且没有错误可继续。incomplete 必须让所有阻塞项得到有效处理。真实失败、未知写入、未关闭缺口、运行中、取消等继续阻塞。

depends_on 等待、旧 after_task_id 核对、复制来源的依赖判断采用相同入口。原始 status 不被改成 success。

## 第四步：已经停下的下游如何继续

恢复函数 resume_ready_dependents 只检查已登记任务，不选择角色、不生成任务、不重写工具参数。

必须同时满足：

- 属于当前请求，原先确实声明了前置依赖。
- 原终止原因只有 dependency_not_succeeded。
- 从未开始执行：没有 execution_started、execution_ms、实际成果或 partial_result。
- 未被用户明确取消，管理器不在关闭阶段。
- 所有前置任务均通过 dependency_ready。
- 没有仍在运行的同一任务句柄。

恢复时，将原阻塞结果存入 dependency_history，保留同一个 task_id、委派、工具范围和依赖，重新进入 queued。它第一次真正执行后会设置 execution_started，之后不能再走这条自动恢复通道。

重复审核不会重复执行；多前置任务必须全部就绪；链式依赖在各自前置完成后逐步恢复；恢复快照保留原始报告和审核记录。

## 完整数据流

```text
用户提出需求
→ 主模型 start_task(research, task, expected_output)
→ 调度器保存任务编号、合同和作用域
→ 主模型登记 learning，depends_on=[research任务编号]
→ research 调用 read_note
→ 现有仓库按项目作用域读取本地笔记
→ 工具中间件记录真实正文来源、调用编号和查询结果
→ research 调用 submit_task_result，提交正文摘要及自报gap
→ 交接单带回原合同、gap及实际证据
→ 下游若已遇到阻塞，只记录 dependency_not_succeeded，尚未调用子模型
→ 主模型对照工作单审核
   ├─ 真缺正文：补派/澄清，下游继续阻塞
   ├─ 其他任务已补齐：resolve_task_gap 引用真实结果
   └─ 缺口不适用：dismiss_task_gap 引用原任务真实交付证据
→ 程序保留原始 incomplete，登记审核结果
→ dependency_ready 检查全部阻塞项
→ resume_ready_dependents 恢复原下游task_id
→ 下游仍使用原来的权限、工具范围、用户授权及业务仓库
→ 下游真实完成后主模型汇报业务结果
```

此次不修改笔记数据库表，也不增加新的资料保存位置。任务状态、证据和审核记录沿用 TaskManager 的 JSON 持久化和现有事件日志；实际业务读写仍走原工具与仓库。

## 验证方式与实际结果

本轮为离线程序验证：真实 TaskManager、工具 Schema、子图及主循环测试，模型使用脚本替身。**没有在本轮调用付费模型，不宣称真实 MiniMax 已通过新协议。**

最终相关回归 **102 项通过**，日志：learning_eval/reports/gap-review-20261027/verified-tests.log。Python AST 检查通过；改动的已跟踪文件 diff 空白检查通过，仅有仓库换行风格提示。

覆盖：无关缺口审核后恢复、真实缺失阻塞、真实执行错误不可豁免、伪造编号、跨请求、空结果、错误交付引用、多前置、链式恢复、重复审核、用户取消、关闭、保存回执存在时不重跑、已开工任务不重跑、快照恢复、合同变化/损坏审核拒绝、旧 after_task_id，以及完整主模型工具调用到下游恢复。

中间一次回归失败源于旧脚本交卷没有新必填字段，已更新该测试输入；另一次完整主循环测试误用了未带请求作用域的去重键，修正测试查找后通过。没有为通过这些测试放宽生产依赖条件。

执行命令（项目根目录）：

```powershell
.\.venv-deepagents\Scripts\python.exe -X utf8 -B -m unittest learning_eval.tests.test_gap_review_dependencies learning_eval.tests.test_task_gaps learning_eval.tests.test_task_dependencies learning_eval.tests.test_task_contract -q
```

## 自己动手

1. 阅读 test_review_retains_report_and_unblocks_dependency：确认原始状态仍为 incomplete，下游却只运行一次。
2. 阅读 test_unresolved_real_gap_still_blocks：再加一个真实未完成项，审核一个无关gap不能解除全部阻塞。
3. 启动新后端、刷新网页，提出“读取指定笔记，然后依据正文给出学习建议”。观察日志；正常模型未产生无关gap时，不会出现审核事件，这是正常现象。
4. 若出现无关gap，检查 task_gap_dismissed 和 task_dependency_resumed；不要仅以最终回答是否流畅判断成功。
5. 换成不存在的资料，检查不能声称取得正文并继续基于其内容完成任务。语义表现仍需真实模型评测。

## 当前限制

- 本次采用任务级交付验收：所有阻塞项都需要处理。尚未实现“任务还有真实失败，但下游只需要某一项成果”的成果级依赖放行。
- 纯文本工作没有工具证据时，不开放无关gap豁免捷径；需要另行设计可验证的交付证据。
- requirement 的原文引用检查不是自然语言证明器，主模型仍可能误判。
- 未重启正在运行的正式后端；重启后才加载代码，网页刷新后才加载新日志文案。
- 未修改角色权限、用户授权、真实业务资料或模型配置。
