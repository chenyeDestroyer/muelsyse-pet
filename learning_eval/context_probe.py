"""隔离的长期学习上下文对比；生产run_turn，脚本模型记录真实输入。"""
import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from pydantic import Field
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage, messages_to_dict
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool

from companion_harness.workspace import ProjectWorkspace
from companion_harness.request_pipeline import run_turn
from agent_core.context import TurnContext
from agent_core.budget import local_token_count


CASES = ('old-preference', 'two-attempts', 'large-background', 'duplicate-projection')


class ProbeModel(BaseChatModel):
    calls: list[Any] = Field(default_factory=list)
    archive_id: str = ''
    scenario: str = ''

    @property
    def _llm_type(self):
        return 'context-injection-probe'

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools])

    def _generate(self, *args, **kwargs):
        raise AssertionError('async only')

    async def _agenerate(self, messages, **kwargs):
        tools = {t['function']['name'] for t in kwargs.get('tools', [])}
        role = (('summary' if str(messages[0].content).startswith('请仅生成对话增量摘要') else 'auxiliary') if not tools else 'supervisor' if 'start_task' in tools else
                'practice' if 'practice_records' in tools and 'learning_records' not in tools else 'learning')
        self.calls.append({'role': role, 'messages': messages_to_dict(messages),
                           'text': '\n'.join(str(m.content) for m in messages)})
        returned = [m for m in messages if isinstance(m, ToolMessage)]
        if role == 'supervisor':
            if not any(m.tool_calls for m in messages if isinstance(m, AIMessage)):
                agent = 'practice' if self.scenario == 'two-attempts' else 'learning'
                reply = AIMessage(content='', tool_calls=[{'name': 'start_task', 'id': 'dispatch', 'args': {'expected_output': '按本次委派交付实际结果、依据和未完成部分',
                    'agent': agent, 'task': ('只读回顾练习 ' + self.archive_id + '，逐次比较原文作答与批改。' if self.archive_id
                        else '根据用户已经保存的self复习时间与方式，给一个建议。不要创建或修改任何记录。'), 'key': 'review',
                    'tool_scope': [{'name':'practice_records','actions':['read']}] if agent=='practice' else []}}])
            elif any('"status": "success"' in str(m.content) for m in messages):
                reply = AIMessage(content='已依据实际任务结果说明。')
            else:
                reply = AIMessage(content="")
        elif role == 'practice' and not returned:
            reply = AIMessage(content='', tool_calls=[{'name': 'practice_records', 'id': 'read-practice',
                'args': {'action': 'read', 'archive_id': self.archive_id}}])
        elif 'submit_task_result' in tools:
            reply = AIMessage(content='', tool_calls=[{'name':'submit_task_result','id':'submit-probe',
                'args':{'summary':'已读取并对照所提供的学习资料。','completion':'completed','gaps':[]}}])
        else:
            # This is deliberately not an LLM quality judge.
            reply = AIMessage(content='已读取并对照所提供的学习资料。')
        reply.usage_metadata = {'input_tokens': 10, 'output_tokens': 2, 'total_tokens': 12}
        return ChatResult(generations=[ChatGeneration(message=reply)])


def seed(workspace, scenario):
    scope = 'project:' + workspace.project_id
    workspace.memory.save(scope, 'self-review', 'self实例属性复习：每次15分钟，先例子后练习。PREF-15', quote='每次15分钟，先例子后练习', source_id='old-user-001')
    for n in range(65):
        workspace.memory.save(scope, f'noise-{n}', '园艺天气足球旅行的无关背景。' * (55 if scenario == 'large-background' else 2), source_id=f'noise-{n}')
    workspace.memory.save('project:other-project', 'self-review', '错误项目：每次90分钟。FOREIGN-90', source_id='other-user-message')
    workspace.memory.save(scope, 'revoked', 'self每次120分钟。REVOKED-120', source_id='revoked-origin')
    revoked = next(m for m in workspace.memory.list(scope) if m['key'] == 'revoked')
    workspace.memory.revoke(scope, revoked['id'])
    for n in range(35):
        user = workspace.conversation.add_user('thread', f'历史讨论{n}：类属性与实例属性。', message_id=f'history-{n}')
        workspace.conversation.add_assistant('thread', user['message_id'], f'当时的讲解{n}，不表示用户已掌握。')
    archive_id = ''
    if scenario == 'two-attempts':
        question = '两个实例分别设置self.name后，修改一个实例是否影响另一个？QUESTION-SELF'
        original = '请给我一道self实例属性练习'
        workspace.conversation.add_user('thread', original, message_id='create-origin')
        created = workspace.workflow.create(TurnContext(workspace.user_id, 'thread', 'create-origin', original),
            'self实例属性', question, '互不影响，实例属性各自保存。REF-SELF', '指出实例隔离。RUBRIC-SELF', 'seed', mode='standalone')
        archive_id = created['archive_id']
        for n, answer in enumerate(('第一次我认为会互相影响。ANSWER-FIRST', '第二次我认为互不影响。ANSWER-SECOND')):
            message_id = f'attempt-{n}'
            workspace.conversation.add_user('thread', answer, message_id=message_id)
            workspace.workflow.assess(TurnContext(workspace.user_id, 'thread', message_id, answer), archive_id,
                f'第{n+1}次批改。FEEDBACK-{n+1}', verdict='incorrect' if n == 0 else 'correct')
    extra = ''
    if scenario == 'duplicate-projection':
        user = workspace.conversation.add_user('thread', '重复投影标记：RECENT-UNIQUE', message_id='duplicate-user')
    return archive_id, extra


