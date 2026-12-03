# 网页停止与轻量会话续聊

2026-10-22。正式 Deep Agents 主聊天入口已接入。先重启本地 Python 服务，再刷新网页。旧 legacy 执行器和侧边解释不包含同一套恢复协议。

## 如何使用

运行时，输入框右下角为方块停止按钮。停止会取消本次尝试；正在收尾的同步写入需要等真实结果，随后恢复输入。

有未完成任务时，可以直接发送任意自然语言，补充要求、调整剩余工作、询问进度或提出新问题。前后端不按几个固定“继续”短句分类。

主模型先作一次结构化判断：继续、仅回答、独立新任务或需要澄清。继续可以同时带上用户修改。只有真的不明确时才询问。任务卡片仍提供关联指定任务、完整修改后重跑和另开任务。

“修改后重跑”仍然从新的任务身份开始，不撤销旧成果；普通自然语言修改可以由主 Agent 结合旧成果调整接下来的工作。

## 一次消息如何执行

1. AppRuntime 先保存用户原话、建立本次尝试并取得本机执行锁。此时不会启动旧子任务。
2. 在现有 request accounting 范围内，使用同一主模型理解本次输入。读取范围仅限当前用户、项目和会话的任务；普通自动输入最多装配最近八个候选，卡片可以明确选择其他任务。
3. 如果只是询问进度或澄清，使用本次消息自己的账本回答，并在工具边界施加只读约束。原任务保持暂停。
4. 如果是独立新任务，不恢复旧执行图，不自动继承旧附件。
5. 如果确定继续，以 SQLite 短事务将本次 attempt 关联到原 job；run_id、command_id 和 usage 日志不重建。原问题和原作答身份保留，新要求另存为真实用户更新。
6. 主 Agent 得到近期聊天、旧主执行消息、程序恢复材料和最新用户原话。旧工具调用没有回执时补充明确的中断/未知结果，不伪造成功，也不立即重放旧调度。
7. 完成子任务的结论、回执、错误和来源信息可以复用。未完成子任务只有在主 Agent 重新委派后才执行；调整过的任务使用新的子任务或新的图执行状态。
8. 回答、阶段、用量和终态照常落盘。意图理解失败或被取消也保留请求账本；没有完成归属判断的请求保留独立记录，不强行分配到某个任务。

## 保存了什么，模型看到了什么

- 普通聊天历史保存用户/助手正文；给模型的是摘要和最近最多十二条消息，受字符预算限制。
- 主 Agent 检查点保存自己的模型消息、调度结果和已消费事件。
- 子 Agent 各自保存工具调用与返回消息。整段子对话不会自动并入主 Agent；主 Agent 获得结论、错误、真实回执和来源查询事实。
- 恢复材料是从现有记录生成的有界视图，包含原问题、用户更新、主 Agent 已生成文字、部分输出、子任务结果、工具状态和近期失败原因；不是用户另写的一份笔记。
- 自动长期记忆提取不等同上述执行记录；只在符合原规则的成功完成后提取用户明确事实。仅询问进度时不进行自动提取。

## 约束与限制

- 恢复业务上下文，不冻结远程模型生成的内部状态，不保证从某个 token 继续。
- 新用户要求先进入主 Agent 决策；没有完整依赖图，也不承诺每次都能精确复用所有中间推理。
- 原作答身份与本次控制消息分开。工具权限读取真实用户要求，不把主模型改写的任务当作新授权。
- 原任务与后续消息的明确否定限制目前保守累积；如果要撤销旧的只读或离线限制，可以明确另开任务。没有实现通用的自然语言权限撤销解释器。
- 笔记版本、学习计划、执行策略变化仍可能产生恢复冲突。冲突会作为未完成保留具体原因，不伪装成通用模型故障。
- 笔记与事务型练习/计划有确定目标或稳定操作回执。没有核对契约的未知外部写入不自动重放。
- 恢复材料会裁剪；长任务仍可能需要再次读取业务资料，不把省略当成不存在。
- 价格与跨案例平均成功费用仍属于原成本计划后续阶段。本次已将新增的意图理解调用纳入现有 Token 账本，未知用量不补零。
- 模型可能判断错误或给出不准确的知识回答。可以用明确的另开任务/重跑入口修正；执行机制验收不等于回答质量验收。

## 验证与源码入口

最终证据：`learning_eval/reports/light_continuation_verification.json`；测试解释：`learning_eval/docs/LIGHT_CONTINUATION_VERIFICATION.md`。

实现入口：`app_runtime.py`、`agent_core/continuation.py`、`agent_core/runtime.py`、`agent_core/durable.py`、`companion_harness/jobs.py`、`companion_harness/request_accounting.py`。网页用量明细将新增调用显示为“续聊意图理解”。

复现离线验收：

```powershell
& '.\.venv-deepagents\Scripts\python.exe' -X utf8 -B -m unittest learning_eval.tests.test_light_continuation learning_eval.tests.test_run_control learning_eval.tests.test_resume_execution learning_eval.tests.test_resume_process learning_eval.tests.test_run_control_browser learning_eval.tests.test_delivery learning_eval.tests.test_budget learning_eval.tests.test_business -v
```

真实模型小测试需使用已配置服务商，会产生实际调用：

```powershell
& '.\.venv-deepagents\Scripts\python.exe' -X utf8 -B -m learning_eval.real_light_continuation
```

它只使用合成学习对话，旧中断状态由测试预置；当前续聊调用是真实模型。真正终止进程的测试另由离线脚本模型完成，两类证据分别报告。
