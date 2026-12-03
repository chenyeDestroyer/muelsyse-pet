# 修好评分器：事件顺序、内部缓存、编号证据和历史重算

日期：2026-10-27。项目：muelsyse-pet。

## 学习目标

想象老师批改实验作业：学生确实先读教材再答题，但录像没有“步骤编号”字幕，老师就把两个步骤都记成0，最后误判顺序错误。另一个老师要求助教逐字抄长段证据，助教多写一个引号就导致整张评分表作废。

这次修复的就是这些测量问题。我们没有顺便修改出题、批改、附件读取和任务恢复的业务实现。要学会区分：业务执行失败、评分程序误判、模型评委格式无效、模型评委语义判断错误。

## 修改前后行为

| 问题 | 修改前 | 修改后 |
| --- | --- | --- |
| T09顺序 | 缺失sequence默认0，0<0为false | 按原事件数组的索引比较，不排序、不改原日志 |
| 只读查询引起索引写入 | record_search缓存变化被当业务修改 | 只排除record_search_chunks、record_search_runs两个精确表名 |
| 模型评委引用 | 从嵌套JSON中抄长句，引号和转义易漂移 | 模型输出E编号，程序回查原字段与字符位置 |
| 无效评委响应 | 一次失败即未知，诊断不充分 | 格式/引用失败最多纠正一次；有效低分不重抽 |
| 协议失败成本 | 增加重试后可能按一次评审计数 | 保存逐次attempts、响应、用量和耗时，并累计所有尝试 |
| 旧记录重算 | 旧审计入口要求整批完成、当前源码仍相同 | 新入口允许已停止的不完整批次，只重算实际落盘项 |
| 临时工作区消失 | 重跑实验可能依赖旧路径 | 重算只读取冻结合同、result.json和judgment.json，不重建旧工作区 |
| 测试种子 | S4仍使用旧阶段字段goal | 按当前契约改为objective；不放宽业务参数校验 |

## 1. 评分实际上分成两部分

第一部分是程序能直接核对的事实：是否真实读取、数据库保存几行、笔记是否原样、阶段绑定是否正确、操作顺序是否满足。对应 benchmark_scoring.hard_checks 和 resume_scenarios.check_scenario。

第二部分是需要理解语义的判断：解释是否正确、是否泄露答案、建议是否符合用户目标。对应独立模型评委。它不应代替程序判断数据库里究竟有没有保存。

最终建议通过仍要求：程序通过，且模型质量评分和语义硬规则都通过。未知模型评分保持None；即使模型给100分，也不能覆盖业务失败。

## 2. T09顺序如何修复

新函数 learning_eval/scoring_facts.py::read_before_creation 遍历 events：

1. 找到 event=tool_finished、status=success、tool=read_note，且 source_id 或 source_ids确实对应py-attr的事件。
2. 找到 event=tool_started、tool=practice_records、arguments.action=create的事件。
3. 比较它们在原列表中的位置。最早一次成功读取必须早于最早创建尝试。
4. 没有读取、读错来源、读取失败、先创建后读，均继续判失败。
5. 不会为了让案例通过而重排事件；可选sequence字段不再作为此验收依据。

这里只证明“该来源成功读完发生在创建开始之前”。并不能仅凭顺序证明题目理解正确，语义另评。

正反例测试也修改了旧用例：以前只改sequence模拟反向顺序，现在真实反转事件列表，避免测试夹具和实际日志采用两套定义。

## 3. 内部缓存与业务成果如何区分

business_snapshot仍保留实际快照和原变化记录。本次没有删除数据库里的缓存，也没有修改用户资料。

scoring_facts.business_changes 在评分时复制changes，只对 changed_tables 的最后一个冒号之后的精确表名进行白名单过滤：

```text
record_search_chunks
record_search_runs
```

学习记录、练习、计划、笔记文件等改动仍检查；record_search_runs_backup这样的相似名字不会被排除。业务表不因名称中带cache就自动免责。

正式评分入口benchmark_scoring、resume_scenarios、quality_case、ablation共用这项规则。历史审计resume_audit也复用它。C01“先不运行、预测后再运行”的既有否定词规则收敛到scoring_facts，正式评分和离线审计采用同一判断。

## 4. 编号证据评委的实际数据流

```text
冻结的案例合同 + 已保存result.json
    ↓
evidence_catalog构建匿名证据目录
    ↓
给评委：评分规则、实际编号模板、证据目录
    ↓
评委返回：逐项分数/是否满足 + 理由 + E编号
    ↓
parse_json严格解析
    ↓
validate_references检查编号、类型、完整规则集合
    ↓
程序按编号提取证据并计算加权分数
    ↓
保存judgment-v2.json和独立调用账本
```

### 4.1 目录来自哪里

