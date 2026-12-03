# lesson 209 引用如何跨文件交接与请求对象的来历

## 学习目标

能用断点说明“谁创建对象、哪个参数接到对象、谁继续保存它”；能沿当前入口找到主循环、子 Agent 和工具装配；能找到策略真实文件。

## 引用与名称

引用可以理解成程序找到对象的一种联系。变量名是名称，对象在运行时存在于内存。两个名称可以联系到同一个对象，`is` 用来检查是否为同一个对象。Python 层不需要自己填写内存地址。

```python
# worker.py
class Worker:
    def __init__(self, received):
        print(received)
        self.data = received
    def add(self):
        self.data.append('B 中的方法新增的内容')

# main.py
from worker import Worker
a = []
b = Worker(a)
b.add()
assert b.data is a
print(a)
```

main 中调用 Worker(a)，就进入 worker.py 定义的初始化函数。函数参数 received 取得 a 所引用的列表。`self.data = received` 保存这条联系，随后 add 通过 self.data 继续找到列表。main 中创建、worker 中访问和修改，操作的是同一个对象。

worker.py 顶层直接写 a，仍需定义或导入这个名称。函数参数的名字只在相应作用域有效。文件中的函数接到了参数，不会让文件里的所有函数自动得到同名参数。

数字是不可变对象：`a += 1` 对整数通常计算新值并重新绑定名称。`import A; A.a += 1` 可以更新 A 模块的属性；`from A import a; a += 1` 通常只改当前模块的名称绑定。在函数内部直接 a += 1 又未声明或传参，可能触发 UnboundLocalError。用列表的 append 展示共享修改更直观。

## 后续函数怎样取得对象

显式传参：`first(obj)` 内调用 `second(obj)`。对象属性：方法用 `self.runtime`。闭包：内部函数使用外部函数留下的变量，例如 make_runner 返回的 execute 使用 model/workspace/manager。框架依赖：FastAPI 调用 get_service 再把结果传给 chat。四种方式都需要明确的引用来源。

## Request 从哪里来

核对本机安装的 Starlette：applications.py 在请求 scope 字典写入 `scope['app'] = self`；routing.py 调用 `Request(scope, receive, send)`；requests.py 中 app 属性读取 `self.scope['app']`。Request 构造参数是请求环境及收发接口。

因此 `get_service(request: Request)` 接到的是框架创建的实例，`request.app` 能通过内部 scope 找到应用。类型注解 `: Request` 帮助框架识别依赖，具体构造发生在框架请求流程中。

`request.app.state.service` 依次找到 FastAPI、应用状态容器和启动时保存的 WebService。业务函数 chat 经装饰器登记到 APIRouter；create_app 使用 include_router 将路由加入应用；收到匹配请求后框架调用该函数。函数所在文件负责定义与登记，服务和应用由启动流程提供。

## 更新后的数据流

```text
main → AppRuntime → WebService(runtime) → create_app(service)
     → FastAPI + app.state.service + RpcGateway + Uvicorn
     → service.start → Qt 窗口与桌宠

前端 WebSocket 连接 /rpc → 网关 serve 等待消息
前端 app.js → rpc-client.js → JSON.stringify → socket.send
→ WebSocket 帧 → 本机 TCP → Uvicorn / ASGI / FastAPI
→ web_api/rpc.py: receive_text → json.loads → 校验 → dispatch
→ ASGITransport 在后端进程内调用业务路由
→ Request / Depends(get_service)
→ web_api/chat.py: chat
→ conversation_control.py: submit
→ 可立即执行时 app_runtime.py: _submit_now → 后台线程 _run
→ runtime.runner
→ companion_harness/request_pipeline.py: execute_request
→ workspace_for / strategy_snapshot / 历史与附件准备
→ run_model_turn → load_model → run_turn
→ agent_core/coordination.py 主循环
→ TaskManager / agent_core/agents.py 专业 Agent
→ 工具 → 仓库 → 工具结果 → 后续模型决策
```

