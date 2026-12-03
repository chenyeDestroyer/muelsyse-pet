# 从网页入口迁移到桌面应用：WebSocket 与 JSON-RPC 2.0

日期：2026-11-02。本课对应一次实际代码修改，正式入口已经启用独立应用窗口。本课的验证分为真实网络连接、真实界面、固定模型回包三个层面；真实大模型回答质量继续由原评测系统检验。

## 1. 学习目标：先把三个层次分开理解

可以把整个系统想成一家学习服务中心。

1. **应用窗口**是接待大厅。用户在这里输入问题、查看计划、选择资料。
2. **通信通道**是大厅与后台的内部电话。用户请求和后台执行进度通过这条通道传递。
3. **Agent 与业务服务**是后台工作人员。他们负责查询资料、调用模型、保存笔记、维护学习记录。

这次更换大厅的承载方式和内部电话，后台继续使用当前已经实现的业务能力。

你需要学会解释：Qt 窗口如何加载界面；WebSocket 如何建立连接；JSON-RPC 如何配对请求与回复；一段回答如何作为事件回到界面；文件如何通过同一套通信得到交付；断线时程序怎样核对状态。

## 2. 修改前后，用户看到的变化

| 环节 | 修改前 | 修改后 |
| --- | --- | --- |
| 正式启动 | 桌宠与外部浏览器页面 | 桌宠与独立 Qt 应用窗口 |
| 聊天等业务请求 | 浏览器 HTTP GET/POST/PATCH/DELETE | WebSocket 中的 JSON-RPC 请求 |
| 聊天增量与日志 | EventSource 接收 SSE | 同一条 WebSocket 接收 run.event 通知 |
| 图片和交付文件 | 图片或下载链接直接访问 HTTP 业务地址 | RPC 获取文件描述，再按块读取字节 |
| 评测 | 独立评测网页 | 独立评测应用窗口 |
| 重复启动正式入口 | 打开已有网页 | 通过本机进程间连接唤醒已有窗口 |
| 旧进程正在运行 | 用户可能继续看到旧页面 | 新启动器提示先退出旧进程，再启动应用 |

界面继续使用已有 HTML/CSS/JavaScript，Qt WebEngine 把它们显示在自己的桌面窗口里。这样可保留聊天排版、公式渲染、执行过程和设置面板。

**通信范围**：本课迁移的是界面与 Python 后端之间的业务通信。模型供应商 API、资料下载等由其原有客户端继续处理。桌宠的 Qt 同进程信号继续服务原生组件。

**静态资源**：HTML、CSS、JavaScript 仍由应用专用的本机资源入口加载；WebSocket 也需要初次握手。正式应用模式要求桌面窗口提供启动凭证，并阻止外部 HTTP 业务调用。用户通过桌面入口进入应用。

## 3. 一次完整启动的程序流程

```text
双击 start_companion.cmd
  → pythonw 运行 launch_companion.py
  → 固定使用 .venv-deepagents 的 Python 启动 main.py
  → main() 创建 QApplication
  → QLockFile 检查同一安装是否已有正式进程
  → 创建 AppRuntime
  → 创建 WebService(desktop_mode=True)，绑定 127.0.0.1 的动态端口
  → create_app() 登记业务路由与 RpcGateway
  → 创建 ApplicationHost 和 QWebEngineView
  → 本机资源加载器给当前服务附上启动凭证
  → 首屏响应在临时应用 Profile 中建立 HttpOnly Cookie
  → 页面加载 rpc-client.js 和原界面脚本
  → JavaScript 建立 /rpc WebSocket，服务端检查来源与 Cookie
  → 页面用 state.get 读取状态，用 events.subscribe 订阅事件
  → 显示项目、会话、角色、历史与运行进度
```

`QApplication` 管理图形程序的事件循环。用户点击、窗口重绘、定时器回调都由它安排。

`QWebEngineView` 是界面承载控件。它在应用窗口里渲染现有页面。`QWebEngineProfile` 保存这组窗口的 Cookie 等运行信息，本次使用临时 Profile，与用户日常浏览器隔离。

