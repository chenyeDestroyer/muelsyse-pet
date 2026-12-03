# 学习陪伴风格计划与隐含反馈候选设计

日期：2026-10-27
状态：已在对话中确认方向，等待用户复核书面规格后进入实现计划

## 1. 目标

在不增加每个成功轮次模型调用数的前提下，让系统做到：

1. 回答前根据已确认偏好生成可追溯的 `style_plan`，并实际注入主 Agent。
2. 将本轮回答、运行结果和 `style_plan` 绑定保存。
3. 下一轮只根据用户实际看到的回答、上一轮计划和用户原话判断反馈。
4. 明确纠正可进入现有版本化记忆更新；隐含反馈只形成候选证据。
5. 两次独立且同向的具体反馈只把候选推进到 `awaiting_confirmation`，不能自动成为正式偏好。
6. 用户明确确认后，候选才通过现有 `MemoryStore` 的 `create/update` 链进入 `memories`。

## 2. 非目标

- 不读取、保存或推断模型隐藏思维链。
- 不因一句“不错”“嗯”“我懂了”猜测用户喜欢某个具体风格。
- 不把答题成绩直接解释为风格喜好。
- 不把候选偏好注入普通回答，也不交给子 Agent自行更新。
- 不新增 `style_decision.sqlite` 或第二份正式用户画像。
- 第一阶段不增加回答前反馈模型调用；因此新反馈通常在本轮结束后入账，最早下一轮提示确认。
- 第一阶段只归因到时间上立即前一轮；“上上次”“之前第二个回答”等跨轮指代只记为未解析，不猜目标。
- 本阶段不宣称后台提取在进程崩溃后会自动恢复；已有回执只能保证再次执行时幂等，可靠待办属于后续独立改造。

## 3. 当前基线

`companion_harness/engine.py` 当前在结果满足以下条件时调用一次 `workspace.memory.learn()`：

```text
outcome.status == completed
且不是 replayed
且不是 durable.response_only
且 learn_memory == true
```

该调用标记为 `usage:memory`。它已经同时提取正式偏好操作和学习线索。当前偏好输入只有本轮用户原话、当前有效记忆和学习主题；没有上一轮风格计划、回答和候选证据。

现有 `_run_key(project, character, message_id)` 不含 `thread_id`，而正式 UI 的 `ui-0` 会在不同会话重复。本功能实施前必须把 thread 纳入 `learn()` 和 v2 回执身份。旧回执只保留审计，不参与新正式 UI 请求的幂等命中；不能在无法证明 thread 的情况下“兼容复用”。安全重跑依靠新 key、现有 memory CAS 和同源写入去重。

## 4. 术语与唯一真相源

### 4.1 正式偏好

唯一来源仍是用户级 `memory.sqlite` 的 `memories`。只有明确用户陈述或明确候选确认可以修改。

### 4.2 style_plan

回答前的结构化表达约束和来源回执。它说明程序要求本轮采用什么，不证明模型实际完全遵守。它不是长期偏好真相源。

### 4.3 候选与证据

候选是非权威状态，不进入 `MemoryStore.context()` 的正式偏好集合。证据保存用户逐字引用以及它所评价的真实上一轮请求。

### 4.4 整轮反馈

`general_positive` 或 `general_negative` 表示用户总体评价，但没有具体风格归因。它可以用于以后做总体体验评测，不能累计成某个具体偏好候选。

## 5. 方案比较

### 方案 A：后置联合抽取，零额外模型调用（采用）

- 回答前由本地程序解析规范偏好键，生成 `style_plan`。
- 回答后复用现有 `usage:memory` 调用，联合输出正式记忆操作和反馈操作。
- 新反馈在轮末入账，待确认问题通常下一轮显示。

优点：调用数不增加、正式偏好单一来源、失败隔离清楚。缺点：确认通常延后一轮。

### 方案 B：把联合抽取移到回答前（暂不采用）

