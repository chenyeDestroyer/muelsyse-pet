"""默认收起的真实执行记录。只展示程序事件，不展示模型内部思维。"""

from PySide6.QtWidgets import QFrame, QPushButton, QTextBrowser, QVBoxLayout


def describe_trace(record):
    """传入公开轨迹字典；返回纯文本说明；不渲染笔记中的 HTML 或模型内部推理。"""
    if record.get('event') == 'note_loop':  # 子操作单独显示，不误报主任务已经完成。
        phase = record.get('phase', '')  # 操作阶段来自程序回调。
        if phase == 'search_start':  # 搜索前显示查询词和检索器类型。
            return f"笔记搜索：{record.get('query', '')}（{record.get('mode', '')}）"  # 返回纯文字。
        if phase == 'search_result':  # 搜索结果只公开数量，正文仍需读取。
            return f"笔记搜索结果：{record.get('query', '')}，{record.get('count', '0')} 条"  # 不显示原始材料。
        if phase in ('read_start', 'read_result'):  # 先显示编号，成功后显示实际标题。
            return f"{'已读取笔记' if phase == 'read_result' else '正在读取'}：{record.get('title', '')} [{record.get('note_id', '')}]" + ('（正文已截断）' if record.get('truncated') == 'True' else '')  # 截断必须明确提示。
        if phase == 'tool_error':  # 工具失败可由模型修正，不等于本轮已经结束。
            return f"笔记工具未完成：{record.get('message', '')}"  # 使用已脱敏提示。
        if phase == 'stop':  # 程序给出真正的停止原因。
            return f"笔记查询停止（{record.get('reason', '')}）：{record.get('message', '')}"  # 不猜测内部思考。
    kind = record.get('kind') or record.get('event') or record.get('type') or ''
    label = record.get('label') or record.get('title') or record.get('node') or ''
    status = record.get('status', '')
    headings = {'plan': '已生成任务清单', 'start': '开始执行', 'complete': '执行完成', 'task_start': '开始执行',
                'task_done': '执行完成', 'task_end': '执行结果',
                'clarification': '等待补充', 'error': '执行失败', 'memory': '记忆来源'}
    text = headings.get(kind, kind or '执行记录') + (' · ' + str(label) if label else '')
    if status:
        statuses = {'running': '执行中', 'pending': '待执行', 'complete': '已完成',
                    'success': '已完成', 'waiting': '等待补充', 'failed': '失败'}
        text += '  [' + statuses.get(status, str(status)) + ']'
    for key, caption in [('instruction', '要求'), ('input_sources', '输入来源'),
                         ('inputs_from', '前置任务'), ('result_preview', '结果摘要'),
                         ('dependencies', '前置任务'), ('output_preview', '结果摘要'),
                         ('preview', '结果摘要'), ('message', '说明')]:
        value = record.get(key)
        if value not in (None, '', []):
            if isinstance(value, list):
                value = '、'.join(str(item.get('label', '')) if isinstance(item, dict) else str(item) for item in value)
            text += '\n' + caption + '：' + str(value)[:500]
    if isinstance(record.get('tasks'), list):
        text += '\n' + ' → '.join(str(task.get('label') or task.get('intent') or '') for task in record['tasks'])
    return text


class ExecutionPanel(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('executionPanel')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(5)
        self.toggle = QPushButton('执行过程 · 展开')
        self.toggle.setCheckable(True)
        self.toggle.toggled.connect(self.set_expanded)
        self.details = QTextBrowser()
        self.details.setOpenLinks(False)
        self.details.setMaximumHeight(165)
        self.details.setMinimumHeight(95)
        self.details.hide()
        layout.addWidget(self.toggle)
        layout.addWidget(self.details)
        self.records = []

    def set_expanded(self, expanded):
        self.details.setVisible(expanded)
        self.toggle.setText('执行过程 · ' + ('收起' if expanded else '展开'))

    def reset(self, records=()):
        self.records = list(records)[-80:]
        self.toggle.setChecked(False)
        self._render()

    def append(self, record):
        self.records.append(record)
        self.records = self.records[-80:]
        self._render()

    def _render(self):
        self.details.setPlainText('\n\n'.join(describe_trace(record) for record in self.records) or '发送消息后，这里会显示实际执行的任务。')
        bar = self.details.verticalScrollBar()
        bar.setValue(bar.maximum())
