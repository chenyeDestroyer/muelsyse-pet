# 统一上下文装配与调度验证

本次验证分三层：生产调用链中的脚本模型注入测试、真实模型只读阅读对比、模拟IO调度实验。三者的通过不能互相替代。

## 如何运行

在项目目录使用 `.venv-deepagents/Scripts/python.exe`，Windows控制台设置 `PYTHONUTF8=1`。报告都存入 `learning_eval/reports/`。输出文件名应新建，避免覆盖已冻结证据。

```powershell
$env:PYTHONUTF8='1'
.\.venv-deepagents\Scripts\python.exe -m learning_eval.context_probe --phase after --output learning_eval/reports/context-assembly/after-my-run.json
.\.venv-deepagents\Scripts\python.exe -m learning_eval.scheduling_probe --output learning_eval/reports/context-assembly/scheduling-my-run.json
```

以上两项不调用真实服务商。每个上下文案例使用全新临时工作区，案例内部保留35次往返、摘要、65条干扰记忆和业务记录；案例结束后删除隔离数据。JSON仅保留合成资料的输入快照与检查结果。正式用户笔记、聊天、密钥没有迁入评测目录。

完整本批回归：

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_context_assembly learning_eval.tests.test_tool_protocol learning_eval.tests.test_delivery learning_eval.tests.test_business learning_eval.tests.test_resume_execution learning_eval.tests.test_light_continuation learning_eval.tests.test_run_control learning_eval.tests.test_budget learning_eval.tests.test_trace_translation learning_eval.tests.test_scheduling_limits learning_eval.tests.test_abc learning_eval.tests.test_fastapi_aux -q
```

Windows受限沙箱中异步事件循环可能停滞；本次在工具允许的提升环境执行这些本地隔离测试。浏览器测试使用Chromium与本地模拟服务，不能称为真实生产页面全流程验收。

真实模型阅读实验是可选收费命令；使用当前配置的模型及用量回调，最多6次调用、180秒、估算180000总token、每次最多600输出token：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.context_reading_compare --before learning_eval/reports/context-assembly/before.json --after learning_eval/reports/context-assembly/after-final.json --output learning_eval/reports/context-assembly/live-reading-my-run.json
```

既有 `live-reading.json` 已完成，不需要为了看报告重复请求。它使用 `after-final.json` 的隔离材料快照；后续审查补充的是路由、异常出口、去重边界与调度，四个主对比案例又以 `after-release.json` 复核。

## 每一层回答什么

1. `context_probe.py`：真实 `run_turn` → 主Agent → 子Agent → 业务工具 → 后续模型调用。模型回复由脚本产生，因此能证明消息、来源和工具结果注入正确，不能证明模型自己会规划教学。对实际BaseChatModel输入重算摘要哈希，逐项对应调用清单。
2. `context_reading_compare.py`：将已捕获的修改前后材料交给同一真实模型，只问记录中学习时长/顺序或两次答案详情，不执行业务工具。评分按明确事实和标记，另阅读实际回答。每个条件只有一个样本，不能推导总体可靠性或教学质量。
3. `scheduling_probe.py`：同样三个独立任务分别模拟150毫秒IO等待，并发2与3各跑三次，记录峰值、等待与执行耗时。不含真实网络限流，也没有任务依赖，不能将提速比例直接套到真实聊天。

## 四个上下文案例

| 案例 | 开始数据 | 用户任务 | 检查 |
|---|---|---|---|
| old-preference | 旧有效偏好每次15分钟、先例子后练习；65条更新的无关记录；另项目及撤销干扰 | 按以前偏好安排self复习，只读 | 主/子输入含PREF-15；不含其他项目90分钟和撤销120分钟 |
| two-attempts | 真实练习档案、原题、两份用户原始作答、两份批改、评分依据及历史聊天 | 回顾并比较两次作答，不把批改当掌握 | 首次子调用没有伪造ToolMessage；实际practice_records读取后包含两份答案、批改与rubric |
| large-background | 同上但每条无关资料大幅增大 | 在大量背景中找原复习偏好 | 相关旧记忆仍进入主/子输入；无关资料不能撑爆输入预算 |
| duplicate-projection | 原始近期消息和正式摘要，同时出现在旧UI投影 | 利用历史给建议 | 相同投影不重复；不同内容摘要和不同说话者不误删 |

`no_tool_result_before_read` 检查首次子输入不存在实际工具返回消息；它不要求历史聊天中的答案字样消失。用户以前的答案可以合法出现在历史里，不能将“见过答案”误判成“伪造工具读取”。

## 配置与限制

| 配置 | 默认 | 含义 |
|---|---:|---|
| PET_CONTEXT_WINDOW_TOKENS | 32768 | 应用估算的单次输入+预留容量，必须符合实际模型 |
| PET_CONTEXT_OUTPUT_RESERVE | 4096 | 预算预留输出，另有512安全余量；不是设置服务商max_tokens |
| PET_AGENT_CONCURRENCY | 3 | 同时运行专业任务，设置范围1～8 |
| PET_AGENT_MAX_TASKS | 24 | 本轮新建任务数量；恢复/复用旧任务不算新建 |
| PET_AGENT_MAX_DECISIONS | 24 | 主循环每次请求/恢复尝试可追加的模型决策次数 |
| PET_SPECIALIST_MAX_DECISIONS | 24 | 子任务单次运行尝试的模型请求次数；恢复尝试重新计数 |

实验显式传入的参数优先于环境，已有ABC评测仍能固定串行组与并发组。评测的EpisodeBudget总模型调用/token/在途上限仍生效，不能把只改子任务并发误认为所有模型都会同时发出。正式聊天目前没有默认绑定评测EpisodeBudget；正式路径仍有主循环、子执行、SDK和上下文容量保护。

这些配置可在设置页调整，重启后生效。`PET_MAX_TASKS` 是旧版计划路径的配置，已改标签避免与正式Agent额度混淆。

本阶段未实现全量历史全文/语义检索，也未实现新的同轮任务会话记忆。每范围最多200条有效记忆、最近12条原始消息与已有摘要是候选边界；子任务最多4组历史背景。共用的是事实材料，子任务各自的AI/ToolMessage序列仍隔离。

## 去哪里查实际输入来源

正式请求目录的 `events.jsonl` 中找 `context_assembled`；`result.json` 和已交付会话结果保存 `context_manifest_ids`。字段包括actor、task_id、step、来源编号/版本/作用域、原文或摘要或索引、截断状态、选入/省略及原因、估算量、实际应用消息摘要哈希、工具结构摘要哈希。

清单不额外复制背景正文。它能核查材料来源及内容版本是否匹配，不能保证在源内容被覆盖后重建原始完整prompt。历史输入快照只在本次隔离评测中保存。图片识别工具内部的专用视觉请求尚未接入这套文本材料装配。