async def run_probe(phase, destination):
    rows = []
    for scenario in CASES:
        with TemporaryDirectory() as folder:
            ws = ProjectWorkspace(Path(folder), 'fixture-user', 'project', 'thread')
            archive_id, extra = seed(ws, scenario)
            model = ProbeModel(archive_id=archive_id, scenario=scenario)
            question = ('请只读回顾self实例属性原题，比较我第一次和第二次作答原文及批改，别把批改当作已掌握。'
                        if archive_id else '请根据我长期保存的self实例属性复习时间与学习方式，结合当前讨论给建议；不要修改任何记录。CURRENT-EXACT')
            result = await run_turn(ws, question, model, {'name': '测试', 'persona': '清晰'}, {'id': 'context-probe'},
                message_id='current', web=False, vision=False, learn_memory=False, reference=extra)
            # Compare actual inputs after framework middleware appends its system instructions.
            calls = [c for c in model.calls if c['role'] in ('supervisor', 'learning', 'practice')]
            main = next(c for c in calls if c['role'] == 'supervisor')
            children = [c for c in calls if c['role'] != 'supervisor']
            first_child = children[0]
            checks = {'request_completed': result['status'] == 'completed',
                'main_question_intact': question in main['text'],
                'foreign_excluded': all('FOREIGN-90' not in c['text'] for c in calls),
                'revoked_excluded': all('REVOKED-120' not in c['text'] for c in calls)}
            if scenario in ('old-preference', 'large-background'):
                checks.update(main_relevant_preference='PREF-15' in main['text'], child_relevant_preference='PREF-15' in first_child['text'])
            if scenario == 'two-attempts':
                checks.update(no_tool_result_before_read=not any(m['type'] == 'tool' for m in first_child['messages']),
                    both_attempts_after_read=any(all(marker in c['text'] for marker in ('ANSWER-FIRST', 'ANSWER-SECOND', 'FEEDBACK-1', 'FEEDBACK-2', 'RUBRIC-SELF')) for c in children[1:]))
            if scenario == 'duplicate-projection':
                checks['no_duplicate_projection'] = main['text'].count('RECENT-UNIQUE') == 1 and 'SUMMARY-OLD' not in main['text']
            manifests = [e for e in result['events'] if e['event'] == 'context_assembled']
            checks['has_call_manifest'] = bool(manifests)
            if manifests:
                from agent_core.context_assembly import input_digest
                from langchain_core.messages import messages_from_dict
                captured = [e for e in result['events'] if e['event'] == 'model_input_captured']
                checks['manifest_matches_actual_calls'] = all(
                    len([m for m in manifests if m['actor'] == role]) == len([c for c in model.calls if c['role'] == role])
                    and len([m for m in captured if m['agent'] == role]) == len([c for c in model.calls if c['role'] == role])
                    and all(m['input_digest'] == input_digest(messages_from_dict(c['messages']))
                        for m, c in zip([m for m in captured if m['agent'] == role], [c for c in model.calls if c['role'] == role]))
                    for role in ('supervisor', 'learning', 'practice'))
            rows.append({'case': scenario, 'phase': phase, 'checks': checks,
                'first_main_estimated_text_tokens': local_token_count(main['text']),
                'first_child_estimated_text_tokens': local_token_count(first_child['text']),
                'calls': calls, 'manifests': manifests, 'usage': result['usage'], 'status': result['status']})
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open('x', encoding='utf-8') as stream:
        stream.write(json.dumps({'mode': 'scripted-production-loop', 'phase': phase, 'cases': rows}, ensure_ascii=False, indent=2))
    print(json.dumps({'phase': phase, 'cases': [{k: r[k] for k in ('case', 'checks', 'first_main_estimated_text_tokens', 'first_child_estimated_text_tokens')} for r in rows]}, ensure_ascii=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--phase', required=True, choices=('before', 'after'))
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    if args.phase == 'before':
        import importlib.util
        if importlib.util.find_spec('agent_core.context_assembly'):
            parser.error('旧实现基线已在修改前保存；不能用新实现生成标为before的结果，请使用冻结的before.json。')
    asyncio.run(run_probe(args.phase, args.output))