可以在第二次反馈当轮立即确认，但增加首字延迟，并需要为“抽取成功、回答失败”设计提案提交与恢复事务。

### 方案 C：主 Agent调用反馈工具（不采用）

少一个后台抽取器，但主 Agent可能忘记调用，且会重新引入 Agent职责过大、重复保存和跨 Agent文本漂移问题。

## 6. 回答前的 style_plan

### 6.1 生成位置

在 `run_turn()` 已读取 `references['memory']` 后、创建 `RequestContext` 与首次主模型调用前执行：

```text
references['memory']
  -> StyleResolver.resolve()
  -> manager.style_plan
  -> 注入 manager.system_prompt
```

不调用模型。

### 6.2 第一阶段规范维度

只把下列规范 key 解析为结构化计划：

- `explanation_order`
- `detail_level`
- `example_count`
- `hint_policy`
- `answer_visibility`
- `tone`

规范值固定为：

| dimension | 允许值 |
|---|---|
| `explanation_order` | `example_first` / `concept_first` / `steps_first` |
| `detail_level` | `concise` / `balanced` / `detailed` |
| `example_count` | `none` / `one` / `multiple` / `on_request` |
| `hint_policy` | `hints_first` / `direct_explanation` / `socratic` |
| `answer_visibility` | `hidden_until_attempt` / `show_after_hint` / `show_immediately` |
| `tone` | `neutral` / `encouraging` / `direct` |

程序保存并比较的是规范 `dimension + value`；人类可读 `content` 由固定模板生成，不能让确认模型重新发挥。非规范旧记忆继续经过原有上下文装配作为背景，但不能被程序假装成已解析维度。后续偏好提取提示优先输出规范 key/value。

为让本地解析不依赖再次理解自然语言，`memories` 需增添可空字段 `category` 与 `canonical_value`。新规范风格卡写入 `category=style`、`key=dimension`、`canonical_value=允许值`；`content` 只作人类说明。旧卡两字段为空，不做猜测式迁移。`memory_revisions` 同步记录 before/after canonical value。

### 6.3 优先级

同一维度：

```text
本轮用户明确要求 > 当前角色关系偏好 > 当前项目正式偏好 > 通用正式偏好 > 默认风格
```

第一阶段不使用关键词规则强行解析任意临时要求；用户原话本身仍是主模型的最高优先级指令，但临时要求不会伪装成结构化 `style_plan` 字段。因此第一阶段的具体反馈归因只覆盖正式计划中的维度；对临时风格的反馈由明确偏好链处理或等待澄清。

### 6.4 数据格式

```json
{
  "schema_version": 1,
  "request_id": "req-001",
  "scope": {
    "project_id": "p",
    "thread_id": "thread-1",
    "character_id": "muelsyse"
  },
  "policies": {
    "explanation_order": {
      "value": "example_first",
      "source": "project_memory",
      "scope": "project:p",
      "memory_id": "mem-017",
      "memory_version": 2
    }
  }
}
```

## 7. 保存与下一轮读取

`style_plan` 加入本轮结构化 `result`，由现有 `run_saved_turn()` 在保存助手正文时一起写入：

- 独立实验：`agent_turn_results.result_json`
- 正式聊天：`public_message_bindings.result_json`

请求 `events.jsonl` 同时写 `style_plan_resolved` 审计事件，但下一轮业务读取不能依赖事件文件。

实现时必须在 `run_saved_turn()` 调用 `conversation.reply()` 之前，将 `manager.style_plan` 注入 `result`；在 `engine.py` 返回后再补字段已经太晚，无法进入同事务保存的旧结果。

给 `ConversationStore` 增加受 `user_id + thread_id` 限制的上一轮交换读取方法，返回：

```json
{
  "previous_user_message_id": "...",
  "previous_assistant_message_id": "...",
  "previous_request_id": "...",
  "assistant_text": "用户实际看到的回答",
  "style_plan": {}
}
```

