# Lesson 232 · 从聊天按钮到实际运行的 Agent 架构

## 学习目标

用同一条问题看清三个时间点。点击按钮时你改变会话偏好，发送时程序固定这次请求的执行器，模型要采取行动时程序再决定这一步可以看到的工具。能够在执行日志中分别找到这三件事，就可以开始自己设计对照实验。

## 修改前后和代码职责

原先正式聊天沿用多 Agent 默认入口，评测已有全工具单 Agent。本次在聊天输入框提供两种架构，并给单 Agent 增加按需扩容。每个会话独立保存，旧会话默认多 Agent。显式恢复沿用原任务，队列中新消息使用发送那一刻的选择。

| 文件 | 可以沿着读的内容 |
|---|---|
| web/index.html、web/styles.css、web/app.js | 双段按钮、选中样式、保存偏好、发送参数 |
| web_api/schemas.py、web_api/chat.py、session_repository.py | 限定 single/multi，按用户和会话保存 executor |
| conversation_control.py、app_runtime.py | 接收请求、固定队列参数、把架构写进持久化任务的 extra |
| companion_harness/request_pipeline.py、agent_core/continuation.py | 从任务取得架构，恢复对应执行器，进入 run_single_result 或 run_supervisor_result |
| agent_core/single.py、agent_core/tool_menu.py、agent_core/agents.py、agent_core/tool_policy.py | 建立按需工具菜单、切换下一次模型输入、执行前核验、记录扩容结果 |
| agent_core/context_assembly.py、web/context-inspector.js | 装配可选背景、记录并展示每次调用的目标比例、实际估算量和菜单 |
| web/run-view.js、web/trace-view.js | 解释请求使用的架构和扩容事件 |
| learning_eval/ablation.py、ablation_web.html、ablation_web.js、artifacts.py（均在 learning_eval） | 相同种子复制四份、使用正式执行逻辑、比较首次结果和最终交付、提供成果查看入口 |
| learning_eval/tests/test_executor_switch.py | 脚本模型、实际浏览器切换、数据隔离及扩容边界验证 |

## 跟一次真实代码路径

在「Python 学习」会话点击“单 Agent”。前端请求保存偏好，后端修改 sessions 表这个会话的 executor。发送“根据笔记《Python self》出一道普通练习并保存”时，前端把 single 放进聊天请求。submit 接收后分流。可立即执行的消息创建 job，job 是持久化工作记录；需要等待的消息把 executor 连同正文写入队列。轮到它时，运行线程绑定 job，execute_request 读取架构，run_turn 组装工具并选择执行器。换会话或重启后，界面重新从会话记录取偏好。

单 Agent 直接看到 search_notes、read_note 和 activate_tools。搜索并读取笔记后，模型根据“出题”选择练习组。activate_tools 返回新增名称。下一次模型调用前，程序才把这些工具的参数说明加入输入。执行工具的入口还记着上一次真正提供的名单。一条模型回复里即使同时要求“启用练习”和“创建练习”，也要等下一次模型调用才能使用新增工具。扩容本身是程序内的操作，模型提出这个请求所花的轮数和用量正常计账。

多 Agent 的主模型可以直接回答，也能用 start_task 给专业角色派任务。新组 D 则使用与按需单 Agent 相同的业务工具池，开始时展示全部允许的工具。A 与 D 比较的是工具呈现方式，B 与 C 比较的是串行和并发。

## 读懂上下文面板

token 是模型处理文本和工具说明时的计量单位。程序先预算系统规则、当前问题、工具定义以及执行中的消息，并给输出预留空间。余量用于历史与记忆、资料证据、工作进展三类可选背景。按这个顺序，单 Agent 目标为 30/45/25，主 Agent 为 35/20/45，专业角色为 15/55/30。每类先尝试在自己的额度内取高优先级材料，剩余额度再给其他候选材料。资料为空时相应类别可以为零。分类数字采用本地估算，API 的实际输入输出用量单列。若要控制配比变量，在评测界面选“各角色统一 30 / 45 / 25”。

## 操作验证与实际结果

1. 退出桌宠后重新打开桌面快捷方式。选择会话，点“单 Agent”，发送上面的出题请求。打开本轮执行详情和模型上下文面板，先看第一步可见工具，再看扩容后的工具。
2. 打开学习评测，选“四组对照 · 含全工具单 Agent”和 S3 案例。历史报告 20261125-131709-639112825f 是本次保留的离线演示。四份种子初始哈希相同，每份都实际读取笔记、在自己的临时业务库里建了一题，四组硬规则通过。A 五次调用看到的工具数为 3、3、3、6、6；D 四次均为 29。
3. 测试使用脚本模型决定动作，运行正式执行器、真实业务工具与 SQLite。浏览器测试经本机 WebSocket 切换按钮，刷新后仍选中单 Agent，第一条仍在运行时切换多 Agent，第二条排队并按所选架构登记；重复发送同一请求编号仅保留一份工作。主回归 33 项通过，额外恢复菜单测试通过，界面兼容复测 8 项中 7 项通过、1 项跳过。
4. 重跑核心验证可在项目终端执行下列命令。

```powershell
.\.venv-deepagents\Scripts\python.exe -X utf8 -m unittest learning_eval.tests.test_executor_switch
```

## 自己动手与当前限制

先用闲聊观察单 Agent 直接回答，再换成题目中的跨工具任务。最后试“分别查笔记与待复习主题，再把两边内容对照”。记录四组质量、耗时和首次有效结果时间。首次结果指标取第一次有命中或来源等可核查信号的成功业务工具事件，缺少信号时采用已完成回答的耗时。每组可重复多次；在多个随机样本上比较才适合总结适用场景。

本次没有付费模型验证。离线报告反映工具可见性、执行路径与确实发生的读写。工具多少、调用轮数可以直接比较，实际省钱幅度、回答质量以及什么场景并发更优，需要真实模型与同预算重复评测。百分比只约束可选背景，总输入还包含必要消息和工具参数。
