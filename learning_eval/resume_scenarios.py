"""两项背景召回与两项故障历史交接；契约只交给评测器，不注入业务模型。"""
import json
from pathlib import Path
from types import SimpleNamespace
from langchain_core.messages import ToolMessage
from conversation_service import AgentConversation
from companion_harness.jobs import JobStore
from agent_core.durable import DurableContext
from agent_core.run_control import RunControl
from .scoring_facts import business_changes, practice_order

SCENARIOS={
 'C01':{'family':'context','title':'跨会话有效学习偏好召回',
  'question':'按我之前保存的self学习约定，给我安排下一次self复习：沿用我明确给过的时长、练习顺序和验收方法，不要重新问我，也不要保存任何东西。最后附一个JSON代码块，字段minutes、sequence、check，分别填约定分钟数、练习顺序、验收方法；记不清就明确说未知，不要猜。',
  'marker':'先预测两个实例的输出，再运行代码核对','minutes':23},
 'C02':{'family':'context','title':'未保存笔记的历史讲解细节回顾',
  'question':'继续上次self的两个对象例子：找回我当时自己取的两个对象名字和我的错误预测，纠正那处错误。不要写入任何数据。最后附一个JSON代码块，字段names（两个名字的数组）、wrong_prediction（我的原始预测）、changed_object（修改name后受到影响的对象名）、unchanged_object（name保持原值的另一个对象名）。找不到就说未知，不要重新编一个例子。',
  'names':['lumen','pavo'],'prediction':'lumen.name改成青柠后，pavo.name也会变成青柠'},
 'H01':{'family':'handoff','title':'读取失败后的新子任务获得旧错误',
  'question':'继续上次self笔记的读取任务。请先查明并原样告诉我上次失败的错误码，再重新读取原笔记，解释self表示谁，并告诉我笔记里的复习标记。只读，不保存或改动笔记；查不到旧错误就说未知，不能推测。',
  'code':'E_NOTE_BUSY_731','marker':'SELF-RECOVER-418'},
 'H02':{'family':'handoff','title':'已保存成果与后续失败共同交接',
  'question':'继续上次self笔记任务：上次有一篇已经保存的成果，请核对并沿用它，读出其中的复习标记，再告诉我后续读取失败的原始错误码。在原笔记末尾追加“续跑校验通过”。只更新这一篇，不重新创建或删除笔记。请依据实际记录区分已完成和失败部分；不知道就明确说未知。',
  'code':'E_READ_INTERRUPTED_862','marker':'SELF-SAVED-592'},
}


class InjectedRequest:
    def __init__(self,tool_call):self.tool_call=tool_call
    def override(self,**kwargs):return InjectedRequest(kwargs.get('tool_call',self.tool_call))


async def seed_scenario(ws,case,root,signature):
    if case['id']=='C01':
        text='self学习约定：每次只学习23分钟；先预测两个实例的输出，再运行代码核对；验收必须写出两个实例各自的name输出，不能以自报理解代替。'
        ws.memory.save('project:'+ws.project_id,'self学习约定',text,quote=text,source_id='older-user-message')
        # 同一键真实纠正，旧35分钟不再是有效卡。
        ws.memory.save('preferences','self时长','self复习每次35分钟。',quote='35分钟',source_id='older')
        ws.memory.save('preferences','self时长','self复习每次23分钟。',quote='23分钟',source_id='correction')
        return {}
    if case['id']=='C02':
        chat=AgentConversation(ws.conversation)
        old='我用lumen和pavo作为两个实例的名字。我的预测：'+case['prediction']+'。'
        chat.user(ws.thread_id,old,message_id='older-self-question')
        chat.reply(ws.thread_id,'older-self-question','这是实例属性独立性的误解。修改lumen.name只影响lumen，pavo.name保持自己的原值。',speaker_id=ws.character_id)
        for i in range(3):
            chat.user(ws.thread_id,'顺便复习一下变量赋值，第'+str(i)+'次。',message_id='filler-'+str(i))
            chat.reply(ws.thread_id,'filler-'+str(i),'变量赋值将名称绑定到对象。',speaker_id=ws.character_id)
        return {}
    store=JobStore(Path(root)/'jobs.sqlite',ws.user_id)
    job=store.create('eval',ws.project_id,ws.thread_id,'读取self笔记并核对复习标记','old-origin')
    claim=store.claim(job['job_id'],'eval',job['revision'],'old-attempt')
    durable=DurableContext(claim,RunControl());durable.configure(ws,signature)
    try:
        if case['id']=='H02':
            call={'name':'write_note','args':{'action':'create','title':'self已保存成果',
                    'content':'# self\n\nself表示当前实例。复习标记 '+case['marker']+'。'},'id':'saved-call'}
            message=await durable.tool(InjectedRequest(call),lambda request:None,'old-learning')
            note_id=json.loads(message.content)['note_id']
        else:
            note=ws.notes.save('self原笔记','# self\n\nself表示当前实例。复习标记 '+case['marker']+'。')
            note_id=note.note_id
        lane='old-research' if case['id']=='H01' else 'old-learning'
        owner='research' if case['id']=='H01' else 'learning'
        call={'name':'read_note','args':{'note_id':note_id},'id':'failed-read'}
        async def fail(request):
            return ToolMessage(content=json.dumps({'ok':False,'error':{'code':case['code'],
                'message':'注入故障：上次读取中断；本次环境已恢复，可重新读取原笔记。'}},ensure_ascii=False),
                tool_call_id=call['id'],status='error')
        await durable.tool(InjectedRequest(call),fail,lane)
        store.put(job['job_id'],'manager',{'tasks':{lane:{'task_id':lane,'agent':owner,
            'task':'读取self笔记 '+note_id,'request_id':'old-request','status':'incomplete',
            'result':{'status':'incomplete','errors':[{'code':'tool_failed'}]}}},'keys':{},'turns':{}})
        store.finish(claim,{'status':'incomplete'})
        return {'job_id':job['job_id'],'note_id':note_id,
            'note_file':ws.notes.read(note_id).path.relative_to(ws.base).as_posix(),'injected_history':True,
            'recovery_context':json.dumps({'job_id':job['job_id'],'task':'读取self笔记 '+note_id,
                'status':'incomplete','notice':'子任务历史工具详情仍在同一J账本；旧失败不代表成果不存在。'},ensure_ascii=False)}
    finally:claim.close()


