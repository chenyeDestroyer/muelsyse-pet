"""Raw current-session context for greetings and the legacy chat entry point."""
from contextlib import closing
import json

from session_repository import SessionRepository


class _CapturedMemoryRepository:
    """Freeze only the selected read view; writes still reach the real repository."""

    def __init__(self, repository, session_id, question, context):
        self._repository = repository
        self._memory_key = (session_id, question)
        self._memory_context = context

    def __getattr__(self, name):
        return getattr(self._repository, name)


class _MemoryReadView:
    """Read original messages in one SQLite snapshot before starting a worker."""

    def __init__(self, repository, session_id):
        with closing(repository.connect()) as db:
            db.execute('BEGIN')
            row = db.execute('SELECT * FROM sessions WHERE user_id=? AND session_id=?',
                             (repository.user_id, session_id)).fetchone()
            if row is None:
                raise KeyError('会话不存在或不属于当前用户')
            self.session = dict(row)
            self.rows = [dict(r) for r in db.execute(
                "SELECT role,text FROM session_messages WHERE user_id=? AND session_id=? "
                "AND role IN ('你','缪尔赛思') ORDER BY position", (repository.user_id, session_id))]

    def get(self, session_id):
        return self.session

    def messages(self, session_id):
        return self.rows


def capture_memory(repository, session_id, question, *, include_current=False):
    if not include_current:
        return _CapturedMemoryRepository(repository, session_id, question, '{}')
    view = _MemoryReadView(repository, session_id) if isinstance(repository, SessionRepository) else repository
    return _CapturedMemoryRepository(repository, session_id, question,
                                     memory_context(view, session_id, question))


def clipped(text, limit):
    if len(text) <= limit:
        return text
    half = max(1, (limit - 12) // 2)
    return text[:half] + '\n[中间省略]\n' + text[-half:]


def topic_preview(repository, session):
    """UI preview only; this does not create or persist a conversation summary."""
    questions = [m['text'] for m in repository.messages(session['session_id']) if m['role'] == '你']
    return '用户话题摘录：' + '；'.join(clipped(text, 100) for text in questions[-2:]) if questions else ''


def memory_context(repository, current_id, question, *, include_current=True):
    if not include_current:
        return '{}'
    if isinstance(repository, _CapturedMemoryRepository) and repository._memory_key == (current_id, question):
        return repository._memory_context
    repository.get(current_id)
    rows = [{'role': m['role'], 'text': m['text']} for m in repository.messages(current_id)
            if m['role'] in ('你', '缪尔赛思')]
    if rows and rows[-1]['role'] == '你' and rows[-1]['text'] == question:
        rows = rows[:-1]
    return json.dumps({'current_session_messages': rows}, ensure_ascii=False)
