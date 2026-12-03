"""固定当前源码的真实模型重复对照；python -m learning_eval.resume_experiment --live。"""
from __future__ import annotations
import argparse
import asyncio
import copy
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import random
import shutil
from .relational_fixtures import copy_workspace
import subprocess
import time
from uuid import uuid4
import zipfile

from .benchmark_cases import IDS,get_case,seed_workspace,evidence
from .ablation import workspace_at,business_snapshot,compare_states,_tree_hash
from .resume_controls import install_controls,variant_scope
from .resume_scenarios import SCENARIOS,seed_scenario,check_scenario
from .resume_report import task_pass,write_summary

SOURCE_ROOT=Path(__file__).resolve().parents[1]


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str),encoding='utf-8')


def schedule(repetitions=3,seed=41):
    rng=random.Random(seed);blocks=[]
    for family,identifiers,variants in [('core',IDS,('single','multi')),
            ('context',('C01','C02'),('multi','no_background')),
            ('handoff',('H01','H02'),('multi','no_handoff'))]:
        for identifier in identifiers:
            for repetition in range(1,repetitions+1):
                order=list(variants);rng.shuffle(order)
                blocks.append([{'family':family,'case_id':identifier,'repetition':repetition,'variant':v} for v in order])
    rng.shuffle(blocks)
    return [row for block in blocks for row in block]


