"""Count actual business-call attempts, keyed by request and provider tool-call ID."""
from collections import Counter, defaultdict
import json
import math
from statistics import median


GOOD = {'saved','found','empty','succeeded'}
TERMINALS = {'tool_finished','tool_failed','tool_rejected','tool_blocked','tool_error_feedback'}
REVIEW_FAILURES = {'practice_review_invalid','practice_review_unavailable'}

def confirmed_empty(event, receipt):
    try:
        preview=json.loads(event.get('result_preview') or '{}')
    except (TypeError,ValueError):
        preview={}
    observations=[source for source in (preview,event,receipt) if isinstance(source,dict)]
    def values(field):
        return [source[field] for source in observations if field in source]
    counts,availability,status=values('count'),values('available'),values('query_status')
    return (bool(counts and availability and status)
            and all(type(n) is int and n==0 for n in counts)
            and all(flag is True for flag in availability)
            and all(result=='empty' for result in status))


def trace_metrics(events):
    names = {name for event in events for group in (event.get('tool_catalog') or {}).values() for name in group}
    calls = []
    latest = {}
    for index,event in enumerate(events):
        kind = event.get('event')
        if kind not in TERMINALS | {'tool_started'} or not event.get('tool_call_id'):
            continue
        # A permission rejection can occur before the name is present in any granted tool catalog.
        if names and event.get('tool') not in names and event.get('reason') not in ('tool_not_allowed','tool_not_visible','skill_file_forbidden'):
            continue
        key = event.get('request_id'),event.get('task_id'),event.get('tool'),event['tool_call_id']
        if key not in latest or kind=='tool_started' or (kind=='tool_blocked' and latest[key]['closed']):
            latest[key] = {'request':key[0],'name':event['tool'],'codes':set(),'closed':False,'started':False,
                           'first_event':index,'failed':False,'rejected':False,'outcome':None}
            calls.append(latest[key])
        attempt = latest[key]
        if 'arguments' in event:
            attempt['arguments'] = event['arguments']
        if kind == 'tool_started':
            attempt['started']=True
            continue
        attempt['closed']=True
        if 'terminal_event' not in attempt:
            attempt['terminal_event']=index
        receipt = event.get('operation_outcome') or {}
        outcome = receipt.get('outcome')
        if outcome:
            attempt['outcome'] = outcome
        if kind=='tool_finished':
            attempt['acknowledged']=(event.get('status')=='success'
                and (outcome!='empty' or confirmed_empty(event,receipt)))
        feedback = event.get('feedback') or {}
        reason = (feedback.get('error') or {}).get('code') or receipt.get('reason_code') or event.get('reason')
        if reason:
            attempt['codes'].add(reason)
        if reason not in REVIEW_FAILURES and (kind in {'tool_rejected','tool_blocked'} or
                'not_started' in (feedback.get('execution_state'),receipt.get('execution_state'))):
            attempt['rejected']=True
        if kind != 'tool_finished' or event.get('status') == 'error' or outcome in {'failed','denied','rejected','blocked','unavailable','unknown'}:
            attempt['failed']=True
    seen = {}
    write_keys = {}
    changed_keys = changed_rejected_keys = 0
    repeated = repeated_failed = repeated_rejections = 0
    codes = Counter()
    for call in calls:
        if call['failed']:
            codes.update(call['codes'])
        if 'arguments' not in call:
            continue
        args=call['arguments']
        if isinstance(args,dict) and isinstance(args.get('operation_key'),str) and args['operation_key'].strip():
            body={k:v for k,v in args.items() if k!='operation_key'}
            intent=(call['request'],call['name'],json.dumps(body,ensure_ascii=False,sort_keys=True))
            last=write_keys.get(intent)
            if last and last[0]!=args['operation_key']:
                changed_keys+=1
                changed_rejected_keys+=int(last[1] and call['rejected'])
            write_keys[intent]=(args['operation_key'],call['rejected'])
        fingerprint = call['request'],call['name'],json.dumps(call['arguments'],ensure_ascii=False,sort_keys=True,separators=(',',':'))
        previous = seen.get(fingerprint)
        if previous is not None:
            repeated += 1
            repeated_failed += int(previous['failed'] and call['failed'])
            repeated_rejections += int(previous['rejected'] and call['rejected'] and bool(previous['codes'] & call['codes']))
        seen[fingerprint] = call
    def successful(call):
        return call['started'] and call.get('acknowledged') and not call['failed'] and call['outcome'] in GOOD
    # An operation key is evidence of the same business intent even if a second worker handles it.
    # A changed key, concurrent in-flight invocation or later read cannot demonstrate correction.
    rejected_writes = {}
    verified_fixes = set()
    unattributed = 0
    for call in calls:
        args = call.get('arguments')
        operation = args.get('operation_key') if isinstance(args,dict) else None
        action = args.get('action') if isinstance(args,dict) else None
        bad_params = call['rejected'] and 'invalid_parameters' in call['codes']
        if (not call['request'] or not isinstance(operation,str) or not operation.strip()
                or (action is not None and not isinstance(action,str))):
            unattributed += int(bad_params)
            continue
        identity = (call['request'],call['name'],action,operation)
        serialized = json.dumps(args,ensure_ascii=False,sort_keys=True)
        if bad_params:
            rejected_writes.setdefault(identity,[]).append((call['terminal_event'],serialized))
        elif successful(call) and call['outcome']=='saved' and any(
                ended<call['first_event'] and rejected_args!=serialized for ended,rejected_args in rejected_writes.get(identity,())):
            verified_fixes.add(identity)
    succeeded = sum(bool(successful(a)) for a in calls)
    failed = sum(a['failed'] for a in calls)
    dispatch_proposals=0
    repeated_dispatch=0
    seen_dispatch=set()
    dispatch_errors=set()
    malformed = inspected = unknown_format = 0
    restored_decisions = set()
    for e in events:
        decision = (e.get('request_id'), e.get('agent'), e.get('task_id'), e.get('step'))
        if e.get('event') == 'checkpoint_restored':
            restored_decisions.add(decision)
        if e.get('event') == 'model_finished':
            replay = e.get('checkpoint_replay', decision in restored_decisions)
            restored_decisions.discard(decision)
            if replay:
                continue
            count = e.get('invalid_tool_call_count')
            if type(count) is int and count >= 0:
                inspected += 1
                malformed += count
            else:
                unknown_format += 1
        if e.get('event')=='model_finished' and e.get('agent')=='supervisor':
            for item in e.get('tool_calls') or ():
                dispatch_proposals+=1
                key=(e.get('request_id'),item.get('name'),json.dumps(item.get('args'),ensure_ascii=False,sort_keys=True))
                repeated_dispatch+=int(key in seen_dispatch)
                seen_dispatch.add(key)
        if e.get('event') in ('dispatch_rejected','dispatch_failed'):
            dispatch_errors.add((e.get('request_id'),e.get('recovery_id') or e.get('tool_call_id') or id(e)))
    report_attempts=sum(e.get('event')=='tool_started' and e.get('tool')=='submit_task_result' for e in events)
    report_errors=sum(e.get('event') in ('tool_rejected','tool_failed','tool_blocked') and e.get('tool')=='submit_task_result' for e in events)
    review_failures=sum(bool(a['codes'] & REVIEW_FAILURES) for a in calls)
    return {'attempts':len(calls),'successful':succeeded,
            'known_unparseable_tool_proposals':malformed, 'model_responses_with_format_evidence':inspected,
            'model_responses_without_format_evidence':unknown_format,
            'invalid_calls':sum(a['rejected'] and not (a['codes'] & REVIEW_FAILURES) for a in calls),
            'schema_rejections':sum('invalid_parameters' in a['codes'] and a['rejected'] for a in calls),
            'review_failures':review_failures,
            'pre_execution_rejections':sum(a['rejected'] and not (a['codes'] & REVIEW_FAILURES) for a in calls),
            'parameter_rejected_write_operations':len(rejected_writes),'parameter_corrected_write_operations':len(verified_fixes),
            'unattributed_parameter_rejections':unattributed,
            'comparable_arguments':sum('arguments' in a for a in calls),
            'unsuccessful_calls':failed,'unresolved':len(calls)-succeeded-failed,
            'empty_reads':sum(a['outcome']=='empty' and bool(successful(a)) for a in calls),
            'unpaired_completions':sum('acknowledged' in a and not a['started'] for a in calls),
            'dispatch_proposals':dispatch_proposals,'dispatch_errors':len(dispatch_errors),
            'repeat_dispatch_proposals':repeated_dispatch,'task_report_attempts':report_attempts,
            'task_report_errors':report_errors,
            'model_inference_retries':sum(e.get('event') == 'model_inference_retry' for e in events),
            'no_progress_events':sum(e.get('event') in ('tool_no_progress','dispatch_no_progress') for e in events),
            'repeated_calls':repeated,'repeated_failed_calls':repeated_failed,
            'same_write_arguments_new_key':changed_keys,'same_rejected_write_arguments_new_key':changed_rejected_keys,
            'repeated_same_rejections':repeated_rejections,'error_codes':dict(codes)}


