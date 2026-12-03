# 网页执行日志中文翻译实施计划

目标：以已保存的执行事件为唯一依据，按接收顺序展示易读中文，完整技术字段保留在折叠详情。正常阶段不靠额外模型生成摘要；未知事件保留提示，配置/哈希等可只留详情。

架构：新增 web/trace-view.js 暴露 TraceView.translate(records) 与 render(node,records,{streaming})。translate 返回带原始 index、text、tone、at 的有序列表，不排序、不改原事件。render 使用 textContent，提供时间线和原始记录折叠块。app.js 调用该模块，现有历史关联与 SSE 保持原协议。

执行顺序：

1. learning_eval/tests/test_trace_translation.py 先验证缺失模块失败；再测试乱序时间戳仍保持接收顺序、并发任务、业务失败不误报成功与未知事件回退。
2. 实现工具、角色和状态映射。成功笔记文案只在工具回执 saved=true 时使用；无法解析的工具预览只说操作返回，saved=false 或结构化错误明确为失败。
3. 在 web/index.html 的 app.js 前加载模块，在 web_server.py 白名单加入静态文件；替换 app.js 的 JSON 预览渲染。主要任务面板复用末条中文状态，保留已有旧流程任务卡。
4. 增加 web/styles.css 时间线和详情样式。实时更新保留外层/原始日志展开状态；保留原始消息对应 run_id，不把最新日志贴给其他回答。
5. 本地 WebService + Chromium 测试实时记录、原始日志、HTML 纯文本、完成更新和刷新恢复，保存截图。运行命令：

```powershell
.\.venv-deepagents\Scripts\python.exe -X utf8 -m unittest learning_eval.tests.test_trace_translation learning_eval.tests.browser_delivery -q
```

验收：转换结果按输入索引递增；日常视图不展示嵌套 JSON 字段；技术详情包含完整输入记录；故障和最终未完成保留；浏览器无 JS 错误；新增脚本返回成功；已有回复/用量正常。

本计划在当前会话内顺序执行，不启动额外代理；这批修改完成后新增 Obsidian 课程，写入实际测试与限制。无需调用真实模型。已有日志保留数量上限不会因本次呈现改造取消。