`QLockFile` 负责避免同一安装重复启动正式后台。`QLocalServer` 和 `QLocalSocket` 负责让新启动进程告诉已有窗口“请显示到前面”。这是本机进程间通信。

## 4. WebSocket 和 JSON-RPC 分别解决什么

WebSocket 建立一条持续、双向的连接。前端可以发请求，后端也可以主动推送执行进度。

JSON-RPC 2.0 规定消息的组织方式。一个请求通常包含四个字段：

```json
{
  "jsonrpc": "2.0",
  "id": "window-7",
  "method": "chat.post",
  "params": {
    "body": {
      "session_id": "真实会话编号",
      "message": "查找 Python self 笔记"
    }
  }
}
```

- `jsonrpc`：协议版本。
- `id`：这一条通信请求的编号。客户端使用它寻找对应回执。
- `method`：后端已经登记的操作名称。本项目由业务路由名与操作类型生成，例如 `state.get`、`chat.post`、`save_settings.post`。
- `params`：这次操作的参数。本项目支持命名参数 `path`、`query`、`body`，分别表达路径参数、查询参数和正文对象。

例如查询状态：

```javascript
const reply = await PetRPC.call('state.get', {});
const currentSession = reply.data.active_session_id;
```

`await` 等待该操作的结果，同时让 JavaScript 事件循环继续处理其他工作。

`Promise` 可以理解成一张未来领取结果的凭据。`rpc-client.js` 用 `pending` 这个 Map 保存“请求编号 → 等待结果的凭据”。收到带同一 `id` 的回复后，找到对应 Promise 并完成它。

