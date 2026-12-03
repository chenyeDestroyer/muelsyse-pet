"""会话输入控制；后台执行保持由AppRuntime、原业务工具与DurableContext负责。"""
import time
from uuid import uuid4

from companion_harness.jobs import JobConflict
from text_attachments import decode_attachments


class ConversationControl:
    def submit(self, session_id, message, image=None, attachments=None, *, task_action='auto', job_id=None,
               expected_revision=None, command_id=None, input_mode='auto', expected_run_id=None, executor=None, selected_skill_ids=None):
        if input_mode not in ('auto','queue','steer'): raise ValueError('输入处理方式无效')
        if not isinstance(message,str) or not (message.strip() or image or attachments):
            raise ValueError('请输入消息或添加附件')
        if task_action not in ('auto','new','resume','restart'): raise ValueError('任务动作无效')
        if input_mode=='steer' and task_action!='auto':
            raise JobConflict('调整当前工作与显式新建/恢复动作不能同时使用')
        if task_action=='resume' and (image or attachments):
            raise JobConflict('原样恢复不接收新附件；新增资料请使用自然续聊调整要求')
        decode_attachments(attachments)
        if image is not None and (not isinstance(image,dict) or set(image)!={'content_base64'}):
            raise ValueError('图片参数无效')
        body = dict(message=message, image=image, attachments=attachments, task_action=task_action,
                    job_id=job_id, expected_revision=expected_revision, command_id=command_id or uuid4().hex,
                    _requested_input_mode=input_mode)
        with self._lock:
            session=self.repository.get(session_id)
            if selected_skill_ids:
                body['selected_skill_ids'] = list(dict.fromkeys(selected_skill_ids))
            if executor is not None and executor not in ('single', 'multi'):
                raise ValueError('未知的 Agent 架构')
            body['executor'] = executor or session.get('executor', 'multi')
            if session['archived']: raise ValueError('请先恢复归档会话再继续聊天')
            # 完成后的重复输入也命中队列记录，不能再创建一个新工作。
            existing = self.inputs.list(session_id,states=('done','cancelled','blocked',*self.inputs.OPEN))
            old = next((row for row in existing if row['command_id']==body['command_id']),None)
            if old:
                if old['body'].get('selected_skill_versions'):
                    body['selected_skill_versions'] = old['body']['selected_skill_versions']
                if executor is None:
                    body['executor'] = old['body'].get('executor', 'multi')
                if 'executor' not in old['body']:
                    body.pop('executor')
                item,_=self.inputs.enqueue(session_id,body,old['mode'],old['target_run_id'],old['target_job_id'])
                return item['target_run_id'] if item['mode']=='steer' else item['input_id']
            if self.jobs.command(body['command_id']):
                immediate=dict(body);immediate.pop('_requested_input_mode')
                return self._submit_now(session_id,**immediate)
            if selected_skill_ids:
                registry = self.harness.project_skills(session_id)
                body['selected_skill_versions'] = {k: registry.get(k).content_sha256 for k in body['selected_skill_ids']}
                if task_action=='resume':
                    raise JobConflict('原样恢复使用先前技能；更改技能请发送新请求')
            active=self._active_run
            if expected_run_id is not None and (not active or active['run_id']!=expected_run_id or active['session_id']!=session_id):
                raise JobConflict('调整目标已经结束或变化，请刷新后重试')
            if input_mode=='steer' and (not active or active['session_id']!=session_id):
                raise JobConflict('只能调整当前会话正在执行的任务')
            if active:
                if (task_action=='resume' and job_id==active['job_id'] and active['session_id']==session_id):
                    return active['run_id']
                mode=input_mode if active['session_id']==session_id else 'queue'
                if mode == 'auto' and body['executor'] != active.get('executor', 'multi'):
                    mode = 'queue'
                if mode=='auto' and task_action!='auto':mode='queue'
                target=self._job_claim.job['job_id'] if self._job_claim else active['job_id']
                item,created=self.inputs.enqueue(session_id,body,mode,active['run_id'],target)
                if created:
                    self._publish('input_queued',self.inputs.public(item),session_id,active['run_id'])
                    if mode=='steer': self._run_control.stop('steer')
                    elif mode=='auto': self._run_control.notify_input()
                return active['run_id'] if mode=='steer' else item['input_id']
            body.pop('_requested_input_mode')
            return self._submit_now(session_id,**body)

    def pending_inputs(self, session_id):
        self.repository.get(session_id)
        return [self.inputs.public(row) for row in self.inputs.list(session_id,states=(*self.inputs.OPEN,'blocked'))]

    def cancel_input(self, session_id, input_id):
        with self._lock:
            self.repository.get(session_id)
            item=self.inputs.get(input_id)
            if not item or item['session_id']!=session_id: raise JobConflict('输入不属于当前会话')
            if not self.inputs.transition(input_id,'cancelled',allowed=('pending','queued','held','blocked')):
                raise JobConflict('该输入已开始处理，不能取消队列项')
            self._publish('input_cancelled',self.inputs.public(self.inputs.get(input_id)),session_id)
            return {'cancelled':True,'input_id':input_id}

    def resume_queue(self, session_id):
        with self._lock:
            self.repository.get(session_id)
            if self._active_run: raise JobConflict('当前仍有执行中的工作')
            for item in self.inputs.list(session_id,states=('held','pending')):
                self.inputs.transition(item['input_id'],'queued',allowed=(item['state'],))
            self._queue_storage_failed=False
            return self._dispatch_input(session_id)

    def _pending_live_inputs(self, run_id):
        return self.inputs.list(states=('pending',),target_run=run_id)

    def _resolve_live_input(self, item, mode):
        with self._lock:
            if not self._active_run or self._active_run['run_id']!=item['target_run_id']:
                self.inputs.transition(item['input_id'],'held',allowed=('pending',),error='target_changed')
                return False
            if mode not in ('queue','steer'):
                if not self.inputs.transition(item['input_id'],'held',allowed=('pending',),error='routing_failed'):
                    return False
                self._run_control.stop('input_ambiguous')
                self._publish('input_blocked',self.inputs.public(self.inputs.get(item['input_id'])),item['session_id'])
                return True
            if not self.inputs.transition(item['input_id'],'queued' if mode=='queue' else 'steer',allowed=('pending',),resolved_mode=mode):
                return False
            self._publish('input_routed',self.inputs.public(self.inputs.get(item['input_id'])),
                          item['session_id'],item['target_run_id'])
            if mode=='steer': self._run_control.stop('steer')
            return True

    def _dispatch_input(self, session_id=None):
        """仅在旧worker归还所有权后启动；steer优先，普通消息FIFO。"""
        with self._lock:
            if self._active_run or self.side.active_run is not None or getattr(self,'_queue_storage_failed',False): return None
            rows=self.inputs.list(session_id,states=('steer','queued'))
            if not rows:return None
            item=next((row for row in rows if row['state']=='steer'),rows[0])
            if not self.inputs.transition(item['input_id'],'dispatching',allowed=(item['state'],)):return None
            body=dict(item['body'])
            body.pop('_requested_input_mode', None)
            try:
                previous=self.jobs.command(body['command_id'])
                if previous:
                    known=self.jobs.get(previous['job_id'],item['session_id'])
                    attempt=next(a for a in known['attempts'] if a['run_id']==previous['run_id'])
                    if attempt['status']=='completed':
                        self.inputs.transition(item['input_id'],'done',allowed=('dispatching',))
                        return self._dispatch_input(session_id)
                    raise JobConflict('该输入已有执行尝试，请恢复对应job，不能当新输入重放')
                if item['state']=='steer' or (item['resolved_mode']=='steer' and item['target_job_id']):
                    old=self.jobs.get(item['target_job_id'],item['session_id'])
                    body.update(task_action='steer',job_id=old['job_id'],expected_revision=old['revision'])
                run_id=self._submit_now(item['session_id'],**body,_run_id=item['input_id'])
                self.inputs.transition(item['input_id'],'running',allowed=('dispatching',))
                self._publish('input_started',self.inputs.public(self.inputs.get(item['input_id'])),item['session_id'],run_id)
                return run_id
            except Exception as error:
                self.inputs.transition(item['input_id'],'blocked',allowed=('dispatching',),error=type(error).__name__)
                self.inputs.hold(None,'queue_start_failed')
                self._publish('input_blocked',self.inputs.public(self.inputs.get(item['input_id'])),item['session_id'])
                return None

    def _settle_inputs(self, run_id, control):
        """终态公开为空闲之前结清旧run；同步done监听者可立即开启下一轮。"""
        try:
            item=self.inputs.get(run_id)
            if item:self.inputs.transition(run_id,'done',allowed=('running','dispatching'))
            if control and control.stop_reason in ('user','input_ambiguous'):
                self.inputs.hold(None,'user_stopped',target_run=run_id)
            else:
                for pending in self.inputs.list(states=('pending',),target_run=run_id):
                    self.inputs.transition(pending['input_id'],'queued',allowed=('pending',))
            return True
        except Exception:
            first=not getattr(self,'_queue_storage_failed',False)
            self._queue_storage_failed=True
            if first:self._publish('task',{'text':'待办状态保存失败，已暂停自动派发；请核对存储后明确继续队列。'},
                                   getattr(control,'session_id',None),run_id)
            return False

    def _after_worker(self, run_id, control):
        with self._lock:
            if not self._settle_inputs(run_id,control):return
            if control and control.stop_reason in ('user','input_ambiguous'):return
            if self._active_run:return
            self._dispatch_input()

    def wait_idle(self, timeout=10):
        deadline=time.monotonic()+timeout
        while True:
            remaining=deadline-time.monotonic()
            if remaining<=0:return not self.busy
            worker=self._thread
            if worker:worker.join(min(remaining,.1))
            with self._lock:
                main_idle = self._thread is worker and not self._active_run and (not worker or not worker.is_alive())
            if main_idle:
                # The side worker needs this lock to publish its terminal event.
                if not self.side.wait_idle(max(0,deadline-time.monotonic())):return False
                with self._lock:
                    if self._thread is worker and not self._active_run and not self.side.active_run:return True
