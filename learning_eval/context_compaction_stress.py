"""离线压缩极限测试：固定摘要、拒绝外部网络、仅生成测试材料。"""
import argparse
import asyncio
from contextlib import contextmanager
import ipaddress
import json
from pathlib import Path
import random
import socket
import time
import tracemalloc
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage,HumanMessage,SystemMessage,ToolMessage,messages_to_dict
from agent_core.budget import estimate_input_tokens,local_token_count
from agent_core.context_assembly import RequestContext,ContextCapacityError,digest,input_digest
from agent_core.context_compaction import ContextCompactor,CompactionPolicy,validate_protocol,ContextProtocolError


@contextmanager
def offline_network_guard():
    """Windows asyncio需要本机回环socket；外部IPv4/IPv6及DNS一律拒绝。"""
    attempts=[];connect=socket.socket.connect;connect_ex=socket.socket.connect_ex;lookup=socket.getaddrinfo
    def allowed(address):
        if not isinstance(address,tuple):return True  # Unix本地socket。
        host=address[0]
        if host=='localhost':return True
        try:return ipaddress.ip_address(host.split('%')[0]).is_loopback
        except ValueError:return False
    def guard(method):
        def call(sock,address,*args,**kwargs):
            if not allowed(address):attempts.append(str(address));raise AssertionError('offline_test_network_forbidden')
            return method(sock,address,*args,**kwargs)
        return call
    def resolve(host,*args,**kwargs):
        if host is not None and not allowed((host,0)):
            attempts.append(str(host));raise AssertionError('offline_test_dns_forbidden')
        return lookup(host,*args,**kwargs)
    with patch.object(socket.socket,'connect',guard(connect)),patch.object(socket.socket,'connect_ex',guard(connect_ex)),\
            patch.object(socket,'getaddrinfo',resolve):
        yield attempts


def pair(number,body):
    identifier='read-'+str(number)
    call={'name':'read_note','id':identifier,'args':{'note_id':'fixture-'+str(number)}}
    payload={'id':'fixture-'+str(number),'version':'v1','source':'notes','query_status':'found',
             'scope':'指定笔记','count':1,'available':True,'content':body,'truncated':False}
    from agent_core.content_blocks import declare
    payload = declare(payload, 'read_note', [(('content',), {'note_id':payload['id'], 'version':payload['version']})], identity=('id','version'))
    return [AIMessage(content='',tool_calls=[call]),ToolMessage(content=json.dumps(payload,ensure_ascii=False),
        tool_call_id=identifier)]


def context(window=1000000):
    workspace=SimpleNamespace(user_id='offline-user',project_id='offline-project',thread_id='offline-thread',character_id='fixture')
    manager=SimpleNamespace(log=lambda *args,**kwargs:None)
    from agent_core.context_assembly import ContextAssembler
    context = RequestContext(workspace,'比较这些资料的概念并总结',{},manager)
    context.assembler = ContextAssembler(context.scope,context.assembler.query,window_tokens=window,output_reserve=20000)
    return context


