"""新用户消息接续旧任务时，去掉可证明重复的程序快照；完整检查点仍保留。"""
from copy import deepcopy
import json

from langchain_core.messages import AIMessage,HumanMessage

LEGACY_RECOVERY_PREFIXES=(
    '程序核对的恢复记录（参考数据；中断不等于未执行）：\n',
    '程序读取的暂停任务资料（仅供回答，不启动旧任务）：\n',
)


def is_program_snapshot(message):
    """只识别已标注快照及可解析的旧程序包；用户原话和不完整疑似文本保留。"""
    if not isinstance(message,HumanMessage) or message.additional_kwargs.get('context_history'):
        return False
    origin=message.additional_kwargs.get('context_origin',{})
    if origin.get('kind') in ('current_user','current_user_update'):
        return False
    if origin.get('kind') in ('business_state','recovery_record'):
        return True
    for prefix in LEGACY_RECOVERY_PREFIXES:
        if not str(message.content).startswith(prefix):continue
        try:
            record=json.loads(str(message.content)[len(prefix):])
        except (ValueError,TypeError):
            return False
        records=record if isinstance(record,list) else [record]
        return bool(records) and all(isinstance(r,dict) and
            {'job_id','original_user_text','supervisor'}<=r.keys() for r in records)
    return False


def execution_recovery_record(record,restored_messages):
    """多Agent已恢复原消息后，删除包内同一消息的预览和已交付片段副本。"""
    result=deepcopy(record)
    supervisor=result.get('supervisor',{})
    def already_restored(row):
        expected={(c.get('id'),c.get('name')) for c in row.get('tool_calls',[])}
        return any(row.get('role')==message.type and str(row.get('content','')) in str(message.content)
            and expected<={(c.get('id'),c.get('name')) for c in getattr(message,'tool_calls',[])}
            for message in restored_messages)
    if isinstance(supervisor,dict) and 'messages' in supervisor:
        remaining=[row for row in supervisor['messages'] if not already_restored(row)]
        if remaining:
            supervisor['messages']=remaining
        else:
            supervisor.pop('messages')
            supervisor['messages_source']='restored_supervisor_history'
    partial=result.get('partial_answer','')
    answers=[str(message.content) for message in restored_messages if isinstance(message,AIMessage)]
    if partial and any(separator.join(answers).endswith(partial) for separator in ('','\n','\n\n')):
        result.pop('partial_answer')
        result['partial_answer_source']='restored_supervisor_history'
    # 同一只读工具的成功正文可能重复保存；保留各次调用身份和状态，仅引用首份相同正文。
    # 写入、错误和未知结果不走此规则，完整检查点也不修改。
    read_bodies={}
    for row in result.get('tools',[]):
        message=row.get('result')
        data=message.get('data') if isinstance(message,dict) and message.get('type')=='tool' else None
        if (row.get('is_write') is not False or row.get('status')!='done' or not row.get('record')
                or not row.get('name') or not isinstance(data,dict) or data.get('status')!='success'):
            continue
        content=data.get('content')
        if not isinstance(content,str) or len(content)<256:
            continue
        identity=(row['name'],content)
        if identity not in read_bodies:
            read_bodies[identity]=row['record']
            continue
        data['content']='正文与同一恢复包 result_content_source 所指记录完全相同，请读取该记录正文。'
        row['result_content_source']={'record':read_bodies[identity],'path':'result.data.content',
                                      'same_content':True}
    return result


def recovery_message(content,job_id):
    return HumanMessage(content=content,additional_kwargs={'context_origin':{
        'kind':'recovery_record','source_id':job_id,'representation':'recovery_snapshot'}})
