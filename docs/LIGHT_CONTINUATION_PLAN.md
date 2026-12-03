# 轻量会话续聊实施计划

目标：保存用户原话，让现有主模型结合已落盘进度决定继续、只回答或新任务；不建立完整步骤依赖图。

架构：网页不再按固定短句拦截。普通输入先有自己的任务尝试和账本；有未完成任务时，主模型在同一记账范围内作一次结构化决定。确定继续后，以事务将本次尝试关联回原任务，保留原问题身份。主协调器重新决策，旧子任务不会抢先启动；已完成结果和真实回执可以复用。

- [x] 先增加失败测试：任意表达、原问题与新要求共存、只回答不误完成原任务、新任务不污染旧任务、旧子任务不抢跑、工具错误与来源可见、取消与进程终止恢复。
- [x] 扩展 jobs.py 的输入身份和尝试绑定；原任务原文不可变，网络期间不持有 SQLite 事务。
- [x] 增加 continuation.py，从现有记录构造有界恢复材料；同一主模型返回 continue/new/respond/clarify，不使用自然语言关键词分类。
- [x] 更新主协调器与子图恢复：先接纳新消息；未完成旧任务仅显式重新委派后执行；参数变化建立新的子任务图，原回执仍保留。
- [x] 更新网页和 AppRuntime 入口，保留显式新任务、完整重跑和多候选选择。
- [x] 执行专项与相关回归、真实子进程终止及 Chromium 测试；条件允许时在隔离目录执行少量真实模型验证，单独报告。
- [x] 更新使用说明；写入新的 Obsidian 课程并校验副本哈希。

主要文件：app_runtime.py、web/app.js、companion_harness/jobs.py、companion_harness/engine.py、agent_core/continuation.py、agent_core/durable.py、agent_core/runtime.py、agent_core/context.py、agent_core/turn_lifecycle.py。

测试统一放 learning_eval/tests，证据放 learning_eval/reports。项目不是 Git 仓库，修改前副本保存在 E:/LangChain/muelsyse-pet-light-continuation-20261021。不修改其他会话的无关改动。

验收命令：.venv-deepagents/Scripts/python.exe -X utf8 -B -m unittest learning_eval.tests.test_light_continuation learning_eval.tests.test_resume_execution learning_eval.tests.test_resume_process learning_eval.tests.test_run_control learning_eval.tests.test_run_control_browser -v。

限制：恢复已保存的业务上下文，不恢复远程生成的内部状态；未知外部写入不盲目重试；语义准确率须与脚本模型的执行机制测试分别报告。

实际结果：73 个独立离线用例通过；最终三种真实模型意图验证通过。详细证据见 learning_eval/reports/light_continuation_verification.json。课程同步收据位于修改前备份目录，编号由写入时 Obsidian 最大编号决定。
