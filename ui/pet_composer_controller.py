"""精简输入条与已有聊天内核的接线；草稿不属于模型对话历史。"""
from companion_harness import store_backend as storage
from PySide6.QtCore import QObject


class PetComposerController(QObject):
    def __init__(self, pet):
        super().__init__(pet)
        self.pet, self.chat, self.composer = pet, pet.chat, pet.composer
        self.session_id = self.chat.session_id
        self.drafts = {}  # 会话编号 -> 文字与附件的内存快照，不是模型的记忆。
        self._loading = False
        self._submitting = False
        self.composer.draft_changed.connect(self._remember)
        self.composer.submitted.connect(self._submit)
        self.chat.request_started.connect(self._started)
        self.chat.client.succeeded.connect(lambda _: self.sync())
        self.chat.client.failed.connect(self._failed)
        if hasattr(self.chat, 'snapshot_loaded'):
            self.chat.snapshot_loaded.connect(self.sync)
            self.chat.client.event_received.connect(self._runtime_event)
        self.sync()

    def _remember(self):
        if not self._loading:
            if self.composer.has_draft():
                self.drafts[self.session_id] = self.composer.snapshot_draft()
            else:
                self.drafts.pop(self.session_id, None)

    def sync(self, snapshot=None):
        if self.pet.runtime is not None:
            snapshot = snapshot or self.pet.runtime.snapshot()
            session_id = snapshot['active_session_id']
            busy = snapshot.get('busy', False) or snapshot.get('side', {}).get('busy', False)
        else:
            session_id = self.chat.session_id
            busy = not self.chat.send_button.isEnabled()
        if session_id != self.session_id:
            self._remember()
            self.session_id = session_id
            self._loading = True
            try:
                self.composer.restore_draft(self.drafts.get(session_id, {'text': '', 'items': ()}))
                self.composer.set_error('')
            finally:
                self._loading = False
        self.composer.set_busy(busy)

    def _started(self):
        self.composer.set_error('')
        self.composer.set_busy(True)

    def _failed(self, message):
        self.sync()
        self.composer.set_error(message)

    def _runtime_event(self, event):
        if event.get('type') in ('side_start', 'side_done', 'side_error'):
            self.sync()  # 使用最新状态，不用旧结束通知把正在运行的新请求解锁。
        elif event.get('session_id') == self.session_id and event.get('type', '').startswith('input_'):
            self._input_notice(event.get('data') or {})
            self.sync()

    def _input_notice(self, item):
        labels = {'pending':'输入已接收，正在判断用途。', 'queued':'输入已排队，等待当前任务结束。',
                  'steer':'调整要求已接收，正在等待安全切换。', 'held':'输入已保留，请在完整聊天的任务记录中继续队列或取消。',
                  'blocked':'输入暂未执行，已保留在完整聊天的任务记录。', 'cancelled':'已取消待办。'}
        if item.get('state') in labels:
            self.composer.set_error(labels[item['state']])

    def _submit(self, message):
        if self._submitting:
            return
        self._submitting = True
        try:
            self._receive_submission(message)
        finally:
            self._submitting = False

    def _receive_submission(self, message):
        original = self.composer.snapshot_draft()
        target_session_id = self.session_id
        accepted_id = None
        if self.pet.runtime is not None:
            self.pet.runtime.refresh_selection()
        if self.pet.runtime is not None and self.pet.runtime.active_session_id != self.session_id:
            self.sync()
            self.composer.set_error('会话已切换，原草稿已保留在原会话，请重新发送。')
            return
        try:
            if self.pet.runtime is not None:
                # 明确指定草稿所属会话，网页刚好切换也不会写入另一个会话。
                payload = self.composer.attachment_draft.payload()
                snapshot = self.pet.runtime.snapshot()
                if snapshot.get('side', {}).get('busy'):
                    raise RuntimeError('侧边追问仍在执行，请稍后再发送。')
                if snapshot.get('busy') and original['items']:
                    raise ValueError('带附件的草稿请在当前任务结束后发送。')
                options = {'session_id': target_session_id, 'input_mode': 'auto'}
                run = snapshot.get('active_run') or {}
                if run.get('session_id') == target_session_id and run.get('run_id'):
                    options['expected_run_id'] = run['run_id']
                if payload['image'] is not None:
                    options['image'] = payload['image']
                if payload['attachments']:
                    options['attachments'] = payload['attachments']
                accepted_id = self.chat.client.ask(message, **options)
            else:
                # 旧课堂入口仍走原 ChatWindow 流程，避免绕过历史保存。
                if original['items']:
                    raise ValueError('附件请通过正式 main.py 桌宠入口发送；旧课堂入口仅支持文字，附件已保留。')
                if not self.chat.send_button.isEnabled():
                    raise RuntimeError('已有任务正在执行，请等待本轮完成')
                self.chat.input.setText(message)
                self.chat.send_message()
                if self.chat.status.text().endswith('请求未完成'):
                    raise RuntimeError('消息暂未接收，草稿已保留。')
        except (ValueError, RuntimeError, KeyError) as error:
            self.composer.set_error(str(error))
            self.sync()
            return
        except (OSError, *storage.Error) as error:
            self.composer.set_error(f'消息暂未接收（{type(error).__name__}），草稿已保留。')
            self.sync()
            return
        if self.session_id == target_session_id:
            self.composer.accept_submission(original['text'], original['items'])
            if accepted_id is not None:
                rows = self.pet.runtime.snapshot().get('queued_inputs', [])
                self._input_notice(next((row for row in rows if row['input_id'] == accepted_id), {}))
        else:
            # 接收途中切换会话，按发送时的编号清理A，保留B与新加入的草稿。
            saved = self.drafts.get(target_session_id)
            if saved is not None:
                sent_ids = {item.id for item in original['items']}
                remaining = tuple(item for item in saved['items'] if item.id not in sent_ids)
                text = '' if saved['text'] == original['text'] else saved['text']
                if text or remaining:
                    self.drafts[target_session_id] = {'text': text, 'items': remaining}
                else:
                    self.drafts.pop(target_session_id, None)
        self.sync()

