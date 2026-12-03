"""公开正文分段与阶段回执；不读取 reasoning/tool 参数作为正文。"""
from langchain_core.messages import message_chunk_to_message
import re



def text_content(content):
    if isinstance(content, str):
        return content
    return ''.join(item.get('text', '') for item in content or []
                   if isinstance(item, dict) and item.get('type') in ('text', 'output_text'))


def deliver_original_question(manager, question):
    """用户明确回顾原题且本轮只确认一个真实档案时，补齐已读原题。"""
    if getattr(manager, 'defer_practice_answers', False):
        return False
    subject = r'(?:原题|(?:上次|以前|之前|过去|原来)(?:做过|做的|的)?(?:的)?(?:题目|题|练习))'
    requested = (re.search(subject, question) and
                 re.search(r'回顾|回看|找回|查看|展示|完整|原文|全文|原样|贴出|发给|复述', question))
    withheld = re.search(r'不(?:要|必|用|需要).{0,12}(?:原题|题目|全文|原文|展示|复述)|(?:只需|只要|仅|只).{0,5}(?:概述|摘要|简述|总结)', question)
    if not requested or withheld:
        return False
    workspace = getattr(manager, 'workspace', None)
    if workspace is None:
        return False
    identifiers = set()
    for task in manager.tasks.values():
        if task.get('request_id') != manager.request_id or task.get('status') != 'success':
            continue
        result = task.get('result') or {}
        checks = result.get('source_checks') or {}
        for observation in (checks.get('practice_records') or {}).get('observations', []):
            if (observation.get('action') == 'list' and observation.get('query_status') == 'found'
                    and (observation.get('query') or {}).get('record_type', 'archives') == 'archives'
                    and (observation.get('count') or 0) > 1):
                return False  # 多个实际候选时交由模型和用户确认。
        for operation in result.get('successful_operations', []):
            request = operation.get('request') or {}
            args = request.get('arguments') or {}
            if (request.get('tool') == 'practice_records' and args.get('action') == 'read'
                    and args.get('record_type', 'archives') == 'archives' and args.get('archive_id')
                    and operation.get('query_status') == 'found'):
                identifiers.add(args['archive_id'])
    if len(identifiers) != 1:
        return False
    identifier = next(iter(identifiers))
    try:
        record = workspace.workflow.read(identifier)
    except (ValueError, KeyError, OSError):
        return False
    body = record.get('question', '')
    if not isinstance(body, str) or not body.strip() or body in '\n\n'.join(manager.public_parts):
        return False
    text = '\n\n**原题原文**\n\n' + body
    if manager.on_event and not getattr(manager, 'expression_prompt', None):
        manager.on_event({'event':'response_delta', 'text':text, 'stage_id':'original-practice'})
    if manager.public_parts:
        manager.public_parts[-1] += text
    else:
        manager.public_parts.append(text.strip())
    manager.log('practice_original_delivered', archive_id=identifier)
    return True


def deliver_created_question(manager, question):
    """用户要求出题时，仅按本轮真实保存回执补齐题干，不展示参考答案。"""
    if getattr(manager, 'defer_practice_answers', False) or not re.search(r'(?:出|生成|创建|给).{0,12}(?:题|练习)', question):
        return False
    if re.search(r'不(?:要|必|用|需要).{0,8}(?:展示|显示|给出|输出).{0,5}(?:题|内容|正文)', question):
        return False
    found = {}
    for task in manager.tasks.values():
        if task.get('request_id') != manager.request_id or task.get('status') != 'success':
            continue
        for receipt in (task.get('result') or {}).get('receipts', []):
            if receipt.get('saved') is True and receipt.get('archive_id') and isinstance(receipt.get('question'),str):
                found[receipt['archive_id']] = receipt['question']
    if len(found) != 1:
        return False
    identifier, body = next(iter(found.items()))
    if not body.strip() or body in '\n\n'.join(manager.public_parts):
        return False
    text = '\n\n**已保存练习的题目原文**\n\n' + body
    if manager.on_event and not getattr(manager, 'expression_prompt', None):
        manager.on_event({'event':'response_delta','text':text,'stage_id':'created-practice'})
    if manager.public_parts:
        manager.public_parts[-1] += text
    else:
        manager.public_parts.append(text.strip())
    manager.log('practice_created_question_delivered',archive_id=identifier)
    return True


async def stream_supervisor(bound, messages, manager, step):
    stage_id = f'supervisor-{step}'
    manager.current_stage = stage_id
    manager.current_text = ''
    manager.public_parts = getattr(manager, 'public_parts', [])
    separate_final = bool(getattr(manager, 'expression_prompt', None))
    def send(text):
        if not text:
            return
        publish = manager.on_event if not separate_final and not getattr(manager, 'defer_practice_answers', False) else None
        if not manager.current_text and manager.public_parts and publish:
            manager.on_event({'event': 'response_delta', 'text': '\n\n', 'stage_id': stage_id})
        manager.current_text += text
        if publish:
            manager.on_event({'event': 'response_delta', 'text': text, 'stage_id': stage_id})
    manager.log('response_stage', stage_id=stage_id,
                title='主管执行中' if separate_final else '正在回复', status='streaming')
    from .skill_metrics import model_skill_metadata
    call_config = {'tags': ['usage:supervisor'],
                   'metadata': model_skill_metadata(manager, phase='supervisor')}
    try:
        if hasattr(bound, 'astream'):
            combined = None
            async for chunk in bound.astream(messages, config=call_config):
                combined = chunk if combined is None else combined + chunk
                send(text_content(chunk.content))
            if combined is None:
                raise ValueError('主模型返回空流')
            response = message_chunk_to_message(combined)
        else:  # 仅用于旧教学假模型；实际 ChatOpenAI 有 astream。
            try:
                response = await bound.ainvoke(messages, config=call_config)
            except TypeError:
                response = await bound.ainvoke(messages)
            send(text_content(response.content))
    except BaseException:
        if manager.current_text and not separate_final:
            manager.public_parts.append(manager.current_text)
        manager.log('response_stage', stage_id=stage_id, title='回复中断', status='interrupted')
        raise
    if manager.current_text and (not separate_final or response.tool_calls):
        if (separate_final and manager.on_event and not manager.defer_practice_answers
                and not getattr(manager, 'buffer_restored_reply', False)):
            prefix = '\n\n' if manager.public_parts else ''
            manager.on_event({'event':'response_delta', 'text':prefix + manager.current_text, 'stage_id':stage_id})
        manager.public_parts.append(manager.current_text)
    title = '中间对白' if response.tool_calls else ('执行草稿' if separate_final else '回答正文')
    manager.log('response_stage', stage_id=stage_id, title=title, status='generated')
    return response



def delivered_result(manager, result):
    parts = list(getattr(manager, 'public_parts', []))
    final = str(result.get('answer', ''))
    if parts and final and final != parts[-1]:
        parts.append(final)
    return {**result, 'final_answer': final, 'answer': '\n\n'.join(parts) if parts else final}