只读取时间上立即前一交换，不得跳过失败/取消/未完整交付轮去找更早的 completed。前一交换必须状态为 completed、正文已交付、作用域与当前项目/线程/角色相符；否则 `feedback_context=null`。不得通过文件修改时间猜上一轮，也不得跨线程取最近请求。

## 8. 后台联合模型输入

仍然只调用一次 `usage:memory`。输入按需包含：

```text
本轮用户原话与 message_id
上一轮真实回答或有明确截断标记的受控摘录
上一轮 style_plan（含 memory_id@version）
当前仍有效的相关 memories（含当前 version）
当前项目/角色作用域相关的 tentative / awaiting_confirmation 候选
候选的必要证据引用
```

旧计划版本是历史因果证据；正式修改必须重新核对当前记忆版本，不能用旧 `memory_version` 覆盖新版。

输入边界：上一回答最多 4000 字符且明确标记是否截断；候选最多 5 条，优先单个待确认和同维度最近候选；反馈输出最多 2 条。若截断片段不能证明被评价风格实际出现，则 `observed_in_answer=unknown`，不得形成具体候选。本阶段不为格式错误追加第二次修复模型调用；非法反馈项由程序拒绝并记入账本。

模型输出扩展为：

```json
{
  "memories": [],
  "learning_observations": [],
  "preference_feedback": []
}
```

具体 feedback 项至少包含：`feedback_type`、`attribution`、`target_dimension`、`observed_value`、可空的 `suggested_value`、`observed_in_answer`、`quote`、`prior_request_id`，以及已有候选时的 `candidate_id@version`。模型不能自由生成 scope；scope 由程序根据被引用的正式卡或当前项目固定。

严格分支协议：

```text
overall_feedback
  sentiment = positive | negative
  attribution = generic_unattributed
  不得含 target/candidate，不入 memory 数据库

candidate_evidence
  direction = supports | contradicts
  attribution = explicit_dimension | comparative_specific
  observed_in_answer = true | false | unknown
  target_dimension、observed_value 必填
  suggested_value 可空；为空时不得新建候选

confirmation_interpretation
  action = confirm | dismiss | modify | unrelated
  只允许在服务端已提供真实 confirmation_context 时出现
```

同一 `message_id + dimension` 只能走一种通道。若模型同时给普通 memory op 和 feedback op，程序拒绝普通 memory op。普通 memory op 还必须由本轮 quote 独立表达规范 dimension/value 和长期意图；凡是依赖“这样/可以/上一条”等上一轮上下文才能理解的内容，一律不能绕过 candidate promotion。UI 点击确认直接走受信程序分支；自由文字确认才使用 `confirmation_interpretation`。

## 9. 反馈归因

只接受三种归因：

| attribution | 示例 | 是否累计具体候选 |
|---|---|---|
| `explicit_dimension` | “先举例的方式很好” | 是 |
| `comparative_specific` | “这次短一点更清楚” | 是，仍为 tentative |
| `generic_unattributed` | “上一条不错” | 否 |

具体反馈还必须输出 `observed_in_answer=true`，表示用户实际看到的回答中确实呈现了被评价特征；若模型没有遵守计划或摘录无法证明，则为 false/unknown，不能累计具体候选。

程序要求具体反馈的 `target_dimension` 必须出现在立即上一轮 `style_plan`。本轮新目标不走 feedback：明确长期目标交现有正式偏好链，临时目标为 noop。

用户说“以后都这样”时：若上一轮同时有多个可能维度，必须等待澄清；不能批量确认全部维度。

“太长了”只明确反对当前详细度，没有明确选择 `concise` 还是 `balanced`，因此不能凭空创建 proposed_value；记录 `style_feedback_unresolved` 审计事件并让主对话按需澄清。`generic_unattributed` 也只写当前请求事件，不进入长期 memory 数据库。

## 10. 数据表

仍使用 `memory.sqlite`。

