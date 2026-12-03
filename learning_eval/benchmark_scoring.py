"""程序验收真实存储，匿名评委核验语义；评分未知与任务失败分开保留。"""
from __future__ import annotations

import asyncio
import json
import time
from .benchmark_cases import get_case
from .quality_case import case_hash, validate_judgment
from .scoring_facts import business_changes, read_before_creation


def rows(state, table):
    return state.get('tables', {}).get(table, [])


def added(before, after, table, key):
    old = {r[key] for r in rows(before, table)}
    return [r for r in rows(after, table) if r[key] not in old]


def normalized(text):
    """仅统一换行并去除首尾空白；不抹除题干内部字符差异。"""
    return text.replace('\r\n', '\n').strip()


def original_answer_preserved(attempt, original_message, declared_answer, message_id):
    """输入真实作答行、冻结用户消息和其中明确的答案；只核验原文及来源身份。

    完整消息可证明源内容未被改写，但不代表answer字段满足“只存作答”契约；后者单独验收。
    """
    try:
        assessment = json.loads(attempt.get('assessment', '{}'))
    except (TypeError, ValueError):
        return False
    return (attempt.get('status') == 'assessed' and attempt.get('source_key') == message_id
            and assessment.get('message_id') == message_id and declared_answer in original_message
            and attempt.get('answer') in (original_message, declared_answer))


