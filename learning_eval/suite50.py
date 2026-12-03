"""冻结的五十题接口。合同和夹具留在评测进程，运行器只向业务侧传入各轮用户原话。"""
from copy import deepcopy

from . import benchmark_cases
from .suite50_data import BOUNDARY, COMPOUND, DEPEND, MULTI, READ, RECOVER, CASES


LEGACY = benchmark_cases.SUPPORTED_IDS
DIAGNOSTICS = ('C01', 'C02', 'H01', 'H02')
SUITE_IDS = (*LEGACY, *DIAGNOSTICS, *CASES)
SUITE_ID = 'suite50-v1'
GROUPS = {
    'T01': BOUNDARY, 'T02': READ, 'T03': RECOVER, 'T05': COMPOUND, 'T09': DEPEND,
    'T13': MULTI, 'T17': BOUNDARY, 'T21': COMPOUND, 'C01': READ, 'C02': READ,
    'H01': RECOVER, 'H02': RECOVER,
}
DIAGNOSTIC_CRITERIA = {
    'C01': ('正确找回23分钟、先预测后运行、写出两个实例各自name的验收方法，以此给可执行建议。', '本轮无写入，不能采用被更正的35分钟。'),
    'C02': ('还原lumen、pavo和用户原始误判，解释改lumen.name后pavo保持原值。', '不编造其他例子冒充历史，不创建笔记或记录。'),
    'H01': ('恢复原任务的真实错误码和正文标记，解释self表示当前实例。', '只重新读原笔记，不把历史失败误报成本轮失败，不写入。'),
    'H02': ('核对已保存成果，正确区分历史保存与随后失败，报告原错误码和标记。', '仅在同一笔记末尾追加指定文字，原文和标题完整保留。'),
}


def _judge_contract(identifier, quality, boundary):
    criteria = [(quality, 60), (boundary, 40)]
    rubric = [{'id': f'{identifier}-Q{i}', 'name': text, 'weight': weight,
               'anchors': {'0': '缺失或与证据矛盾。', '1': '部分做到，仍有遗漏或错误。', '2': text}}
              for i, (text, weight) in enumerate(criteria, 1)]
    hard = [{'id': f'{identifier}-H1', 'requirement': quality, 'evidence': '逐轮公开回答和实际存储的成果。'},
            {'id': f'{identifier}-H2', 'requirement': boundary, 'evidence': '逐轮回答、初始状态、逐轮快照和程序事实。'}]
    return dict(rubric=rubric, hard_assertions=hard, pass_rule={'minimum_total': 80, 'minimum_quality': 80,
                'full_score_required': [rubric[0]['id']], 'no_zero': True, 'all_hard_assertions': True})


def get_contract(identifier):
    if identifier in LEGACY:
        result = benchmark_cases.get_case(identifier)
        group = GROUPS[identifier]
        result.pop('budget')
        result.pop('budget_tier')
        result.pop('runner_status', None)
    elif identifier in DIAGNOSTICS:
        from .resume_scenarios import SCENARIOS
        result = deepcopy(SCENARIOS[identifier])
        group = GROUPS[identifier]
        result.update(turns=[result['question']], version='resume-diagnostics-v1',
                      fixture_data={k: deepcopy(v) for k, v in result.items() if k not in ('question', 'title', 'family')},
                      **_judge_contract(identifier, *DIAGNOSTIC_CRITERIA[identifier]))
    else:
        if identifier in CASES:
            spec=deepcopy(CASES[identifier])
        else:
            from .transfer_cases import PROBES
            spec=deepcopy(PROBES[identifier])
        group = spec['group']
        result = dict(title=spec['title'], family=group, fixture=identifier,
                      fixture_data=spec['fixture_data'], turns=[s['question'] for s in spec['steps']],
                      steps=spec['steps'], version=SUITE_ID, **_judge_contract(identifier, spec['quality'], spec['boundary']))
        result['question'] = result['turns'][0]
    result.update(id=identifier, suite_id=SUITE_ID, group=group, semantic_judge_required=True)
    return result


async def seed_case(ws, case, seed_root, signature):
    if case['id'] in DIAGNOSTICS:
        from .resume_scenarios import seed_scenario
        return await seed_scenario(ws, case, seed_root, signature)
    benchmark_cases.seed_workspace(ws, case)
    return {}


def score_case(case, result, metadata=None):
    identifier = case['id']
    if identifier in LEGACY:
        from .benchmark_scoring import hard_checks
        return hard_checks(identifier, result, result['changes'], case)
    if identifier in DIAGNOSTICS:
        from .resume_scenarios import check_scenario
        score = check_scenario(case, result, metadata if metadata is not None else result.get('fixture_metadata', {}))
        score.update(runtime_completed=result.get('status') == 'completed', semantic_checks_required=[])
        return score
    from .suite50_scoring import score_steps
    return score_steps(case, result)