### preference_candidates

```text
candidate_id TEXT PRIMARY KEY
candidate_key TEXT NOT NULL
project_id TEXT NOT NULL
character_id TEXT NOT NULL
scope TEXT NOT NULL
dimension TEXT NOT NULL
proposed_value TEXT NOT NULL
proposed_content TEXT NOT NULL
target_memory_id TEXT
target_memory_version INTEGER
status TEXT NOT NULL
version INTEGER NOT NULL
prompted_message_id TEXT
prompt_count INTEGER NOT NULL DEFAULT 0
confirmation_id TEXT
reserved_request_id TEXT
reserved_thread_id TEXT
presented_candidate_version INTEGER
terminal_reason TEXT
created_at TEXT NOT NULL
updated_at TEXT NOT NULL
```

状态仅允许：

```text
tentative
awaiting_confirmation
confirmation_reserved
confirmation_prompted
confirmed
dismissed
conflicted
expired
```

`candidate_key` 由用户库身份、project_id、作用域、dimension、canonical value 和目标 memory_id 共同规范化计算。项目/通用候选的 `character_id` 固定为空字符串，关系候选才写当前角色；数据库对未终结状态建立唯一约束，防止“先举例”“例子优先”“example_first”裂成多个候选。项目候选可跨同一项目的多个线程累计；具体线程只属于 evidence。关系候选必须匹配当前 character。

### preference_candidate_evidence

```text
evidence_id TEXT PRIMARY KEY
candidate_id TEXT NOT NULL
project_id TEXT NOT NULL
character_id TEXT NOT NULL
thread_id TEXT NOT NULL
source_message_id TEXT NOT NULL
prior_request_id TEXT NOT NULL
prior_user_message_id TEXT NOT NULL
prior_assistant_message_id TEXT NOT NULL
direction TEXT NOT NULL
attribution TEXT NOT NULL
quote TEXT NOT NULL
created_at TEXT NOT NULL
UNIQUE(candidate_id, source_message_id, prior_request_id)
```

除上述唯一约束外，同一个 `(source_message_id, prior_request_id, dimension)` 最多只能贡献一条计数证据，不能把一句话挂到同维度多个候选刷计数。不在证据表复制完整回答和 style_plan；通过 `prior_request_id` 回读已有执行结果，避免多份内容漂移。

confirmed 行仅作为历史证据；任何当前风格读取必须回到 `memories`。正式偏好已等值满足时，候选直接 expired(reason=`already_satisfied`)；目标记忆被撤销或版本不兼容时 expired，不得借确认复活。

## 11. 状态机

| 当前状态 | 新事件 | 新状态与行为 |
|---|---|---|
| 无 | 第1条具体同向反馈 | `tentative` |
| `tentative` | 第2条同向、不同消息与不同回答 | `awaiting_confirmation` |
| `tentative` / `awaiting_confirmation` | 反向或互相冲突证据 | `conflicted`，停止自动确认，等待明确要求 |
| `awaiting_confirmation` | 某请求 CAS 认领 | `confirmation_reserved`，生成唯一 `confirmation_id`，记录 request/thread 与候选版本 |
| `confirmation_reserved` | 确认卡真实交付 | `confirmation_prompted`，绑定 assistant message；确认 token 保持稳定 |
| `confirmation_prompted` | 用户明确确认并绑定该卡 | 程序从 candidate 复制规范值写正式偏好，之后 `confirmed` |
| `confirmation_prompted` | 用户明确否认 | `dismissed` |
| 任意未终结 | 正式偏好已等值满足 | `expired(already_satisfied)` |
| 任意未终结 | 目标记忆被撤销或版本冲突 | `expired(target_changed)` |

本阶段不按时间自动过期，避免引入未经验证的天数阈值。候选被提示一次后不重复自动追问；用户未回答时保持 `confirmation_prompted`，只有用户再次明确谈及该维度才处理。

