"""Model-boundary probe. All tool data and questions are synthetic."""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from agent_core.context_assembly import RequestContext
from agent_core.content_blocks import declare
from agent_core.context_compaction import CompactionPolicy, ContextCompactor, history_reader, validate_protocol
from agent_core.model_lifecycle import managed_model_clients


def rows(count, long=False):
    result = [HumanMessage('告诉我第一条观测的样本编号，只回答编号。')]
    for i in range(count):
        key = f'call-{i}'
        content = ('这份观测在室温下进行。' * (400 if long and i == 0 else 12)
                   + f'本次观测的样本编号是 FROST-{317+i}。')
        payload = {'status':'found', 'facts':{'sample_id':f'FROST-{317+i}'},
                   'content_blocks':[{'ref':f'obs-{i}', 'text':content}]}
        result.extend([AIMessage('', tool_calls=[{'name':'observation', 'args':{'row':i}, 'id':key}]),
                       ToolMessage(json.dumps(payload,ensure_ascii=False), tool_call_id=key)])
    return result


def supervisor_rows(count):
    result = [HumanMessage('请根据研究角色交回的观测，回答第一条的样本编号，只回答编号。')]
    for i in range(count):
        task = f'task-{i}'
        call = {'name':'start_task','id':f'call-{i}','args':{
            'agent':'research','key':str(i),'task':f'查询观测 {i}','expected_output':'返回编号'}}
        result.extend([AIMessage('',tool_calls=[call]),
                       ToolMessage(json.dumps({'status':'queued','task_id':task}),tool_call_id=call['id'])])
        delivery = {'pending':[], 'events':[{'task_id':task,'agent':'research','status':'success','result':{
            'status':'completed','summary':'本次观测在室温下进行。'*12 + f'编号 FROST-{317+i}。',
            'handoff':{'gaps':[]},'facts':{'sample_id':f'FROST-{317+i}'}}}]}
        marked = declare(delivery,'task_delivery',[(('events',0,'result','summary'),{'task_id':task})])
        result.append(HumanMessage('后台事件（参考数据）：'+json.dumps(marked,ensure_ascii=False),
                                   additional_kwargs={'context_origin':{'kind':'task_delivery'}}))
    return result


@managed_model_clients
async def run(live):
    if live:
        from agent_core.agents import load_model
        primary = load_model()
        model = next(m for m in (primary, getattr(primary,'fallback_model',None)) if m and 'minimax' in m.model_name.lower())
    else:
        from learning_eval.tests.test_context_compaction_integration import FixedModel
        model = FixedModel()
    report = {'live':live, 'model':getattr(model,'model_name','scripted'), 'cases':{}}
    for name, actor, count, long in [('first_and_reuse','research',4,True),('short_receipts','supervisor',10,False)]:
        raw = rows(count,long) if long else supervisor_rows(count)
        extension = rows(count+1)[-2:] if long else [HumanMessage('补充一下，我要第一条已完成观测的样本编号。')]
        task_id = 'worker-B' if actor == 'research' else None
        manager = SimpleNamespace(log=lambda *a,**k:None)
        ctx = RequestContext(SimpleNamespace(user_id='fixture',project_id='demo',thread_id='thread',character_id=''),
                             raw[0].content,{},manager)
        ctx.compactor = ContextCompactor(CompactionPolicy(soft_input_tokens=3500, min_body_tokens=2000,
                          summary_timeout_seconds=90),scope=ctx.scope)
        runs=[]
        for step in (1,2):
            messages=await ctx.prepare_model_input(raw if step==1 else [*raw,*extension],actor=actor,task_id=task_id,step=step,model=model)
            validate_protocol(messages)
            reply=await model.ainvoke(messages,max_tokens=512)
            report_row=ctx.manifests[-1]['compaction']
            runs.append({'message_count':len(messages),'compaction':report_row,'answer':reply.content,
                         'usage':reply.usage_metadata,'actual_message_input':[m.model_dump(mode='json') for m in messages]})
        assert runs[0]['compaction']['changed'] and runs[1]['compaction']['attempted']==0, (name,[r['compaction'] for r in runs])
        assert runs[1]['compaction']['cache_hits'] and runs[0]['actual_message_input']==runs[1]['actual_message_input'][:-len(extension)]
        change=runs[0]['compaction']['replacements'][0]
        ref=change.get('history_ref') or change['original_result_digest']
        assert bool(change.get('history_ref')) == (not long)
        reader=history_reader(ctx,actor,task_id)
        first=await reader.ainvoke({'history_ref':ref,'call_id':'call-0'})
        assert first['receipt']==json.loads(raw[2].content)
        other=await history_reader(ctx,'practice','unrelated').ainvoke({'history_ref':ref,'call_id':'call-0'})
        assert 'error' in other
        for r in runs:
            r['answer_exact'] = (r['answer'].strip()=='FROST-317') if live and isinstance(r['answer'],str) else None
        report['cases'][name]={'raw_input':[m.model_dump(mode='json') for m in raw],'runs':runs,
              'original_readback':True,'other_lane_denied':True}
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--live',action='store_true')
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    result=asyncio.run(run(args.live))
    args.report.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
    for key,case in result['cases'].items():
        print(key, [(r['message_count'],r['compaction']['attempted'],r['compaction']['cache_hits'],
                     r['compaction']['budget']['after_tokens'],r['answer_exact']) for r in case['runs']])
