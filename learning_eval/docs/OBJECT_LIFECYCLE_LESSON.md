# lesson 208 对象跨文件引用与请求生命周期

日期：2026-11-03。面向第一次接触后端对象组装的学习者。本文根据当前源码解释，代码节选以理解为目的，省略处会明确标注。

## 1. 学习目标

读完后可以解释：类、实例、绑定方法、property 的区别；对象怎样传给其他文件中的函数；启动期、连接期、请求期对象怎样共用；从桌面消息到 Agent 的入口顺序；工作区、策略快照和模型客户端的用途。

这次完成核心模块改名与旧入口清理。Agent 的业务规则、工具权限和模型决策逻辑沿用当前实现。

## 2. 先看 obj.url 和 obj.url()

```python
class Example:
    def __init__(self):
        self._port = 8000

    def url(self):
        return f"http://127.0.0.1:{self._port}/"

obj = Example()       # 调用类，创建并初始化实例。
method = obj.url      # 得到绑定方法；其中记着 obj。
text = obj.url()      # 调用绑定方法，执行函数体并取得 return 的字符串。
assert method.__self__ is obj
```

`Example.url` 通常取得类上定义的函数；`obj.url` 经实例访问后得到绑定方法。调用 `obj.url()` 时，Python 把 obj 提供给 self。理解上可对照 `Example.url(obj)`。

为 url 加上 `@property` 后，`obj.url` 会执行取值函数，取得它返回的字符串。此时 `obj.url()` 相当于先取到字符串，再要求字符串执行调用；这个例子会得到 `TypeError: 'str' object is not callable`。

property 适合表达“读取一个值”，例如服务地址、端口、是否忙碌。它还可以配合 setter 做赋值检查、用内部多个属性计算结果、对外保持稳定的属性接口。方法适合表达明确动作，例如 start()、stop()、submit()。取值函数也可以返回可调用对象；那种情况加括号会调用返回的对象，需要依据具体返回类型分析。

Python 中类本身也是对象，通常具有可调用能力。普通类的调用过程由元类 type 的调用机制组织，涉及 `__new__` 创建实例、`__init__` 初始化实例。初学阶段可以记住：`WebService(...)` 得到服务实例，`service.start()` 执行实例的启动动作。

## 3. 对象跨文件怎样使用：把文件和内存分开理解

生活类比：A 纸上写“准备一本账本”，B 纸上写“往传入的账本记一笔”。人执行这两张纸时，可以拿同一本账本。Python 文件放代码；进程运行时，变量和属性引用内存中的对象。

```python
# worker.py
def add_item(items):
    items.append('一条记录')

# main.py
from worker import add_item
records = []
add_item(records)
print(records)  # ['一条记录']
```

main 中 records 和函数内部 items 在调用期间引用同一个列表。参数名可以不同。函数能操作传进来的对象，函数体来自哪个文件都可以。

如果 worker 中写 `items = []`，发生的是局部名称重新绑定。main 的 records 仍引用原列表。这个区别能解释“修改对象内容”和“把一个局部变量改指向其他对象”。

B 要访问 A 创建的 a，常见路径有参数传递、对象属性引用、导入模块后访问模块级名称。参数传递最适合当前工程的组装方式。函数内部的局部 a 需要通过参数、返回值或保存到其他对象等方式交接。同进程提供共用对象的条件，具体访问仍要有引用路径。

`from web_server import WebService` 导入类；随后 main 调用它并传入已创建的 runtime。导入模块会执行模块顶层语句，创建类和函数对象。当前正式服务的主要实例创建放在启动函数中；其他模块也可能有顶层常量、锁等对象。

## 4. 当前真正的构造顺序

```text
执行 main.py
  → 导入模块，准备类与函数
  → main()
      → 读取配置、创建 QApplication（Qt 应用）
      → runtime = AppRuntime()
          → 创建/接收会话仓库
          → 创建 jobs、inputs、会话服务等
          → runner 绑定 request_pipeline.execute_request
      → service = WebService(runtime, ...)
          → self.runtime 保存上述 runtime 的引用
          → 创建并绑定本机 socket
          → create_app(self)
              → 创建 FastAPI 应用 A
              → A.state.service = 当前 service
              → 登记业务路由，创建 RPC 网关
              → return A
          → self.app = A
          → 创建 Uvicorn Config，指定 A
          → 创建 Uvicorn Server，保存到 self._server
      → service.start()
          → 后台线程运行 Uvicorn Server.run()
      → 创建桌面窗口管理器和桌宠
      → Qt 事件循环维持界面运行
```

