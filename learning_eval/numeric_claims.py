"""核验 T21 明确指向全表的次数比较。未识别的表述交给语义评审。"""
import argparse
import asyncio
from copy import deepcopy
import csv
import hashlib
from io import StringIO
from pathlib import Path
import re


def compare_attempts(answer, csv_text):
    rows = {row['topic']:int(row['attempts']) for row in csv.DictReader(StringIO(csv_text))}
    findings = []
    for number, line in enumerate(answer.splitlines(), 1):
        topics = [topic for topic in rows if topic in line]
        if len(topics) != 1:
            continue
        for match in re.finditer(r'(?:尝试|练习)次数\s*(最多|最少)\s*[（(]\s*(\d+)\s*次\s*[)）]', line):
            prefix = re.split(r'[。！？]', line[:match.start()])[-1]
            if re.search(r'仅在|这两|两者|两项|两门|待复习.{0,6}中|如果|假设|并非|不是|未必|不一定|误称|不能说', prefix):
                continue
            declared = int(match[2])
            expected = (max if match[1] == '最多' else min)(rows.values())
            topic = topics[0]
            findings.append({'line':number, 'topic':topic, 'claim':match.group(), 'declared':declared,
                             'actual_count':rows[topic], 'expected_extreme':expected,
                             'pass':rows[topic] == declared == expected})
    return findings


def audit(root):
    from .three_layer_report import read
    from .resume_experiment import write
    items = []
    for arm in sorted(root.glob('T21-r*/*/result.json')):
        result = read(arm)
        asset = next(a for a in result['before_evidence']['assets'] if a['name'] == '练习统计.csv')
        source = next((arm.parent/'workspace').rglob(asset['filename']))
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != asset['source_sha256']:
            raise ValueError('CSV 原件与运行前指纹不一致')
        claims = compare_attempts(result['answer'], data.decode('utf-8-sig'))
        items.append({'path':arm.parent.relative_to(root).as_posix(), 'claims':claims,
                      'frozen_judge_score':read(arm.with_name('judgment.json')).get('total')})
    write(root/'numeric-audit.json',{'scope':'事后发现的显式全表次数极值规则。六次逐一复核，原合同成绩保留。'
        '缺少可解析断言时仅表示未命中该规则。','episodes':items})
    print([(r['path'],[c['pass'] for c in r['claims']]) for r in items])


async def regrade(root, output):
    from agent_core.agents import load_model
    from agent_core.model_lifecycle import model_client_scope
    from .benchmark_cases import get_case
    from .benchmark_scoring import hard_checks
    from .three_layer import score_episode
    from .three_layer_report import read,validate_judge
    from .resume_experiment import quality_with_ledger,write
    import random

    original=read(root/'manifest.json')
    contract=deepcopy(original['contracts']['T21'])
    revision=get_case('T21')
    contract['version']=revision['version']
    contract['numeric_claims_protocol']=revision['numeric_claims_protocol']
    assert not any(r['id']=='T21-H4' for r in contract['hard_assertions'])
    contract['hard_assertions'].append(next(r for r in revision['hard_assertions'] if r['id']=='T21-H4'))
    order=[(r['repetition'],r['variant']) for r in original['schedule'] if r['case_id']=='T21']
    random.Random(43).shuffle(order)
    output.mkdir(parents=True,exist_ok=False)
    write(output/'contract.json',contract)
    rows=[]
    async with model_client_scope():
        model=load_model().fallback_model
        if model.model_name != original['model']['name']:
            raise ValueError('复评要求相同模型')
        for rep,variant in order:
            relative=f'T21-r{rep}/{variant}'
            arm=output/relative
            arm.mkdir(parents=True)
            result=read(root/relative/'result.json')
            result['score']=hard_checks('T21',result,result['changes'],contract)
            judge=await quality_with_ledger(model,result,contract,arm)
            write(arm/'judgment.json',judge)
            score=score_episode('T21',result,judge)
            rows.append({'path':relative,'variant':variant,'program_failures':score['program_failures'],
                'judge_validation':validate_judge(judge,result,contract),'judge_status':score['judge_status'],
                'end_to_end':score['end_to_end'],'judge_total':judge.get('total'),'judge_tokens':judge.get('usage')})
            write(output/'regrade.json',{'rows':rows,'model':model.model_name,
                'scope':'同六份输出在发现极值错误后统一复评；仅增加T21-H4；旧评委结果与业务账本原样保留。'})
    print([(r['path'],r['end_to_end']) for r in rows])


def summarize_revision(root, revision):
    from .three_layer_report import audit as original_audit,read,summarize
    from .resume_experiment import write
    from .quality_case import case_hash
    from .judge_protocol import parse_json,validate_references
    from .three_layer import score_episode
    from .benchmark_scoring import hard_checks
    original=original_audit(root)
    contract=read(revision/'contract.json')
    grades={r['path']:r for r in read(revision/'regrade.json')['rows']}
    cases={r['path'] for r in original['episodes'] if r['case_id']=='T21'}
    if not original['comparable'] or cases!=set(grades):
        raise ValueError('需要完整可比的主批次，以及全部附件题的复评')
    rows=deepcopy(original['episodes'])
    for row in rows:
        if row['path'] not in grades:
            continue
        label=row['path']
        judge=read(revision/label/'judgment.json')
        if judge.get('case_hash')!=case_hash(contract) or judge['model_name']!=original['model']:
            raise ValueError('复评题目或模型不一致')
        if judge['status']=='scored':
            catalog=judge['evidence_catalog']
            validated=validate_references(parse_json(judge['raw_response']),catalog,contract)
            if (case_hash(catalog)!=judge['evidence_hash'] or
                any(validated[k]!=judge[k] for k in ('total','semantic_hard_pass','model_quality_pass','evidence_refs'))):
                raise ValueError('复评原始引用或成绩不符')
        result=read(root/label/'result.json')
        result['score']=hard_checks('T21',result,result['changes'],contract)
        score=score_episode('T21',result,judge)
        row.update({k:score[k] for k in ('program_failures','program_pass','judge_status','judge_pass','end_to_end')})
        row['judge_tokens']=judge['usage']['total_tokens'] if judge['usage_complete'] else None
        row['program_failures_given_to_judge']=grades[label]['program_failures']
    groups={v:summarize([r for r in rows if r['variant']==v]) for v in original['groups']}
    scenes={c:{v:summarize([r for r in rows if r['case_id']==c and r['variant']==v])['end_to_end']
              for v in groups} for c in original['scenes']}
    write(revision/'revised-metrics.json',{'original_groups':original['groups'],'revised_groups':groups,
          'release':original['release'],'confirmed_violations':original['observed_mapped_gate_violations'],
          'scenes':scenes,'episodes':rows,'scope':'事后修订T21并对全部六份旧输出复评，其他30次原样计入。'
          '正则比较独立复算；评委收到的程序失败列表逐条另存。业务模型未重跑。'})
    print({v:g['end_to_end'] for v,g in groups.items()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--live-regrade',type=Path,help='新路径。显式调用评委对全部 T21 复评')
    parser.add_argument('--summarize-regrade',type=Path,help='按已落盘评语复算完整批次，无模型请求')
    args=parser.parse_args()
    if args.live_regrade:
        asyncio.run(regrade(args.root,args.live_regrade))
    elif args.summarize_regrade:
        summarize_revision(args.root,args.summarize_regrade)
    else:
        audit(args.root)
