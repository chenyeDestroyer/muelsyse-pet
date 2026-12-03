"""计划内的纯数据变更；事务与写入回执仍由 PlanService/Repository 负责。"""
import copy
import json
from uuid import uuid4
from .plan_schema import PlanValidationError


def fail(code,message,field='action'):
    raise PlanValidationError(code,message,field)


def completed_ids(plan):
    if 'completed_stage_ids' in plan:return list(plan['completed_stage_ids'])
    count=len(plan['stages']) if plan['status']=='completed' else plan['current_stage'] if plan['status']=='active' else 0
    return [s.get('id',f'stage-{i}') for i,s in enumerate(plan['stages'][:count])]


def stage_index(plan,args,*,insertion=False):
    if args.get('stage_id'):
        found=[i for i,s in enumerate(plan['stages']) if s['id']==args['stage_id']]
        if not found:fail('stage_not_found','阶段编号不存在，请先读取计划。','stage_id')
        return found[0]
    index=args.get('stage_index')
    limit=len(plan['stages'])+int(insertion)
    if type(index) is not int or not 0<=index<limit:
        fail('stage_not_found','需指定真实 stage_id 或从0开始的 stage_index；新增末尾可用阶段数量。','stage_index')
    return index


def mutate_stage(plan,action,args,normalize):
    if plan['status'] not in ('draft','active','completed'):
        fail('plan_not_ready','尚未形成草案，不能操作阶段。')
    index=stage_index(plan,args,insertion=action=='insert_stage')
    plan['completed_stage_ids']=completed_ids(plan)
    if action=='jump':
        if plan['status']=='draft':fail('plan_not_active','草案确认前不能开始阶段；可先阅读预览。')
        plan.update(current_stage=index,status='active')
        plan.pop('current_focus',None)
        return
    patch=args.get('stage')
    if not isinstance(patch,dict) or not patch:fail('stage_required','需要提供阶段内容。','stage')
    allowed={'title','objective','activity','check','source_note_ids','day','source_sections'}
    if set(patch)-allowed:fail('stage_invalid','不能改写稳定编号；仅修改阶段标题、目标、活动、检查方法或资料来源。','stage')
    plan.setdefault('edit_history',[]).append({'revision':plan['revision'],'action':action,
        'index':index,'stages':copy.deepcopy(plan['stages'])})
    if action=='edit_stage':
        if plan['stages'][index]['id'] in plan['completed_stage_ids']:
            fail('stage_completed','已完成阶段保留历史，请新增复习阶段。','stage_id')
        plan['stages'][index]=normalize([{**plan['stages'][index],**patch}])[0]
    else:
        if len(plan['stages'])>=12:fail('too_many_stages','当前最多12个阶段。','stage')
        stage=normalize([{**patch,'id':'stage-'+uuid4().hex[:12]}])[0]
        plan['stages'].insert(index,stage)
        if plan['status']=='active' and index<=plan['current_stage']:plan['current_stage']+=1
        if plan['status']=='completed':plan.update(current_stage=index,status='active')
    plan.pop('current_focus',None)


def interview(plan,session,action,args,turn):
    if action=='ask':
        field=args.get('field','')
        if field not in ('goal','background','schedule','clarification'):
            fail('invalid_field','field选择goal/background/schedule/clarification。','field')
        question=args.get('question',''); options=args.get('options')
        if not isinstance(question,str) or not question.strip():
            fail('invalid_question','问题正文需要非空字符串。','question')
        if (not isinstance(options,list) or not 2<=len(options)<=4
            or any(not isinstance(o,str) or not o.strip() for o in options)
            or len(set(options))!=len(options)):
            fail('invalid_options','请提供2～4个不同的简短选项；自由填写由界面提供。','options')
        if plan.get('question'):fail('question_pending','当前问题尚未回答，不要覆盖；向用户显示现有选项。','question')
        plan['question']={'id':uuid4().hex[:16],'field':field,'text':question.strip(),'options':options}
        if turn:
            plan['question']['asked_message_id'] = turn.request_message_id or turn.message_id
        plan['interactive']=True
        session.update(intake_active=1,mode='study')
        return
    question=plan.get('question')
    if not question or args.get('question_id')!=question.get('id'):
        fail('stale_question','问题已更新或已回答，请刷新后回答当前问题。','question_id')
    if not turn:fail('answer_required','回答必须来自真实用户消息。','value')
    if question.get('asked_message_id') == (turn.request_message_id or turn.message_id):
        fail('question_pending', '问题刚在本轮提出。请向用户展示问题并等待下一条真实答复。', 'question_id')
    from .context import policy_text
    value=policy_text(turn)
    from study_plan_service import confirmation_only_turn
    if confirmation_only_turn(turn):
        fail('question_pending', '本轮原文只确认计划，未回答当前采集问题。请展示实际计划状态和待答问题，等待用户回复。', 'question_id')
    if value.startswith('/plan-answer '):
        payload=json.loads(value.partition(' ')[2]);value=payload.get('value')
        if payload.get('question_id')!=question['id']:fail('stale_question','问题已更新，请刷新。','question_id')
    if not isinstance(value,str) or not value.strip():
        fail('answer_required','回答需要非空字符串。','value')
    value=value.strip()
    plan.setdefault('dialogue',[]).append({'question_id':question['id'],'question':question['text'],
        'field':question['field'],'answer':value,'message_id':turn.message_id})
    if question['field']!='clarification':
        plan.setdefault('intake',{})[question['field']]=value
        plan.setdefault('verified_intake',{})[question['field']]=value
    plan.update(question=None,intake_verified=True)
    session['intake_active']=0