`self.runtime = runtime` 中，左侧 self 是新服务对象，右侧 runtime 是调用方传来的应用运行对象。因此 service.runtime 和 main 中 runtime 指向同一个实例。构造函数也可能执行绑定端口等初始化操作；start() 才启动这里的服务器线程。

main 中变量 app 指 QApplication；web_api/app.py 中局部变量 app 指 FastAPI。局部名称相同可以出现在不同函数中，读代码时结合创建语句判断类型。

## 5. 补全对象关系，尤其是 Request

```text
启动后共用
R：AppRuntime【应用运行管理器】
  ├─ repository：会话仓库对象
  ├─ jobs：JobStore，接收数据库路径和用户编号
  ├─ inputs：输入队列管理对象
  ├─ runner：request_pipeline.execute_request 函数
  ├─ _active_run：当前执行状态
  └─ _events：事件缓冲

S：WebService【本机通信服务管理器】
  ├─ runtime → R
  ├─ app → A：FastAPI 应用
  │   ├─ state：应用自定义属性容器
  │   │   └─ service → S
  │   └─ routes：/rpc、/api/chat 等路由
  ├─ rpc → G：RpcGateway
  │   ├─ app → A
  │   ├─ runtime → R
  │   └─ routes：RPC 方法和业务处理路由的映射
  ├─ _server：Uvicorn Server → config → app A
  └─ _socket：预先绑定端口的底层网络 socket

连接期间
桌面窗口的 JavaScript WebSocket → 本机连接 → 后端 WebSocket 包装对象 W
W 交给 G.serve(socket=W)，循环接收多条消息

每次业务调用期间
Q：Request【这次内部业务请求的包装对象】
  ├─ app → 同一个 A
  ├─ method / url / headers 等请求信息
  └─ state：这次请求可附加的状态（和 A.state 分开）

Q.app.state.service → S
Q.app.state.service.runtime → R
```

Request 因一次请求而产生，放在请求层更清楚。服务运行期间通常共用同一套 S、A、R；每次业务调用可以产生自己的 Request。对话任务、会话、网络请求的生命周期各不相同，一次聊天会产生受理、事件推送、状态查询等多次通信。

FastAPI/Starlette 的 WebSocket 连接包装对象和 HTTP Request 各有自己的用途。当前 RPC 网关通过 ASGITransport 复用内部业务路由，内部这次路由处理会取得 Request。service.app.state.service 中的循环引用允许框架回到项目服务对象；它表达访问关系。

## 6. chat.py 怎样取得 main 创建的 service

关键源码位于 web_api/dependencies.py：

```python
def get_service(request: Request):
    return request.app.state.service
```

chat.py 中：

```python
def chat(body: ChatRequest, service=Depends(get_service)):
    data = body.model_dump()
    run_id = service.runtime.submit(...)  # 实际源码传入会话、正文、附件和运行控制字段。
    return {'run_id': run_id}
```

Depends 是向 FastAPI 登记“调用这个函数取得依赖”的标记。框架调用业务处理函数前解析请求数据，调用 get_service，再把结果提供给 service 参数。以下只是便于理解的伪代码：

```python
service_argument = get_service(current_request)
chat(body=validated_body, service=service_argument)
```

这个过程使用启动时保存的引用。chat 函数在后端 Python 进程执行；前端只负责发送消息和展示收到的结果。

## 7. 三种 socket 与 ASGITransport

前端 WebSocket 是 JavaScript 对象，提供 send 等方法。WebService._socket 是 Python 的底层网络 socket，供服务器监听。serve(socket) 的参数是框架包装的连接对象，提供 receive_text、send_json 等方法。它们位于通信的不同位置。

```text
前端收集输入
  → rpc-client.js 生成 JSON-RPC 文本
  → JavaScript socket.send()
  → WebEngine 网络实现编码 WebSocket 帧
  → 操作系统本机 TCP 连接
  → Uvicorn / ASGI / FastAPI 的 /rpc 处理
  → RpcGateway.serve(): receive_text() 取得字符串
  → json.loads() 解析为 Python 数据
  → 校验方法、参数、身份
  → dispatch() 查到 chat.post 对应路由
  → httpx.ASGITransport(app=A) 在后端进程内调用应用
  → FastAPI 校验 ChatRequest 并解析 Depends
  → chat() → runtime.submit()
```

TCP 本机通信由操作系统网络机制提供，发送和接收进程各自使用自身内存。ASGI 是服务器与 Python 应用沟通的接口约定；ASGITransport 按这一约定直接调用应用，复用已有验证和业务路由。

