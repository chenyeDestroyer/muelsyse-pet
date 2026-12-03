# 每次任务的成本与失败分析 Implementation Plan

> For agentic workers：后续使用 `executing-plans` 按阶段执行、核验并更新复选框；不隐式启动子 Agent。

**Goal：**每次案例运行可追溯地展示成功状态、失败步骤、模型调用次数与 Token、费用、总耗时和实际存在的运行记录；所有失败尝试也进入统计。

**Architecture：**复用现有单轮 `UsageLedger`，先完成调用明细与追加式持久化，再按唯一调用 ID 合并各轮及评委明细。预算负责准入，账本负责事实，独立计价器负责金额，报告从同一份事实生成。

**Tech Stack：**Python 3.11、asyncio、ContextVar、LangChain 回调、JSONL、现有 SQLite、unittest。首版沿用 Python 评测器，借鉴 Trace/Span 关联，不以接入 OpenTelemetry SDK 或迁移 Inspect AI 为前置条件。

**计划状态：**阶段一已实施并完成离线验收；成本阶段二、三保留待执行。可靠续跑首版已按用户后续授权实施，见 `docs/WEB_RUN_CONTROL.md`。账本阶段一与本轮业务续跑是两项独立交付；本轮不代表成本聚合或真实服务商计价已经完成。

**初始设定：**2026-10-21，当时仅保存计划并解释概念。**本次实施：**用户已授权执行阶段一，现已完成，详见末尾实施记录。

---

## 1. 初始方案核对（阶段一实施前的基线）

本计划以2026-10-21本轮实际源码为准，不回滚或覆盖其他正在进行的改动。

| 文件 | 当前可复用的基础 | 本计划仍需补齐 |
| --- | --- | --- |
| `agent_core/usage.py` | 请求级账本、回调ID去重、usage_complete校验、merge方法 | 调用身份/时间/阶段、开始即落盘、恢复、全退出路径和合并冲突规则 |
| `agent_core/agents.py` | 统一客户端、usage回调、角色标签 | 将模型身份和调用关联信息交给采集器 |
| `companion_harness/engine.py` | 单轮入口、请求目录、正常路径的最终usage | 早期返回、异常和取消的统一计量收尾；辅助操作失败状态 |
| `agent_core/runtime.py`、`conversation_store.py`、`companion_harness/memory.py` | 摘要和记忆的模型标签；业务状态 | 操作状态与模型状态分开；识别内部捕获并返回的错误 |
| `agent_core/budget.py` | EpisodeBudget、估算预留、用量结算 | 与调用明细关联；预算预留不得冒充真实消耗或费用 |
| `companion_harness/ablation/budget.py` | 旧Budget失败记录和可选价格计算 | 复用经验，明确与新预算/账本的职责，避免重复相加 |
| `agent_eval_lab/adapters.py`、`runner.py` | worker隔离、运行状态、耗时、部分记录 | 案例账本、跨进程编号、超时恢复、报告保留usage和失败细节 |
| `companion_harness/rsi/evaluation.py`、`rsi_service.py` | 业务runner后独立调用评委，审计元数据 | 将评委纳入案例成本；临时目录清理前保存审计材料 |
| `evaluation/learning_eval.py` | 多步业务检查及结果usage的数值汇总 | 统一使用调用明细合并；兼容已有业务检查，避免重放重复计费 |

上一轮14项离线诊断是当时源码的行为证据；本轮 `usage_complete` 和 `merge` 已存在，不能直接拿旧诊断中预期“缺陷仍存在”的断言验证新代码。实施时保留旧结果，建立针对当前目标的验收测试。

## 2. 执行顺序与边界

1. **阶段一：先补账本与失败落盘。**优先级最高；它的记录可靠性通过后，再进入阶段二。
2. **阶段二：贯通案例、辅助调用和评委。**首版明确选择“保留单轮账本，按调用明细合并”，不依赖简单增加外层装饰器。
3. **阶段三：补独立计价与统一报告。**使用前两阶段的事实记录计算与展示，失败支出不得排除。

保持现有业务权限、用户界面字段和历史记录读取兼容。工具操作必须保留关联信息；工具内部有模型调用时，该调用另记模型费用。先覆盖总模型费用，外部搜索等其他服务成本单列范围，不能把仅模型费用称为全部运营成本。

## 3. 阶段一：账本与失败落盘（已完成）

