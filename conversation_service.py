"""会话保存入口：统一写入策略，沿用两种仓库的字段、事务和旧数据。

正式入口的Agent账本引用公共正文；独立实验继续使用自己的完整账本。
"""


class SessionConversation:
    """界面/侧栏保存适配器；兼容SessionRepository和SideRepositoryAdapter。"""
    def __init__(self, repository):
        self.repository = repository

    def user(self, session_id, text, *, image_ref='', attachments=None):
        options = {}
        if image_ref:
            options['image_ref'] = image_ref
        if attachments is not None:
            options['attachments'] = attachments
        return self.repository.append(session_id, '你', text, **options)

    def reply(self, session_id, text):
        # 保留旧入口的最后一条同文去重语义；不按正文合并不同轮用户消息。
        history = self.repository.messages(session_id)
        if not history or history[-1]['role'] != '缪尔赛思' or history[-1]['text'] != text:
            return self.append_reply(session_id, text)

    def append_reply(self, session_id, text):
        """兼容旧执行器本来要求逐次追加的路径，不擅自改变其去重行为。"""
        return self.repository.append(session_id, '缪尔赛思', text)

    def reply_if_missing(self, session_id, user_position, text):
        """异常交付仅补缺：本轮已提交正文时，不再追加带中断标记的副本。"""
        history = self.repository.messages(session_id)
        for row in history:
            if row['position'] > user_position and row['role'] not in ('你','系统') and row['text'].strip():
                return row
        self.reply(session_id,text)
        return None

    def finish_reply(self, session_id, user_position, text):
        """终态交付遵守已提交正文；失败包装与正文冲突时单独显示系统提示。"""
        saved = self.reply_if_missing(session_id,user_position,text)
        conflict = saved is not None and saved['text'] != text
        if conflict:
            self.system(session_id,'回答正文已保存，但后续执行或交付出现异常。请查看执行记录，避免重复提交已执行的操作。')
        return (saved['text'] if saved else text), conflict

    def system(self, session_id, text):
        return self.repository.append(session_id, '系统', text)

    def delivery(self, session_id, user_position, usage, stages):
        positions = [m['position'] for m in self.repository.messages(session_id)
                     if m['position'] > user_position and m['role'] != '你']
        for position in positions:
            self.repository.save_delivery(session_id, position, usage, stages)
        return positions


class AgentConversation:
    """Agent消息登记入口；ConversationStore选择独立正文或正式公共来源。"""
    def __init__(self, store):
        self.store = store

    def user(self, thread_id, text, message_id=None):
        return self.store.add_user(thread_id, text, message_id=message_id)

    def reply(self, thread_id, user_message_id, text, *, speaker_id='', execution_result=None, supervisor_history=None):
        history = {} if supervisor_history is None else {'supervisor_history': supervisor_history}
        return self.store.add_assistant(thread_id, user_message_id, text,
            speaker_id=speaker_id, execution_result=execution_result, **history)

    def delivery(self, thread_id, user_message_id, usage, stages, *, context_manifest_ids=None):
        return self.store.save_delivery_metadata(thread_id, user_message_id, usage, stages,
                                                context_manifest_ids=context_manifest_ids)

    def import_history(self, thread_id, history):
        """接续已提交历史；正式库仅登记引用，独立沙箱仍导入原文。"""
        previous_user = None
        for row in history:
            if row['role'] == '你':
                previous_user = self.user(thread_id, row['text'], message_id='ui-' + str(row['position']))
            elif row['role'] != '系统' and previous_user is not None:
                if self.store.reply_for(thread_id, previous_user['message_id']) is None:
                    if getattr(self.store, 'transcript', None):
                        self.store.add_assistant(thread_id,previous_user['message_id'],row['text'],
                            speaker_id='legacy:' + row['role'],source_position=row['position'])
                    else:
                        self.reply(thread_id, previous_user['message_id'], row['text'], speaker_id='legacy:' + row['role'])
                previous_user = None