协议细则参考 [JSON-RPC 2.0 官方规范](https://www.jsonrpc.org/specification)。本次实现覆盖请求、通知、标准错误和批量请求；应用业务方法使用命名参数对象。

## 5. 聊天如何从输入框走到模型，再回到界面

### 5.1 用户点击发送

`web/app.js` 收集用户文字、会话编号、附件以及可能的任务恢复参数，继续调用界面自己的 `api()`。

`api()` 内部现在使用 `window.PetRPC.fetch()`。这个兼容方法返回 JavaScript 的 `Response` 对象，已有界面可以继续调用 `response.json()` 和检查 `response.ok`。

`PetRPC.fetch()` 的内部流程是：

```text
界面提供路径与正文
  → routeFor() 从 system.describe 返回的目录寻找真实方法
  → 整理 path / query / body
  → call() 分配请求编号，登记 Promise
  → WebSocket.send(JSON.stringify(...))
  → 等待同编号 JSON-RPC 回复
  → 转换成 Response，交回已有界面函数
```

`fetch` 这个名字保留了界面的调用习惯；这里真正发送网络消息的是 `WebSocket.send()`。

### 5.2 Python 接到请求

`web_api/rpc.py` 的 `serve()` 先验证 JSON 格式、协议字段、请求编号和资源上限。

`dispatch()` 只接受已经登记的方法，再检查路径、查询和正文结构。随后使用 `httpx.ASGITransport`，在当前进程内部调用原 FastAPI 业务处理器。

ASGI 是 Python Web 服务与框架之间的调用约定。本课的适配器直接把请求交给内存中的 FastAPI 应用，业务参数仍经过原来的 Pydantic 模型和授权检查。界面与后端的实际网络交互走 WebSocket。

这一层保留的好处是：项目归属、文件访问、请求字段、操作键和业务权限继续由同一份实现校验。开发人员维护一套规则即可。

### 5.3 AppRuntime 接单

`web_api/chat.py:chat()` 调用：

```python
run_id = service.runtime.submit(...)
return {'run_id': run_id}
```

原处理器的 202 接单状态被装入 RPC 结果：

```json
{
  "jsonrpc": "2.0",
  "id": "window-7",
  "result": {
    "status": 202,
    "headers": {"content-type": "application/json"},
    "data": {"run_id": "本轮执行编号"}
  }
}
```

这条回执确认任务已经被接收。后面的执行事件继续告诉界面实际进展。

### 5.4 Agent 与数据库工作

```text
AppRuntime 的任务执行
  → execution_engine / companion_harness 现有入口
  → 准备本轮身份、项目范围、记忆、策略、资料
  → 主 Agent 的工具循环
  → 按需要 start_task 委派专业 Agent
  → 专业 Agent 调用自己的业务工具
  → 仓库层查询或写入笔记文件、SQLite 等
  → 工具返回真实结果和回执
  → 子任务结果交给主 Agent
  → 主 Agent 综合回答
```

本次通信迁移继续调用这条业务链。学习计划、练习、记忆和 RSI 的内部判断规则由原模块负责。

### 5.5 回答、日志与结束事件回到界面

AppRuntime 把 `start`、`chunk`、`trace`、`usage`、`done` 等事件加入已有事件缓冲。

RPC 网关的订阅协程调用 `runtime.events_since(after, 1)`，获取游标之后的事件，并向连接发送通知：

```json
{
  "jsonrpc": "2.0",
  "method": "run.event",
  "params": {
    "id": 123,
    "type": "chunk",
    "session_id": "会话编号",
    "run_id": "本轮执行编号",
    "data": {"text": "self 表示当前实例。"}
  }
}
```

通知用于主动告知情况，因此没有请求配对编号。里面的 `params.id` 是业务事件游标。

`rpc-client.js:Events.receive()` 将通知变成原界面认识的事件；`app.js:handleEvent()` 据此更新对应回答。原有执行过程面板、token 用量和阶段展示继续使用。

## 6. 这些编号分别属于哪一层

| 编号 | 用途 | 例子 |
| --- | --- | --- |
| JSON-RPC `id` | 配对一次界面请求与回执 | 保存设置这一次操作的回执 |
| `run_id` | 标记一次用户请求的整体执行 | 查资料并生成学习计划 |
| `task_id` | 标记主 Agent 委派的一个子任务 | research 阅读指定章节 |
| `tool_call_id` | 配对子 Agent 的工具请求与工具结果 | 一次 read_note 调用 |
| 事件 `id` | 排序和补取执行事件 | 从第 123 条之后继续接收 |
| `project_id` / `session_id` | 归属和隔离 | 该任务属于哪个项目、哪段会话 |

读取日志时，先确认编号所属的层，再追踪它。界面传输与 Agent 工具调用分别维护自己的编号。

## 7. 文件怎样通过 RPC 交付

文件需要处理字节，JSON 需要结构化文本。本项目采用文件描述加按块读取：

```text
点击成果链接
  → RPC 调用原下载处理器，核验项目范围或成果编号
  → 获得 blob 描述：临时编号、总字节数、分块大小
  → blob.read(blob_id, offset=0)
  → 解码 Base64，保存第一块字节
  → 按 next 偏移继续读取
  → 核对偏移与总大小，组合 Blob
  → 文字通过 textContent 显示在预览框
  → 下载通过 Blob URL 交给 Qt 的保存文件对话框
  → blob.release() 释放服务端暂存
```

Base64 把字节表示成可放入 JSON 的字符串；它会增加传输体积。本次使用每块 192 KiB 的原始字节，服务端和连接都有限制，避免无界缓存。

文字预览通过 `textContent` 展示。资料里即使包含 `<script>` 字样，也会作为资料文字显示。

头像和聊天图片同样由 RPC 读取，再绑定 Blob URL。旧图片替换或节点移除时释放对应对象地址。

上传继续复用已有 JSON/Base64 与后端文件校验，再经 RPC 发送。已有图片限额、项目文件路径约束和文档解析流程保持生效。

## 8. 断线、取消和恢复

一条连接可能因窗口刷新或程序退出而关闭。客户端关闭所有未完成的等待，并显示“已提交操作可能继续执行，请刷新状态核对”。它会保留事件游标，在重新建立连接后重新订阅。

事件缓冲仍保存该游标之后的数据时，后台补发事件。游标已过期时，运行时返回 reset，界面重新读取状态快照。

写操作可能已经成功保存，只是回执未送达。因此断线后需要查询真实状态，客户端保持一次提交原则。原来的操作键、任务编号和状态查询继续承担业务幂等与恢复职责。

用户点击“停止”，界面发送独立 RPC 请求，后端仍调用 `runtime.stop_run()`。停止之后的继续、修改后重跑，都走原有任务恢复实现。补充验收实际执行了停止、刷新、继续与修改分支。

事件缓冲主要服务运行中的连接恢复；进程重启后的任务恢复依赖已有持久化任务和检查点。应用的重新连接能力与 Agent 的断点恢复能力可以分别测试。

## 9. 本次修改文件与职责

| 文件 | 修改职责 |
| --- | --- |
| `ui/application_window.py` | Qt 应用窗口、导航、临时 Profile、资源凭证、窗口唤醒、保存对话框 |
| `main.py` | 默认同时启动桌宠与应用；单实例；旧进程提示；打开评测窗口 |
| `launch_companion.py` | 桌面快捷入口启动应用，继续使用既有日志和正式解释器 |
| `web_main.py` | 单独应用入口；临时数据演示；显式 headless 调试模式 |
| `ui/desktop_pet.py` | 双击与菜单打开已有应用窗口；更新用户提示 |
| `web_server.py` | Uvicorn 开启 WebSocket、配置消息上限、应用模式标记 |
| `web_api/rpc.py` | 方法目录、协议验证、进程内业务调用、通知、分块与连接清理 |
| `web_api/app.py` | 注册 RPC 网关，继续组装共用业务处理器 |
| `web_api/security.py` | 区分桌面静态资源与网关内部业务调用，设置连接策略 |
| `web_api/chat.py` | 更新聊天接单与事件传输的说明 |
| `web/rpc-client.js` | WebSocket 请求与通知的公共客户端，文件预览与下载 |
| `web/app.js`、`harness.js`、`study.js` | 现有界面改用公共客户端；聊天改订阅 RPC 事件 |
| `web/index.html`、`harness.html`、`study.html` | 按顺序加载公共通信脚本 |
| `web/styles.css`、`harness.css`、`study.css` | 给 RPC 文件预览提供可滚动排版 |
| `learning_eval/ablation_web.py`、`.js`、`.html` | 评测业务改走 RPC，默认显示独立应用 |
| `learning_eval/eval_api.py` | 评测应用的来源检查、WebSocket 服务、有限正文清理 |
| `requirements.txt` | 明确声明 websockets 与 httpx 依赖 |
| `.vscode/launch.json`、`learning_eval/start.cmd`、`README.md` | 更新用户启动入口与说明 |
| `learning_eval/tests/test_rpc_*.py` | 协议、真实客户端、Qt 窗口和评测文件验收 |
| `learning_eval/tests/rpc_browser_support.py` | 让已有界面测试等待真正的 RPC 回执 |
| 既有启动、布局、上传、恢复测试 | 将浏览器启动预期和 HTTP 回执等待调整到新入口 |
| `learning_eval/tests/verify_desktop_rpc.py` | 统一运行本次主要验收，生成报告与截图 |

阅读源码推荐顺序：`main.py` → `ui/application_window.py` → `web/rpc-client.js` → `web_api/rpc.py` → `web_api/chat.py` → `app_runtime.py`。这样每次只跟一层。

## 10. 实际验证结果

主要验收共 42 项：41 项通过，1 项因 Windows 缺少符号链接权限而跳过。补充测试 10 项全部通过。合计 51 项通过、1 项跳过。

主要报告：`E:/LangChain/muelsyse-pet/learning_eval/reports/desktop_rpc_acceptance.json`。

主要截图：`E:/LangChain/muelsyse-pet/learning_eval/reports/desktop_rpc_native.png`。

已经实际验证：

- 本机 WebSocket 握手、错误来源与缺少凭证的拒绝。
- 方法目录、参数校验、错误码、重复编号拒绝、批量与通知。
- 聊天接单、增量、结束、断开后事件补取。
- Chromium 运行真实前端，聊天、刷新和页面切换；观察到业务通过 WebSocket 执行，页面未发出 HTTP 业务请求。
- Qt WebEngine 真正显示窗口、发送消息、收到回答，并截图。
- 评测界面实际提交模拟任务并显示结果。
- 多分块交付文件重组、SHA256 校验、实际下载、文字预览。
- 停止/继续/修改任务分支，大图片上传、粘贴事件、设置热更新和原生图片入口。
- 原有临时 SQLite、项目/会话、鉴权、HTTP 兼容与服务关闭回归。

验收模型使用固定回包，真实模型调用次数为 0。它证明传输和业务接线可工作；真实模型推理质量、不同供应商响应与付费评测继续按原流程验证。

回归过程中遇到 Windows 在拒绝 HTTP 请求时提前关闭连接的问题：发送错误回执前，小正文最多清理 2 MiB，并设置 0.25 秒时间上限。修改后的请求边界测试通过。保留了修改前验收报告 `desktop_rpc_acceptance_before_drain_fix.json`。部分主动断连测试仍可出现 Windows Proactor 的连接关闭诊断，测试结果和业务断言通过。

## 11. 现在怎样启动和自己操作

1. 如果旧版仍在运行，先通过桌宠右键菜单退出。已经运行的 Python 进程继续持有旧代码，重新启动后才能加载本次修改。
2. 双击项目根目录 `start_companion.cmd`，或原来的桌面快捷方式。
3. 看到桌宠和独立应用窗口后，在输入框发一条消息。
4. 展开这条回答的执行过程，查看工具、子任务、用量和最终状态。
5. 点击应用顶部“对照评测”，打开独立评测应用。
6. 关闭主聊天窗口会保留桌宠；双击桌宠可再次显示窗口。通过桌宠菜单“退出”结束主应用。独立评测窗口关闭后结束它自己的服务。

只体验离线窗口：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 web_main.py --demo
```

只运行主应用：

```powershell
.\.venv-deepagents\Scripts\python.exe -X utf8 -u main.py
```

单独打开评测应用：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval web --port 0
```

主要验收命令：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.tests.verify_desktop_rpc
```

补充上传与停止恢复验收：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_run_control_browser learning_eval.tests.test_image_upload_limit -v
```

## 12. 你的练习

**练习一：追一次普通查询。** 在 `RpcGateway.dispatch()` 暂停，观察 `method`、`params` 和选中的 `route`。再到 `chat()` 看当前 `session_id` 和 `message`。最后查同一 `run_id` 对应的执行事件。

**练习二：认识请求与事件。** 找到 `rpc-client.js` 里判断 `packet.id` 的分支，再找 `packet.method === 'run.event'` 的分支。用自己的话解释为什么它们分别处理回执与通知。

**练习三：查看错误反馈。** 在临时测试环境调用一个不存在的方法，观察 `-32601`。随后给 `chat.post` 传错字段类型，观察 `-32602` 和业务错误信息。确认模型没有被调用。

**练习四：核对文件。** 在评测应用打开一个已保存交付物，再下载，比较内容与原报告里的来源编号。理解成果编号、临时 blob 编号和文件本身之间的关系。

## 13. 当前边界与后续建议

- 当前交付采用源码应用入口和项目虚拟环境。制作带安装器、自动更新、代码签名的发行包可作为下一步工程任务。
- 本地静态资源入口保留。正式业务通信已经迁移到 RPC；显式 `--headless` 保留工程调试使用的 HTTP/SSE 兼容模式。
- 请求超时、断连后保留“执行状态待核对”的含义。项目原有持久化与操作键负责业务恢复，前端维持谨慎的重试策略。
- 文件使用有大小上限的缓存与分块。超大文件、跨网络部署、多个远端用户需要单独设计存储与身份方案。
- 当前工具安全边界继续位于业务工具和仓库层。WebSocket、JSON-RPC 负责通信；系统级进程隔离可以按实际需求继续建设。
- 本次保存了原入口和通信文件备份：`E:/LangChain/muelsyse-rpc-backup-20261102`。该目录用于核对本次核心迁移，项目真实数据继续位于原位置。回退时逐文件核对修改范围与依赖，保护其他批次的修改。

项目教程书中原先 HTTP/SSE 的章节仍可用于理解旧版。本课提供当前应用通信的数据流，可以作为新版入口的阅读补充。