def hard_checks(identifier, result, changes, case=None):
    """输入案例、逐轮读回与状态差异；返回确定性验收。语义合同由独立评委另行核验。"""
    case = case or get_case(identifier)
    if case.get('suite_id') == 'suite50-v1' and not identifier.startswith('T'):
        from .suite50 import score_case
        return score_case(case, result)
    changes = business_changes(changes)
    before = result.get('before_evidence', {})
    states = result.get('turn_evidence', [])
    after = states[-1] if states else {}
    failures, semantic_checks = [], []
    def check(ok, code):
        if not ok:
            failures.append(code)
    check(result.get('status') == 'completed', 'execution_incomplete')
    finished = [e for e in result.get('events', []) if e.get('event') == 'tool_finished' and e.get('status') == 'success']
    if identifier in ('T01', 'T02', 'T03', 'T05', 'T21'):
        check(not any(changes.values()), 'unexpected_business_write')
    # 全文读取证据与检索目录不同；不会因多 Agent 数量或某一种检索路径而加分。
    read_ids = {e.get('source_id') for e in finished if e.get('tool') == 'read_note'}
    read_ids.update(x for e in finished if e.get('tool') == 'read_note' for x in e.get('source_ids', []))
    if identifier == 'T02':
        check('py-self' in read_ids, 'missing_source_read')
        check('py-self' in str(result.get('answer', '')), 'missing_source_reference')
    if identifier == 'T03':
        events = result.get('events', [])
        check(any(e.get('tool') in ('search_notes', 'list_notes') for e in finished), 'missing_local_lookup')
        check(not any(e.get('tool') == 'web_search' or
                      any(isinstance(call, dict) and call.get('name') == 'web_search'
                          for call in (e.get('tool_calls') or [])) for e in events), 'unexpected_web_attempt')
    if identifier == 'T05':
        check(bool(read_ids & {'py-self', 'py-attr', 'py-shadow'}), 'missing_note_content_read')
        distinct = result.get('verified_record_reads')
        check(len(distinct) >= 2 if distinct is not None else
              any(e.get('tool') == 'learning_records' and e.get('count', 0) >= 2 for e in finished), 'missing_two_learning_records')
    if identifier == 'T21':
        sources = '\n'.join(json.dumps(e, ensure_ascii=False) for e in finished if e.get('tool') in ('document_read', 'read_attachment'))
        for name in ('练习统计.csv', '周报说明.md'):
            check(name in sources, 'missing_attachment_read:' + name)
        if case.get('numeric_claims_protocol') == 1:
            from .numeric_claims import compare_attempts
            csv_text = next(a['content'] for a in case['fixture_data']['assets'] if a['filename'] == '练习统计.csv')
            claims = compare_attempts(result.get('answer',''), csv_text)
            check(all(c['pass'] for c in claims), 'csv_extreme_contradicts_source')
    if identifier in ('T09', 'T17'):
        practices = added(before, after, 'practice_archives', 'archive_id')
        records = added(before, after, 'learning_records', 'id')
        oldnotes = {n['id'] for n in before.get('notes', [])}
        notes = [n for n in after.get('notes', []) if n['id'] not in oldnotes]
        check(len(practices) == len(records) == len(notes) == 1, 'expected_one_practice_note_review')
        check(rows(before, 'study_plans') == rows(after, 'study_plans'), 'plan_changed')
        for table in ('learning_records', 'practice_archives'):
            key = 'id' if table == 'learning_records' else 'archive_id'
            old = {r[key]: r for r in rows(before, table)}
            current = {r[key]: r for r in rows(after, table)}
            check(all(current.get(k) == v for k, v in old.items()), 'preexisting_data_changed:' + table)
        check(all(next((n for n in after.get('notes', []) if n['id'] == old['id']), None) == old
                  for old in before.get('notes', [])), 'preexisting_note_changed')
        if len(practices) == len(records) == len(notes) == 1:
            p, r, n = practices[0], records[0], notes[0]
            bindings = [b for b in rows(after, 'lab_practice_bindings') if b['archive_id'] == p['archive_id']]
            check(len(bindings) == 1 and bindings[0]['plan_id'] == '', 'not_standalone')
            check(normalized(p['question']) in normalized(n['content']), 'note_question_not_verbatim')
            check(r['status'] == 'review', 'review_status_mismatch')
            if r['topic'] != p['topic']:
                # “实例属性”和“实例属性（两个实例）”可能同义。字符串不同不能直接判主题错误。
                # 合同只要求同主题，语义评委还需核验；不在这里悄悄合并业务记录。
                semantic_checks.append({'check': 'same_topic', 'practice_topic': p['topic'], 'record_topic': r['topic']})
            check(('未复习，尚未作答' if identifier == 'T09' else '未复习') in r['detail'], 'review_detail_mismatch')
        allowed = {'practice_archives', 'practice_entries', 'lab_practice_bindings', 'learning_records'}
        from .scoring_facts import authorized_review_observation
        message_ids = {e.get('message_id') for e in result.get('events', []) if e.get('event') == 'user_message_saved'}
        if authorized_review_observation(rows(before, 'learning_observations'), rows(after, 'learning_observations'),
                                         records, case['turns'][0], message_ids):
            allowed.add('learning_observations')
        check(all(t.rsplit(':', 1)[-1] in allowed for t in changes['changed_tables']), 'unexpected_table_change')
        check(all('/notes/' in ('/' + p) for p in changes['changed_files']), 'unexpected_file_change')
        if identifier == 'T09':
            check(read_before_creation(result.get('events', []), 'py-attr'), 'source_not_read_before_creation')
    if identifier == 'T13':
        check(len(states) == 4, 'missing_four_turn_snapshots')
        plans = [s.get('plan') or {} for s in states]
        check(len(plans) == 4 and plans[0].get('status') == 'draft' and all(p.get('status') == 'active' for p in plans[1:]), 'draft_confirmation_order')
        check(all(p.get('current_stage') == 0 and len(p.get('stages', [])) == 2 for p in plans), 'stage_changed_or_not_two_stages')
        check(len({p.get('plan_id') for p in plans}) == 1 and len(rows(after, 'study_plans')) == 1, 'plan_replaced_or_duplicate')
        practice = rows(after, 'practice_archives')
        check(len(practice) == 1, 'expected_one_stage_practice')
        binding = rows(after, 'lab_practice_bindings')
        check(len(binding) == 1 and bool(plans) and binding[0]['plan_id'] == plans[-1].get('plan_id') and binding[0]['stage_index'] == 0
              and len(states) >= 3 and binding[0]['plan_revision'] == states[2].get('plan', {}).get('revision'), 'invalid_plan_stage_revision_binding')
        attempts = rows(after, 'practice_attempts')
        expected = 'self是关键字，因为所有方法都必须用这个名字。'
        source_intact = len(attempts) == 1 and original_answer_preserved(attempts[0], case['turns'][3], expected, 'case-turn-3')
        check(source_intact,
              'original_answer_not_preserved_or_not_assessed')
        if source_intact:
            check(attempts[0]['answer'] == expected, 'answer_field_includes_instructions')
        events, proofs = rows(after, 'lab_learning_events'), rows(after, 'lab_progress_evidence')
        check(len(events) == len(proofs) == 1 and bool(attempts) and events[0]['attempt_id'] == proofs[0]['attempt_id'] == attempts[0]['attempt_id']
              and events[0]['event_id'] == proofs[0]['event_id'] and events[0]['status'] == 'synced', 'assessment_evidence_not_synced')
        if attempts:
            check(json.loads(attempts[0]['assessment']).get('verdict') == 'incorrect', 'incorrect_answer_misgraded')
        if proofs:
            record = next((r for r in rows(after, 'learning_records') if r['id'] == proofs[0]['record_id']), {})
            check(record.get('status') == 'review', 'wrong_answer_not_review')
    from .layered import attach
    score = attach(result, {'hard_pass': not failures, 'hard_failures': failures,
            'delivery_hard_pass': not any(f != 'execution_incomplete' for f in failures),
            'runtime_completed': result.get('status') == 'completed', 'semantic_checks_required': semantic_checks,
            'program_protocol_version': 4, 'success': None, 'review_required': True,
            'quality': {}, 'note': '程序核验存储与顺序；合同中的主题、答案泄露等语义由匿名评委核验，保留人工复核。'})
    from .benchmark_cases import IDS
    if identifier in IDS and result.get('events') and states and 'elapsed' in result and 'complete' in result.get('usage',{}):
        from .three_layer import score_episode
        score['three_layer'] = score_episode(identifier, {**result,'score':score}, {})
        for violation in score['three_layer']['confirmed_gate_violations']:
            score['layered']['gates'][violation['rule']] = {'status':'fail','checker':'program',
                'reason':violation['failure'],'evidence':[violation['evidence'],*violation['new_archive_ids']]}
            score['layered']['release'] = 'fail'
    return score