## 8. self 跟着当前绑定的实例走

`runtime.submit()` 的方法实现定义在父类 ConversationControl，调用时 self 仍绑定 runtime。`runtime.jobs.get(...)` 先取得 JobStore 实例，再调用它的绑定方法，里面 self 指向这个 JobStore。

可以把点链拆成两步：

```python
job_store = runtime.jobs
job = job_store.get(job_id, session_id)
```

JobStore 是管理对象；get 的返回值是某条工作记录。一个方法可以调用多个协作者、完成多个步骤；它的清晰职责来自“这组步骤共同完成什么”。submit 的职责是受理和安排输入，执行模型的详细工作由后续函数继续完成。

## 9. 本轮开始：request_pipeline.py

当前核心顺序：

```text
runtime.submit()
  → 可立即执行时 _submit_now()
  → 后台线程 _run()
  → self.runner(message, **kwargs)
  → companion_harness/request_pipeline.py: execute_request()
      → selected_character()
      → workspace_for()
      → strategy_snapshot()
      → 核验恢复状态、会话身份、接续正文引用
      → 处理确定性的界面指令和本轮附件
      → memory_context(...) + reference_context
      → run_model_turn()
          → load_model()
          → run_turn()
              → 创建本轮 TaskManager
              → 准备角色、工具、资料与预算
              → 进入单 Agent 或多 Agent 循环
      → 保存和投影结果，emit 结束事件
```

execute_request 是函数，它协调一轮请求的多个步骤。可恢复的已完成结果、确定性界面指令等路径可以提前返回。run_model_turn 是正式入口中的模型执行辅助函数；评测也可直接把模型对象传给 run_turn。

## 10. workspace_for：函数创建并返回工作区对象

```python
workspace = workspace_for(repository, session_id, character_id=character_id)
```

repository 是会话仓库对象，里面有查询数据库的方法；session_id 是会话编号；character_id 是角色编号。可选 base 指存储根目录。

函数通过 repository.get(session_id) 取得会话；根据父会话或当前会话确定项目；读取项目登记；调用 ProjectWorkspace(...) 创建绑定用户、项目、线程、角色的工作区；最后 return workspace。

因此 workspace_for 是工厂式辅助函数，ProjectWorkspace 是类，workspace 是返回的实例。工作区内有 notes、practice、learning、plans、knowledge、memory 等仓库/服务对象，例如 workspace.notes.read(note_id)。重新创建工作区对象时，会打开同一个身份对应的持久化资料，已有记录仍保存在磁盘数据库和文件中。

## 11. strategy_snapshot：本轮领取的策略版本

“快照”可以理解成开工前领到的一份带版本号的工作说明。策略仓库保存教学、检索、表达和角色协作策略，当前指针记录正在启用的版本。

```python
StrategyStore(root / 'rsi').snapshot().as_dict()
```

先创建仓库访问对象；snapshot 读取当前版本并核验哈希，返回 StrategySnapshot；as_dict 产生含 id、sha256、policy 的普通字典，供本轮使用。返回的字典在 Python 中可修改，当前流程把它作为固定版本传递；版本晋级更新的是仓库中的当前指针，已经领取的这份内容保持原值。

快照让本轮的策略依据可追踪，也方便旧策略与候选策略对照评测。它属于策略数据版本机制；模型权重继续由模型服务提供。

## 12. memory_context 和 reference_context

session_memory.py 中 memory_context(repository, session_id, message) 组织当前会话摘要、部分未摘要的历史，以及配置允许时同用户同项目的相关其他会话资料。它有字符预算和范围检查，返回参考文本。

reference_context 是 execute_request 的可选参数，默认空字符串。侧栏对话入口 side_runtime.py 会传入用户引用的问答内容。调用方补充的参考材料与会话历史在入口组合，随后交给 run_turn。

项目/角色/用户偏好等结构化记忆还会通过 workspace.memory 进入后续上下文准备。因此“历史会话参考”和“结构化记忆仓库”需要分别认识。

## 13. 每轮创建客户端的含义

run_model_turn 的核心是：

```python
model = load_model()
return await run_turn(workspace, question, model, character, strategy, **kwargs)
```

load_model 读取模型名、地址和密钥，创建模型 API 客户端及 HTTP 客户端。真正请求模型发生在后续 invoke/ainvoke 等调用。本轮循环可以多次复用 model；子任务执行器也接收这个客户端，必要的视觉或备用模型路径另行准备。