## 12. 确认呈现

采用零额外模型调用方案时，第二次反馈在本轮结束后才完成入账。因此 `awaiting_confirmation` 在下一轮生成一张结构化确认卡，作为本轮 `result` 的 `preference_confirmation` 交给现有选项/自由填写 UI；它不是回答风格指令。

规则：

- 一次只展示一个候选。
- 不阻断用户当前明确任务；确认卡在正文之后展示。
- 确认问题必须描述具体维度和值，不能只问“是否保存这个偏好”。
- 子 Agent不接收候选状态，也不能确认或否认。
- 生成结果前，程序用 SQLite CAS 把一个 awaiting candidate 原子认领为 `confirmation_reserved`；其他线程认领失败便不展示，防止同一项目候选在两个线程同时出现。
- 确认卡携带不可猜的 `confirmation_id`、candidate_id 和展示时的 candidate version。候选随后绑定真实 assistant message 即使 version 增加，token 仍有效；确认时核对 token 未消费、状态为 prompted、当前 candidate 没有其他语义变更，而不是要求卡中的旧 version 永远等于当前 version。
- Web 请求新增受信字段 `preference_confirmation:{confirmation_id, action}`，由 schema、runtime 传至 engine；隐藏 ID 不拼入用户文本。服务端重新核对当前用户、项目、线程和立即前一条已交付卡。自由文字只有在时间上立即前一条助手结果确实带有唯一 confirmation 卡时才允许语义核对。
- `awaiting_confirmation` 不能改变当前 style_plan；只有 confirmed 后的正式 memory 可以。
- 用户明确确认/否认由后台联合调用核对原话并绑定真实 `candidate_id@version`。在后台回执成功前，主回答不得声称“已经保存”；成功后由 `memory_updated`/确认卡状态展示真实回执。
- “可以，但只对数学”不确认旧候选：旧候选 dismissed，完整原话按显式、收窄作用域的新偏好处理；无法确定 scope 时澄清。

确认卡先随回答结果持久化，再把 `conversation.reply()` 返回的真实 assistant message id 写回 candidate 的 `prompted_message_id`。两个 SQLite 不能做跨库原子事务；若进程恰好在中间退出，下一轮必须以已保存结果中的 confirmation_id 做幂等修复：卡已保存则补标 prompted，卡未保存则 CAS 释放 reservation，不能重复展示或丢失关联。

## 13. 程序校验

模型仅提出操作，程序必须校验：

1. 用户引用逐字存在于本轮原话。
2. 上一轮请求、消息和回答属于同一用户、项目、线程及角色；项目/角色字段须独立核对，不能只信 scope 文本。
3. `target_dimension` 与上一轮计划真实字段一致。
4. `memory_id@version`、`candidate_id@version` 属于当前允许作用域。
5. 证据来自不同 `message_id` 和不同 `prior_request_id`。
6. `generic_unattributed` 永远不能增加具体候选计数。
7. confirmed 写正式记忆和候选终态应在同一 SQLite 事务中完成。
8. 同一消息重放返回既有回执，不重复增加证据。
9. 用户说“不记录/不要记住”时，`writes_forbidden` 同时禁止 candidate 与 evidence 写入。
10. 明确忘记正式偏好时，同维度或同 target memory 的未终结候选一并 dismissed，不得再次提示。
11. confirmation 使用的 content/value 必须由程序从 candidate 原样复制，模型不能在用户只说“可以”时改写内容或 scope。
12. 正式 memory 与 feedback 对同一消息同一维度互斥；短确认和依赖上一轮的评价只能走受限反馈/确认通道。
13. 项目级 awaiting candidate 必须先原子认领 confirmation_id，任何时刻只允许一个线程展示未消费确认卡。

## 14. 失败与恢复