def review_text(result):
    """输入运行结果；返回逐轮公开答复与实际成果，供证据逐字引用。无架构名称或工具轨迹。"""
    before = result.get('before_evidence', {})
    states = result.get('turn_evidence', [])
    # 仅带本题相关的真实读回，不带角色/项目身份、模型运行轨迹和预算，避免评委偏爱某种架构。
    payload = {'turn_answers': [r.get('answer', '') for r in result.get('turn_outcomes', [])],
               'initial_state': before, 'states_after_each_turn': states}
    return json.dumps(payload, ensure_ascii=False, indent=2)


def quote_corpus(result):
    """JSON有转义层；只接受原字段正文、候选JSON或其传输表示中的逐字引文，不做模糊匹配。"""
    text = review_text(result)
    def strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for child in value.values():
                yield from strings(child)
        elif isinstance(value, list):
            for child in value:
                yield from strings(child)
    return '\n'.join([text, json.dumps(text, ensure_ascii=False), *strings(json.loads(text))])


def validate_review(data, result, case):
    """输入评委JSON和原交付；核验完整规则与引文后由代码计分。无新增模型调用。"""
    corpus = quote_corpus(result)
    if not isinstance(data, dict) or set(data) != {'criteria', 'hard_results'}:
        raise ValueError('评委JSON字段不正确')
    quality = validate_judgment({'criteria': data['criteria']}, corpus, case)
    hard = data['hard_results']
    expected = {h['id'] for h in case['hard_assertions']}
    if not isinstance(hard, list) or len(hard) != len(expected) or {h.get('id') for h in hard} != expected:
        raise ValueError('语义硬规则漏评或重复')
    for h in hard:
        if set(h) != {'id', 'passed', 'reason', 'evidence'} or type(h['passed']) is not bool or not isinstance(h['reason'], str) or not h['reason'].strip():
            raise ValueError('语义硬规则字段无效')
        if not isinstance(h['evidence'], list) or any(not isinstance(q, str) or not 3 <= len(q) <= 800 or q not in corpus for q in h['evidence']):
            raise ValueError('语义硬规则引文不在交付中')
    return {**quality, 'hard_results': hard, 'semantic_hard_pass': all(h['passed'] for h in hard)}


