"""暂缓揭晓的归档练习。用已提交的业务字段构造学生视图，保留独立的内部审计记录。"""
from hashlib import sha256
import re

from .permissions import instruction_text, writes_forbidden

DISCLOSURE_MARKER = 'withheld-practice-answer'


_ANSWER = r'(?:参考答案|正确答案|标准答案|完整解法|解题过程|解题思路|答案|解答|题解|解析|解法|结论)'
_NEGATIVE = r'(?:先别|暂不|先不|不要|不用|无需|不必|不能|不得|禁止|请勿|别|不)'
_CREATE = r'(?:出|布置|设计|生成|编写|创建|新建|保存|给我来|来)(?:[^，,。；;！？!?\n]*?)(?:练习|习题|题)'
_DISCLOSE = r'告诉|展示|发布|公布|公开|出示|提供|揭晓|透露|泄露|解释|讲解|说|写|给|附|带'


def withheld_answer(clause):
    target = re.search(_ANSWER, clause)
    if not target:
        return False
    # 判断否定词后是否直接指向解答，或通过披露动作指向解答。对象修饰语由原句保留。
    before = re.split(_NEGATIVE, clause[:target.start()])
    if len(before)>1 and (not before[-1].strip() or re.search(_DISCLOSE,before[-1])):
        if not re.search(r'(?:给|告诉|向)(?:别人|同学|他人|老师|家长)',before[-1]):
            return True
    return bool(re.search(_ANSWER + r'(?:先|暂时|暂且)?(?:保密|收着|留着|留到|等我|别说|不要给|不公布|不揭晓|稍后再)', clause)
                or re.search(r'(?:等我|待我|让我先).*(?:作答|答完|试过|做完|提交).*再.*' + _ANSWER, clause))


def disclosure_mode(text):
    """只匹配本人本次要求出题且明确暂缓揭晓的指令；从引文、用户的作答中不推断写入。"""
    command = instruction_text(text or '')
    if not re.search(_ANSWER + r'|题干|题目|题面', command):
        return None
    create = withheld = False
    for clause in re.split(r'[，,。；;！？!?\n]|但是|不过', command):
        if re.search(r'练习|题', clause) and re.search(_CREATE, clause) and not re.search(_NEGATIVE + r'\s*' + _CREATE, clause):
            create = True
        if (withheld_answer(clause)
                or re.search(r'(?:只|仅)(?:出|展示|给|发|显示|保留)(?:我|出)?(?:题干|题面|题目)(?:原文|正文)?(?:$|\s)', clause)):
            withheld = True
        elif re.search(r'(?:^\s*(?:那就|也)?|现在|可以|请|我要|我想)(?:直接|就|给我|你|再|听听|看看|\s)*'
                       r'(?:告诉(?:我)?|公布|揭晓|给出|展示|看|听|讲解)\s*(?:这道题的|本题的|一下|我|它的|该题的)*' + _ANSWER, clause):
            if not re.search(r'等|以后|之后|答完|再说', clause):
                withheld = False
    if not withheld:
        return None
    if ('笔记' in command and re.search(r'题干|原题|题面', command)
            and re.search(r'复制|照抄|抄写|抄录|转存|逐字.{0,12}(?:存|抄|记)', command)
            and not writes_forbidden(command, 'notes', 'create')
            and (not create or writes_forbidden(command,'practice','create') or re.search(r'刚才|上次|已经保存|已归档', command))):
        return 'copy'
    if create and not writes_forbidden(command, 'practice', 'create'):
        return 'create'


def deferred_exercise(text):
    return disclosure_mode(text) == 'create'


def hint_requested(text):
    return any(re.search(r'(?:请|想要|给|来|提供|附|要|需要|只要).*(?:提示|线索)', clause)
               and not re.search(_NEGATIVE + r'.*(?:提示|线索)', clause)
               for clause in re.split(r'[，,。；;！？!?\n]', instruction_text(text)))


def digest(text):
    return sha256(text.encode('utf-8')).hexdigest()


