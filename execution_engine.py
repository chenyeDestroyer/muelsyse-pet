"""Synchronous LangGraph execution shared by desktop and localhost browser."""
import json
import os
from pathlib import Path
import traceback
from conversation_service import SessionConversation
from dotenv import load_dotenv
from langchain_core.messages import HumanMessage
from langchain_core.exceptions import OutputParserException  # 区分生成内容格式错误与 API 连接错误。
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.sqlite import SqliteSaver
from conversation_graph import build_graph
from execution_trace import GraphTrace
from session_memory import memory_context
from task_queue import TASK_LABELS
from vision_service import image_data_url
from web_search_service import BaiduSearch
from text_attachments import attachment_context
from practice_repository import PracticeRepository
from pet_config import get_learning_settings

DB_PATH = Path(__file__).resolve().parent / 'data' / 'conversations.sqlite'


class DeferredVisionModel:
    """Create a separate image model only if the graph actually visits vision."""

    def __init__(self, factory):
        self.factory = factory
        self.model = None

    def invoke(self, messages):
        if self.model is None:
            self.model = self.factory()
        return self.model.invoke(messages)


def error_message(error):
    """传入：执行异常；返回：安全的用户提示；作用：按错误类别解释失败，不展示原始模型内容或密钥。"""
    if isinstance(error, OutputParserException):  # 模型有返回，但内容未通过解析器的格式或字段校验。
        return '模型返回的任务数据格式不正确（OutputParserException），本轮未完成。请重试；代码位置见 data/last_error.txt。'  # 不误导用户修改密钥或网络。
    if isinstance(error, TypeError):
        return '程序处理返回数据时出现 TypeError。请查看项目 data/last_error.txt 中的代码位置。'
    status = getattr(error, 'status_code', None)
    detail = f'，HTTP {status}' if isinstance(status, int) else ''
    return f'模型调用失败：{type(error).__name__}{detail}。请检查地址、密钥、模型名和网络'


def interrupted_answer(text):
    return '【本轮执行中断，以下为已生成内容】\n\n' + text


def append_assistant_once(repository, session_id, answer):
    SessionConversation(repository).reply(session_id, answer)


