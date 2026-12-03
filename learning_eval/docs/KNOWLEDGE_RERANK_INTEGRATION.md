# 正式知识库工具接入Qwen专用重排

2026-10-27，继教材对照实验之后，用户要求正式应用。已实现并保存本机启用配置，既有运行进程需要重启加载新代码。

## 日常实际流程

Agent调用`knowledge_search` → 按项目／角色／已引用共用资料分别授权读取 → 原词项或词项＋向量RRF最多取12个候选 → Qwen/Qwen3-Reranker-8B一次重排 → 按原limit截取 → 按原上下文预算补正文 → 返回真实引用与页码。

保留原词项算法，没有将BM25替换进生产。各来源分别重排，合并时仍保持原来源顺序，不宣称完成跨库全局重排。

自动背景预取、离线只读检查仍默认原检索；底层`search(..., rerank=False)`保持兼容，正式工具显式传`rerank=True`并遵循本机开关。

## 设置与开关

网页设置新增“知识库重排”组：

|字段|默认值／意义|
|---|---|
|PET_KNOWLEDGE_RERANK_ENABLED|仓库默认false；本机已保存true|
|RERANK_BASE_URL|https://api.siliconflow.cn/v1|
|RERANK_MODEL|Qwen/Qwen3-Reranker-8B|
|RERANK_API_KEY|独立密钥，页面不回显；使用原设置服务保存在本机data/settings.json，Git忽略|
|RERANK_TIMEOUT_SECONDS|8；可设置1～30，不自动重试|

保存配置后重启应用以加载新代码与设置。验收进程自己的restart字段不能代表正在运行的另一个应用，报告对此明确区分。

## 出错时

超时、HTTP错误、无效JSON、索引缺失／重复／越界、无效或未排序得分：保留原候选顺序，工具返回重排fallback状态与提示。少于2个候选不调用；缺配置不调用。候选最多12个，每对输入UTF8字节不超过24000、总和不超过128000；超预算保留原排序，不为重排随意截掉正文条件。

成功时每个命中增加`rerank_score`，原`score`继续表示原排名分数。返回`retrieval_rerank`按来源说明是否重排成功。引用关系在网络调用后再次校验，被撤销的资料不返回。

调用通过现有CURRENT_USAGE／UsageLedger记录`knowledge_rerank`阶段，进入本轮总token，不增加业务表。服务未提供完整用量时保留未知；用量账本自身损坏继续遵循原工程的异常传播策略，不假装已经完整统计。

## 验证证据

- 接入后首次回归40/40通过，覆盖9项新增重排测试、共用库HTTP／浏览器／来源隔离、AI索引与只读检查等。
- 正式knowledge_search真实验收3题，使用现有合成资料、真实查询向量与真实Qwen接口：Q01目标第1、D03第1、D06第3。真实API回执6次（3向量＋3重排），10651 token，统计完整，共用库未变化。
- 真实验收没有运行完整主Agent规划与最终讲解；不能把3次工具验收说成3次完整助手任务成功。
- 首次验收适配器注册工具时缺documents字段，在任何查询前失败，已修正并保留v1失败说明；v2为成功结果。

报告：`learning_eval/reports/knowledge-rerank-integration-20261027-v2/`。关闭功能可在网页设置取消开关并重启，不改资料、分块或向量。

离线测试：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_knowledge_reranking learning_eval.tests.test_shared_library learning_eval.tests.test_knowledge_inspection learning_eval.tests.test_ai_knowledge_index learning_eval.tests.test_knowledge_init_race learning_eval.tests.test_retrieval_teaching -v
```

重复真实验收（需要保留本次实验报告与已引用教材；输出目录必须是新的）：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.live_knowledge_rerank --root learning_eval/reports/knowledge-rerank-check-new
```

`--configure`仅在希望验收成功后保存本机设置时使用，会隐藏输入密钥。普通验收读取已保存设置，不要求重复配置。