async def run(output,network_attempts=None):
    cases=[];summary_calls=0
    async def summary(body,**kwargs):
        nonlocal summary_calls
        summary_calls+=1
        return '固定测试摘要：实例属性归各对象保存；仅用于验证结构、预算和缓存，不评价语义保真度。'
    async def measure(name,function):
        started=time.perf_counter();tracemalloc.start()
        try:
            detail=await function()
            peak=tracemalloc.get_traced_memory()[1]
            cases.append({'case':name,'passed':True,'elapsed_seconds':round(time.perf_counter()-started,4),
                          'peak_python_mib':round(peak/1024/1024,2),**detail})
            print(json.dumps(cases[-1],ensure_ascii=False),flush=True)
        finally:tracemalloc.stop()

    async def million():
        unit='实例属性 self.x 归当前对象保存，不能据此判定用户已掌握。\n'
        body=unit*(46000//local_token_count(unit)+1)
        rows=[SystemMessage(content='规则保留'),HumanMessage(content='比较这些资料的概念并总结')]
        for n in range(20):rows.extend(pair(n,body+str(n)))
        rows.extend(pair(20,'最近资料'));rows.extend(pair(21,'最新资料'))
        raw_digest=digest(messages_to_dict(rows));before=estimate_input_tokens(rows,{'tools':[]});ctx=context()
        for n in range(20):ctx.tool_result(rows[2+n*2].tool_calls[0],json.loads(rows[3+n*2].content),'success','A')
        # 对照：不启用压缩时确实超过现有输入预算。
        try:ctx.assemble(rows,actor='research',step=1,task_id='A')
        except ContextCapacityError:pass
        else:raise AssertionError('baseline_should_overflow')
        prepared=await ctx.prepare_model_input(rows,actor='research',step=1,task_id='A',summarize=summary)
        manifest=ctx.manifests[-1]
        assert before>=1000000,(before,'fixture_not_million_tokens')
        assert manifest['estimated_input_tokens']<=manifest['input_budget']
        assert digest(messages_to_dict(rows))==raw_digest
        assert len(prepared)==len(rows)  # 原文不重新进入背景包。
        assert manifest['input_digest']==input_digest(prepared)
        validate_protocol(prepared)
        return {'before_estimated_tokens':before,'after_estimated_tokens':manifest['estimated_input_tokens'],
            'input_budget':manifest['input_budget'],'message_count':len(rows),
            'new_summaries':manifest['compaction']['attempted'],'original_digest_unchanged':True}

    async def thousand():
        rng=random.Random(1401);rows=[HumanMessage(content='总结资料')];count=0
        for group in range(1000):
            pairs=[pair(str(group)+'-'+str(n),'短正文 self 说明') for n in range(rng.randint(1,4))]
            rows.append(AIMessage(content='',tool_calls=[p[0].tool_calls[0] for p in pairs]))
            results=[p[1] for p in pairs];rng.shuffle(results);rows.extend(results);count+=len(results)
        raw=digest(messages_to_dict(rows));ctx=context();prepared=await ctx.prepare_model_input(rows,
            actor='research',step=1,summarize=summary)
        validate_protocol(prepared);assert digest(messages_to_dict(rows))==raw
        return {'closed_batches':1000,'tool_calls':count,'message_count':len(rows),
            'new_summaries':ctx.manifests[-1]['compaction']['attempted'],'original_digest_unchanged':True}

    async def only_short_receipts():
        from learning_eval.receipt_compaction_probe import rows
        items = rows(256)
        ctx = context(None)
        before_hash = digest(messages_to_dict(items))
        view = await ctx.prepare_model_input(items,actor='research',task_id='B',step=1,summarize=summary)
        result = ctx.manifests[-1]['compaction']
        assert result['budget']['eligible_fields'] == 0
        assert result['replacements'] and all(r.get('kind')=='event_history' for r in result['replacements'])
        assert result['budget']['after_tokens'] < result['budget']['before_tokens']
        assert view[-4:] == items[-4:] and digest(messages_to_dict(items)) == before_hash
        validate_protocol(view)
        return {'closed_batches':256, 'trigger_tokens':result['budget']['trigger_tokens'],
                'before_estimated_tokens':result['budget']['before_tokens'],
                'after_estimated_tokens':result['budget']['after_tokens'],'before_messages':len(items),
                'after_messages':len(view),'merged_batches':sum(r['groups'] for r in result['replacements']),
                'body_summaries':0,'event_summaries':len(result['replacements'])}

    async def fuzz():
        rng=random.Random(2401);valid=invalid=0
        for iteration in range(2000):
            rows=[]
            for group in range(rng.randint(1,10)):
                pairs=[pair(str(group)+'-'+str(n),'正文') for n in range(rng.randint(1,4))]
                rows.append(AIMessage(content='',tool_calls=[p[0].tool_calls[0] for p in pairs]))
                results=[p[1] for p in pairs];rng.shuffle(results);rows.extend(results)
            validate_protocol(rows);valid+=1
            # 每个合法历史都再制造一个无法闭合的损坏版本。
            rows[-1].tool_call_id='missing-'+str(iteration)
            try:validate_protocol(rows)
            except ContextProtocolError:invalid+=1
            else:raise AssertionError('broken_protocol_accepted')
        return {'valid_histories':valid,'invalid_histories_rejected':invalid,'seed':2401}

    async def cache_loop():
        rows=[HumanMessage(content='总结概念'),*pair(1,'self实例属性说明。\n'*2500),*pair(2,'短'),*pair(3,'短')]
        ctx=context(40000);started=summary_calls;raw=digest(messages_to_dict(rows));hits=0
        for step in range(200):
            prepared=await ctx.prepare_model_input(rows,actor='research',step=step,task_id='A',summarize=summary)
            validate_protocol(prepared);hits+=ctx.manifests[-1]['compaction']['cache_hits']
            rows.append(AIMessage(content='继续'+str(step)))
        assert summary_calls-started==1,summary_calls-started
        assert digest(messages_to_dict(rows[:7]))==raw
        return {'iterations':200,'new_summaries':summary_calls-started,'cache_hits':hits,'original_prefix_unchanged':True}

    async def safe_overflow():
        rows=[SystemMessage(content='必须保留的规则'),HumanMessage(content='逐字核对用户作答。\n'*100000)]
        raw=digest(messages_to_dict(rows));ctx=context(30000);started=summary_calls
        try:await ctx.prepare_model_input(rows,actor='practice',step=1,summarize=summary)
        except ContextCapacityError as error:
            assert summary_calls==started;assert digest(messages_to_dict(rows))==raw
            return {'expected_stop':'context_capacity','input_budget':error.details['input_budget'],
                'estimated_input_tokens':error.details['estimated_input_tokens'],'new_summaries':0,'original_unchanged':True}
        raise AssertionError('protected_overflow_not_stopped')

    async def overhead():
        rows=[SystemMessage(content='规则'),HumanMessage(content='比较资料'),*pair(1,'简短资料。\n'*40)]
        ctx=context();iterations=100;start=time.perf_counter()
        for n in range(iterations):ctx.assemble(rows,actor='research',step=n)
        baseline=time.perf_counter()-start;start=time.perf_counter()
        for n in range(iterations):await ctx.prepare_model_input(rows,actor='research',step=n,summarize=summary)
        after=time.perf_counter()-start
        return {'iterations':iterations,'assemble_ms_per_call':round(baseline*1000/iterations,3),
            'prepare_ms_per_call':round(after*1000/iterations,3),'new_summaries':0,
            'note':'固定本机微基准，含日志清单生成；不是服务响应时间保证'}

    # 先预热本地分词，再计时；缺词表会保守降级，不允许下载。
    local_token_count('预热')
    for name,function in (('million-token-before-after',million),('1000-parallel-batches',thousand),
                          ('default-threshold-only-short-receipts',only_short_receipts),('4000-protocol-fuzz',fuzz),('200-step-cache',cache_loop),
                          ('protected-overflow',safe_overflow),('fast-path-overhead',overhead)):
        await measure(name,function)
    if network_attempts:raise AssertionError('外网请求尝试次数不为零')
    report={'mode':'offline-fixed-summary-no-provider','real_model_calls':0,'summary_function_calls':summary_calls,
            'external_network_attempts':len(network_attempts or []),'estimator':'cl100k_base+15%+128; not provider tokens','cases':cases}
    destination=Path(output);destination.parent.mkdir(parents=True,exist_ok=True)
    destination.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',default='learning_eval/reports/context-compaction-stress.json')
    args=parser.parse_args()
    with offline_network_guard() as attempts:
        asyncio.run(run(args.output,attempts))
        if attempts:raise AssertionError('外网请求尝试次数不为零')
