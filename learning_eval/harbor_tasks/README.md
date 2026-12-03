# Harbor 容器恢复评测

在仓库根目录运行 `python -m learning_eval.harbor_run`。主机需要可使用 Linux 容器的 Docker 引擎及 uv。命令用独立的 Python 3.12 启动 Harbor 0.27.0，容器内用 Python 3.11 运行项目。首次构建需要访问基础镜像和 Python 包仓库。

每次运行都会在 `learning_eval/reports/harbor-*/` 创建独立构建上下文和 Harbor job。进入 `jobs/sql-resume/` 下的 trial，查看 `result.json`、`agent/` 和 `verifier/`。命令会检查 trial 的异常和 reward；缺少结果或得分不为 1 时返回非零。

本任务使用 Harbor 的 oracle 执行固定的故障脚本。脚本调用项目原有的 run_turn 测试 worker，脚本模型固定生成一次创建练习的工具调用。SQLite 提交后、图回执写入前，父进程向该 worker 发出 SIGKILL，再用新 worker 续接同一 job。验证器重新只读打开任务库和业务库，核对两次尝试状态、题干、练习和回执数量。它评估进程恢复和写入幂等性，不进入真实模型的 50 题成功率分母。

LangSmith 的单题实时实验仍走 `python -m learning_eval acceptance` 的 `--trace-mode langsmith` 入口。容器恢复实验使用合成资料和脚本模型，无需给容器提供模型或 LangSmith 密钥。
