# 在 Harbor 中比较桌宠 Agent

在项目根目录打开 PowerShell，先启动 Docker Desktop。命令使用仓库的 Python 环境，通过 uvx 调用 Harbor 0.27.0。每道题在独立的 Harbor 环境中启动桌宠和 MySQL，在同一题里执行两组。初次运行会构建镜像。容器需要能访问 MiniMax 和 LangSmith。正式运行前，在项目的本机 `.env` 或当前终端配置 `LANGSMITH_API_KEY`，MiniMax 复用桌宠已有的模型名、地址和密钥。

## 运行

```powershell
cd E:\LangChain\muelsyse-pet
.\learning_eval\bench.cmd compare --plan
.\learning_eval\bench.cmd calibrate
.\learning_eval\bench.cmd compare
.\learning_eval\bench.cmd tools
.\learning_eval\bench.cmd memory
```

临时换模型可加 `--model`。例如 `.\learning_eval\bench.cmd calibrate --model deepseek-flash`，随后运行 `.\learning_eval\bench.cmd compare --model deepseek-flash`。用 `--plan` 可免费预览本批计划。与已配置的聊天或备用模型同名时，复用对应配置的地址和密钥；全新型号默认走聊天服务，已配置 MiniMax 备用服务时新的 MiniMax 型号走该备用服务。型号需由该服务提供并支持工具调用。省略参数沿用原来的 MiniMax 评测选择。运行目录的 `manifest.json` 记录最终选定的模型。

| 命令 | 运行内容 |
| --- | --- |
| `compare --plan` | 只列正式题号和实验臂，无需密钥。三个正式模式都支持 `--plan`。 |
| `calibrate` | 25 道独立长任务分别跑单、多 Agent，总共 50 次。整批完成并满足轨迹条件后生成共同预算。 |
| `compare` | 25 道短任务、25 道长任务，各跑两种架构，共 100 次。自动查找同源码、同模型、完整校准集的预算。 |
| `tools` | 12 道定向读取题。两组共用主管的一次真实委派，比较子角色看到 1 个与 25 个工具的效果。实际执行权限相同。宽菜单冻结了从项目 29 个本地业务工具中选出的 25 个真实 Schema。 |
| `memory` | 10 段固定的子角色历史，每段包含长工具回执。比较先缩长工具正文再做事件摘要、直接做事件摘要的效果。 |

只想熟悉流程，可以先运行 `.\learning_eval\bench.cmd compare --smoke --case S03`。它用真实 Harbor 和 MySQL，模型返回固定文本，轨迹留在本地。想观察真实模型在云端的第一条轨迹，可以运行 `.\learning_eval\bench.cmd calibrate --case C51`。单题校准会产生两次真实架构运行，仅用于检查链路。正式比较需要完整校准。已校准后可以用 `compare --group short`、`compare --group long` 或 `compare --case L01` 单独运行。默认逐题串行。

## 成绩怎么算

- **共同预算**。校准前就固定排除条件。一次校准运行必须通过业务验收、有工具证据、用量可核对，且没有同请求同名同参数重复调用、失败或被拒绝的工具、不可解析的提案、委派错误、无进展重试或同一写入换操作键。保留整次运行或排除整次运行。取两种架构合格运行中总 Token 最大值，乘 1.5 向上取整。两种架构都要有合格记录。每题两组从相同预算开始，主模型、子角色和所有轮次共享一个账本。模型调用前按输入估算和输出额度预留，返回后按实际用量结算。报告另记实际超额。
- **端到端成功率** = 通过全部目标、行为约束、工具轨迹与数据库终态核验的运行数 ÷ 这组计划运行数。按架构分列短、长和跨轮跨度。跨跨度组属于长任务子集，已经计入长任务分母。没有拿到有效验收结果的运行单列在 `unknown` 和基础设施错误里，仍占计划分母。
- **预算终止率** = 实际触发 Token 准入拒绝且未完成的运行数 ÷ 这组计划运行数。超时、接口故障和业务答错各自留痕。正式比较时发生的重复调用照常计费、照常评分。
- **工具披露**。平均单轮输入 = 被测子角色有完整统计的输入 Token 总和 ÷ 对应模型调用数。工具选错率 = 选错工具的提案数 ÷ 全部可判定工具提案数。一次模型回复如提议多个工具，逐个计数。报告同时保留实际暴露的工具名和可测样本数。主管选路用量与子角色输入分开。
- **记忆压缩**。检查回答能恢复多少条预先标注的原始事实，按正确事实数 ÷ 要求事实数汇总。同时观察输入消耗和实际压缩触发记录。没有有效分母的指标显示为空。这个实验测同一段历史在两种压缩策略下的保真度。

## 找题目、配置和结果

| 想查看的内容 | 位置 |
| --- | --- |
| 架构题目、跨跨度标记、评分规则 | `learning_eval/paired_cases.py` |
| 工具与记忆消融 | `learning_eval/paired_ablations.py` |
| 公共配置、预算倍率、LangSmith 项目名 | `learning_eval/paired_config.json` |
| 指标与分母 | `learning_eval/paired_metrics.py` |
| 容器环境和独立验收器 | `learning_eval/harbor_tasks/paired/` |
| 本批次成绩 | 控制台打印的 `Harbor report` 目录。默认在 `learning_eval/reports/paired-<模式>-<时间>-<编号>/`。先看 `summary.md` 表格，机器可读版是 `summary.json`。逐题记录及 `trace_url` 在 `rows.json`。消融表格使用两组均有有效测量的配对样本，并显示覆盖率。 |
| 预算依据 | 校准目录的 `budget.json`，列出纳入样本、排除样本及原因、共同上限。 |
| 失败排查 | 批次里的 `infrastructure-errors.json` 和 `jobs/<题号>/<trial>/` 下的 Harbor 结果、验收日志及产物。Harbor 的 reward=1 表示独立验收器确认测量可信，业务通过看 `end_to_end`。 |

LangSmith 打开 Tracing，选配置里的项目，按 `case_id` 和 `arm` 找两条 `paired_episode`，进入 Details 查看子调用及输入、输出 Token。跨轮请在一条题目轨迹里展开各轮。想在 Harbor 本地网页浏览，以实际批次的 `jobs` 目录替换下方占位路径，然后打开终端打印的地址。

```powershell
uvx --python 3.12 --from harbor==0.27.0 harbor view "本次报告目录\jobs"
```
