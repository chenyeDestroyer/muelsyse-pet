# 教材检索对照实验：打开、复现与阅读

后续状态：用户已要求正式接入，知识库工具现支持可开关的Qwen专用重排，本机已启用；见[正式接入说明](KNOWLEDGE_RERANK_INTEGRATION.md)。下文记录的是前一阶段的对照实验，实验成绩未因正式接入而重新计分。

2026-10-27已完成真实调用。仅在learning_eval增加实验，不改变产品默认检索和业务数据结构。

## 从哪里看

- 四组对照：`learning_eval/reports/retrieval-teaching-qwen8b-20261027-v1/report.md`。
- 原流程与BM25、聊天重排的片段解释：`learning_eval/reports/retrieval-teaching-comparison-20261027/analysis.md`。
- 教材原稿与PDF：`learning_eval/reports/retrieval-teaching-live-20261027-v1/materials/`。
- 初始18题原始回执：`learning_eval/reports/retrieval-teaching-live-20261027-v1/`。
- 后续12题探索诊断：`learning_eval/reports/retrieval-teaching-diagnostics-20261027-v1/`。

8份资料已通过原PDF导入服务写入当前用户的真实共用资料库，名称以“合成检索实验20261027-”开头。仅为实验项目`retrieval-teaching-20261027`添加引用，未把资料加入已有学习项目。日常项目要使用时应先引用，不自动污染原来的检索范围。

## 实际结果

|方法|首批18题首条命中|探索12题首条命中|合计30题首条命中|MRR@5|平均排名阶段秒|
|---|---:|---:|---:|---:|---:|
|原词项+Qwen向量+RRF|18/18|6/12|24/30|0.883|0.096|
|BM25+相同向量+RRF|18/18|6/12|24/30|0.894|0.079|
|上述BM25候选+MiniMax聊天重排|18/18|12/12|30/30|1.000|2.906|
|上述BM25候选+Qwen3-Reranker-8B|18/18|10/12|28/30|0.961|0.702|

四组前三条命中均为30/30。目标已经在候选池，重排改善的是顺序。初始18题全部命中后才新增并冻结探索12题，不能将合计30题冒充独立盲测；每题只跑一次，也未生成正式讲解来评测最终回答。

排名耗时排除了共享查询向量。原检索真实读DB，BM25使用固定内存快照；MiniMax与Qwen是在不同时刻调用，不能把这张表当作严格产品性能基准或价格比较。

## 模型分工

- 原AI边界分块：MiniMax-M3.1-Flash，未调用DeepSeek；复用原提示词和覆盖校验。
- 教材与查询向量：现有Qwen/Qwen3-Embedding-8B。
- 聊天列表重排：MiniMax-M3.1-Flash，要求返回全部候选编号一次。
- 专用重排：Qwen/Qwen3-Reranker-8B，通过硅基流动`/v1/rerank`返回索引与分数；不是聊天补全接口。

选文本8B是本轮中文教材质量对照，不表示4B一定较差或8B一定最划算；没有测试其他尺寸和BGE。参考[平台接口](https://api-docs.siliconflow.cn/docs/api/rerank-post)和[Qwen官方模型卡](https://huggingface.co/Qwen/Qwen3-Reranker-8B)。

## 运行方法

在项目根目录打开PowerShell。下列`-new`目录必须不存在；不要覆盖已经完成的报告。

仅制作资料，不调用模型或写入共用库：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval.retrieval_teaching_experiment --root learning_eval/reports/retrieval-materials-new
```

完整重新跑原入库与18题，产生真实模型请求，并调用真实共用库上传与准备入口：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.retrieval_teaching_experiment --root learning_eval/reports/retrieval-live-new --live
```

复用本次固定资料做探索12题：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.retrieval_teaching_diagnostics --source learning_eval/reports/retrieval-teaching-live-20261027-v1 --root learning_eval/reports/retrieval-diagnostic-new
```

复用本次30题候选，仅请求专用重排模型；启动后隐藏输入密钥，不在命令行里写密钥：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval.retrieval_teaching_dedicated --primary learning_eval/reports/retrieval-teaching-live-20261027-v1 --diagnostic learning_eval/reports/retrieval-teaching-diagnostics-20261027-v1 --root learning_eval/reports/retrieval-qwen-new
```

离线验证：

```powershell
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_retrieval_teaching -v
```

## 用量与限制

原入库、30次查询向量与30次MiniMax重排，调用账本记录76次、93893 token；其中MiniMax聊天重排69672 token。额外专用Qwen重排30次、101448输入token、0输出token，均来自实际API回执。累计106次、195341 token；不同服务的计量、定价口径可能不同，这不是费用测算。

模型输入不包含标准答案或相关片段标记，判定在模型返回后由程序读取冻结相关集合。专用返回必须包含全部真实候选索引且无重复、分数有限并已排序；异常保持未知，不能用旧排序冒充成功。用量缺失保持未知。

不建议依据本集合立即全量上线重排。普通问题原排序已足够；BM25没有证明首条改善；重排适合进一步验证复杂条件，但需要真实教材、更大题集、最终回答对照与重复运行。24个纯页码/链接包装块也是后续可以单独评估的分块质量问题，本次未删除。