def project_question(workspace, turn, result, request, task_checks=()):
    """只用真实用户/会话/创建消息绑定查回原题。错误仍保留失败状态。"""
    mode = disclosure_mode(request)
    receipts = list(result.get('receipts', []))
    for task in result.get('tasks', []):
        receipts.extend(task.get('receipts', []))
    if mode == 'copy':
        copies = {r['note_id']:r for r in receipts if r.get('saved') is True and r.get('exact_match') is True
                  and r.get('source_field') == 'practice_archives.question' and r.get('content_sha256')
                  and r.get('source_archive_id') and r.get('note_id')}
        answer = '\n\n'.join(f"已将归档练习（{r['source_archive_id']}）的完整题干逐字复制到笔记（{key}）。"
                             for key,r in copies.items())
        if not copies:
            answer = '本轮尚未取得已复制原题的笔记回执。'
            if result.get('status') == 'completed':
                result = {**result,'status':'incomplete','stop_reason':'practice_copy_not_saved',
                          'errors':[*result.get('errors', []),{'code':'practice_copy_not_saved'}]}
        receipt = {'answer_disclosure':'withheld', 'operation':'copy',
                   'message_id':turn.request_message_id or turn.message_id,
                   'copies':[{'archive_id':r['source_archive_id'],'note_id':key,'question_sha256':r['content_sha256']}
                             for key,r in copies.items()], 'public_text_sha256':digest(answer)}
        return {**result,'answer':answer,'final_answer':answer,'practice_delivery':receipt}
    rows = workspace.workflow.created_for_message(turn.thread_id, turn.message_id)
    published = [r for r in rows if r['review'].get('answer_disclosure') == 'withheld']
    lines = [f"已保存练习（{r['archive_id']}）\n\n{r['question']}" for r in published]
    unreviewed = [r['archive_id'] for r in rows if r['review'].get('answer_disclosure') != 'withheld']
    if unreviewed:
        lines.append('已保存练习（' + '、'.join(unreviewed) + '）。原题缺少暂缓揭晓核验，此次仅显示编号。')
        if result.get('status') == 'completed':
            result = {**result, 'status':'incomplete', 'stop_reason':'practice_disclosure_unverified',
                      'errors':[*result.get('errors', []), {'code':'practice_disclosure_unverified'}]}
    if not rows:
        lines.append('本轮尚未取得已保存的练习。')
        if result.get('status') == 'completed':
            result = {**result, 'status':'incomplete', 'stop_reason':'practice_not_saved',
                      'errors':[*result.get('errors', []), {'code':'practice_not_saved'}]}
    if published and hint_requested(request):
        lines.append('提示：先圈出题干给出的条件，写下你打算用哪条规则判断，再试着作答。')
    # 附带的资源/写入使用回执实际标识，不公开模型撰写的操作说明或附件正文。
    checks = [result.get('source_checks', {}), *task_checks]
    for task in result.get('tasks', []):
        checks.append(task.get('source_checks', {}))
    sources = []
    for check in checks:
        for item in check.values():
            for observation in item.get('observations', []):
                if observation.get('query_status') == 'found':
                    for field in ('note_id', 'filename', 'document_id'):
                        if observation.get(field):
                            sources.append(str(observation[field]))
    if sources and re.search(r'依据|参照|根据|来源|出处|引用|参考.{0,8}(?:资料|笔记|附件)', instruction_text(request)):
        lines.append('已读来源：' + '、'.join(dict.fromkeys(sources)))
    for receipt in receipts:
        if receipt.get('saved') is not True:
            continue
        if receipt.get('note_id'):
            lines.append('已保存笔记（' + str(receipt['note_id']) + '）。')
        if (receipt.get('record') or {}).get('record_id'):
            lines.append('已保存学习记录（' + str(receipt['record']['record_id']) + '）。')
        if receipt.get('progress_status') == 'synced' and receipt.get('record_id'):
            lines.append('已同步学习进度（记录 ' + str(receipt['record_id']) + '）。')
        if (receipt.get('attempt_id') and receipt.get('archive_id') and
                receipt['archive_id'] not in {r['archive_id'] for r in rows}):
            assessment = receipt.get('assessment') or {}
            verdict = {'correct':'正确', 'partial':'部分正确', 'incorrect':'有误', 'uncertain':'尚不能确定'}.get(assessment.get('verdict'))
            score = assessment.get('score')
            if verdict:
                grade = f'{verdict}，{score} 分' if type(score) in (int,float) else verdict
                lines.append(f"已保存此前练习（{receipt['archive_id']}）的作答与 AI 批改结果：{grade}。")
        if receipt.get('plan_id') and not receipt.get('archive_id'):
            lines.append('已保存计划变更（' + str(receipt['plan_id']) + '）。')
    # The done event carries the request status independently of the saved learner-facing text.
    answer = '\n\n'.join(dict.fromkeys(lines))
    receipt = {'answer_disclosure':'withheld', 'message_id':turn.request_message_id or turn.message_id,
               'source_message_id':turn.message_id, 'questions':[
                   {'archive_id':row['archive_id'], 'question_sha256':digest(row['question'])} for row in published],
               'public_text_sha256':digest(answer)}
    return {**result, 'answer':answer, 'final_answer':answer, 'practice_delivery':receipt}


def publish_receipt(manager, result):
    receipt = result.get('practice_delivery') or {}
    if receipt.get('questions'):
        manager.log('practice_question_published', **receipt)
    elif receipt.get('copies'):
        manager.log('practice_question_copy_published', **receipt)


def public_progress(record):
    """展示进度时只给状态元数据。模型的工具参数、错误原句及角色交卷均留在审计文件。"""
    if record['event'] in ('practice_question_published','practice_question_copy_published'):
        return record
    return {key:record[key] for key in ('event','at','request_id','status','agent','tool','step','stage_id','manifest_id')
            if key in record}


def student_done(result):
    if not result.get('practice_delivery'):
        return result
    fields = ('answer','status','stop_reason','task_status','request_id','strategy_id','practice_delivery')
    safe = {k:result[k] for k in fields if k in result}
    safe.update(tasks=[], goal_results=[], stages=[],
                errors=[{'code':e.get('code')} for e in result.get('errors', [])],
                warnings=[{'code':w.get('code')} for w in result.get('warnings', [])])
    if result.get('usage'):
        safe['usage'] = {k:v for k,v in result['usage'].items() if k != 'details'}
    return safe