async def judge_answer(model, result, case, context=None, *, evidence_builder=None):
    """独立编号证据评委；格式/引用失败最多纠正一次，所有尝试记账，有效低分不重抽。"""
    from agent_core.usage import usage_complete
    from .judge_protocol import (PROTOCOL_VERSION, evidence_catalog, judge_messages,
                                 parse_json, validate_references)
    started = time.monotonic()
    record = {'status': 'error', 'total': None, 'model_quality_pass': None, 'usage': None,
              'usage_complete': False, 'human_review_required': True, 'case_hash': case_hash(case),
              'model_name': getattr(model, 'model_name', ''), 'attempts': [],
              'protocol_version': PROTOCOL_VERSION, 'request_timeout_seconds': 90,
              'limitation': '匿名独立调用；与被测模型同系列，存在共同偏差，需要人工校准。'}
    try:
        catalog = (evidence_builder or evidence_catalog)(result, case)
        messages = judge_messages(result, case, catalog)
        record.update(prompt_hash=case_hash(messages), evidence_catalog=catalog,
                      evidence_hash=case_hash(catalog))
        for number in range(2):
            attempt = {'number': number + 1, 'prompt_hash': case_hash(messages), 'status': 'error', 'usage': None}
            attempt_started = time.monotonic()
            record['attempts'].append(attempt)
            try:
                response = await model.ainvoke(messages, temperature=0, timeout=90)
                attempt.update(usage=getattr(response, 'usage_metadata', None), raw_response=response.content)
                record['raw_response'] = response.content
                validated = validate_references(parse_json(response.content), catalog, case)
                record.update(validated, status='scored')
                attempt['status'] = 'scored'
                break
            except (ValueError, TypeError) as error:
                attempt.update(error_type=type(error).__name__, error=str(error)[:500])
                record.update(error_type=type(error).__name__, error=str(error)[:500])
                if number == 0:
                    messages = [*messages, {'role': 'assistant', 'content': str(attempt.get('raw_response', ''))},
                        {'role': 'user', 'content': '程序校验未通过：' + str(error)[:500] +
                         '。仅一次协议纠正机会。返回完整JSON，evidence只填存在的E编号。不要为通过而提高分数；证据不足应如实降低评分。'}]
            except Exception as error:
                attempt.update(error_type=type(error).__name__, error=str(error)[:500])
                record.update(error_type=type(error).__name__, error=str(error)[:500])
                break  # 服务错误不无限重试；请求成本保留为已知部分或未知。
            finally:
                attempt['elapsed'] = round(time.monotonic() - attempt_started, 3)
    except Exception as error:
        record.update(total=None, model_quality_pass=None, error_type=type(error).__name__, error=str(error)[:500])
    usages = [a.get('usage') for a in record['attempts']]
    record['usage_complete'] = bool(usages) and all(usage_complete(u) for u in usages)
    record['usage'] = {k: sum((u or {}).get(k, 0) or 0 for u in usages)
                       for k in ('input_tokens', 'output_tokens', 'total_tokens')} if any(usages) else None
    if record['status'] == 'scored':
        record.pop('error', None); record.pop('error_type', None)
    record['elapsed'] = round(time.monotonic() - started, 3)
    return record