QApplication 管理 Qt 窗口系统、输入事件和界面事件循环；WebEngine 在 Qt 窗口里显示并运行前端。应用界面、服务器异步运行、Agent 多轮决策各有不同层次的循环。

## run_turn 中 try 前后

run_turn 是 request_pipeline.py 中的一个异步函数，同文件还定义了 execute_request、workspace_for 等函数。执行到 try 之前的普通语句会正常执行；try 用来确定异常处理或 finally 清理的作用范围。

靠近主 Agent 执行的 try 之前，代码保存本轮原文、确定预算、准备日志回调、处理文件入口、创建 TaskManager、绑定工具/子任务执行器、装配身份记忆与策略。try 内调用 run_supervisor_result 或 run_single_result，处理记忆更新并生成结果；finally 恢复上下文变量并关闭 manager。文件前面另有局部 try，承担各自的异常处理。

## 推荐阅读顺序

1. request_pipeline.py 的 execute_request：理解一轮请求的外层工作。
2. 同文件 run_model_turn、run_turn：理解客户端与运行依赖怎样准备。
3. agent_core/coordination.py：TaskManager、_run_supervisor、create_task、结果队列。
4. agent_core/agents.py：make_runner 返回 execute，execute 创建 Deep Agent 并调用 ainvoke。
5. agent_core/tool_catalog.py 与 tools.py：角色工具目录及基本业务工具。
6. companion_harness/tools.py、document_tools.py：正式知识库、记忆、资料工具。
7. 对应 repository/store：实际读写 SQLite、Markdown 等持久化内容。

asyncio 的事件循环由 Python 库实现，当前正式执行通过 asyncio.run 驱动；主 Agent 的决策循环在 coordination.py；子 Agent 的工具循环由 Deep Agents/LangGraph 创建的图驱动。

## 策略数据

当前默认位置是 data/harness/rsi/active.json。读取其中 id，再打开 versions/<id>.json。策略文件保存 id、sha256、policy、created_at、parent_id、origin；active 文件包含 id、sha256、approved_ids、history。

snapshot 读取当前版本并核验内容哈希；as_dict 生成包含策略数据的字典。本轮通过该字典持有版本内容。活动指针之后切换时，这轮已领取的内容保持原样。

## 修改文件与清理结果

新增 data/README.md 提供正式数据阅读入口，新增本课项目副本。没有修改运行代码。

十个历史目录移到 E:\LangChain\muelsyse-data-archive-20261104：ai_chunking_runs、context_diagnostics、harness-verification、lesson17_demo、pdf_diagnostics、pdf_structure_recovery、pdf_transcription_runs、structured_chunking_runs、test-tmp、ui_preview。

这些目录是历史实验/诊断/教学结果，本次检查未发现当前 Python 实现或主要设置对它们的使用引用。移出而保留备份，让源码目录更清楚且保留审计资料；历史文字中的绝对路径可能需要按备份清单定位。

保留真实业务数据库、WAL/SHM、项目资料、角色资产、设置、迁移记录和仍有维护引用的 qa。仅仅没有搜到目录名称，不能完整证明动态访问不存在；业务数据归属不明确的项继续保留。

## 验证与实际结果

检查本地项目及已安装框架源码；检查历史目录内容、主要设置和 Harness JSON 引用。移动时核验源/目标绝对路径，并拒绝子项中的目录联接；备份清单记录文件数与字节数。后续逐项核对归档数量、大小及策略哈希。本轮未调用真实模型，未更改业务逻辑。

## 动手练习与限制

将 worker.py 和 main.py 示例放在独立练习目录，给 __init__ 和 add 打断点。先查看 received，再查看 self.data 与 a 的身份。把 main 的 a 改名为 notebook，保持 worker 参数名不变，观察程序仍可运行。

给 get_service 打断点，展开 request.scope['app']，再找 app.state.service。打开 active.json 查到当前版本文件，仅阅读 id/policy，不手动改 active 指针。

当前清理以已经核对的历史产物为边界；更深层的业务数据清理需要结合项目登记、关联引用和保留需求逐项核验。