**计划涉及的运行文件：**扩展 `agent_core/usage.py`；新增职责单一的 `agent_core/usage_journal.py` 处理追加与恢复；衔接 `agent_core/agents.py`、`companion_harness/engine.py`；新增 `companion_harness/request_accounting.py` 统一请求收尾，并微调 `web/app.js` 的用量、状态和耗时底栏。上述阶段一文件已实现。

**计划测试文件：**`E:\LangChain\muelsyse-pet-cost-analysis-20261021\test_usage_persistence.py`，保持项目外测试资料习惯。

- [x] 1A：定义并核对记录契约。保留现有 `calls/input_tokens/output_tokens/total_tokens/missing_calls/complete/details` 兼容字段，新增以下明细，不写完整提示词、资料正文、密钥或原始异常正文。

| 字段 | 含义与规则 |
| --- | --- |
| schema_version、event_id | 版本与事件唯一标识，用于兼容读取和事件去重 |
| trace_id、request_id、task_id | 案例、单轮与子任务归属；不可观测时明确缺失 |
| span_id、parent_span_id | 操作父子关系，不自动假定已符合OTel编码规范 |
| call_id、attempt、label、phase | 调用唯一ID、重试序号、角色和步骤；重复回调不产生新尝试 |
| provider、model、response_id | 模型身份与可用的响应证据；配置值与实际响应元数据区分 |
| started_at、ended_at、duration_ms | UTC时间供关联，单调时钟测持续时间；跨进程不直接相减单调时钟 |
| status、error_code、error_type | running/completed/failed/cancelled/interrupted，稳定错误分类 |
| usage、usage_source、usage_complete | 提供方用量及来源；无效或未提供明确未知 |

- [x] 1B：对当前 `usage_complete` 和去重做有意义的回归。覆盖合法零值、缺字段、布尔值、负数、总量不一致、重复结束、失败后成功重试、两个并发请求不串账。保存原始计量信息；供应商口径不匹配时标未知，不强行改写成完整。
- [x] 1C：实现模型开始事件追加落盘，然后才允许实际请求继续。每条完整JSONL事件写入后flush；首版对关键开始/结束记录同步到文件。使用锁保护同进程并发；每个worker独立文件，父进程合并，避免跨进程同时追加一个文件。
- [x] 1D：实现恢复：按event/call ID重建最新状态；重复事件幂等；尾部半行不掩盖已完成行，损坏行要产生完整性警告。已结束记录不被较旧running覆盖；有开始无结束的调用标interrupted，Token和完整费用未知。恢复读取不能自动重跑业务工具。
- [x] 1E：在创建请求身份和目录后绑定账本与journal；统一收尾正常、模型异常、用户取消、整体超时、早期文件/资料拒绝和存储异常。最终结果采用临时文件替换保存。记录写失败必须显式暴露，不能继续声称采集完整；已提交业务操作不自动重试。

**验收条件：**

- [x] 正常成功有调用身份、阶段、起止时间与usage，重复回调不重复计数。
- [x] 失败、取消、中断的尝试均保留；没有usage时只展示已知合计，完整性为否。
- [x] 发模型请求前已存在该调用的开始记录。
- [x] 用测试子进程写开始事件并保持运行，父进程终止该测试进程后仍能恢复此记录；仅测试专属临时目录和明确持有的测试进程句柄。
- [x] 早期拒绝确实未发模型请求时可证明0次；journal丢失或损坏不能推断0次。
- [x] 不影响现有流式正文、阶段交付、历史usage读取；日志失败不会被伪装成正常完成。

**已执行的阶段一验收命令：**

```powershell
Set-Location -LiteralPath 'E:\LangChain\muelsyse-pet'
& '.\.venv-deepagents\Scripts\python.exe' -X utf8 -B 'E:\LangChain\muelsyse-pet-cost-analysis-20261021\test_usage_persistence.py'
```

实际结果：25项离线验收通过；真实测试子进程被终止后，恢复得到2次调用、已知12 Token、1次用量未知。另有2项真实Chromium界面测试通过、11项既有流式/学习评测测试通过、27项单多Agent回归中26项通过、1项因Windows缺少符号链接权限跳过。所有模型响应均为模拟；日志与截图位于项目外的 usage-phase1 / cost-analysis 目录。

## 4. 阶段二：案例、辅助调用和评委