- style_plan 生成是纯本地操作，失败时记录警告并使用空计划，不阻断回答。
- 主回答失败/取消时没有可评价的完整新回答，不保存该轮为后续反馈目标。
- 后台反馈抽取失败不改变正式偏好；错误进入现有请求账本。
- 候选写入使用稳定消息与上一轮请求身份去重；若调用确实重试则不重复计数。
- 正式确认遇到记忆或候选版本冲突时返回 conflict，重新读取后再决定，不盲目覆盖。
- 当前 `memory.learn` 是回答保存后的内联调用，没有持久待办。若进程在回答已保存、反馈落库前退出，缓存回放不会自动补跑；本阶段必须在文档和结果中如实标记此限制，不把“可幂等重试”说成“会自动恢复”。可靠 outbox/job 是后续独立阶段。

## 15. 模型调用与成本

第一阶段保持：

```text
普通成功新轮次：主/子 Agent调用 + 原有1次 usage:memory
反馈轮次：主/子 Agent调用 + 同一1次 usage:memory
```

不新增第二个反馈模型。`style_plan` 和候选查询均为本地操作。新增 token 来自后台调用中受控的上一轮回答摘录、计划和少量候选，应进入现有成本账本。

正式主/单 Agent接收已确认的 `style_plan`；第一阶段所有 specialist 均不接收 style_plan 或候选。模型反馈抽取格式错误时不发起第二次修复调用，因此“零额外调用”承诺不被隐藏重试破坏。

## 16. 测试与验收

### 离线程序测试

1. 正式卡生成计划并携带真实 ID/version。
2. 计划进入主模型输入，但候选不进入子 Agent输入。
3. style_plan 与回答和执行结果同轮保存，重放读取一致。
4. 下一轮只能读取同线程真实上一轮交换。
5. “上一条不错”只能产生 `generic_unattributed`，不创建候选。
6. “先举例很好”创建 tentative。
7. 相同消息或相同上一轮请求不能重复计数。
8. 两个独立同向证据只推进 awaiting_confirmation。
9. 用户确认后才写正式 memories，并保留版本校验。
10. 用户否认后 dismissed，后续不再询问。
11. 多维度“以后都这样”不自动批量确认。
12. 进程重建后仍能读取计划、候选与证据。
13. 正式偏好版本变化时旧确认冲突，不覆盖新版。
14. 不同线程相同 `ui-0` 不得复用 memory_update_runs；thread 必须进入幂等身份。
15. 失败/取消的立即上一轮使 feedback_context 为空，不能回跳更早回答。
16. confirmation 卡未真实交付时，“可以”不能确认候选。
17. 同一句证据不能同时给同维度多个候选计数。
18. 反向证据进入 conflicted，不产生相反偏好的猜测。
19. 截断回答无法证明特征时不做具体归因。
20. `writes_forbidden` 禁止候选证据；forget 级联停止待确认候选。
21. 同消息同维度不能同时写正式 memory 和 candidate evidence。
22. 两线程竞争同一 awaiting candidate 时只有一个取得 confirmation reservation。
23. 点击确认必须携带受信 confirmation_id；文本中伪造 ID 无效。
24. 旧的不含 thread 的回执不能命中新正式 UI 请求。

### 模型测试

在离线测试通过后再运行小规模真实模型测试，单独统计：

- 具体反馈归因准确率；
- 泛化反馈误归因率；
- 临时要求误存率；
- 确认后正式更新成功率；
- 新增输入 token、总调用数、费用与耗时。

### 消融

```text
A：无长期偏好
B：仅明确偏好（当前实现）
C：明确偏好 + style_plan
D：style_plan + 候选反馈 + 用户确认
```

不能仅用模型评委证明学习效果。学习效果需要另行使用练习、迁移题或延迟测验验证；本功能首先证明长期风格一致性和安全更新。

## 17. 实施边界

本规格是一阶段闭环。暂不实现自动 A/B 风格实验、数值置信度、强化学习或跨项目自动共享候选。通用偏好仍需用户明确授权，项目候选不能自动提升为全局偏好。