def source_hashes():
    paths=list(SOURCE_ROOT.glob('*.py'))
    for folder in ('agent_core','companion_harness','learning_eval','ui','web_api'):
        # 必须在遍历前剪掉报告树；先rglob再过滤仍会进入并发清理的临时目录。
        for parent, directories, files in os.walk(SOURCE_ROOT/folder):
            directories[:] = [name for name in directories if name not in ('reports','__pycache__')]
            paths.extend(Path(parent)/name for name in files if name.endswith('.py'))
    paths.append(SOURCE_ROOT/'tools/mysql/business-schema.sql')
    paths.extend(SOURCE_ROOT.glob('requirements*.txt'))
    # The public delivery boundary includes the first-party browser client.
    for extension in ('*.js','*.html','*.css'):
        paths.extend((SOURCE_ROOT/'web').glob(extension))
    paths.extend((SOURCE_ROOT/'profiles').rglob('*.json'))
    paths.extend((SOURCE_ROOT/'learning_eval'/'cases').glob('*.json'))
    paths.extend((SOURCE_ROOT/'skills').rglob('SKILL.md'))
    return {p.relative_to(SOURCE_ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(set(paths))}


def freeze_source(root,hashes):
    with zipfile.ZipFile(Path(root)/'source.zip','w',zipfile.ZIP_DEFLATED) as archive:
        for name in hashes:archive.write(SOURCE_ROOT/name,name)


def case_contract(identifier):
    if identifier in IDS:return get_case(identifier)
    case=copy.deepcopy(SCENARIOS[identifier]);case.update(id=identifier,turns=[case['question']],version='resume-diagnostics-v1',
        budget={'max_elapsed_seconds':300,
            'max_inflight_model_calls':2,'concurrency':2})
    return case


async def prepare_seed(pair,case,signature):
    seed=Path(pair)/'seed';ws=workspace_at(seed/'workspace')
    ws.memory.save('preferences','explanation','先用生活例子再解释代码。',quote='先用生活例子再解释代码',source_id='fixture')
    if case['id'] in IDS:
        seed_workspace(ws,case);meta={}
    else:meta=await seed_scenario(ws,case,seed,signature)
    write(seed/'metadata.json',meta)
    return _tree_hash(seed)


def rebase_note_intents(store,job_id,seed_notes,clone_notes):
    """副本的确定性笔记已提交；仅重定位其意图目标，不改内容、版本或工具回执。"""
    changes=[]
    for key,intent in store.items(job_id,'note:'):
        target=Path(intent['target']).resolve()
        relative=target.relative_to(Path(seed_notes).resolve())
        replacement=Path(clone_notes).resolve()/relative
        if not replacement.is_file() or hashlib.sha256(replacement.read_bytes()).hexdigest()!=intent['expected']:
            raise ValueError('副本笔记内容不符，拒绝重定位检查点')
        intent['target']=str(replacement);store.put(job_id,key,intent)
        changes.append({'key':key,'from':str(target),'to':str(replacement)})
    return changes


def bind_selected_continuation(durable, question, message_id, metadata, *, record=None, restore_supervisor=True):
    """The selected job follows the same scoped recovery path as the product."""
    from agent_core.continuation import bind_selected_update, recovery_record
    if metadata['job_id'] != durable.job_id:
        raise ValueError('指定历史任务与当前任务不匹配')
    if record is None:
        record = recovery_record(durable.store, durable.job, durable.workspace, exclude_attempt_id=durable.claim.attempt_id)
    bind_selected_update(durable, durable.workspace, record, message_id, question, restore_supervisor=restore_supervisor)


def usage_from_budget(budget):
    accounting=budget.snapshot();details=accounting['details']
    complete=bool(details) and not accounting['usage_incomplete'] and all(r.get('usage') for r in details)
    usage={'complete':complete,'calls':len(details),'details':details,
        **{k:sum((r.get('usage') or {}).get(k,0) or 0 for r in details) for k in ('input_tokens','output_tokens','total_tokens')}}
    return accounting,usage


def usage_from_turns(outcomes):
    """Read the production request ledger. Replaying a receipt incurs only current_usage."""
    snapshots = [o.get('current_usage' if o.get('replayed') else 'usage') or {} for o in outcomes]
    details = [row for snapshot in snapshots for row in snapshot.get('details', [])]
    return {
        'complete': bool(snapshots) and all(s.get('complete') is True for s in snapshots),
        'calls': sum(s.get('calls', 0) for s in snapshots),
        'details': details,
        **{key: sum(s.get(key, 0) or 0 for s in snapshots)
           for key in ('input_tokens', 'output_tokens', 'total_tokens')},
    }


async def quality_with_ledger(model,result,case,arm,*,evidence_builder=None):
    from .benchmark_scoring import judge_answer
    from agent_core.usage import UsageLedger,CURRENT_USAGE
    traces=[];ledger=UsageLedger(lambda kind,data:traces.append({'kind':kind,**data}),journal_path=arm/'judge-usage.jsonl')
    token=CURRENT_USAGE.set(ledger)
    try:judgment=await judge_answer(model,result,case,evidence_builder=evidence_builder)
    finally:
        ledger.close('completed');CURRENT_USAGE.reset(token)
    judgment['call_accounting']=ledger.snapshot()
    judgment['fallback_events']=[e for e in traces if e.get('event')=='model_fallback']
    return judgment


async def run_episode(item,pair,case,model,character,strategy,seed_hash,signature,progress=None, *, isolate_child_handoff=False, trace_event=None):
    from agent_core.durable import DurableContext
    from agent_core.run_control import RunControl
    from companion_harness.jobs import JobStore
    from companion_harness.request_pipeline import run_turn
    from .benchmark_scoring import hard_checks
    arm=Path(pair)/item['variant'];copy_workspace(Path(pair)/'seed',arm)
    clone_hash=_tree_hash(arm)
    if clone_hash!=seed_hash:raise RuntimeError('初始副本指纹不一致')
    ws=workspace_at(arm/'workspace');meta=json.loads((arm/'metadata.json').read_text(encoding='utf-8'))
    store=JobStore(arm/'jobs.sqlite',ws.user_id)
    if meta.get('job_id'):
        relocations=rebase_note_intents(store,meta['job_id'],workspace_at(Path(pair)/'seed/workspace').notes.root,ws.notes.root)
        write(arm/'fixture-relocations.json',relocations)
    ws.attachments=ws.asset_catalog()
    before=business_snapshot(ws);before_evidence=evidence(ws)
    write(arm/'business-before.json',before)
    captures=[];events=[];outcomes=[];states=[]
    from .trace_channels import journal_for_turn
    def relay(kind,data):
        if kind in ('trace','chunk'):
            with (arm/'public-events.jsonl').open('a',encoding='utf-8') as stream:
                stream.write(json.dumps({'turn':index+1, 'channel':kind, 'record':data},ensure_ascii=False,default=str)+'\n')
            if kind=='trace':
                public_trace.append(data)
                if trace_event is not None:
                    trace_event(index + 1, data)
            else:
                public_chunks.append(data.get('text'))
    started=time.monotonic()
    if progress is not None:progress.update(started=started)
    with variant_scope(item['variant'],captures):
        for index,question in enumerate(case['turns']):
            public_trace, public_chunks = [], []
            if meta.get('job_id'):
                from agent_core.continuation import recovery_record
                job=store.get(meta['job_id'],'eval')
                record = json.loads(meta['recovery_context']) if isolate_child_handoff else recovery_record(store, job, ws)
            else:job=store.create('eval',ws.project_id,ws.thread_id,question,f'case-turn-{index}')
            claim=store.claim(job['job_id'],'eval',job['revision'],f"run-{item['variant']}-{index}")
            durable=DurableContext(claim,RunControl(),intent_text=question)
            try:
                durable.configure(ws,signature)
                if meta.get('job_id'):
                    bind_selected_continuation(durable,question,f'case-turn-{index}',meta,record=record,
                                               restore_supervisor=item['variant'] != 'single')
                with durable.bind():
                    outcome=await run_turn(ws,question,model,copy.deepcopy(character),copy.deepcopy(strategy),
                        executor='single' if item['variant']=='single' else 'multi', concurrency=2,
                        learn_memory=False,web=False,vision=False,
                        skills_enabled=signature.get('skills_enabled',False),
                        message_id=f'case-turn-{index}',emit=relay)
            except TimeoutError:
                outcome={'status':'incomplete','answer':'外部请求超时。','stop_reason':'request_timeout'}
            except Exception as error:
                outcome={'status':'failed','answer':'实验执行异常。','stop_reason':'execution_error',
                    'error_type':type(error).__name__,'error':str(error)[:500]}
            try:store.finish(claim,outcome)
            finally:claim.close()
            private, receipt = journal_for_turn(ws.root,public_trace,outcome)
            outcome = {**outcome, 'private_trace_receipt':receipt, 'public_chunks':public_chunks}
            events.extend(private)
            with (arm/'events.jsonl').open('a',encoding='utf-8') as stream:
                for event in private:
                    stream.write(json.dumps(event,ensure_ascii=False)+'\n')
            outcomes.append(outcome);states.append(evidence(ws))
            write(arm/f'turn-{index+1}.json',{'question':question,'result':outcome,'state':states[-1]})
            if outcome['status']!='completed':break
    elapsed=time.monotonic()-started
    after=business_snapshot(ws)
    write(arm/'business-after.json',after)
    usage=usage_from_turns(outcomes)
    accounting={'mode':'observe','config':{},'usage_incomplete':not usage['complete']}
    result={'status':'completed' if len(outcomes)==len(case['turns']) and all(o['status']=='completed' for o in outcomes) else 'incomplete',
        'answer':outcomes[-1].get('answer',''),'turn_outcomes':outcomes,'events':events,'elapsed':elapsed,
        'trace_channels_version':1,'scoped_read_evidence_version':1,'note_append_evidence_version':1,
        'before_evidence':before_evidence,'turn_evidence':states,'changes':compare_states(before,after),
        'usage':usage,'budget':accounting,'stop_reason':outcomes[-1].get('stop_reason',''),
        'intervention':{'variant':item['variant'],'model_inputs':len(captures),
            'selected_handoff_calls':sum(any(s['kind']=='task_handoff' for s in c['manifest']['selected']) for c in captures),
            'selected_background_calls':sum(any(s['kind']!='task_handoff' for s in c['manifest']['selected']) for c in captures),
            'handoff_available_calls':sum(bool(c['manifest'].get('task_handoff')) for c in captures)},
        'seed_hash':seed_hash,'clone_hash':clone_hash,'fixture_metadata':meta}
    if case['id'] == 'T05':
        from .scoring_facts import verified_record_reads
        result['verified_record_reads']=verified_record_reads(captures,events,before_evidence)
    if case.get('suite_id') == 'suite50-v1':
        from .suite50 import score_case
        result['score'] = score_case(case, result, meta)
    else:
        result['score']=hard_checks(case['id'],result,result['changes'],case=case) if case['id'] in IDS else check_scenario(case,result,meta)
    write(arm/'model-inputs.json',captures);write(arm/'result.json',result)
    return result,arm


async def run_batch(root,*,repetitions=3,seed=41,live=False,only=None,model_source='current'):
    from agent_core.agents import load_model
    from agent_core.dialogue_policy import static_policy_snapshot
    from agent_core.model_lifecycle import model_client_scope
    from character_profile import get_character
    from .benchmark_scoring import judge_answer
    root=Path(root);root.mkdir(parents=True,exist_ok=False)
    plan=schedule(repetitions,seed)
    if only:plan=[r for r in plan if r['case_id'] in only]
    fingerprints=source_hashes();freeze_source(root,fingerprints)
    strategy=static_policy_snapshot();character=copy.deepcopy(get_character(character_id='muelsyse'))
    write(root/'frozen-character.json',character)
    signature={'strategy':strategy.get('sha256') or strategy.get('id'),'character':'muelsyse','protocol':1,
               'skills_enabled':False,'skill_runtime_schema':1}
    contracts={r['case_id']:case_contract(r['case_id']) for r in plan}
    if model_source not in ('current','configured_fallback'):raise ValueError('未知模型来源')
    metadata={'status':'planned','validation_kind':'real_model' if live else 'dry_run','planned':len(plan),'model_source':model_source,
        'repetitions':repetitions,'seed':seed,'schedule':plan,'contracts':contracts,'source_sha256':fingerprints,
        'python_packages':{k:importlib.metadata.version(k) for k in ('langgraph','deepagents','langchain-openai')},
        'git_head':subprocess.check_output(['git','rev-parse','HEAD'],cwd=SOURCE_ROOT,text=True).strip(),
        'controls':{'no_background':'移除自动候选/历史背景/工具结果再注入，保留TaskHandoff与必需消息',
            'no_handoff':'仅关闭TaskHandoff，其他背景与原生工具结果不变'},
        'limitations':['开发集且每题仅有限重复，不是总体显著性结论','故障历史为注入；本轮模型和工具是真实执行',
            '所有组冻结自动记忆学习/会话摘要；不代表开启这些后台模型后的产品全轮成本']}
    write(root/'manifest.json',metadata)
    if not live:return metadata
    rows=[];pairs={};metadata['status']='running'
    async with model_client_scope():
        model=load_model()
        if model_source=='configured_fallback':
            model=getattr(model,'fallback_model',None)
            if model is None:raise ValueError('项目未配置可用备用模型')
        metadata['model']={'name':model.model_name,'temperature':model.temperature,
            'fallback':getattr(getattr(model,'fallback_model',None),'model_name',None),
            'context_window':os.getenv('PET_CONTEXT_WINDOW_TOKENS'),'output_reserve':os.getenv('PET_CONTEXT_OUTPUT_RESERVE')}
        write(root/'manifest.json',metadata)
        with install_controls():
            for index,item in enumerate(plan):
                if source_hashes()!=fingerprints:
                    metadata['status']='source_changed';break
                print('EPISODE',index+1,len(plan),json.dumps(item,ensure_ascii=False),flush=True)
                key=(item['case_id'],item['repetition']);case=contracts[item['case_id']]
                pair=root/f"{item['case_id']}-r{item['repetition']}"
                if key not in pairs:pairs[key]=await prepare_seed(pair,case,signature)
                try:
                    progress={}
                    result,arm=await run_episode(item,pair,case,model,character,strategy,pairs[key],signature,progress,
                                                 isolate_child_handoff=item['family'] == 'handoff')
                except Exception as error:
                    accounting,usage=usage_from_budget(progress['budget']) if progress.get('budget') else ({},{'complete':False,'total_tokens':0})
                    result={'status':'failed','stop_reason':'harness_error','elapsed':time.monotonic()-progress['started'] if progress.get('started') else 0,
                        'score':{'hard_pass':False,'hard_failures':['harness_error:'+type(error).__name__]},
                        'usage':usage,'budget':accounting,'error':str(error)[:1000]}
                    arm=pair/item['variant'];write(arm/'result.json',result)
                judgment={'status':'not_required'}
                if case['id'] in IDS and 'turn_outcomes' in result:
                    # 评委在业务预算外单独记账；一律保留失败/未知，不挑最好的一次补分。
                    print('JUDGE',item['case_id'],item['variant'],flush=True)
                    judgment=await quality_with_ledger(model,result,case,arm)
                    write(arm/'judgment.json',judgment)
                passed=task_pass(result)
                suggested=bool(passed and judgment.get('model_quality_pass') and judgment.get('semantic_hard_pass')) if judgment.get('status')=='scored' else None
                row={**item,'path':str(arm.relative_to(root)),'passed':passed,'status':result['status'],
                    'elapsed':result['elapsed'],'usage':{k:v for k,v in result['usage'].items() if k!='details'},
                    'failures':result['score'].get('hard_failures',[]),'stop_reason':result.get('stop_reason'),
                    'model_suggested_pass':suggested,'judge_status':judgment['status'],
                    'judge_usage':{k:v for k,v in judgment.get('call_accounting',{}).items() if k in ('input_tokens','output_tokens','total_tokens','calls','missing_calls','complete')},
                    'judge_usage_complete':judgment.get('call_accounting',{}).get('complete'),
                    'judge_fallback_events':judgment.get('fallback_events',[]),
                    'intervention':result.get('intervention',{})}
                rows.append(row);write_summary(root,rows,metadata)
                print('RESULT',json.dumps(row,ensure_ascii=False),flush=True)
    if metadata['status']=='running':metadata['status']='completed' if len(rows)==len(plan) else 'incomplete'
    metadata['source_unchanged']=source_hashes()==fingerprints
    if not metadata['source_unchanged']:metadata['status']='source_changed'
    write(root/'manifest.json',metadata);write_summary(root,rows,metadata)
    return metadata


def main():
    from .paths import REPORTS_ROOT
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true');parser.add_argument('--repetitions',type=int,default=3)
    parser.add_argument('--seed',type=int,default=41);parser.add_argument('--root',type=Path)
    parser.add_argument('--case',action='append',choices=(*IDS,*SCENARIOS))
    parser.add_argument('--model-source',choices=('current','configured_fallback'),default='current')
    args=parser.parse_args()
    if not 1<=args.repetitions<=5:parser.error('重复次数须为1～5')
    root=args.root or REPORTS_ROOT/('latest-ablation-20261026-'+uuid4().hex[:8])
    print('REPORT_ROOT',root,flush=True)
    asyncio.run(run_batch(root,repetitions=args.repetitions,seed=args.seed,live=args.live,only=args.case,model_source=args.model_source))


if __name__=='__main__':main()
