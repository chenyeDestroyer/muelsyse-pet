# 上下文输入副本压缩：实现与离线复现

2026-10-24。已接入正式主Agent、子Agent和单Agent调用入口；本批验证只使用固定摘要函数和脚本ChatModel，没有调用真实模型服务。

## 工作流程

```text
完整的Agent工作消息（继续用于执行和检查点）
       ↓ 只读，不从数据库加载全部数据
RequestContext.prepare_model_input
       ├─ 检查完整工具批次与安全候选
       ├─ 原必需输入达到75% → 复用缓存／请求有限摘要
       │                    仅替换副本中白名单正文
       └─ RequestContext.assemble
                去重背景、筛选可选资料、检查最终输入预算
                           ↓
                    本次模型输入副本
                           ↓
                新AIMessage追加完整原始工作序列
```

装配入口负责获取本Agent当前消息与共享背景、预算及来源清单。`ContextCompactor`负责协议分组、安全候选和摘要缓存。摘要模型仅提炼给定正文，不能自行选择要删除哪些消息、修改工具编号或改写状态。

本版没有修改SQLite表结构、检查点格式、数据路径、用户的百万上下文配置，也不负责迁移旧数据。`assemble()`原同步接口继续保留，跟进路由和会话摘要沿用原有入口，不递归触发压缩。

## 能压缩什么

仅考虑较早已闭合工具批次中的成功只读JSON结果，正文至少2000个本地估算token：

| 工具 | 允许变化的正文路径 | 保护的定位信息 |
| --- | --- | --- |
| `read_note` | `content` | 笔记ID、版本、原工具参数 |
| `read_attachment` | `content` | 文件名、原工具参数 |
| `document_read` | 文本结果的`content` | 文件名/file_ref、原工具参数 |
| `document_read_sections` | `sections[i].markdown` | document_id、version、section_id、页码、原工具参数 |

最近两批工具调用、当前任务点名的来源、逐字引用/原题/批改等精确任务保持原样。系统规则、用户消息、AIMessage、业务状态、保存回执、错误结果、多模态内容和未知结构不压缩。消息数量、顺序、类型、tool_call_id及AIMessage工具参数不变。即使同批多个工具乱序返回，也按编号核对闭合关系；缺失、重复或孤立结果不会送给模型。

工具结果JSON的业务字段保持原值，包括query_status、count、available、version、next_start、warnings、原truncated。输入副本另用`context_origin`标明representation=summary、truncated=true、原结果指纹和回查定位；这表示正文展示变为摘要，并不修改原业务回执的事实。

## 控制调用次数和失败行为

默认策略集中于`agent_core/context_compaction.py`的`CompactionPolicy`：75%触发，55%目标，每次最多4份新摘要，每请求最多8份；最近两批保留；缓存最多64项。摘要输入上限65536个本地估算token，真实适配器还计算任务、规则和封装后的总输入；输出最多1024 token、4000字符，单次超时15秒。

55%是尽力达到的目标，受到保护规则和调用次数上限约束。百万输入样本只压缩4份，最终仍高于目标比例，但已经满足硬预算，因此可以继续。受保护内容本身超限时返回`incomplete/context_capacity`；协议损坏返回`incomplete/context_protocol`，不假报任务成功。

摘要异常、空白、非文本、过长、无明显缩短、返回工具调用等情况不使用该摘要。原消息不变，若原输入仍可容纳就继续，否则容量保护停止。相同失败候选在本请求内不反复请求。取消、共享预算耗尽、用量持久化异常继续向原执行层传播，不当作可忽略的摘要失败。

缓存按请求scope、Agent角色、task_id、任务文本、工具参数、原结果和正文路径分隔。恢复后不依赖缓存：由现有检查点取完整工作序列，重新准备输入。重新装配会复用已有摘要，避免重复生成；它仍需要本地检查，不代表CPU工作为零。

## 来源与用量

压缩后ToolMessage的正文指纹会变化。去重同时携带原结果指纹，防止共享tool_evidence再次把完整长正文塞回背景。共享资料池仍保留真实原结果，其他任务按自身需求筛选。

每个正式调用只生成一份最终`context_assembled`清单，输入指纹对应实际发送列表。`compaction`字段包含候选位置、原指纹、摘要指纹、来源定位、尝试与缓存次数，不保存摘要或原文正文。附加`context_compaction_started`、`context_compaction`事件提供诊断。

真实摘要调用使用当前未绑定业务工具的模型，设置`usage:context_compaction`和task_id/phase。已有UsageCallback及共享预算因此继续采集与限制该调用。本批以本地脚本ChatModel返回4输入+1输出token，验证账本记录1次、总5 token；这些是固定测试数值，不是服务商账单。

## 离线运行

在项目根目录执行：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_context_compaction learning_eval.tests.test_context_compaction_safety learning_eval.tests.test_context_compaction_integration -q
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.context_compaction_stress
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval test
```

极限脚本拒绝外部socket与DNS，仅允许Windows asyncio需要的本机回环。报告默认`learning_eval/reports/context-compaction-stress.json`，只含模拟数据统计。完整回归使用项目原有离线测试及临时数据。

当前极限报告六组通过：

| 验证 | 实际结果 |
| --- | --- |
| 百万输入前后对照 | 1,151,467 → 923,309估算token；预算979,488；4份固定摘要；46条消息，原指纹不变 |
| 1000组并行工具批次 | 2502个调用，3503条消息；乱序结果配对通过 |
| 随机协议 | 2000份合法历史通过，2000份损坏历史全部拒绝，seed=2401 |
| 200次连续装配 | 1次生成固定摘要，199次缓存命中，原前缀不变 |
| 巨大受保护问题 | 1,265,223估算token；安全停止，无摘要请求，原文不变 |
| 小输入100次本机微基准 | 原assemble约2.638ms/次，新prepare约3.631ms/次；无摘要调用 |

耗时和Python峰值内存见报告。百万样本整个构造、对照、压缩、指纹检查过程约18.19秒、Python分配峰值43.91MiB，不能解释为真实API延迟或整个进程的内存。微基准含本机分词和清单生成，只说明此样本的增量约1ms，不能推广成固定延迟保证。

## 边界

这是第一版保守正文压缩。没有合并删除旧AI/Tool批次，也没有概括所有长HumanMessage、调度结果、练习答案或所有工具类型；这些受保护内容增长后仍可能停止。过大的单篇正文不拆分递归摘要。真实摘要会增加延迟与token消耗，语义遗漏、否定条件和代码精度还需要后续真实模型对照；本次离线通过只证明结构、安全边界、缓存和恢复机制。

最终相关回归60项全部通过。全量回归450项为448通过、1跳过、1失败；浏览器续跑测试等待就绪信号超时，单独复跑通过，偶发原因未确认。随后来源结构加固通过相关60项和六组压力复测；全量日志保留，不宣称全量全部通过。最终压力证据见`learning_eval/reports/context-compaction-stress-final.json`。