新模块 learning_eval/judge_protocol.py 读取：

- turn_outcomes中的公开回答，按轮次区分；
- before_evidence初始状态；
- turn_evidence每轮结束后的真实数据库和笔记读回；
- 程序硬检查结果；
- 过滤内部缓存后的业务变化；
- 成功读取事件中的来源编号、文件标识、条数等程序证据。

不向评委提供single/multi标签、运行预算和架构名称。fixture和用户问题只是合同背景，不能冒充候选交付的证据。

### 4.2 证据长什么样

示意：

```text
E00001 /turn_answers/0[0:500] = 用户实际看到的回答……
E00002 /states_after_each_turn/0/tables/practice_attempts = []
```

每项保存path、text、start、end。长字符串以500字符展示片段，保留字符偏移；这是评委展示用切片，不是修改教材或RAG分块。

空数组、空表、null和数字也有编号，评委可以引用“没有作答记录”这样的状态证据，不必凭空拼一个句子。

评委只需返回：

```json
{"id":"T13-Q2","score":0,"reason":"未保存作答记录","evidence":["E00002"]}
```

模型不再重抄包含公式、Markdown、引号和反斜杠的长段落。程序检查E00002确实存在，再原样取回对应字段，保留可追溯路径。

**编号存在只证明来源可找到，不证明这条证据足以支持模型的结论。** 这一点需要人工校准与程序事实检查兜底。

### 4.3 失败如何处理

- 接受纯JSON，或仅包裹单个JSON的代码围栏；不从大段解释中猜取JSON。
- 拒绝重复JSON键、NaN、Infinity、重复规则、漏规则、非法分数、不存在的证据编号。
- 非零评分和passed=true必须有证据编号；0分可无引文。
- 格式/引用验证失败时，把具体错误反馈给模型，最多再调用一次。第二次仍失败就保留error，total=null。
- 服务异常不无限重试。有效低分第一时间保存，不因“不满意”继续抽样。
- 每次attempt独立保存原始响应、错误、usage、elapsed；最终用量包含失败尝试。业务预算与评委账本分开。

旧协议的validate_review继续保留，用于读取旧引文评分。新评分标记protocol_version=2；离线验证按版本选择解释方式，不能把旧引文当新编号。

## 5. 新旧批次如何公平重算

新增 learning_eval/rescore_saved.py：

1. 读取每批manifest.json冻结合同和summary.json实际完成项。
2. 检查已记录项属于原计划，拒绝重复项和越出目录的记录路径。
3. 对全部组、全部已完成重复采用同一评分规则，不按single/multi选择不同标准。
4. 可以读取source_changed的停止批次，但只评价已经落盘的31条，不把未运行的29条补成通过或失败。
5. 每项读取result.json快照；不加载旧临时workspace，不重新执行模型业务任务。
6. 只输出到新目录。保留raw_passed、raw_failures与新失败原因，记录被排除的内部表名。
7. 如果原记录是harness_error或缺少必需证据，标记program_audit_status=unknown，不伪装成业务答错。
8. 保存原manifest、summary、result、judgment的SHA256；完成后再次核验，确认输入未改。

真实评委复测选取最新批次全部20份核心结果，包括旧评分有效与无效项。没有只抽未知项然后把新旧最好结果拼起来。旧60条批次只重新计算程序事实分，不额外花钱重评其所有语义答案。

## 6. 实际结果

### 程序事实评分

| 历史批次 | 实际落盘/计划 | 原程序通过 | 修正后通过 |
| --- | ---: | ---: | ---: |
| latest-ablation-20261026-minimax | 60/60 | 22 | 30 |
| latest-ablation-20261027-rerun | 31/60 | 14 | 19 |

最新批次增加的5条：T09-r1 single/multi两条顺序误判，以及T05-r1/multi、H01-r1/multi、C01-r3/no_background三条内部缓存误报。

T13流程失败、H02预算耗尽且未完成交付、指定附件没有读到等真实失败没有因此放行。其他案例即使去掉缓存误报，只要仍有真实错误就继续不通过。

**这些是同一批历史答案的重新计分，不是当前修改后业务系统的通过率。**

### 真实模型评委

模型：项目已配置的MiniMax-M3.1-Flash。

- 同一20份历史核心结果，旧协议有效8份、未知12份；新协议有效19份、未知1份。
- 共24次调用，4份使用一次协议纠正；3份纠正后有效，1份仍未知。
- 累计220,136 Token，用量完整；累计评审耗时221.403秒。
- T17-r1/single两次都引用不存在的E编号，因此保持未知，不给0分，也不接受其自报满分。
- 没有货币单价换算，不猜测人民币费用。

进度消息曾误说20/20，最终文件复核后已纠正为19/20。正式结果以新报告及离线校验为准，不能沿用那条中途口头数字。

