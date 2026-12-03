"""显式练习档案命令；查询不需要模型猜测。"""

from operation_result import operation_reply
import re
from practice_repository import STATUS_LABELS


COMMANDS = ('/practices', '/practice', '/practice-close', '/practice-followup')
HELP = '查看最近练习：/practices\n查看详情：/practice 档案编号\n补讲当前练习：/practice-followup 你的问题\n结束当前练习：/practice-close'
KINDS = {'question': 'AI 原题', 'answer': '你的作答', 'assessment': 'AI 批改',
         'followup_request': '补讲请求', 'explanation': 'AI 补讲'}


def is_recent_practice_query(text: str) -> bool:
    """仅直达明确的整句列表查询；复杂请求仍由规划器拆解。"""
    text = text.strip().rstrip('？?。！!').strip()
    return bool(re.fullmatch(
        r'(?:(?:请|请你)?(?:帮我|给我)?(?:查看|查询|看看|看一下|列出)(?:一下)?(?:我)?'
        r'(?:最近|之前|以前)(?:的)?(?:做过的题目|做过的题|练习档案|练习记录|练习)'
        r'|我(?:最近|之前|以前)(?:都)?做过(?:哪些|什么)题(?:目)?)', text))


def is_practice_command(text):
    parts = text.strip().split(maxsplit=1)
    return bool(parts and parts[0].lower() in COMMANDS)


def handle_practice_command(repository, text, active_id='', thread_id=''):
    if repository is None:
        return operation_reply('此运行入口尚未启用练习档案。请从正式 main.py 启动。', 'failed')
    parts = text.strip().split(maxsplit=1)
    command = parts[0].lower()
    argument = parts[1].strip() if len(parts) > 1 else ''
    try:
        if command == '/practices' and not argument:
            records = repository.recent()
            if not records:
                return operation_reply('还没有练习档案。让桌宠出题即可开始记录。\n' + HELP)
            return operation_reply('最近的练习档案（最多20条）：\n\n' + '\n\n'.join(
                f"**{record['topic']}** — {STATUS_LABELS[record['status']]}\n题目：{record['question']}\n编号：`{record['archive_id']}`\n时间：{record['created_at']}"
                for record in records))
        if command == '/practice' and argument:
            record = repository.read(argument)
            attempts = record['attempts']
            statuses = {'pending': '等待批改或批改中', 'assessed': '已批改', 'failed': '批改失败，答案已保存'}
            attempt_text = '\n\n'.join(
                f"### 第 {item['attempt_number']} 次作答\n作答编号：{item['attempt_id']}\n状态：{statuses[item['status']]}\n你的答案：\n{item['answer']}\n\nAI 批改：\n{item['feedback'] or '尚无批改结果'}"
                for item in attempts)
            entries = '\n\n'.join(f"### {KINDS.get(item['kind'], item['kind'])}\n{item['text']}" for item in record['entries'])
            if attempt_text:
                # 新作答已按次数展示；保留原题、旧版记录和补讲，不重复展示新明细。
                entries = '\n\n'.join(f"### {KINDS.get(item['kind'], item['kind'])}\n{item['text']}"
                                      for item in record['entries'] if not item['source_key'].startswith('attempt:'))
                entries += '\n\n' + attempt_text
            return operation_reply(f"练习编号：`{record['archive_id']}`\n状态：{STATUS_LABELS[record['status']]}\n出题要求：{record['topic']}\n结束原因：{record['end_reason'] or '尚未结束'}\n\n{entries}")
        if command == '/practice-close' and not argument:
            if not active_id:
                return operation_reply('当前会话没有正在进行的练习。', 'needs_clarification')
            if repository.read(active_id)['thread_id'] != thread_id:
                return operation_reply('练习与当前会话不匹配。', 'failed')
            repository.finish(active_id)
            return operation_reply('已结束当前练习，原题、作答与 AI 回复仍保留在档案中。')
        return operation_reply(HELP, 'needs_clarification')
    except (KeyError, ValueError):
        return operation_reply('档案编号无效、档案不属于当前用户或练习已经结束。\n' + HELP, 'needs_clarification')
