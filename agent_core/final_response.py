"""Assemble the tool-free final response from the execution context."""
import json

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from character_profile import _runtime_persona
from .delivery import text_content
from .usage import usage_callbacks_for


def expression_prompt(character):
    persona = _runtime_persona(character.get('persona', character.get('style', '')))
    return '你是最终回复节点。结合以下材料，根据最后一条用户消息直接给出用户要求的答复。\n' + character.get('name', '学习伙伴') + '\n' + persona


def final_messages(manager, question, result):
    history, events, memories = [], [], []
    for msg in getattr(manager.context, 'expression_history', []):
        origin = msg.additional_kwargs.get('context_origin', {}).get('kind')
        if origin == 'assembled_background':
            for item in json.loads(msg.content.split('\n', 1)[1]):
                kind = item['kind']
                if kind.startswith('history_') or kind in ('session_summary', 'summary'):
                    history.append(item)
                elif kind in ('memory','preference','relationship','session_memory','memory_profile','memory_scene'):
                    memories.append(item)
        elif not isinstance(msg, SystemMessage) and origin not in ('current_user','current_user_update','business_state'):
            events.append(msg)
        elif isinstance(msg, SystemMessage) and msg is not manager.context.expression_history[0]:
            events.append(msg)
    messages = [SystemMessage(content=manager.expression_prompt)]
    if history:
        messages.append(HumanMessage(content=json.dumps({'历史事件与摘要':history}, ensure_ascii=False)))
    messages.extend(events)
    messages.append(AIMessage(content=result['final_answer']))
    if memories:
        messages.append(HumanMessage(content=json.dumps({'相关记忆':memories}, ensure_ascii=False)))
    messages.append(HumanMessage(content=question))
    return messages


async def render_final(model, manager, question, result):
    if result['status'] != 'completed' or result['stop_reason'] not in ('answered', 'completed'):
        return result
    messages = manager.context.assemble(final_messages(manager, question, result), actor='final_response',
                                        step=1, include_background=False)
    manager.log('response_stage', stage_id='final_response', title='整理最终回复', status='running')
    config = {'tags':['usage:final_response','nostream'], 'metadata':{'phase':'final_response'},
              'callbacks':usage_callbacks_for(model), 'run_name':'final_response'}
    reply = await model.ainvoke(messages, config=config)
    rendered = text_content(reply.content)
    manager.log('response_stage', stage_id='final_response', title='最终回复已生成', status='generated')
    return {**result, 'final_answer':rendered, 'answer':result['answer'].removesuffix(result['final_answer']) + rendered}