### 语义误判仍需注意

抽查T13-r1/single：评委把公开回复中引用过作答，误认为已经完成“原始作答保存”这部分；另一个规则又因未展示mode字段而质疑已有阶段绑定。这说明编号机制解决的是转抄与定位，不能消除模型理解错误。

程序仍报告execution_incomplete、original_answer_not_preserved_or_not_assessed、assessment_evidence_not_synced，因此本案例没有被最终放行。另有T17-r1/multi虽然质量分100，语义硬规则判出提示泄露，仍不能按总分直接通过。

19/20是**结构与证据可追溯性有效率**，不是“评分准确率95%”。后续要有人工逐项标注才能衡量准确率。

### 离线验证

相关测试40项通过（最终日志：learning_eval/reports/scoring-repairs-tests-final.log）。测试涵盖正反顺序、错误来源、失败读取、精确缓存白名单、编号伪造、JSON重复字段、有限重试、有效低分不重抽、失败用量累计、部分批次复算、临时工作区缺失、源文件保留、篡改分数检测。

新增 verify_scoring_replay.py 用原记录重新生成证据目录，校验case_hash、evidence_hash、原始JSON响应、逐条编号、加权分数与Token账本。已复验19份有效、1份未知，未增加模型调用。汇总中的新评委用量与旧评委用量分列，不混用新状态和旧成本。

## 7. 逐文件职责

| 文件 | 本次修改 |
| --- | --- |
| learning_eval/scoring_facts.py | 新增统一的缓存过滤、真实事件顺序、C01顺序规则 |
| learning_eval/judge_protocol.py | 新增编号证据目录、严格JSON解析、引用验证、评委提示词 |
| learning_eval/benchmark_scoring.py | 接入新事实规则与评委协议，最多两次尝试，累计成本，保留旧协议验证 |
| learning_eval/resume_scenarios.py | 诊断案例复用缓存和C01规则 |
| learning_eval/resume_audit.py | 历史严格审计入口复用规则，保留其原有整批限制 |
| learning_eval/quality_case.py | S4程序检查复用缓存过滤，S4旧语义协议未整体迁移 |
| learning_eval/ablation.py | 通用验收过滤缓存、按attempt统计评委调用、种子goal改objective |
| learning_eval/rescore_saved.py | 新增停止批次只读复算和真实评委重测命令 |
| learning_eval/verify_scoring_replay.py | 新增无收费离线复验和派生汇总校正 |
| learning_eval/tests/test_scoring_repairs.py | 新增顺序、缓存、编号和重试协议回归 |
| learning_eval/tests/test_rescore_saved.py | 新增历史文件保留、部分批次、错误环境及离线重放测试 |
| learning_eval/tests/test_benchmark_smoke.py | 更新反向事件夹具与编号证据模拟响应 |
| learning_eval/docs/SCORING_REPAIR_LESSON.md | 本课项目副本，另同步Obsidian正式课程 |
| learning_eval/reports/scoring-repair-20261027-live/calibration-notes.md | 保存抽查中发现的模型语义局限，不隐藏无效结果 |

没有修改业务Agent的工具权限、阶段推进、作答保存、附件定位和恢复策略。

## 8. 自己动手练习

先运行无需付费的正反例：

```powershell
Set-Location E:\LangChain\muelsyse-pet
$env:PYTHONIOENCODING='utf-8'
.\.venv-deepagents\Scripts\python.exe -m unittest learning_eval.tests.test_scoring_repairs learning_eval.tests.test_rescore_saved -v
```

再离线复验已付费的结果，不发起模型请求：

```powershell
.\.venv-deepagents\Scripts\python.exe -m learning_eval.verify_scoring_replay learning_eval/reports/scoring-repair-20261027-live
```

观察练习：打开T09原result.json的events，找成功read_note和practice_records(create)的位置；确认不存在sequence也能判顺序。再看新summary中这两个案例失败项怎样变化。

证据练习：打开任一judgment-v2.json，沿evidence_refs中的E编号查evidence_catalog，找到path及start/end，再回原result.json核对。只在复制的测试目录中尝试把总分改掉，确认离线重放拒绝，不要改原实验记录。

若以后要重新评分另一批：使用rescore_saved的--root和一个从未存在的新--output目录。默认离线；加--live会真实调用当前配置的评委并收费。命令拒绝覆盖已有输出。不要为了得到理想分数反复重评后只挑高分。

## 当前限制

本次固定评委输出协议并纠正确定性误判，不保证模型理解每条规则都正确；没有重新验证业务修复。内部表过滤是明确的两个表名，未来新增缓存须审计后补充，不能一概隐藏写入。历史快照或必要证据缺失时无法凭空恢复事实，应保持未知。完整人工标注集、多评委一致性和不同服务商对照是后续工作。
