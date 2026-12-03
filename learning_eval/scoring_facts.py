"""正式评分与历史重算共用的事实规则；不修改原始事件、快照或文件。"""
from copy import deepcopy
import json
import re

INTERNAL_TABLES = frozenset(('record_search_chunks', 'record_search_runs'))


def authorized_review_observation(before, after, new_records, user_text, message_ids):
    """允许同一复习登记的附属回执，同时核验旧行未动、引用原话和新增记录关联。"""
    old = {r['id']: r for r in before}
    current = {r['id']: r for r in after}
    new = [r for r in after if r['id'] not in old]
    if len(new) != 1 or len(new_records) != 1 or any(current.get(k) != v for k, v in old.items()):
        return False
    obs, record = new[0], new_records[0]
    try:
        receipt = json.loads(obs.get('receipt') or 'null')
    except (TypeError, ValueError):
        return False
    return (isinstance(receipt, dict) and receipt.get('saved') is True
            and receipt.get('observation_id') == obs['id']
            and receipt.get('record_id') == obs.get('record_id') == record['id']
            and receipt.get('status') == record.get('status') == 'review'
            and obs.get('user_id') == record.get('user_id') and bool(obs.get('user_id'))
            and obs.get('kind') == 'self_report' and obs.get('review_preference') is None
            and bool(obs.get('message_id')) and obs['message_id'] in message_ids and bool(obs.get('quote'))
            and obs['quote'] in user_text and '未复习' in str(obs.get('observation')))


def verified_record_reads(captures, events, before):
    """用模型实际收到的工具消息对齐种子行。分页或分次读取同样可以覆盖两条记录。"""
    seeds = {str(r['id']):r for r in before['tables']['learning_records']}
    receipts = {(e.get('tool'),e.get('tool_call_id')):i for i,e in enumerate(events)
                if e.get('event') == 'tool_finished' and e.get('status') == 'success'
                and e.get('query_status') == 'found' and e.get('tool') in ('learning_records','record_search')}
    found = {}
    for capture in captures:
        for message in capture['messages']:
            data = message['data']
            key = (data.get('name'), data.get('tool_call_id'))
            if message['type'] != 'tool' or key not in receipts:
                continue
            try:
                body = json.loads(data['content'])
            except (TypeError,ValueError):
                continue
            if not isinstance(body,dict):
                continue
            for row in body.get('records', []):
                record_id = str(row.get('record_id'))
                seed = seeds.get(record_id)
                if seed and all(row.get(k) == seed[k] for k in ('topic','detail','status')):
                    found.setdefault(record_id, receipts[key])
            for row in body.get('candidates', []):
                record_id = str(row.get('resource_id'))
                seed = seeds.get(record_id)
                if (seed and seed['detail'] and row.get('resource_type') == 'learning_record' and row.get('excerpt_truncated') is False
                        and row.get('topic') == seed['topic'] and seed['detail'] in row.get('excerpt','')):
                    found.setdefault(record_id, receipts[key])
    return found


def business_changes(changes):
    result = deepcopy(changes)
    runtime_tables = {('learning.sqlite', 'supervisor_turn_history'), ('task_threads.sqlite', 'task_threads'),
                      ('task_threads.graphs.sqlite', 'checkpoints'), ('task_threads.graphs.sqlite', 'writes')}
    result['changed_tables'] = [t for t in changes.get('changed_tables', [])
                                if t.rsplit(':', 1)[-1] not in INTERNAL_TABLES
                                and tuple(t.replace('\\', '/').rsplit('/', 1)[-1].rsplit(':', 1)) not in runtime_tables]
    result.setdefault('changed_files', [])
    return result


def read_before_creation(events, source_id):
    """按落盘列表的真实到达顺序，要求成功读完来源早于最早创建尝试。"""
    reads = [i for i, e in enumerate(events) if e.get('event') == 'tool_finished'
             and e.get('status') == 'success' and e.get('tool') == 'read_note'
             and (e.get('source_id') == source_id or source_id in (e.get('source_ids') or []))]
    creates = [i for i, e in enumerate(events) if e.get('event') == 'tool_started'
               and e.get('tool') == 'practice_records' and e.get('arguments', {}).get('action') == 'create']
    return bool(reads and creates and min(reads) < min(creates))


def practice_order(sequence):
    if isinstance(sequence, list) and all(isinstance(s, str) for s in sequence): text = '\n'.join(sequence)
    elif isinstance(sequence, str): text = sequence
    else: return False
    text = re.sub(r'(?:不要|不用|无需|不必|不会|没有|禁止|避免|尚未|不|未|别)\s*(?:立即|先|再|直接|实际|去)?\s*(?:运行|执行)', '', text)
    prediction = text.find('预测')
    actions = [m.start() for m in re.finditer(r'(?:运行|执行)(?!结果|输出)', text)]
    return prediction >= 0 and bool(actions) and prediction < min(actions)
