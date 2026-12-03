# 原始计划参数错误的真实 MiniMax 复测

## 学习目标

像检查办事窗口一样，分别检查：正常材料能否提交、一次填错能否改对、一直填错会不会无休止排队。区分“错误处理有效”和“整个业务完成”，不能把它们当成同一件事。

本批未修改运行代码，运行现有 `learning_eval.plan_parameter_probe`，新增真实模型报告与本文。模型为 **MiniMax-M3.1-Flash**；数据隔离在 learning_eval/reports，未操作正式用户笔记。不是脚本模型模拟。

## 实际结果

| 案例 | 结果 | 模型调用 | Token |
|---|---|---:|---:|
| 多Agent，一次注入原来的错误对象 | 明确反馈后改成列表，真实保存draft，completed | 13 | 106506 |
| 多Agent，持续注入错误对象 | 第3次拒绝后tool_repair_exhausted，未保存draft，符合停止预期 | 7 | 62448 |
| 原始T13，无故障注入 | 未复现原列表结构错误；保存了两阶段draft，但第1轮后因预算停止，后3轮未执行 | 23 | 216186 |

原始T13的第一轮要求保存两阶段Python对象与属性学习草案，结合笔记和误区，先不生效。本次原题未追加提示。故障注入专项则按既有脚本补充基础并要求source_note_ids字符串列表，所以不能把专项成功冒充原题全流程通过。

## 修改前后观察

用户最初报告：错误结构只得到泛化失败，7次创建参数错误、31次调用、236400 Token仍未完成。

本次专项明确观察到：第一次工具参数中 `source_note_ids` 是dict，反馈后第二次创建参数变为list，随后保存成功。持续错误在3次失败后停止。这里的错误由测试程序在模型输出后注入，不能据此计算模型自然产生错误的概率，更不能保证今后永不报错。

实际反馈包括：

```json
{
  "ok": false,
  "tool": "study_plan",
  "execution_state": "not_started",
  "error": {
    "code": "invalid_parameters",
    "fields": [{
      "path": "stages[0].source_note_ids",
      "expected": "array",
      "received_type": "object",
      "message": "必须是字符串列表，例如 [\"py-self\", \"py-attr\"]，不能是对象或裸字符串"
    }]
  }
}
```

## 原始T13仍未完成的原因

本次没有source_note_ids结构错误，但出现了以下独立错误：

1. `update_intake`被计划意图核对以intent_needs_clarification拒绝。
2. 后续已有真实draft保存，但部分失败/缺口仍未解除；主Agent用resolve_task_gap尝试解释解除写入类缺口，被拒绝。
3. 一次委派使用尚未成功的前置任务，触发dependency_not_ready。
4. 后续revise没有operation_key，收到明确拒绝。
5. 累计216186 Token后，下一次调用的预计预算超过剩余额度，停止。不是实际消耗满240000才停止。

数据库证明草案已保存，不应说“全部失败”；任务状态仍incomplete，也不能说“全流程通过”。这批只定位问题，没有扩大范围修改意图核对或恢复策略。

## 执行与数据流

```text
原始请求或专项请求
→ 主模型理解任务并委派
→ 子模型生成study_plan调用
→ 专项测试可在此处注入source_note_ids错误对象
→ ScopedTools/Pydantic验证
  ├─ 错误：不进入创建服务 → 字段反馈 → 模型纠正；3次持续错误终止
  └─ 正确：进入PlanService → 意图/业务校验 → SQLite study_plans草案
→ 子任务收集真实回执并交卷
→ 主任务核验未解除错误及依赖
→ 完成，或保留已保存成果后按预算停止
```

这解释了为什么“参数结构已修正”之后仍可能在业务核验或主任务恢复环节未完成。

## 文件职责与验证依据

- `learning_eval/plan_parameter_probe.py`：既有探针，未修改；使用真实API、注入错误、统计用量并导出数据库证据。
- `learning_eval/reports/plan-parameters-20261026-224602-79c6e4/repair-multi/report.json`：一次注入的真实调用、反馈、修正和保存证据。
- `learning_eval/reports/plan-parameters-20261026-224603-1ae606/persistent-multi/report.json`：3次拒绝和停止证据。
- `learning_eval/reports/plan-parameters-20261026-224603-6262f4/natural-t13/report.json`：原始题的真实事件、草案和预算停止证据。
- `learning_eval/reports/recheck-*-console.txt`：本次控制台记录。
- 本文：复测教学副本，另同步指定Obsidian目录。

使用项目 `.venv-deepagents`，执行 `-m learning_eval.plan_parameter_probe --live --case repair-multi`、`persistent-multi`、`natural-t13`。`--live`会调用付费模型，不要为了练习反复无预算运行。

## 动手练习与限制

1. 在一次注入报告里找到错误与后续合法工具参数，核对字段路径及真实draft。
2. 找出持续错误报告中的failures=3，区分“测试通过”和“任务成功”：该测试的预期就是停止。
3. 阅读原题报告的study_plans表，解释为什么有草案但任务仍incomplete。

每种情形只跑了一次，受模型随机性和其他流程影响，不足以估算稳定成功率或节省比例。原始T13四轮没有全部运行；后续应优先调查已保存结果与未解除错误的关联，以及多余的计划更新调用，而不是继续放宽超时。