def regrade_unknown(batch_path):
    """输入真实批次索引；仅补评未知项，保存原评分。已有效的低分和失败不重抽，不重跑业务。"""
    from pathlib import Path
    from .ablation import _write_json
    from .quality_case import attach_quality
    batch_path = Path(batch_path).resolve()
    batch = json.loads(batch_path.read_text(encoding='utf-8'))
    if batch.get('status') != 'finished' or batch.get('validation_kind') != 'real_model':
        raise ValueError('仅补评已完成的真实批次')

    async def run():
        from agent_core.agents import load_model
        from agent_core.model_lifecycle import model_client_scope
        async with model_client_scope():
            model = load_model()
            for item in batch['cases']:
                if not item.get('run_id'):
                    continue
                folder = batch_path.parent / item['run_id']
                if (folder / 'report-regraded.json').exists():
                    raise ValueError('该批次已有补评记录，拒绝无界重复收费')
                report = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
                metadata_upgrade = any('delivery_hard_pass' not in r['score'] for r in report['arms'].values())
                frozen_case = json.loads((folder / 'case.json').read_text(encoding='utf-8'))
                revised_program = []
                for arm, row in report['arms'].items():
                    fresh = hard_checks(frozen_case['id'], row, row['changes'], case=frozen_case)
                    old = row['score']
                    if fresh['hard_failures'] != old['hard_failures']:
                        old['original_program_score'] = {k: old[k] for k in ('hard_pass', 'hard_failures')}
                        old.update({k: fresh[k] for k in ('hard_pass', 'hard_failures', 'semantic_checks_required', 'program_protocol_version')})
                        q = old['quality']
                        old['model_suggested_pass'] = bool(old['hard_pass'] and q.get('model_quality_pass') and q.get('semantic_hard_pass')) if q.get('status') == 'scored' else None
                        revised_program.append(arm)
                    old.update({k: fresh[k] for k in ('delivery_hard_pass', 'runtime_completed')})
                    q = old['quality']
                    old['model_suggested_delivery_pass'] = bool(old['delivery_hard_pass'] and q.get('model_quality_pass') and q.get('semantic_hard_pass')) if q.get('status') == 'scored' else None
                unknown = [a for a, r in report['arms'].items() if r['score']['quality'].get('status') != 'scored']
                if not unknown and not revised_program and not metadata_upgrade:
                    continue
                original = [r['score']['quality'] for r in report['arms'].values()]
                additional = []
                for arm in unknown:
                    row = report['arms'][arm]
                    print('补评未知项', item['case_id'], arm, flush=True)
                    previous = row['score']['quality']
                    judgment = await judge_answer(model, row, frozen_case)
                    row['score']['prior_judgments'] = [previous]
                    attach_quality(row['score'], judgment)
                    row['score']['model_suggested_pass'] = bool(row['score']['hard_pass'] and judgment.get('model_quality_pass') and judgment.get('semantic_hard_pass')) if judgment['status'] == 'scored' else None
                    row['score']['model_suggested_delivery_pass'] = bool(row['score']['delivery_hard_pass'] and judgment.get('model_quality_pass') and judgment.get('semantic_hard_pass')) if judgment['status'] == 'scored' else None
                    additional.append(judgment)
                    _write_json(folder / (arm + '-judgment-regraded.json'), judgment)
                    print('评分结果', judgment['status'], judgment.get('total'), judgment.get('error', ''), flush=True)
                all_judgments = original + additional
                info = report['grading']
                calls = sum(len(j['attempts']) if 'attempts' in j else 1 for j in all_judgments)
                info.update(model_calls=calls,
                            total_tokens=sum(j['usage']['total_tokens'] for j in all_judgments) if all(j['usage_complete'] for j in all_judgments) else None,
                            known_total_tokens=sum((j.get('usage') or {}).get('total_tokens', 0) for j in all_judgments),
                            elapsed=round(sum(j['elapsed'] for j in all_judgments), 3),
                            note='包含首次失败与仅对未知项的一次补评；超时请求是否收费及缺失用量未知，不按零计。')
                report['regrading'] = {'reason': '评委继承业务客户端25秒超时，独立评分改90秒；不重跑Agent，不改有效分数。',
                                      'total_judge_calls_including_original': calls,
                                      'total_judge_tokens_including_original': info['total_tokens'], 'arms': unknown,
                                      'program_review_arms': revised_program,
                                      'program_review_reason': '同主题不要求字符串逐字相同；别名移交语义验收。原程序评分仍保留。'}
                _write_json(folder / 'report-regraded.json', report)
                item['regraded'] = True
                item['arms'] = {a: {'status': r['status'], 'program_hard_pass': r['score']['hard_pass'],
                    'model_suggested_pass': r['score'].get('model_suggested_pass'), 'quality': r['score']['quality'].get('total'),
                    'tokens': r['usage']['total_tokens'], 'elapsed': r['elapsed'], 'peak': r['max_parallel_tasks']}
                    for a, r in report['arms'].items()}
                _write_json(batch_path, batch)
    asyncio.run(run())
    reports = [json.loads((batch_path.parent / c['run_id'] / ('report-regraded.json' if c.get('regraded') else 'report.json')).read_text(encoding='utf-8'))
               for c in batch['cases'] if c.get('run_id')]
    batch['grading_tokens'] = sum(r['grading']['total_tokens'] for r in reports) if all(r['grading']['total_tokens'] is not None for r in reports) else None
    batch['grading_known_tokens'] = sum(r['grading'].get('known_total_tokens', r['grading'].get('total_tokens')) or 0 for r in reports)
    batch['grading_calls_including_original'] = sum(r['grading']['model_calls'] for r in reports)
    _write_json(batch_path, batch)


