# 共用后端的三类结构修复：确认、权限、完成状态

## 学习目标

把系统想成办公室：用户同意一份草案，需要知道同意的是哪一份、哪个版本；“不要改计划”不等于“不能保存笔记”；前台拿错了一把钥匙，后来用另一把打开同一档案柜，不应该永久记成“资料没拿到”。

本课学习三个后端概念：状态转换、按资源检查写限制、用实际证据判断错误是否恢复。它们放在共用代码中，A单Agent、B多Agent串行、C多Agent并发一起受益，没有为某一题新增角色提示词或专用节点。

## 修改前后行为

| 问题 | 原来 | 现在 |
|---|---|---|
| 确认计划 | 只认少量固定短语，正常长句被拒 | 在当前草案上下文识别明确肯定确认，继续核验真实用户原文、计划、阶段、版本 |
| 局部禁止写入 | 看见“不要保存”就整轮只读 | 写前查资源和动作：计划禁止创建/修改，不妨碍允许的题目、笔记、review |
| 换读取器恢复 | 错误按工具名和参数各记一笔，换接口成功也留下旧错误 | 同一附件、相同起点、实际完整正文可解除可替代读取失败；保留失败日志并追加恢复事件 |
| CSV | 工具泛称UTF-8文本，但后端拒绝csv | 文本工具契约明确支持txt/md/py/json/csv/tsv；处理UTF-8 BOM，其他文档走document_read |
| 没有计划时查证据 | 空plan_id进入仓库后抛错 | 返回当前会话无计划、查询不适用，不把它说成学习记录为空；提供错误ID仍报错 |

本轮没有改数据库结构，没有新增Agent，也没有扩大为任意文件执行能力。

## 一、确认不是随便找一个“确认”字

`study_plan_service.py` 的 `plan_action(text, snapshot)` 负责从用户话里识别动作。它返回动作描述，不负责直接写数据库。

新增的是常见肯定确认表达的解析，不是把T13整句话加入白名单：例如“同意这个学习计划，开始吧”“确认当前草案，按这个方案来”。

否定、条件句、询问、别的计划、引述和“修改后再确认”不能触发。允许“我确认这份计划，但不要推进阶段”这样的分开约束：确认计划与推进阶段是不同动作。

随后 `agent_core/plan_service.py` 的 `_authorize()` 仍检查原本的保护：

1. 本次TurnContext有真实用户原文和message_id，不接受子Agent任务文字替代。
2. 操作的是当前会话已绑定的草案。
3. 用户确认时的plan_id、revision、stage_index与当前状态一致。
4. 状态必须允许draft → active；确认不等于推进阶段，也不等于掌握知识。

revision可以理解为文件的“第几稿”。你看过第2稿后说同意，后台若已改成第3稿，就不能拿你对第2稿的同意替第3稿盖章。这个检查没有取消。

## 二、权限从一个总开关变成资源与动作

新增 `agent_core/permissions.py`。核心接口：

```python
writes_forbidden(text, resource=None, action=None)
ensure_write_allowed(text, resource, action)
```

text是程序绑定的真实用户要求。resource由程序填写，不让模型自选身份或把工具伪装成别的资源；action来自已经解析的实际工具参数。

例如：

```text
“保存摄影练习与笔记，记录待复习；不要保存新计划或改旧计划。”

plans/create    → 禁止
plans/revise    → 禁止
notes/create   → 此限制不禁止
practice/create→ 此限制不禁止
records/record → 此限制不禁止
```

“此限制不禁止”不是自动授予一切权限：工具角色白名单、作用域、文件边界、真实请求、版本与业务字段校验仍各自负责。

全局“只读”“不要保存任何内容”仍阻止写入。没有明确对象的禁写从严处理；“不要推进计划”只限制推进，“新建笔记但不要修改旧笔记”区分创建与修改。

解析器分句处理明确禁令，排除代码和明确引述。它是有边界的规则解析器，不是能理解所有自然语言的权限模型；遇到复杂省略或指代仍可能需要澄清，不宣称已经成为操作系统沙箱。

入口分成两层：

- `ScopedTools.awrap_tool_call()`：执行前按TOOL_RESOURCES映射检查。新写工具漏登记资源时，遇到明确限制从严拒绝。
- 笔记工具、计划服务、练习工作流、正式额外工具、记忆、文档分析等入口：复用同一判断，避免直接调用绕过外层规则。

`agent_core/context.py`继续导出同名函数，旧导入路径兼容。旧的单参数调用只代表全局只读；需要判断“能否同步学习记录”的地方改传records/sync。

## 三、完成状态要看同一目标的实际证据

`agent_core/agents.py` 的每个ScopedTools有自己的：

- `tool_errors`：未解决的错误。
- `read_failures`：失败读取的目标，键是实际项目附件名与字符起点。
- `completed_reads`：实际收到完整正文的目标。
- `recovered_errors`：已恢复错误的审计记录。

收到成功ToolMessage后，程序解析真实payload，只有content为文本、truncated明确为False、文件名一致，才能登记跨读取器恢复。

