"""按实际试次统计；失败也进入分母，不把未配对样本算进配对改善。"""
from statistics import mean


def summarize(rows):
    """输入运行记录；返回分组指标与同案例同重复编号的配对差值。"""
    arms = {}
    for arm in ('single', 'multi'):
        group = [r for r in rows if r['arm'] == arm]
        if not group:
            continue
        costs = [r['usage']['estimated_cost'] for r in group]
        arms[arm] = {'runs': len(group), 'hard_pass_rate': mean(r['hard_pass'] for r in group),
                     'mean_seconds': mean(r['elapsed'] for r in group),
                     'mean_calls': mean(r['usage']['calls'] for r in group),
                     'mean_known_tokens': mean(r['usage']['total_tokens'] for r in group),
                     'usage_complete': all(r['usage'].get('usage_complete', False) for r in group),
                     'estimated_cost': sum(costs) if all(v is not None for v in costs) else None}
    indexed = {(r['case_id'], r['repeat'], r['arm']): r for r in rows}
    pairs = []
    for (case, repeat, arm), single in indexed.items():
        multi = indexed.get((case, repeat, 'multi'))
        if arm == 'single' and multi is not None:
            pairs.append({'case_id': case, 'repeat': repeat,
                          'hard_pass_delta_multi_minus_single': int(multi['hard_pass']) - int(single['hard_pass']),
                          'seconds_delta_multi_minus_single': multi['elapsed'] - single['elapsed'],
                          'calls_delta_multi_minus_single': multi['usage']['calls'] - single['usage']['calls']})
    return {'arms': arms, 'paired_count': len(pairs), 'pairs': pairs,
            'quality_review': 'pending',
            'interpretation': '硬检查不是回答质量分。小样本仅用于排错；尚不能证明任一架构最优。'}