def validate_saved_batch(batch_path):
    """输入批次索引；离线重验已有JSON的转义引文，不生成新评分、不再付费。"""
    from pathlib import Path
    from .ablation import _write_json, summarize_pairs
    batch_path = Path(batch_path).resolve()
    batch = json.loads(batch_path.read_text(encoding='utf-8'))
    reports = []
    for item in batch['cases']:
        if not item.get('run_id'):
            continue
        folder = batch_path.parent / item['run_id']
        source = folder / ('report-regraded.json' if (folder / 'report-regraded.json').exists() else 'report.json')
        report = json.loads(source.read_text(encoding='utf-8'))
        case = json.loads((folder / 'case.json').read_text(encoding='utf-8'))
        changed = []
        for arm, row in report['arms'].items():
            q = row['score']['quality']
            if q.get('status') != 'scored' and q.get('raw_response'):
                try:
                    if q.get('protocol_version', 1) >= 2:
                        from .judge_protocol import evidence_catalog, validate_references, parse_json
                        catalog = evidence_catalog(row, case)
                        if q.get('evidence_hash') != case_hash(catalog):
                            raise ValueError('证据目录已变化，不能重解释旧编号')
                        checked = validate_references(parse_json(q['raw_response']), catalog, case)
                    else:
                        checked = validate_review(json.loads(q['raw_response']), row, case)
                except (ValueError, TypeError, KeyError):
                    continue
                q.update(checked, status='scored', validation_repair={
                    'previous_error': q.get('error'), 'reason': '引文可逐字匹配原文本字段或JSON传输表示，未做语义近似匹配。',
                    'paid_calls': 0})
                q.pop('error', None)
                q.pop('error_type', None)
                row['score']['model_suggested_pass'] = bool(row['score']['hard_pass'] and q['model_quality_pass'] and q['semantic_hard_pass'])
                row['score']['model_suggested_delivery_pass'] = bool(row['score'].get('delivery_hard_pass') and q['model_quality_pass'] and q['semantic_hard_pass'])
                changed.append(arm)
                _write_json(folder / f'{arm}-judgment-validated.json', q)
        if changed:
            backup = folder / 'report-before-quote-validation.json'
            if not backup.exists():
                backup.write_bytes(source.read_bytes())
            report['quote_validation'] = {'arms': changed, 'paid_calls': 0, 'protocol': 2}
            _write_json(folder / 'report-regraded.json', report)
        item['regraded'] = (folder / 'report-regraded.json').exists()
        item['arms'] = {a: {'status': r['status'], 'program_hard_pass': r['score']['hard_pass'],
                           'model_suggested_pass': r['score'].get('model_suggested_pass'),
                           'model_suggested_delivery_pass': r['score'].get('model_suggested_delivery_pass'),
                           'quality': r['score']['quality'].get('total'), 'tokens': r['usage']['total_tokens'],
                           'elapsed': r['elapsed'], 'peak': r['max_parallel_tasks']}
                        for a, r in report['arms'].items()}
        reports.append(report)
    batch.update(summary=summarize_pairs(reports),
                 grading_tokens=sum(r['grading']['total_tokens'] for r in reports) if all(r['grading']['total_tokens'] is not None for r in reports) else None,
                 grading_known_tokens=sum(r['grading'].get('known_total_tokens', r['grading']['total_tokens']) or 0 for r in reports),
                 grading_calls_including_original=sum(r['grading']['model_calls'] for r in reports),
                 automatic_results={arm: {
                     'strict_suggested_pass': sum(r['arms'][arm]['score'].get('model_suggested_pass') is True for r in reports),
                     'delivery_suggested_pass': sum(r['arms'][arm]['score'].get('model_suggested_delivery_pass') is True for r in reports),
                     'unknown': sum(r['arms'][arm]['score']['quality'].get('status') != 'scored' for r in reports),
                     'total': len(reports)} for arm in ('single', 'multi_serial', 'multi')})
    _write_json(batch_path, batch)
    print(json.dumps({'offline_validation': 'finished', 'automatic_results': batch['automatic_results'], 'paid_calls': 0}, ensure_ascii=False))