**计划涉及：**`agent_core/usage.py`、`agent_eval_lab/adapters.py`、`runner.py`、`companion_harness/engine.py`、`memory.py`、`agent_core/conversation_store.py`、`companion_harness/rsi/evaluation.py`、`rsi_service.py`、`evaluation/learning_eval.py`。沿用已有模型/工具事件，在必要处补操作span身份，不另造重复业务日志。

**计划测试文件：**`E:\LangChain\muelsyse-pet-cost-analysis-20261021\test_case_accounting.py`。

- [ ] 2A：为每个 `case_id + arm + repeat` 分配独立trial与trace，单轮继续独立账本。根级合并读取每轮details，以call_id去重；校验同ID身份冲突并保留完整性警告。模型叶子记录计费，父节点只展示小计。
- [ ] 2B：补齐完整性层次：已记录调用的usage完整、已声明入口的采集覆盖、恢复记录是否完整分别标记；不能用非空账本或原complete字段证明全链路覆盖。
- [ ] 2C：摘要和记忆沿用现有标签。未触发、只读跳过、无内容可保存、模型失败、格式解析失败、存储失败分别记录。模型请求成功但记忆JSON失败时，保留模型usage并把解析操作标失败；是否阻断主任务按案例目标判断。
- [ ] 2D：独立建立scorer账本并合并进trial。评分异常/超时也保存尝试和费用未知状态。业务执行状态与evaluation_status分离；评委失败使质量结论未知，不能伪造成产品答案错误。
- [ ] 2E：worker通过显式参数传trial/trace/parent ID；父子进程使用独立journal。超时后父进程读取已落盘明细，并生成实际存在的失败结果清单；不依赖worker的finally执行。ContextVar只管各自进程内的作用域。
- [ ] 2F：历史重放保留original_usage供查看，本次新增消耗另记；案例总账不重新累加历史扣费。RSI运行的临时日志在目录清理前导出到持久运行目录；学习业务评测从明细合并，不能同时再加其旧数值总量。

**验收条件：**

- [ ] 测试设定主/子/摘要/记忆5次655 Token，评委再1次35 Token，案例总计6次690 Token；单轮账本仍保持5次655 Token。
- [ ] 多轮合并、重复合并、重试、历史回执重放均不重复统计；两个trial并发时互不串账。
- [ ] 真实调用项目的记忆方法，假模型返回不合法JSON时，模型完成并保留45个测试Token，解析span失败；45不是固定业务成本。
- [ ] 评委失败有持久运行记录；质量标未知，已知消耗不丢失。
- [ ] 强制结束测试worker后，父报告仍可读到已持久化明细，未观测部分明确未知；所有报告链接实际存在。

后续命令：使用项目Python运行上述 `test_case_accounting.py`，预期unittest为OK。该命令与文件均在本阶段实施后验证，不以本次写计划当作测试通过。

## 5. 阶段三：计价与报告

**计划涉及：**新增 `agent_core/pricing.py`；衔接 `agent_core/budget.py`、`companion_harness/ablation/budget.py` 和 `report.py`；修改 `agent_eval_lab/adapters.py`、`runner.py`、`scoring.py` 的汇总出口，补齐RSI审计和学习评测报告。计价不改变原有业务成功规则。

**计划测试文件：**`E:\LangChain\muelsyse-pet-cost-analysis-20261021\test_cost_reporting.py`。

- [ ] 3A：独立计价器接收规范化调用记录和价格快照。价格按供应商、模型、币种、有效版本及计费类别区分；金额用Decimal计算，最后展示时舍入。普通输入、缓存、输出、推理等按供应商定义映射，不重复累计子集。
- [ ] 3B：区分known_cost、estimated_total_cost和billed_cost。缺用量、缺价格、采集覆盖不足时，全量估算为null；有账单证据才填实际扣款。EpisodeBudget的charged_tokens包含估算预留，不能直接拿来计费。
- [ ] 3C：分别展示execution_cost、evaluation_cost、all_in_cost；优化器成本记实验级，不擅自摊入某个案例。失败尝试与恢复重试均包含；混合币种先分币种展示，不默认兑换。
- [ ] 3D：报告保留下表六项和完整性依据。单次result与全套report引用持久记录；父进程兜底结果也满足契约。保存成功定义版本，硬规则通过不冒称教学质量通过。
- [ ] 3E：按同一架构组、同一案例集合汇总总支出和成功单位成本；全量费用未知时指标为null；成功数为0时为null并标no_success；评分未完成时标待定。保留所有失败运行，不能筛掉后再算。

