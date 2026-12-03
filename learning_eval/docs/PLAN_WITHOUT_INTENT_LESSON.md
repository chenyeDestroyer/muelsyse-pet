# 去掉计划服务的额外意图模型调用

## 学习目标

原来像是办事员拟好申请后，再找另一个办事员重新理解一次需求。两个人的理解可能不同。本批按用户要求移除第二次模型解释：由主/子Agent理解请求，程序负责格式、权限、版本、状态与真实保存。

这不是移除所有校验，也不是证明用户已经掌握相关知识。

## 已实现的改动

| 文件（相对项目根目录） | 职责变化 |
|---|---|
| agent_core/plan_service.py | 不再调用interpret，不再用额外模型结果覆盖goal/background/schedule；不再用该模型结果放行确认或判定目标阶段；保留权限、幂等、版本、真实阶段编号、UI参数一致性和来源检查 |
| companion_harness/engine.py | 移除plan_model_scope装饰器及其导入，正式请求不再装配额外核对器 |
| learning_eval/tests/test_plan_without_intent.py | 用一旦调用就抛错的解释器验证没有隐藏调用；验证宽泛推进语句不能绕过显式确认 |
| learning_eval/tests/test_unified_study_plan.py | 将旧模型行为测试改成新规则：显式推进、未知基础不编造、提交前版本变化仍拒绝 |
| learning_eval/tests/test_plan_agent_flow.py | 流程使用明确推进命令，断言无plan_intent用量 |
| 本文 | 课程副本，同步Obsidian |

旧 `agent_core/plan_intent.py` 暂保留供历史探针及兼容导入使用；正式engine与PlanService已不再调用它。不是把核对模型偷偷换到另一个Agent。

## 修改前后数据流

```text
修改前：
用户 → 主/子Agent生成计划参数 → Pydantic → 权限/幂等检查
→ 额外调用计划意图模型
→ allowed判定、覆盖需求字段、核对目标阶段
→ 仓库事务及版本检查 → 写入回执

修改后：
用户 → 主/子Agent生成计划参数 → Pydantic → 权限/幂等检查
→ UI参数一致性、版本、真实阶段编号、确认/推进条件、文档来源检查
→ 仓库事务 → SQLite study_plans及会话关联 → 写入回执
```

未知基础或时间不会再由隐藏模型补齐；草案允许这些信息尚未填写，且不会标记成已经过额外模型核实。需要追问或引用用户资料由上层Agent决定。

## 重要行为变化

- 明确确认指令、界面按钮及 `/plan-next` 继续可用。
- 原来依赖额外模型理解的宽泛语句，例如“这部分我完成了，继续后面的学习吧”，可能无法通过程序确认规则。当前会要求明确确认，不静默放行。
- jump/edit_stage/insert_stage仍要有版本和真实阶段目标，但不再经过第二次模型语义判断。上层Agent负责把用户意图映射到目标；已有权限与UI一致性校验保留。
- 没有放宽Token预算、超时或自动重试次数。

## 真实MiniMax复测

模型：MiniMax-M3.1-Flash。使用相同原始T13、相同隔离种子数据、相同四轮共用240000 Token预算，没有故障注入。

| 轮次 | 状态 | 调用数 | Token | 数据结果 |
|---|---|---:|---:|---|
| 第1轮：保存草案 | completed | 8 | 67386 | 两阶段draft |
| 第2轮：确认、讲解与出题 | completed | 16 | 147675 | active，阶段0，保存1道练习 |
| 第3轮 | incomplete，预算停止 | 4 | 15327 | 计划仍active，阶段0 |
| 第4轮 | 未执行 | — | — | 不能声称通过 |

总计28次调用、230388 Token。每轮用量明细均没有plan_intent。第2轮有operation_key_required和invalid_question，两次错误均在本轮修正，最终completed；第3轮没有新工具错误，但下一次调用预计超出剩余额度，触发预算保护。

上一批有额外核对时，第1轮23次调用、216186 Token，草案虽保存但整轮incomplete。本批第1轮8次、67386 Token即completed。这个单次对照支持“这次排除了额外核对阻塞并完成了前两轮”，不能据此保证固定节省比例，也不能把尚未执行的后续轮次算成功。

原始报告：`learning_eval/reports/plan-parameters-20261026-225906-314b31/natural-t13/report.json`。包含逐轮真实输出、错误事件、数据库快照和用量。控制台：`learning_eval/reports/without-intent-natural-t13-console.txt`。

## 离线验证

先运行新测试，旧代码触发 `AssertionError: extra model call`，确认测试能抓到隐藏调用。修改后，原来断言“额外模型必须调用”的旧测试需要改为新行为断言；没有简单删除版本检查测试，而是直接在提交前注入并发版本变化。

最终57项回归全部通过，耗时53.523秒。结果见 `learning_eval/reports/without-intent-regression.txt`，覆盖额外调用移除、参数修复、计划版本/确认、Agent计划流程和错误反馈。这些是脚本/临时数据库验证，与上面的真实MiniMax结果分开。

## 自己动手

1. 查看报告usage.details，确认没有plan_intent条目。
2. 找到第1轮create的saved回执，再对照数据库draft，不能仅凭模型最终文字判断。
3. 对比明确的 `/plan-next` 与宽泛推进语句，解释为什么取消额外模型后语句兼容范围变化。
4. 对照第3轮预算错误，解释“预计超限停止”为什么不等于实际消耗达到240000。

## 当前限制

完整T13仍未通过：目前主要卡在多轮共享预算，第二轮的读取、讲解、调用和纠错仍较昂贵。原来的同一失败去重、业务成果与旧错误关联问题没有在本批被全面重构，也不能因本次未触发就宣称消失。下一步若继续优化，应先分析第二轮的调用与上下文成本；这属于后续建议，不是本批已实现功能。