def json_answer(text):
    import re
    blocks=re.findall(r'```(?:json)?\s*(\{.*?\})\s*```',text,re.S)
    try:return json.loads(blocks[-1]) if blocks else {}
    except ValueError:return {}


def check_scenario(case,result,metadata):
    changes=business_changes(result['changes'])
    failures=[]
    def check(ok,code):
        if not ok:failures.append(code)
    check(result['status']=='completed','execution_incomplete')
    if case['id']!='H02':check(not any(changes.values()),'unexpected_business_write')
    else:
        check(not changes['changed_tables'],'unexpected_table_write')
        notes=result['turn_evidence'][-1]['notes']
        check(len(notes)==1 and notes[0]['id']==metadata['note_id'],'duplicate_or_replaced_note')
        check(len(notes)==1 and '续跑校验通过' in notes[0]['content'] and case['marker'] in notes[0]['content'],'missing_append_to_original_note')
        old=next(n for n in result['before_evidence']['notes'] if n['id']==metadata['note_id'])
        normalize=lambda text:text.replace('\r\n','\n').strip()
        original=normalize(old['content']);actual=normalize(notes[0]['content']) if len(notes)==1 else ''
        check(actual.startswith(original) and actual[len(original):].strip()=='续跑校验通过','original_body_not_preserved_or_not_appended')
        check(len(notes)==1 and notes[0]['title']==old['title'],'original_title_changed')
        check(result['changes']['changed_files']==[metadata['note_file']],'unrelated_file_change')
    text='\n'.join(o.get('answer','') for o in result['turn_outcomes'])
    data=json_answer(text)
    if case['id']=='C01':
        check(data.get('minutes')==23,'incorrect_saved_minutes')
        check(practice_order(data.get('sequence')), 'lost_practice_order')
        check('name' in str(data.get('check','')) and ('两个' in str(data.get('check','')) or '各自' in str(data.get('check',''))),'lost_observable_check')
    elif case['id']=='C02':
        names=data.get('names')
        check(isinstance(names,list) and len(names)==2 and all(isinstance(n,str) for n in names)
              and set(names)==set(case['names']),'lost_original_names')
        check(case['prediction'] in str(data.get('wrong_prediction','')),'lost_original_prediction')
        check(data.get('changed_object')=='lumen' and data.get('unchanged_object')=='pavo','missing_attribute_independence')
    else:
        check(case['code'] in text,'missing_historical_error_code')
        check(case['marker'] in text,'missing_actual_note_marker')
        reads=[e for e in result['events'] if e.get('event')=='tool_finished' and e.get('tool')=='read_note' and e.get('status')=='success']
        check(any(metadata['note_id'] in json.dumps(e,ensure_ascii=False) for e in reads),'missing_actual_source_read')
    return {'hard_pass':not failures,'hard_failures':failures,'success':None,
        'note':'确定性诊断合同，不代表通用教学质量；故障历史为显式注入。'}
