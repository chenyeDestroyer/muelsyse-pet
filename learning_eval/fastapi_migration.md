# FastAPI 后端迁移与验收计划

目标：正式桌宠与网页的 HTTP 层改用 FastAPI + Uvicorn，复用 AppRuntime 和现有 Agent、存储。用户已授权开始迁移；本文件记录实现与教学的边界。

## 设计

- `web_server.py` 保留桌宠调用的 WebService 启停、动态端口、url/chat_url 接口，实际运行 Uvicorn。
- `web_api/app.py` 组装真正的 FastAPI，业务路径显式注册，提供 OpenAPI；不把旧 http.server 包在新服务内。
- 按职责拆分聊天/工作台、项目/会话、设置、媒体、SSE；请求模型与本机访问边界单独管理。
- 继续使用原 AppRuntime 的后台任务与事件缓冲。HTTP 接单返回 202，不在 ASGI 事件循环中阻塞等待模型；阻塞存储与资源调用使用线程池。
- 保留本机绑定、Host/Origin/Cookie/请求标记、正文上限、文件白名单、错误格式及流连接上限。策略和真实业务资料不迁入评测目录。
- 文档页面使用本地资源，不因 API 文档开放业务资料或发送 Cookie/正文到外部服务。
- 独立评测网页 `learning_eval/ablation_web.py` 同步使用 FastAPI，保留 create_server 注入及已有报告/实验业务，不借用正式 AppRuntime。

## 执行步骤

- [x] 核对旧服务全部路径、启动调用方与安全/传输契约；备份旧入口与依赖。
- [x] 先写 WebService.app 为 FastAPI 的测试，在旧实现上观察断言失败。
- [x] 写 FastAPI 请求模型、路由、安全中间件、SSE 与文件响应。
- [x] WebService 切换到 Uvicorn，固定依赖，等待启动就绪并可靠关闭。
- [x] 独立评测网页同样迁移，保留实验、报告、成果预览和下载。
- [x] 验证真实回环 HTTP：认证与非法输入、项目/会话、聊天、幂等、SSE 重连/限流/释放、媒体与文件。
- [x] 运行已有浏览器回归：阶段交付、中文日志、停止/继续/修改重跑；检查实际页面和接口文档。
- [x] 补充 README 启动与学习入口。
- [x] 新增 Obsidian lesson 122《FastAPI后端迁移与第一条请求》，已校验同步SHA-256。

## 成功标准与证据

1. 正式 main/web_main 不改调用方式便运行 FastAPI；app.openapi 列出具名业务路由及聊天请求结构。
2. 全部旧业务能力通过显式路由转接，不留旧 HTTP handler；真实网络测试检查 HTTP 状态与 JSON 结构。
3. SSE 在模型任务完成前传送首段内容，支持游标与 reset、取消和退出；断开不会永久占用流名额。
4. 所有检查使用临时 SQLite、离线脚本 runner/脚本模型；模型理解效果不属于框架迁移验收。
5. 测试与报告在 learning_eval；教学正本在用户指定 Obsidian 目录。

## 验证命令

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_fastapi_web learning_eval.tests.test_fastapi_media -v
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_run_control learning_eval.tests.test_delivery -q
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.browser_delivery learning_eval.tests.test_trace_translation learning_eval.tests.test_run_control_browser -q
```

## 2026-10-22 实际结果

统一验收：`python -m learning_eval.tests.verify_fastapi`，98项，0失败/0错误，跳过1项Windows符号链接权限测试；97项通过。依赖检查 `pip check` 通过。报告包含源码与本地文档资源SHA-256。

Chromium实际执行文档页GET得到200、POST得到202；无外部资源请求、无页面异常。既有阶段交付、停止/继续/重跑浏览器流程通过。测试使用脚本模型，不调用真实付费模型。

测试先后捕获并修复：未知变更接口405/404兼容差异、测试夹具SQLite未关闭、缺message上传请求的校验差异、并发start/stop竞态、Windows小幅超限正文偶发RST。小幅超限丢弃最多2MiB/0.25秒，大正文直接拒绝。

限制：仍是本机单进程桌宠；未做公网部署、高并发压测、Qt鼠标交互自动化或真实模型质量评测。个别非法字段由Pydantic统一返回400，错误格式仍是error；大附件JSON仍需完整解析。正式与评测服务当前不依赖http.server。
