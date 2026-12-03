"""验证真实按钮协议，不接受模型参数声明自己已得到用户点击。"""
import json


def trusted_action(action,turn,plan):
    if not turn or not plan:return False
    command,_,data=turn.original_text.partition(' ')
    try:p=json.loads(data)
    except (ValueError,TypeError):return False
    if not isinstance(p,dict) or p.get('plan_id')!=plan['plan_id'] or type(p.get('revision')) is not int or p['revision']!=plan['revision']:return False
    if command=='/plan-edit':return action=='edit_stage'
    if command=='/plan-answer':return action=='answer' and p.get('question_id')==(plan.get('question') or {}).get('id')
    return (command=='/plan-action' and {'next':'advance','confirm':'confirm','jump':'jump'}.get(p.get('operation'))==action
            and type(p.get('stage_index')) is int and p['stage_index']==plan['current_stage'])
