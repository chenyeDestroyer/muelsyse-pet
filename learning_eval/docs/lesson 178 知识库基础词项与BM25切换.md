# lesson 178 知识库基础词项与BM25切换

## 学习目标与生活例子
图书管理员可以按“关键词出现多少次”找书，也可以重视“很少见但有辨识度的词”。基础评分更接近前者，BM25同时考虑词频、词的稀有程度和篇幅。二者都是关键词检索，不是两路都必须执行。

学会区分：关键词评分决定一路排名；向量相似度决定另一路排名；RRF合并两份排名；Reranker重新阅读问题和少数候选，再决定顺序。

## 已实现：修改前后
修改前，正式知识库只能使用基础词项评分，BM25仅存在于实验代码。
修改后，设置 → 知识库检索 → 关键词评分方式，可选基础词项评分或BM25。默认仍是基础评分；保存后重启应用生效。设置不改变向量配置和重排开关。业务记录 record_search 和旧笔记检索不受本设置影响。

## 修改文件与职责
- settings_store.py：注册 PET_KNOWLEDGE_LEXICAL_SCORER，basic/bm25 下拉选项；复用现有校验、持久化和重启提示。web/app.js已有通用下拉渲染，本次无需修改。
- companion_harness/knowledge_scoring.py：正式BM25算法，以及环境配置选择；未配置或手工环境值无效时回退basic。设置界面保存非法值会拒绝。
- companion_harness/knowledge.py：读取已授权分块，选择关键词评分算法，再执行既有向量、RRF、重排；返回 lexical_scorer。
- companion_harness/tools.py：knowledge_search返回 retrieval_lexical_scorers，分别标记project/character/shared实际使用的算法。
- learning_eval/tests/test_knowledge_scoring.py：六项针对性测试，使用临时SQLite和固定向量/重排响应。
- learning_eval/docs/KNOWLEDGE_SCORING_PLAN.md：本次批准方案与实施步骤。
- 本课：教学和验证记录；实验旧评分实现保留，正式代码不依赖learning_eval。

## 执行与数据流
1. 用户保存设置 → SettingsStore校验选项 → 原子写入本地设置文件；此时运行进程不会立即切换。
2. 应用重新启动 → load_settings_environment读取保存值 → 写入进程环境配置。
3. Agent调用knowledge_search(query, source, context)。本次没有修改意图识别或Agent调度。
4. 工具依次查询所需项目库、角色库、共用库；共用库先确定当前项目选中的资料ID。
5. KnowledgeStore执行SQLite查询：chunks连接documents；有document_ids限制时，在SQL中先过滤资料。
6. 读取标题和分块正文，沿用既有英文词/中文二元组分词。basic沿用旧公式；bm25在全部授权分块上统计词频、文档频率和平均分块长度，不能只统计已命中的少量结果。
7. 正关键词分数降序形成排名。有向量配置时沿用原缓存检查、必要的嵌入生成、余弦相似度排序；向量不可用则保持词项检索。
8. RRF按每路的 1/(60+名次) 累加，不直接相加BM25分数与余弦分数。
9. 重排开启时最多选12条候选，使用既有专用重排；失败保留融合顺序。随后截取需要的条数并读取补充上下文。
10. 工具返回来源、引用、排名分数、可选重排分数、retrieval_modes、retrieval_rerank和新增retrieval_lexical_scorers，供Agent回答及排查。

每个资料库分别排名再汇集，并非跨库统一重排。未选中的共用资料不参与BM25统计。

## 关键概念与技术
BM25固定 k1=1.2、b=0.75，不增加高级设置。tf表示词在当前块出现的次数；df表示有多少块包含该词；N表示授权块总数。IDF使用 log(1+(N-df+0.5)/(df+0.5))，稀有词更有辨识度。词频收益会饱和，篇幅按当前长度与平均长度校正。这里的“文档”统计单位是检索分块，不是整本PDF。

RRF只依赖名次，因此切换前后即使关键词原始分数范围不同，仍可复用。返回的hit.score仍是RRF贡献分，不是原始BM25分。

## 验证步骤与实际结果
执行 `.venv-deepagents/Scripts/python.exe -B -X utf8 -m unittest learning_eval.tests.test_knowledge_scoring learning_eval.tests.test_knowledge_reranking learning_eval.tests.test_retrieval_teaching learning_eval.tests.test_shared_library`。

2026-10-27：38项通过，耗时39.836秒。覆盖默认兼容、稀有词排序变化、空集合、手算分数、授权统计范围、向量融合、重排衔接、工具反馈、设置保存加载及非法选项拒绝，也包括既有共用资料库工具/HTTP/浏览器回归。

第一次测试遇到Windows沙箱临时目录原子替换权限错误，临时目录改用项目learning_eval/reports后解决；完整回归在沙箱外运行。git diff --check对本次修改的既有文件通过。

这是本地真实数据库及模拟模型/接口验证，没有调用远程LLM、向量或重排服务；没有做新一轮真实教材质量评测，也没有重启用户当前应用。没有专门做新下拉框的浏览器点击测试，已核对通用select渲染及设置API字段。

## 自己动手
1. 打开设置，找到“知识库检索”的“关键词评分方式”，保持基础评分，检索一个含明确术语的问题。
2. 切换BM25、保存并重启，使用同一句问题、同一资料范围再次检索。
3. 查看工具结果：retrieval_lexical_scorers对应资料库应为bm25；向量可用时retrieval_modes应为hybrid_rrf。
4. 为单独观察关键词变化，可暂时关闭重排，再对照两种排序。完成后恢复原开关。
5. 解释：为什么RRF不需要知道BM25的分数范围？为什么隐藏资料不能参与df统计？

## 当前限制与后续建议
沿用原分词，中文仍是二元组，没有引入专用中文分词器。每次检索遍历授权分块并计算BM25统计，未新增倒排索引；适合目前本地规模，大库需另行评测。BM25不会保证所有问题更准；本次没有声称质量提升比例。建议以后用固定真实问题集比较前五命中率和耗时，再决定是否修改默认值。新增文件不代表已经掌握，请亲手完成上面的对照练习。
