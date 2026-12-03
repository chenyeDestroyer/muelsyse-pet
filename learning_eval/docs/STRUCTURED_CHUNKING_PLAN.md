# 题目、段落与公式边界分块实施计划

用户已批准：改进分块器，保留物理页来源；检索小块后按需补充题目上下文；重新入库指定答案资料并测试，配套 Obsidian 课程。当前目录包含此前尚未提交的工作，本轮只修改相关文件，不自动提交或清理。

## 设计与验收

- 完整物理页仍存 `documents`；检索块仍存 `chunks`，增加来源偏移、页码、父级编号、标题路径、版本和质量警告。
- 新增 `knowledge_contexts` 保存一道题或一个章节的父级上下文及来源片段。父级可跨物理页，小块保持单页来源。
- 保护美元数学、LaTeX 数学环境和代码围栏；先题号/标题，再段落，过长普通正文才在安全句子/字符边界拆分。超长公式保留整段并标记，绝不为凑长度切公式。没有题目时按标题/页面组织，不能凭空补题干。
- `knowledge_search(context='auto')` 按父级去重，在总字符预算内补充父级；`context='none'` 仅返回小块。返回完整性、预算遗漏及可继续读取编号。`knowledge_read` 支持父级编号并在安全边界分页。
- 原数据库增加列，旧数据仍可检索；同一内容重新导入也检查分块版本。整份资料重建使用 SQLite 事务，失败回滚；重复导入保留向量缓存。
- 本轮不重新调用 OCR，也不把整个 PDF 放入模型上下文；现有 JSON 是输入。检索测试区分真实资料/真实 SQLite、模拟 embedding、真实服务模型调用。

## 执行步骤

1. [x] `learning_eval/tests/test_structured_chunking.py`：先复现公式被切断；覆盖题号边界、跨页续题、长公式、长段落、安全分页、上下文预算、老库迁移、版本重建、失败回滚和重复导入。
2. [x] `companion_harness/knowledge_chunking.py`：纯本地边界扫描、原文偏移、父级分组、小块组合、安全阅读窗口。
3. [x] `companion_harness/knowledge.py`：兼容迁移、原子重建、增量版本判断、上下文读取与预算化检索补充。
4. [x] `companion_harness/tools.py`：原有子 Agent 工具增加上下文开关与使用说明，保持主子分工。
5. [x] `learning_eval/structured_chunking_probe.py`：读取用户指定 JSON，备份后重新入库；逐式核对边界/原文覆盖/题目条件、跨页检索、重复入库；真实正文和查询结果保存到私有目录，不写入评测公共报告。
6. [x] 运行新测试及现有 PDF、知识库与角色工具相关回归，保存脱敏结果至 `learning_eval/reports/`。
7. [x] 新增一课，解释全部修改文件、数据流、数据库字段、动手练习和限制；同步 Obsidian 并核对哈希。

## 已完成的验收

最终版本 `structure-math-v2`，17 项定向测试、100 项相关回归通过。指定资料 14 页、48 块、33 个上下文（26 个题目），263 个数学区域没有被任何块边界切入，原文和其他资料保持。最初旧索引的 15 个数学区域有部分副本被切入，完整副本仍被重叠区保留，不能称为丢失。

先完成本地入库；用户另行明确授权发送 48 块与 7 条查询到 `api.siliconflow.cn` 的 `Qwen/Qwen3-Embedding-8B` 后，真实混合检索 7/7 第一位命中，无降级。9 次调用、7764 输入 Token，48 个向量已核对后发布并验证重复入库保留。未调用解题生成模型或重做 OCR。课程同步为 Obsidian lesson 136，字节一致。最终详细数据见私有 `data/structured_chunking_runs/20261023-answerbook-real-hybrid/`，脱敏摘要见 `learning_eval/reports/structured_chunking_verification.json`。

## 可重复验证

```powershell
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_structured_chunking -v
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_long_pdf learning_eval.tests.test_pdf_transcription learning_eval.tests.test_knowledge_inspection -v
```

关键失败条件：任一原文数学范围被切断、非空原文丢失、父级跨题串入、预算内输出被静默截断、旧数据损失、失败后留下半份更新、重复导入仍销毁已有向量。

## 自审

完整页和检索块职责分开；字符预算明确不冒充 Token 预算；规则识别不声称理解所有文档；跨页父级使用显式来源片段，原页图保留；用户授权重新入库这一份资料，不能顺带重建其他教材。课程与真实资料输出路径遵循 AGENTS.md。