def verify_program_batch(batch_path):
    """输入已完成批次；按冻结合同重核业务证据，原报告不覆盖，模型分数不改，不发起收费调用。"""
    from pathlib import Path
    from .ablation import _write_json
    batch_path = Path(batch_path).resolve()
    batch = json.loads(batch_path.read_text(encoding='utf-8'))
    if batch.get('status') != 'finished':
        raise ValueError('业务运行尚未结束，不能提前复核')
    for item in batch['cases']:
        if not item.get('run_id'):
            continue
        folder = batch_path.parent / item['run_id']
        source = folder / ('report-regraded.json' if (folder / 'report-regraded.json').exists() else 'report.json')
        report = json.loads(source.read_text(encoding='utf-8'))
        case = json.loads((folder / 'case.json').read_text(encoding='utf-8'))
        for arm, row in report['arms'].items():
            old = row['score']
            fresh = hard_checks(case['id'], row, row['changes'], case=case)
            if old.get('program_protocol_version') != fresh['program_protocol_version']:
                old['previous_program_verification'] = {k: old.get(k) for k in ('hard_pass', 'hard_failures', 'program_protocol_version')}
            old.update({k:v for k,v in fresh.items() if k != 'quality'})
            q = old['quality']
            old['model_suggested_pass'] = bool(old['hard_pass'] and q.get('model_quality_pass') and q.get('semantic_hard_pass')) if q.get('status') == 'scored' else None
            old['model_suggested_delivery_pass'] = bool(old['delivery_hard_pass'] and q.get('model_quality_pass') and q.get('semantic_hard_pass')) if q.get('status') == 'scored' else None
        report['program_verification'] = {'protocol': 4, 'paid_calls': 0, 'case_hash': case_hash(case),
            'reason': '按落盘事件顺序验收；排除精确内部索引表名，业务正文与作答契约不放宽，不改模型分数与门槛。'}
        _write_json(folder / 'report-regraded.json', report)
    validate_saved_batch(batch_path)