def execute_request(message, repository=None, session_id=None, thread_id=None, emit=None, image_ref='', attachment_ids=None, reference_context='', _dependencies=None):
    """Emit ``(type, data)`` records; persist one assistant reply after success."""
    emit = emit or (lambda kind, data: None)
    deps = _dependencies or {}
    env_loader = deps.get('load_dotenv', load_dotenv)
    model_factory = deps.get('ChatOpenAI', ChatOpenAI)
    saver_factory = deps.get('SqliteSaver', SqliteSaver)
    graph_factory = deps.get('build_graph', build_graph)
    db_path = Path(deps.get('DB_PATH', DB_PATH))
    env_loader(Path(__file__).with_name('.env'), override=False)
    base_url = os.getenv('OPENAI_BASE_URL', '').strip().rstrip('/')
    api_key = os.getenv('OPENAI_API_KEY', '').strip()
    model_name = os.getenv('OPENAI_MODEL', '').strip()
    thread_id = thread_id or os.getenv('CHAT_THREAD_ID', 'muelsyse-default').strip() or 'muelsyse-default'
    emit('start', {'message': message})
    if not all((base_url, api_key, model_name)):
        text = '请先在设置中填写 OPENAI_BASE_URL、OPENAI_API_KEY 和 OPENAI_MODEL'
        emit('error', {'message': text})
        return {'error': text}
    trace = GraphTrace(emit)
    answer = ''
    try:
        model = model_factory(model=model_name, base_url=base_url, api_key=api_key, timeout=20,
                              max_retries=0, default_headers={'Accept-Encoding': 'identity'})
        from vision_config import resolve_vision_config
        vision_config=resolve_vision_config(require_key=False)
        vision_base,vision_key,vision_name=(vision_config['base_url'],vision_config['api_key'],vision_config['model'])
        vision_model = model
        if (vision_base, vision_key, vision_name) != (base_url, api_key, model_name):
            def create_vision_model():
                configured=resolve_vision_config()
                return model_factory(model=configured['model'],base_url=configured['base_url'],
                    api_key=configured['api_key'],timeout=30,max_retries=0,
                    default_headers={'Accept-Encoding': 'identity'})
            vision_model=DeferredVisionModel(create_vision_model)
        image_loader = None
        if repository is not None and session_id:
            image_loader = lambda ref: image_data_url(repository.user_id, session_id, ref)
        search_key = os.getenv('BAIDU_SEARCH_API_KEY', '').strip()
        search_backend = deps.get('search_backend')
        if search_backend is None and search_key:
            search_backend = BaiduSearch(search_key)
        db_path.parent.mkdir(parents=True, exist_ok=True)
        config = {'configurable': {'thread_id': thread_id}}
        active_index = None
        streamed_task = False
        streamed_text = ''
        task_status = None
        inputs = {'messages': [HumanMessage(content=message)], 'memory_context': '', 'attachment_context': '',
                  'reference_context': reference_context,
                  'incoming_image_id': image_ref or ''}
        if repository is not None:
            if repository.get(session_id)['thread_id'] != thread_id:
                raise ValueError('会话身份不匹配')
            inputs['memory_context'] = memory_context(repository, session_id, message)
            if attachment_ids:
                inputs['attachment_context'] = attachment_context(repository.attachments(session_id, attachment_ids))
        if inputs['memory_context']:
            memory = json.loads(inputs['memory_context'])
            trace.has_memory = any(memory.get(key) for key in ('current_session_messages',))

        def display(text):
            nonlocal answer
            if isinstance(text, str) and text:
                answer += text
                emit('chunk', {'text': text})

        def on_search(phase, **data):
            query = data.get('query', '')
            trace.record('search', 'running', trace.active_index, phase=phase,
                         query=query, sources=[{'title': source['title'], 'url': source['url']}
                                               for source in data.get('sources', [])],
                         output_preview=data.get('error', ''))
            if phase == 'start':
                emit('task', {'text': f'正在搜索：{query}'})
            elif phase == 'error':
                emit('task', {'text': '搜索未完成，正在说明可确认的信息'})

        from companion_harness.store_backend import using_mysql
        if using_mysql() and saver_factory is SqliteSaver:
            from langgraph.checkpoint.mysql.pymysql import PyMySQLSaver
            from companion_harness.graph_storage import mysql_uri, register_thread
            checkpoint_context = PyMySQLSaver.from_conn_string(mysql_uri())
            config['configurable']['thread_id'] = register_thread(db_path, thread_id)
        else:
            checkpoint_context = saver_factory.from_conn_string(str(db_path))
        with checkpoint_context as checkpointer:
            practice_store = deps.get('practice_repository')
            if practice_store is None and repository is not None:
                learning_path, _ = get_learning_settings()
                practice_store = PracticeRepository(learning_path, repository.user_id)
            graph = (graph_factory(model, checkpointer, vision_model=vision_model, image_loader=image_loader,
                                   search_backend=search_backend, on_search=on_search, practice_repository=practice_store,
                                   on_note_event=trace.note_operation)  # Loop 子操作接入同一轨迹，实时通知界面并由 runtime 保存。
                     if graph_factory is build_graph else graph_factory(model, checkpointer))
            for mode, data in graph.stream(inputs, config=config, stream_mode=['messages', 'updates']):
                if mode == 'updates':
                    dispatched = data.get('dispatch')
                    if dispatched and 'active_task_index' in dispatched:
                        index = dispatched['active_task_index']
                        if index != active_index:
                            active_index = index
                            streamed_task = False
                            streamed_text = ''
                            total = dispatched['task_total']
                            label = TASK_LABELS[dispatched['intent']]
                            emit('task', {'text': f'正在执行 {index + 1}/{total}：{label}'})
                            if total > 1:
                                phrases = {'chat': '陪你聊聊这部分', 'study': '帮你把这部分讲清楚',
                                           'practice': '给你出一道练习题', 'judge': '看看你对这道题的理解',
                                           'save_note': '整理并保存这部分内容',
                                           'manage_notes': '查看你要的笔记内容', 'manage_learning': '处理这项学习记录请求'}
                                phrases['vision'] = '看看你发来的图片'
                                phrases['list_practices'] = '查看你的练习档案'
                                phrases['study_plan'] = '处理学习计划'
                                display(('好，我先' if not answer else '\n\n接下来，我') + phrases[dispatched['intent']] + '。\n\n')
                    for node_name, update in data.items():
                        if not update:
                            continue
                        trace.update(node_name, update)
                        task_status = update.get('task_status', task_status)
                        messages = update.get('messages', [])
                        if messages:
                            if (node_name == 'vision' and active_index is not None
                                    and any(active_index in (task.get('inputs_from') or [])
                                            for task in trace.tasks[active_index + 1:])):
                                continue  # 识图材料已进入 task_results，等待依赖它的节点作最终说明。
                            final_text = messages[-1].content
                            if node_name in ('tutor', 'companion', 'inquiry') and streamed_task:
                                if isinstance(final_text, str) and final_text.startswith(streamed_text):
                                    display(final_text[len(streamed_text):])
                                continue
                            display(final_text)
                    continue
                chunk, metadata = data
                if metadata.get('langgraph_node') not in ('tutor', 'companion', 'inquiry'):
                    continue
                if 'web_search_decision' in (metadata.get('tags') or []):
                    continue
                if isinstance(chunk.content, str) and chunk.content:
                    streamed_task = True
                    streamed_text += chunk.content
                    display(chunk.content)
        if not answer.strip():
            raise ValueError('接口没有返回可显示的文本')
        if repository is not None:
            SessionConversation(repository).append_reply(session_id, answer)
        if task_status == 'waiting':
            emit('task', {'text': '等待你补充信息，剩余任务已保留'})
        elif task_status == 'failed':
            emit('task', {'text': '任务执行未完成，后续任务已停止'})
        result = {'answer': answer, 'task_status': task_status or 'complete'}
        emit('done', result)
        return result
    except Exception as error:
        lines = [type(error).__name__]
        lines.extend(f'{Path(frame.filename).name}:{frame.lineno} in {frame.name}'
                     for frame in traceback.extract_tb(error.__traceback__))
        try:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            (db_path.parent / 'last_error.txt').write_text('\n'.join(lines), encoding='utf-8')
        except OSError:
            pass
        text = error_message(error)
        if repository is not None and answer.strip():
            try:
                append_assistant_once(repository, session_id, interrupted_answer(answer))
            except Exception:
                pass  # The runtime still releases the UI and reports persistence failures.
        trace.record('error', 'failed', trace.active_index, output_preview=text)
        emit('error', {'message': text, 'partial_answer': answer, 'task_status': 'failed'})
        return {'error': text, 'partial_answer': answer, 'task_status': 'failed'}


