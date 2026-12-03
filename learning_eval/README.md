# Harbor 评测

从项目根目录运行。先用以下命令预览题号和架构，预览不调用模型。

~~~powershell
.\learning_eval\bench.cmd compare --plan
~~~

| 想做什么 | 入口 |
| --- | --- |
| 运行校准、架构对比、工具披露或记忆压缩消融 | [命令、指标与 LangSmith 使用说明](PAIRED_HARBOR.md) |
| 改实验配置 | [paired_config.json](paired_config.json) |
| 看架构题、消融题、指标计算 | [架构题](paired_cases.py) · [消融](paired_ablations.py) · [指标](paired_metrics.py) |
| 看运行结果 | [reports](reports/)，每次配对实验的汇总在该批次的 summary.md |
| 单独验证进程中断后恢复 | 运行 .\.venv-deepagents\Scripts\python.exe -m learning_eval.harbor_run，查看 [sql-resume 容器任务](harbor_tasks/sql-resume/) |

其余 Python 模块供运行器准备合成数据、执行任务、核对数据库和记录轨迹。桌宠功能的回归测试在 [tests](tests/)。