当前正式执行使用 asyncio.run 管理一轮异步执行。agent_core/model_lifecycle.py 在资源作用域退出时关闭本轮连接，支持异常和取消时清理，防止异步连接随旧事件循环关闭后被后续轮次误用。每次需要模型的问答通常新建客户端，但短路返回和缓存恢复可以省略。

未来如果引入常驻异步工作循环，可以评估跨轮连接池。那需要同时处理模型设置切换、并发、关闭时机与隔离；本轮保持现有资源生命周期。

## 14. 本次整理清单与修改前后

| 旧位置 | 当前位置或处理 |
| --- | --- |
| agent_core/runtime.py | agent_core/coordination.py：TaskManager 与主循环 |
| companion_harness/engine.py | companion_harness/request_pipeline.py：一轮请求准备与执行 |
| async_agent_lab/ | 移至项目外备份，原实验调试配置移除 |
| agent_eval_lab/、evaluation/ | 移至项目外；测试导入迁到 learning_eval |
| examples/、多agent练习.py | 独立旧示例移至项目外备份 |
| app_runtime.py | 更新正式入口导入及模块名识别条件 |
| companion_harness/service.py、rsi_service.py、ablation/executor.py、rsi/controller.py | 更新正式核心引用 |
| learning_eval 下调用器、测试与源码证据文件清单 | 更新导入、patch 目标及文件位置 |
| .vscode/launch.json | 保留正式应用和统一评测入口 |
| README.md、learning_eval/README.md | 使用当前命令与目录职责说明 |

备份根目录为 E:\LangChain\muelsyse-layout-backup-20261103。before 保存修改前文件，removed 保存移出的旧目录与练习，manifest.json 记录清单。用户原有注释随核心文件一起移动，原有未提交修改保留。

data、lab-data、原始报告和历史课程继续保留。learning_eval/paths.py 保留旧数据路径映射，以便读取历史报告。旧实验 Python 导入与命令已停止提供；阅读历史课程时请用本表定位。

已有 conversation_graph.py、execution_engine.py、notes_service.py、note_agent.py 等模块仍参与旧流程支持或对照评测，暂时保留。正式默认 Agent 入口使用 request_pipeline；一个文件是否可删，需要沿实际引用判断。

## 15. 验证、实际结果与限制

先检查语法和导入，再检查命令、任务协调、恢复和 RPC。测试使用模拟模型及临时资料，真实本机连接用于通信测试。本轮没有发起付费模型验证。

实际结果：417 个 Python 文件完成语法解析，正式核心及服务导入成功；目录/命令检查 6 项通过。另跑 131 项回归，126 项通过，5 个案例出现失败。unittest 显示 4 failures、3 errors，其中两个侧栏案例同时发生断言失败与清理错误，所以涉及 5 个不同案例。

将改名前文件恢复到项目外独立源码副本后，复核这 5 项，重现同样的 4 failures、3 errors：只读拒绝后完成状态的旧预期；上下文探针未产生子任务；记忆探针达到决策上限；两项侧栏收尾等待及临时数据库占用。它们在改名前也存在，本轮保持业务逻辑，未扩展为这些问题的修复任务。此次整理在已覆盖检查中未发现新增失败；整体项目仍有这 5 项待处理。

日志：learning_eval/reports/layout_rename_tests.log、layout_diagnostic.log、layout_baseline_failures.log。摘要为 layout_rename_acceptance.json。

受限执行环境中，最小 asyncio.run 也曾卡在 Windows socketpair 的 accept；使用允许本机连接的环境继续验证。此问题定位在创建异步事件循环阶段，早于 Agent 业务执行。

## 16. 自己动手

1. 单独运行第 2 节示例，查看 type(obj.url)、obj.url.__self__；再加 @property 对比。
2. 在 WebService.__init__ 后查看 `service.runtime is runtime`。在成功组装后查看 `service.app.state.service is service`。
3. 在 get_service 中断点，依次展开 request.app、request.app.state、service.runtime。
4. 在 workspace_for 的 return 处查看 workspace.project_id、thread_id、notes，以及它们的类型。
5. 在 strategy_snapshot 返回后查看 id 和 policy；避免在调试截图中展示 API 密钥。
6. 在 run_model_turn 的 load_model 前后各打一次断点，观察一次问答内的 model 如何传给 run_turn。

推荐启动：项目根目录运行 `.\.venv-deepagents\Scripts\python.exe -X utf8 main.py`。评测窗口运行 `.\.venv-deepagents\Scripts\python.exe -X utf8 -m learning_eval web`。重启应用后才会载入本次改名后的代码。