def demo_runner(message, repository=None, session_id=None, thread_id=None, emit=None, image_ref='', attachment_ids=None, reference_context=''):
    """Offline UI fixture; deliberately identifies itself as a demonstration."""
    emit = emit or (lambda kind, data: None)
    emit('start', {'message': message})
    demo_intents = ('chat', 'study', 'practice', 'save_note', 'manage_notes', 'manage_learning')
    tasks = [{'intent': intent, 'instruction': TASK_LABELS[intent], 'inputs_from': [i - 1] if i else []}
             for i, intent in enumerate(demo_intents)]
    trace = GraphTrace(emit)
    trace.update('classify_intent', {'tasks': tasks, 'task_results': [], 'task_status': 'running'})
    fragments = ['【离线演示】陪伴：辛苦了，我们慢慢来。', '讲解：Python 的 self 指向当前实例。',
                 '练习：写一个保存 name 的 Student 类。', '保存笔记：演示回执，未写入真实笔记。',
                 '笔记检索：演示返回「Python 类基础」。', '学习记录：演示返回「self 待复习」。']
    results = []
    for index, task in enumerate(tasks):
        trace.update('dispatch', {'active_task_index': index})
        emit('task', {'text': f'正在执行 {index + 1}/6：{TASK_LABELS[task["intent"]]}'})
        text = ('\n\n' if index else '') + fragments[index]
        emit('chunk', {'text': text})
        results.append({'index': index, 'text': fragments[index]})
        trace.update(('companion', 'tutor', 'inquiry', 'save_note', 'manage_notes', 'manage_learning')[index],
                     {'task_results': list(results), 'task_status': 'running'})
    answer = '\n\n'.join(fragments)
    if repository is not None:
        SessionConversation(repository).append_reply(session_id, answer)
    result = {'answer': answer, 'task_status': 'complete'}
    emit('done', result)
    return result
