# 运行记忆演示：真实模型与离线两种入口

## 推荐先看真实模型版

双击 `E:\LangChain\muelsyse-pet\learning_eval\start_live_memory_walkthrough.cmd`，无需启动桌宠。它使用项目现有的模型配置，最多请求模型3次，会产生API费用。如果项目模型配置还不可用，本次运行会记录失败，不会自动切换成固定答案。

只看窗口中的四段中文即可：

1. 给出一条模拟用户原话：每天复习self十五分钟，先看例子，再自己练习。
2. 真模型提取记忆，由项目真正的记忆模块检查原文引用并写入隔离数据库，窗口显示实际保存了什么。
3. 新会话第一次回答：不给记忆，观察模型是否如实说不知道。
4. 新会话第二次回答：装配器提供数据库中的记忆，观察模型是否回答出十五分钟和正确顺序。

模拟的是用户原话，记忆提取结果与两次回答都由当前真实模型生成。新会话没有直接带入旧会话原文；两次回答是相互独立的模型请求，不把第一次回答发给第二次。

也可以运行：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 learning_eval/memory_walkthrough.py --live
```

每次在 `learning_eval/reports/live-memory/<时间-随机编号>/` 创建新目录，包含：

- `report.json`：实际记忆、两次回答、7项状态检查、来源清单、耗时预算及真实模型用量。
- `model_calls.json`：每次模型调用实际接收的消息及原始返回，方便检查是否偷偷给出了答案。
- `usage.jsonl`：统一用量账本，包含记忆提取调用和两次回答调用。
- `work/`：本次独立的会话与记忆数据库。

程序退出码为0表示7项检查全部通过；非0表示有失败或运行异常，不能仅凭窗口出现“十五分钟”就算成功。每次生成新目录，不修改正式业务数据。程序固定测试同一个场景一次；它不代表全部问题可靠通过，也不验证真实主/子Agent的规划、工具调用或检查点恢复。真实模型通常仍有波动。

## 保留的离线演示

推荐在资源管理器中双击 `E:\LangChain\muelsyse-pet\learning_eval\start_memory_walkthrough.cmd`。它固定使用项目`.venv-deepagents`环境，窗口最后会暂停。无需启动桌宠或填写模型密钥。

也可在VS Code打开`learning_eval/memory_walkthrough.py`，选择项目`.venv-deepagents/Scripts/python.exe`解释器运行。终端命令：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 learning_eval/memory_walkthrough.py
```

模块入口同样可用：`python -m learning_eval.memory_walkthrough`（须使用项目环境）。

## 看什么

八步输出分别展示：提取与保存的分工；同项目跨会话共享/不同用户项目隔离；相关候选筛选；两次装配与AI/Tool消息；更新和撤销；容量省略与停止；执行状态；检查点恢复。

每次在`learning_eval/reports/memory-walkthrough/<时间-随机编号>/`新建隔离工作区，并保留：

- `report.json`：14个实际断言的通过结果与验证限制。
- `context_inputs.json`：两次装配输入、子任务基础执行消息和来源清单。
- `demo-checkpoints.sqlite`：框架真实检查点数据库。
- `isolated-workspaces/`：独立演示用户的SQLite记忆/会话库和演示笔记。

目录受Git忽略；不写正式data或用户真实项目。默认离线分支不调用load_model或网络模型，记忆提取返回值由FixedExtraction固定；图节点也返回固定材料。因此不能将离线通过解释成真实AI会正确提取、规划或讲解。

第4步手工向research演示消息列表加入实际读取的隔离笔记结果，不运行模型工具调用。检查的是装配包不写回基础执行历史、同一工具结果不双份注入、工具调用ID配对仍在。

第7/8步调用实际LangGraph同步SqliteSaver。第一次图在explain之前暂停，关闭连接；第二次创建新图和连接，从SQLite读回状态，再用invoke(None)继续。它模拟换对象后恢复，没有杀进程，也不是正式DurableContext全链路验收。

容量演示只复现当前行为：可选背景太长时省略；必需原文太长则明确停止；原始会话数据库不被截断。项目仍有显式跨轮聊天摘要，这个脚本没有调用真实摘要模型，也没有实现执行中压缩后继续。
