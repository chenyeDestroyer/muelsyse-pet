# 请求使用指标

选择一个已经落盘的单项目 `requests` 目录。命令按一级子目录枚举请求，结果写到标准输出。可以多次给出不同的 `--requests-root`。相同请求编号重复时会报错。命令没有默认数据目录，全程离线。

```powershell
python -m learning_eval.usage_report --requests-root "X:\chosen\project\requests"
python -m learning_eval.usage_report --requests-root "X:\chosen\project\requests" --jobs-db "X:\chosen\sessions.jobs.sqlite" --annotations "X:\chosen\labels.jsonl"
python -m learning_eval.usage_report --sample "X:\chosen\synthetic.jsonl"
```

**指标口径**

| 字段 | 证据和分母 |
| --- | --- |
| `completion` | 业务请求报告 completed 为分子，终态可知的请求为分母。失败、取消、中断和 incomplete 都计在分母。另列所有观察请求中有 completed 回执的比例。执行结束不证明业务成果正确。 |
| `terminal_duration` | 终态请求中有运行耗时的样本。按有序样本第 ceil(p × n) 个值计算 P50、P95，单位毫秒。 |
| `first_visible_reply` | 从请求发起到客户端第一次实际显示回复正文。只接受标有 `client_render` 的实测数值。后台模型调用、阶段提示和回复保存时间不能推算该项。 |
| `usage` | 优先复用真实 usage.jsonl 的去重调用账本，缺日志时可用该请求自己的新消费快照。重放只读 current_usage。有零调用回执的 UI 操作计零。汇总记录到的调用数、其中用量完整的调用比例，以及全请求用量完整率。已知 Token 合计仅覆盖有完整输入/输出计数的调用。 |
| `all_request_tokens_per_completed_request` | 全队列所有调用的 Token 合计除以完成请求数，计入失败请求消耗。如果仍有非终态、未知消费或零个成功请求则为 null。 |
| `jobs` | 同一任务的多次执行通过持久化 request_id 关联。只统计本次选定请求能关联到的不同任务及其当前完成数。任务状态可能随续跑改变。 |
| `actions` | 每个指标按请求去重。`yes` 是确认存在该动作的请求数，`known` 是确认有或无该动作的请求数，`unknown` 是其余请求数。比率只在已知样本内计算；有选择的标注不能代表所有用户。 |

**人工标注**

每个请求一行 JSON。明确观察到用户主动停止当前请求，记 `cancel`。明确点选调整当前工作，记 `steer`。人工接手完成当前任务，记 `takeover`。用户明确指出或改正本次输出错误，记 `correction`。普通追问、补充信息、后端取消或模型自动选择的 steer 不足以证明这些动作。已能关联到真实输入表时，显式 `mode=steer` 直接表明按过该控件。样本覆盖期内审核过、确认无该动作的请求可标 false。没有证据的字段留空。

```json
{"request_id":"example-a","reviewed":true,"labels":{"correction":true,"takeover":false},"first_visible_ms":360,"timing_source":"client_render"}
```

合成样本在每行增加 `status`，可带 `elapsed_ms` 和脱敏调用计数。样本内的 `known_tokens` 为 `counted_calls` 次用量完整的调用之和。下面的例子可分别复制到 sample.jsonl 中运行。合成结果标识为 synthetic_reviewed。

```jsonl
{"request_id":"example-a","reviewed":true,"status":"completed","elapsed_ms":2100,"usage":{"calls":2,"counted_calls":2,"known_tokens":900,"complete":true},"labels":{"correction":false,"takeover":false},"first_visible_ms":360,"timing_source":"client_render"}
{"request_id":"example-b","reviewed":true,"status":"incomplete","elapsed_ms":1800,"usage":{"calls":1,"counted_calls":0,"known_tokens":0,"complete":false},"labels":{"correction":true}}
```

人工确认有业务缺陷后，可在现有 `learning_eval/cases/badcases-v1.json` 登记脱敏的问题编号、同源家族、预期行为、严重度、confirmed 状态与可运行的 `learning_eval.tests` 测试标识。用 `python -m learning_eval.badcases --run --output <新报告路径>` 跟踪回归。单个动作标签没有记录用户指出的具体错误，不能自动生成或关闭回归项。