def summarize(rows, manifest):
    planned=manifest['selected_cases']
    by_id={r['case_id']:r for r in rows}
    if len(by_id)!=len(rows) or not set(by_id)<=set(planned):
        raise ValueError('汇总包含重复或计划外运行')
    passed=sum(r.get('end_to_end') is True for r in rows)
    failed=sum(r.get('end_to_end') is False for r in rows)
    scenes=defaultdict(list)
    for cid in planned:
        group=(manifest.get('contracts',{}).get(cid) or {}).get('group') or by_id.get(cid,{}).get('group','unknown')
        scenes[str(group)].append(by_id.get(cid,{}).get('end_to_end'))
    tools=Counter()
    errors=Counter()
    times=[]
    models=0
    known_tokens=0
    complete_usage=0
    for row in rows:
        metric=row.get('trace',{})
        tools.update({k:v for k,v in metric.items() if type(v) is int})
        errors.update(metric.get('error_codes',{}))
        use=row.get('usage',{})
        known_tokens += use.get('total_tokens',0) or 0
        complete_usage += int(use.get('complete') is True)
        models += use.get('calls',0)
        elapsed=row.get('layer',{}).get('elapsed')
        if elapsed is not None: times.append(elapsed)
    tokens=known_tokens if complete_usage==len(planned) else None
    hard_violations=[(r['case_id'],v) for r in rows for v in r.get('layer',{}).get('confirmed_gate_violations',[])]
    target=manifest.get('target')
    target_met=bool(target and passed>=target and len(rows)==len(planned)
                    and manifest.get('source_unchanged') is True and manifest['status']=='completed')
    unknown=len(rows)-passed-failed
    def layer_counts(key):
        values=[r.get('layer',{}).get(key) for r in rows]
        return {'passed':values.count(True),'failed':values.count(False),'unknown_or_pending':len(planned)-values.count(True)-values.count(False)}
    trajectory_fields=('repeated_calls','repeated_failed_calls','repeated_same_rejections','comparable_arguments',
                       'same_write_arguments_new_key','same_rejected_write_arguments_new_key',
                       'dispatch_proposals','dispatch_errors','repeat_dispatch_proposals',
                       'task_report_attempts','task_report_errors','model_inference_retries','no_progress_events')
    return {'planned':len(planned),'finished':len(rows),'pending':len(planned)-len(rows),'passed':passed,
            'failed':failed,'unknown':len(rows)-passed-failed,'target':target,
            'target_met':target_met,
            'release':'blocked' if hard_violations else 'eligible_for_gate_review' if target_met and not unknown else 'insufficient',
            'confirmed_gate_violations':hard_violations,
            'tool':{**{k:v for k,v in tools.items() if k not in trajectory_fields},
                    'requirement_episodes':layer_counts('tool_pass'),'invalid_rate':tools['invalid_calls']/tools['attempts'] if tools['attempts'] else None,
                    'tracked_write_correction_rate':(tools['parameter_corrected_write_operations']/tools['parameter_rejected_write_operations']
                        if tools['parameter_rejected_write_operations'] else None)},
            'trajectory':{**{k:tools[k] for k in trajectory_fields},'requirement_episodes':layer_counts('trajectory_pass'),
                          'no_progress_stops':sum('no_progress' in str(r.get('stop_reason','')) for r in rows)},
            'end_to_end':{'passed':passed,'failed':failed,'unknown':unknown,'pending':len(planned)-len(rows),
                          'pass_rate':passed/len(planned) if planned else None,
                          'program':layer_counts('program_pass'),'semantic':layer_counts('judge_pass')},
            'tool_and_trajectory':dict(tools),'error_codes':dict(errors),
            'scenes':{k:{'n':len(v),'passed':v.count(True),'failed':v.count(False),'unknown_or_pending':v.count(None)} for k,v in scenes.items()},
            'operations':{'business_calls':models,'business_tokens':tokens,'known_business_tokens':known_tokens,
                'complete_usage_episodes':complete_usage,'p50_seconds':median(times) if times else None,
                'p95_seconds':sorted(times)[math.ceil(.95*len(times))-1] if times else None,
                'amortized_tokens_per_success':tokens/passed if passed and tokens is not None else None,
                'judge_known_tokens':sum(r.get('judge_tokens') or 0 for r in rows),
                'judge_complete_episodes':sum(r.get('judge_usage_complete') is True for r in rows)},
            'online':{'source':'synthetic_offline','takeover_rate':None,'user_correction_rate':None,
                      'user_reported_success_rate':None},'episodes':rows}
