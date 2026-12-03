"""保留所有失败及未知用量；分层汇总，不将不同任务混成一个优势。"""
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path


def task_pass(row):
    return row.get('status')=='completed' and row.get('score',{}).get('hard_pass') is True


def wilson(passed,n):
    if not n:return None
    z=1.96;p=passed/n;d=1+z*z/n
    m=(p+z*z/(2*n))/d;e=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/d
    return [max(0,m-e),min(1,m+e)]


def summarize(rows):
    groups=defaultdict(lambda:defaultdict(list))
    for row in rows:groups[row['family']][row['variant']].append(row)
    result={}
    for family,arms in groups.items():
        result[family]={}
        for variant,items in arms.items():
            n=len(items);passed=sum(r['passed'] is True for r in items)
            times=[r['elapsed'] for r in items];cases=defaultdict(list)
            for r in items:cases[r['case_id']].append(r)
            known=[r['usage']['total_tokens'] for r in items if r['usage'].get('complete')]
            result[family][variant]={'n':n,'passed':passed,'rate':passed/n,'wilson_95':wilson(passed,n),
                'unique_cases':len(cases),'all_repeats_passed_cases':sum(all(r['passed'] for r in case) for case in cases.values()),
                'mean_seconds':statistics.mean(times),'median_seconds':statistics.median(times),
                'p95_seconds':sorted(times)[max(0,math.ceil(.95*n)-1)],'total_seconds':sum(times),
                'known_tokens':sum(r['usage'].get('total_tokens',0) or 0 for r in items),'total_tokens':sum(known) if len(known)==n else None,
                'mean_tokens':statistics.mean(known) if len(known)==n else None,
                'usage_complete_episodes':len(known),'unknown_usage_episodes':n-len(known),
                'model_suggested_passed':sum(r.get('model_suggested_pass') is True for r in items),
                'model_judge_unknown':sum(r.get('judge_status') not in ('scored','not_required') for r in items)}
    return result


def write_summary(root,rows,metadata):
    root=Path(root)
    from .layered import evaluate
    from .benchmark_cases import IDS
    from .three_layer import score_episode
    for row in rows:
        if row['case_id'] in IDS and 'three_layer' not in row and row.get('path'):
            directory=root/row['path']
            if (directory/'result.json').exists():
                result=json.loads((directory/'result.json').read_text(encoding='utf-8'))
                if result.get('events') and result.get('turn_evidence'):
                    path=directory/'judgment.json'
                    judge=json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
                    row['three_layer']=score_episode(row['case_id'], result, judge)
                    trajectory=row['three_layer']['trajectory_pass']
                    config=result.get('budget',{}).get('config',{})
                    limits={'max_seconds':config['max_elapsed_seconds'],'max_tokens':config['max_total_tokens']} if config.get('max_total_tokens') is not None else None
                    row['layered']=evaluate(result, result['score'], judge, limits=limits,
                        gate_evidence={s['rule']:{'status':'fail','checker':'program','reason':s['failure'],
                                       'evidence':[s['evidence'],*s['new_archive_ids']]}
                                       for s in row['three_layer']['confirmed_gate_violations']},
                        trajectory_evidence={'status':'pass' if trajectory else 'fail',
                                             'evidence':['three_layer.order','three_layer.edges']}
                        if trajectory is not None else None)
        if 'three_layer' in row and 'layered' in row:
            continue
        row['layered'] = evaluate({'status': row.get('status'), 'elapsed': row.get('elapsed'),
            'usage': row.get('usage', {}), 'source_unchanged': metadata.get('source_unchanged')},
            {'hard_pass': row.get('passed'), 'hard_failures': row.get('failures', [])})
    summary=summarize(rows)
    for family,arms in summary.items():
        for variant,group in arms.items():
            selected=[r for r in rows if r['family']==family and r['variant']==variant]
            if any('three_layer' in r for r in selected):
                statuses=[r.get('three_layer',{}).get('end_to_end') for r in selected]
                group['end_to_end']={name:sum(status is value for status in statuses)
                                     for name,value in [('pass',True),('fail',False),('unknown',None)]}
    payload={'metadata':metadata,'groups':summary,'episodes':rows,
        'definitions':{'passed':'completed且冻结合同的程序状态检查通过；非模型自行宣告成功',
            'quality':'核心题另有独立模型建议评分，非人工认证；诊断题采用可判定的精确事实合同',
            'timing':'包括模型、工具与业务账本；不含种子准备和独立评委',
            'tokens':'同一episode所有主/子/意图/压缩调用；自动记忆提取和摘要刷新各组均冻结，评委另列',
            'confidence':'Wilson区间仅描述小样本；同题重复有关联，不能当作独立任务总体的显著性结论'}}
    (root/'summary.json').write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    lines=['# 最新版本真实模型对照与消融','', '发布门禁另见每条layered；缺证据为unknown，不把程序通过率当发布许可。', '', f"运行状态：{metadata.get('status')}；已运行 {len(rows)} / {metadata.get('planned')} 个episode。",'',
        '|范围|组别|程序通过|端到端通过（未知）|耗时中位数/秒|平均业务Token|全部重复程序通过案例|',
        '|---|---|---:|---:|---:|---:|---:|']
    for family,arms in summary.items():
        for variant,g in arms.items():
            token=f"{g['mean_tokens']:.0f}" if g['mean_tokens'] is not None else '未知（见已知部分）'
            e2e=g.get('end_to_end')
            acceptance=f"{e2e['pass']}/{g['n']}（{e2e['unknown']}）" if e2e is not None else '未测'
            lines.append(f"|{family}|{variant}|{g['passed']}/{g['n']}|{acceptance}|{g['median_seconds']:.3f}|{token}|{g['all_repeats_passed_cases']}/{g['unique_cases']}|")
    lines+=['','通过率定义：正式运行completed，且冻结业务合同的程序验收通过。教学语义评分、未知评分和人工复核另列，不能混同。',
        '消融只控制自动背景注入或TaskHandoff；权限、原文、当前状态、原生工具消息和容量检查始终保留。',
        'context/handoff是定向诊断集，不能将其分数推广到所有用户问题。所有失败都计入分母。',
        '源码、案例、预算及顺序见manifest.json；实际模型输入见每个episode的model-inputs.json。',
        '', '## 失败记录','']
    lines += [f"- {r['case_id']} / {r['variant']} / 第{r['repetition']}次：{', '.join(r.get('failures',[])) or r.get('stop_reason','未知')}" for r in rows if not r['passed']]
    (root/'report.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    return payload
