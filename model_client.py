"""Qt signals around the shared synchronous executor (legacy API retained)."""
from pathlib import Path
from threading import Thread
from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver
from PySide6.QtCore import QObject, Signal
from conversation_graph import build_graph
from execution_engine import execute_request
from session_memory import capture_memory

DB_PATH = Path(__file__).resolve().parent / 'data' / 'conversations.sqlite'


class ModelClient(QObject):
    chunk_received = Signal(str)
    succeeded = Signal(str)
    failed = Signal(str)
    task_progress = Signal(str)
    sessions_changed = Signal()
    trace_received = Signal(dict)

    def set_session(self, repository, session_id):
        session = repository.get(session_id)
        self.repository = repository
        self.session_id = session_id
        self.thread_id = session['thread_id']

    def ask(self, message):
        context = (getattr(self, 'repository', None), getattr(self, 'session_id', None), getattr(self, 'thread_id', None))
        if context[0] is not None and context[1] is not None:
            context = (capture_memory(context[0], context[1], message), *context[1:])
        Thread(target=self._request, args=(message, *context), daemon=True).start()

    def _request(self, message, repository=None, session_id=None, request_thread=None):
        def emit(kind, data):
            if kind == 'chunk':
                self.chunk_received.emit(data['text'])
            elif kind == 'task':
                self.task_progress.emit(data['text'])
            elif kind == 'trace':
                self.trace_received.emit(data)
            elif kind == 'done':
                if repository is not None:
                    self.sessions_changed.emit()
                self.succeeded.emit(data['answer'])
            elif kind == 'error':
                self.failed.emit(data['message'])
        return execute_request(message, repository, session_id, request_thread, emit,
                               _dependencies={'load_dotenv': load_dotenv, 'ChatOpenAI': ChatOpenAI,
                                              'SqliteSaver': SqliteSaver, 'build_graph': build_graph, 'DB_PATH': DB_PATH})
