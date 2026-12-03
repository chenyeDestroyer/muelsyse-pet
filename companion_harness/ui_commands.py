"""保留原路线面板的按钮协议；显式按钮是有版本的业务操作，无需让模型猜参数。"""
import copy
import json
from study_plan_service import Stage, render


def apply_ui_command(workspace, text, message_id):
    """输入真实用户按钮原文和消息ID；返回机器回执或None。普通自然语言仍走主Agent。"""
    command, _, argument = text.partition(' ')
    modes = {'/mode-chat':'chat','陪伴模式':'chat','切换到陪伴模式':'chat',
             '/mode-study':'study','学习模式':'study','切换到学习模式':'study'}
    if command not in ('/plan-action','/plan-edit','/plan-answer') and text.strip() not in modes:
        return None
    event_id = 'harness-ui:' + message_id
    with workspace.lock:
        cached = workspace.plans.cached(workspace.thread_id,event_id)
        if cached:
            return cached
        mapping={'/plan-edit':'edit_stage','/plan-answer':'answer'}
        try:
            hint=json.loads(argument)
            action=mapping.get(command) or {'next':'advance','confirm':'confirm'}.get(hint.get('operation'))
        except (ValueError,AttributeError):action=None
        if action:
            key=(f'lab-plan:{action}:key:ui-{message_id}' if action=='edit_stage' else f'lab-plan:{action}:message:{message_id}')
            receipt=workspace.plans.cached(workspace.thread_id,key)
            if receipt:
                return {**receipt,'continue_model':action=='answer',
                        'answer':'回答已保存，继续完善计划。' if action=='answer' else render(workspace.plan_service.snapshot(workspace.thread_id)['plan'])}
        before = workspace.plan_service.snapshot(workspace.thread_id)
        session, plan = copy.deepcopy(before['session']),copy.deepcopy(before['plan'])
        if text.strip() in modes:
            session['mode'] = modes[text.strip()]
            result = {'saved':True,'answer':'已切换到'+('陪伴' if session['mode']=='chat' else '学习')+'模式，学习路线与进度保留。'}
            return workspace.plans.commit(workspace.thread_id,event_id,before,session,plan,result,False)
        try:
            payload = json.loads(argument)
        except ValueError:
            raise ValueError('路线按钮数据无效，请刷新后重试') from None
        if not isinstance(payload,dict) or not plan or payload.get('plan_id')!=plan['plan_id'] or type(payload.get('revision')) is not int or payload['revision']!=plan['revision']:
            raise ValueError('计划已经更新，请刷新路线后重试')
        from agent_core.context import TurnContext
        turn=TurnContext(workspace.plans.user_id,workspace.thread_id,message_id,text,
                         workspace.plan_service.context(workspace.thread_id))
        args=dict(plan_id=plan['plan_id'],expected_revision=payload['revision'],operation_key='ui-'+message_id)
        if command == '/plan-answer':
            args['question_id']=payload.get('question_id','')
            result=workspace.plan_service.operate('answer',turn,**args)
            return {**result,'continue_model':True,'answer':'回答已保存，继续完善计划。'}
        if command == '/plan-edit':
            args.update(stage_index=payload.get('index'),stage=Stage.model_validate(payload.get('stage')).model_dump())
            action='edit_stage'
        else:
            operation=payload.get('operation')
            if operation not in ('confirm','start','next') or type(payload.get('stage_index')) is not int or payload['stage_index']!=plan['current_stage']:
                raise ValueError('当前阶段或操作已变化，请刷新路线后重试')
            if operation=='start':
                if plan['status']!='active':raise ValueError('请先确认学习计划')
                return None
            action={'confirm':'confirm','next':'advance'}[operation]
        result=workspace.plan_service.operate(action,turn,**args)
        return {**result,'answer':render(workspace.plan_service.snapshot(workspace.thread_id)['plan'])}
