# 个人共用资料库实施记录

用户已确认：每个项目显式勾选共用教材，检索自动包含已选资料。此功能只在同一个用户的项目之间共享，不是多用户公共服务。

目标：上传一次，保存一份原件、解析成果及向量；项目维护引用关系。项目、角色原有知识库继续保留。

## 实施步骤

- [ ] 先添加行为测试：未引用不检索/不读取、跨项目引用、用户隔离、重启复用向量、PDF来源、网页接口。
- [ ] 新增 `companion_harness/shared_library.py`：用户级资产目录、引用关系、解析入库回执及受限读取视图。正文复用 KnowledgeStore，PDF复用 DocumentStore 和 index_prepared。
- [ ] 在 `project_storage.py` 统一计算 library 路径；workspace 绑定 library 和按项目过滤的 shared_knowledge。
- [ ] `KnowledgeStore.search(document_ids=...)` 在排名和向量生成前按明确文档集合过滤；不把未选教材送给 embedding 服务。
- [ ] 连接 knowledge_search/read、自动背景检索、上下文装配和原页/公式来源工具。工具中的 shared 范围仍只含当前项目已选资料。
- [ ] 在现有 HarnessService 中增加上传、项目引用、准备、查看及移除操作；PDF准备后台执行，回执/进度/用量落盘，重启可重试。
- [ ] 工作台新增“共用资料库”页；原聊天页增加携带当前会话的入口。界面展示未选/已选、待处理/处理中/可检索/失败状态，下载原件和解析副本。
- [ ] 执行离线行为、HTTP、现有知识库及上下文回归；用临时合成资料验证，不发送用户教材到外部服务。
- [ ] 完成对应 Obsidian 课程，区分真实本地执行、模拟模型与未执行的真实模型验证。

## 数据设计

用户目录下 `library/knowledge/knowledge.sqlite` 复用 documents/chunks/knowledge_contexts，并新增 library_materials 与 library_references。library_materials 仅保存原件定位、格式、状态、进度、入库回执；library_references 保存 project_id/material_id，不复制正文。原件、PDF页图、JSON/Markdown和解析缓存保存在 library 子目录。

取消引用只影响后续检索/读取，已经发送过的历史消息不会被擦除。“从共用库移除”取消全部项目引用并隐藏资料，保留原件和缓存，重复导入可恢复。

## 验证命令

```powershell
.\.venv-deepagents\Scripts\python.exe -B -m unittest learning_eval.tests.test_shared_library -v
.\.venv-deepagents\Scripts\python.exe -B -m unittest learning_eval.tests.test_structured_chunking learning_eval.tests.test_context_assembly learning_eval.tests.test_storage_phase1 -q
```

初始状态：设计已确认，尚未运行验证。实际结果在完成后追加。