| 用户需要看到的内容 | 报告契约 |
| --- | --- |
| 是否成功 | runtime_status、hard_pass、quality_status、evaluation_status、task_success、success_definition_version |
| 失败在哪一步 | failed_step/span_id、error_code、failure_category、attempt、recovered、evidence_ref；因果不明标unknown |
| 总模型调用数与Token | 已记录尝试数、已知input/output/total、missing_calls、coverage；SDK内部尝试观测不到时另标未知 |
| 总费用 | known_cost、estimated_total_cost、币种、价格版本、执行/评分分项、pricing_complete |
| 总耗时 | 根级单调时钟耗时；分列业务与评分，不能把并发span时间相加当总耗时 |
| 对应运行记录 | trial目录、result文件、调用journal的实际存在路径及trace ID |

**验收条件：**

- [ ] 虚构费用0.02、0.03、0.05元且成功2次，全部费用0.10元，成功单位成本0.05元；失败的0.03元确实参与分子。
- [ ] 将任一完整费用改未知，完整总费用和成功单位成本变null；已知部分仍可查看。
- [ ] 缺价格、多模型、缓存、重复ID、失败有usage、失败无usage、0次调用、0成功均有独立用例。
- [ ] 每条成功/失败/超时报告包含六项信息；trace与文件引用经文件存在性检查；旧报告仍可读取且不回填虚假0值。

后续命令：用项目Python运行 `test_cost_reporting.py`，预期unittest为OK；运行现有 `python -m agent_eval_lab validate` 只验证数据格式，不冒充真实业务成功。

## 6. 课程、验证和后续工作状态

- [x] 本轮解释“评委漏账”：单轮账本已退出，评委在范围外调用；需要独立计量并合并。
- [x] 本轮解释“记忆解析失败仍有45个测试Token”：模型已完成生成，后续JSON解析失败不撤销先前消耗。
- [x] 本轮将三阶段设为当前专项计划，并核对当前源码已有基础。
- [x] 阶段一实施与验证。
- [ ] 阶段二实施与验证。
- [ ] 阶段三实施与验证。

每批运行代码变更都按AGENTS.md新增对应Obsidian课程；先检查最大编号，不覆盖旧课。测试资料留项目外。只有明确被用户指定补充某课时才优先更新该课。

当前目录不是可依赖的Git仓库；实施时先重新核验版本管理状态，能用Git时分批提交，不能用时保留变更前备份和文件差异，不杜撰提交记录。

本轮没有调用真实模型或使用真实价格。后续先完成离线故障注入，再以小案例做真实接口验证，并明确调用范围和费用来源。完成计划设定不等于完成三阶段实现，也不等于用户已经理解全部知识。

## 7. 阶段一实现说明（2026-10-21）

每次模型调用先同步追加开始事件，结束或失败时追加结果；恢复只读，未结束调用标interrupted。正式请求的正常、异常、取消、提前拒绝与超时均统一保存usage及原子result；日志写失败会阻止后续请求并显式失败。网页底部显示整轮已知Token、缺失情况、调用状态和本轮耗时。硬杀进程无法即时推送页面，账本可重启后只读恢复；本阶段没有自动将恢复记录回填聊天历史，也没有从任意模型或工具调用断点续跑。费用及每个交付阶段的独立用量归属仍属后续工作。

## 8. 新增后续目标：可靠续跑（2026-10-21，仅设计）

用户要求主要讨论设计思路并作为后续目标。已登记 `evaluation/SAFE_RESUME_DESIGN.md`：推荐稳定任务单、业务步骤检查点、写入前意图与回执核对；首版手动恢复白名单内本地步骤，复用已提交成果，不盲目重放未知写入。下一步若启动该目标实施，应先将设计转成分批实施与故障注入计划。原成本阶段二、三未被取消，也未被标为完成。

后续实施更新：用户明确要求本轮一并实现停止、可靠续跑与修改重跑。已接正式 Deep Agents 主聊天，支持稳定任务单、主协调器／子图步骤恢复、笔记固定目标对账和不同任务版本；实际终止进程与浏览器验证记录在 `learning_eval/reports/`。完整说明见 `docs/WEB_RUN_CONTROL.md`，不把此项工作算作成本阶段二、三完成。设计文档现位于 `learning_eval/docs/SAFE_RESUME_DESIGN.md`。