```text
read_attachment(photography.log) → 失败，记账、保留tool_failed
document_read(同一个文件，从0开始) → 拿到完整正文
  → 清除同目标的阻塞错误
  → 追加tool_recovered / source_read_recovered
  → 若其他检查与答复均正常，最终completed
```

以下成功不能解除原失败：另一个文件、仅列目录、只拿到截断正文、从不同位置读到尾部，或者一次写入失败后恰好读到了文件。

失败不是被“删掉”：原事件还在JSONL里，网页时间线新增“读取或操作已恢复”。这有助于同时知道曾出过什么错、是否仍阻止完成。

当前恢复限定在同一Agent任务内的文本读取。跨子任务目标替代、多个分页共同覆盖全文仍需更完整的目标证据管理，本轮不冒充已实现。

## 四、具体改了哪些文件

| 文件 | 修改职责 |
|---|---|
| agent_core/permissions.py | 新增集中规则解析、资源映射与写前检查 |
| agent_core/context.py | 保留旧函数导入接口，不复制第二套规则 |
| study_plan_service.py | 通用肯定确认识别与否定/询问等边界 |
| agent_core/plan_service.py | 直接服务调用也检查plans/action；原版本授权保护保留 |
| agent_core/agents.py | 资源级中间件检查；同资料读取恢复账本；保留审计事件 |
| agent_core/tools.py | 笔记/记录直接入口检查；CSV/TSV文本契约；证据不适用状态 |
| agent_core/practice_workflow.py | 创建和批改按practice/action检查；用户原文身份核验保留 |
| agent_core/completion.py | 学习证据是否暂缓按records/sync判断 |
| companion_harness/tools.py | 导出、知识、画像、待办和删除笔记传入自己的资源/动作 |
| companion_harness/memory.py | 自动记忆更新按memory/remember判断 |
| companion_harness/document_store.py | 文档分析按analysis/create判断 |
| companion_harness/document_request.py | 资料规划要求按plans/create判断 |
| companion_harness/documents.py | 文档文本提取补TSV，与读取契约一致 |
| learning_eval/presentation.py | 时间线展示拒绝与恢复事件 |
| learning_eval/benchmark_scoring.py | 分开核验源消息完整性与纯作答字段；指令混入仍失败，保留原程序评分 |
| learning_eval/benchmark_cases.py | 增加不收费的--verify-business，统一复核两批冻结合同 |
| learning_eval/tests/test_structural_fixes.py | 原题外的权限、确认、恢复及真实图回归，使用模拟模型 |
| learning_eval/tests/browser_six_cases.py | 截图前缀区分修复前后，查看历史不调用模型 |

虽然调用点较多，核心逻辑只集中在三个位置；其他文件主要补上资源和动作参数。比在各Agent提示词里重复写规则更容易统一测试。

## 五、程序数据流

```text
用户原文 → TurnContext（原文与本轮要求保持身份）
  → 主Agent决定直接答或委派
  → 子Agent提出工具申请
  → 中间件查角色能力 + 资源/动作限制
  → 工具/业务服务再次核验 + 仓库事务写入或读取
  → 真实回执登记 / 来源失败与恢复登记
  → 完成检查 → 主Agent汇总 → 网页事件与成果链接
```

模型仍负责理解问题和选择工具；程序负责防止违反明确限制、检查真实状态和保存证据。它们分工，不把程序责任全塞进系统提示词。

## 六、验证与自己动手

```powershell
# 不收费：11项边界与真实图设施测试
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m unittest learning_eval.tests.test_structural_fixes

# 不收费：统一离线回归
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval test

# 不收费：按冻结合同重核业务证据，原report.json保留
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -m learning_eval benchmark --verify-business learning_eval\reports\six-case-20261022-152412-7b6c56.json

# 会收费：六题各ABC一轮，新目录保存
.\.venv-deepagents\Scripts\python.exe -B -X utf8 -u -m learning_eval benchmark --live
```

单元测试先复现失败，再实现修复；其中摄影主题的真实图测试证明“实际工具报错→换读取器→完成”机制有效，不代表真实模型一定选出正确下一步。付费结果另附比较分析，不能混称。

练习：

1. 分别输入“不要保存任何内容”和“不要保存计划，但保存题干”，找出哪一层拦住了哪个动作。
2. 在回归测试中把成功读取的文件改名，观察原错误为何不能清除。
3. 将确认时的revision改旧一版，解释为什么自然语言识别成功也不能写入。
4. 打开修复前后T13的逐轮快照：检查确认后的active、阶段是否仍为0、练习与证据编号是否真的对应。

本课不是“所有问题都已解决”的声明。单次模型运行有随机性；权限解析有明确覆盖边界；评分会误判；跨轮元数据新生成，组内三份副本字节一致，跨版本主要冻结题目、资料内容、配置与评分合同。真实结果与剩余问题在后附分析中据实说明。

补充：T13复核证实原始用户消息完整保留，但answer字段包含批改指令。程序验收现在分别说明“原文没丢”和“字段不符合纯作答契约”，不会因此把该题改判成功。本轮没有按测试原句硬编码抽取答案，也没有删除T17重复记录来美化结果。
