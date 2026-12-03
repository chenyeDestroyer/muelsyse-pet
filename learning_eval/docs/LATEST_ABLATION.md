# 当前版本重复对照与定向消融

启动一批新的真实模型实验（会使用当前配置的付费模型）：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.resume_experiment --live --repetitions 3
```

不加 `--live` 只写执行计划、源码快照和案例，不调用模型。`--case H01 --case H02` 可限定案例；新实验使用新目录，拒绝覆盖已有结果。

本次用于能力结论的正式报告位于 `learning_eval/reports/latest-ablation-20261026-minimax/`。主模型DeepSeek中途返回402余额不足，因此使用项目已配置备用模型统一重跑60次，未更改产品配置。复现本次模型时在上述命令后加 `--model-source configured_fallback`。

原始`summary.json`保存运行统计；`audit/summary.json`、`audit/report.md`为统一离线修正两项评分器问题后的派生结果，原score未覆盖。`analysis.md`解释结果和限制，`resume-project.md`是简历稿；`source.zip`与manifest保存源码、模型配置、案例、预算和顺序。每个案例/重复次数下的两组各自保存SQLite、笔记、工具事件、逐轮状态、模型输入与评分。运行代码和原始评分冻结；C01否定句修正是在第44条记录时确认的审计修订，不声称全部审计规则都在运行前固定。

## 三个问题分别比较

|问题|案例|对照|每组重复|episode数|
|---|---|---|---:|---:|
|单Agent与多Agent有什么差异|T01/T05/T09/T13/T17/T21|single / multi|3|36|
|自动背景装配有无帮助|C01偏好召回、C02旧对话细节|multi / no_background|3|12|
|旧错误和成果自动交接有无帮助|H01读取失败、H02已保存后继续更新|multi / no_handoff|3|12|

不把三种不同范围混成一个总体成功率。多Agent组使用2个子任务槽位，但模型是否实际并发由其决定。

`no_background`移除自动候选、历史背景和跨任务工具结果再次注入；仍保留用户原文、当前状态、原生AI/ToolMessage、TaskHandoff、容量与配对检查。`no_handoff`只移除TaskHandoff。因此这里测试的是自动背景注入的作用，不是把整个上下文安全层卸载。

## 如何判断

- **程序验收通过**：运行completed，并满足冻结合同中的真实业务状态与事实字段检查；completed本身不等于成功。
- **模型建议通过**：核心六题在程序通过基础上，独立模型语义合同与质量门槛也通过；不等于人工认证。
- **三次全部通过**：同一案例在该组的三次重复均满足程序验收。重复不是新增独立任务。
- **耗时**：业务执行与保存，不包含种子准备及评委；失败也计入均值和中位数。
- **Token**：episode内主Agent、子Agent和同步意图识别等实际模型调用；不完整记录保留已知部分，总量和均值标未知。所有组冻结自动记忆提取与会话摘要刷新，因此不能把这个数当作开启后台学习后的产品完整成本。
- **评委成本**：在独立UsageLedger中记录所有主备尝试，不并入被测任务成本。

## 能说明什么

这是开发集和有限重复。H01/H02的旧错误是明确注入的历史，H02保存成果和当前读写都是真实SQLite/文件操作。实验从“已经选中旧J”开始，不验证意图路由选J，不验证进程被强杀后的全套恢复。固定的是案例、顺序、模型配置和预算，不能保证远程模型逐字复现。

源码、原始判分或案例发生变化时批次停止，不能继续拼成同版本结论。设施调试中的 `latest-ablation-20261026-main`、`latest-ablation-20261026-final`，以及服务余额不足的 `latest-ablation-20261026-verified` 均单独保留，不混入MiniMax结论。`work-accounting.json`另列前置试跑已知用量和未知项。
