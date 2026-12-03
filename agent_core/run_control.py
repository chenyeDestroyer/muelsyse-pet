"""A cooperative stop signal with cancellation on the real asyncio loop."""
import asyncio
from threading import Event, Lock


class RunControl:
    def __init__(self):
        self.stopped, self.lock = Event(), Lock()
        self.loop = self.task = None
        self.stop_reason = None
        self.input_source = self.input_handler = self.input_router = None
        self.input_goal = ''
        self.input_model = None
        self._input_lock = None
        self._wake = None

    def stop(self, reason='user'):
        if self.stop_reason != 'user':
            self.stop_reason = reason
        self.stopped.set()
        with self.lock:
            if self.loop and self.task and not self.task.done():
                self.loop.call_soon_threadsafe(self.task.cancel)

    def notify_input(self):
        with self.lock:
            if self.loop and self._wake:
                self.loop.call_soon_threadsafe(self._wake.set)

    async def boundary(self, model=None):
        """所有新模型/工具调用前检查输入；已开始的同步写仍按原回执逻辑收尾。"""
        self.check()
        if not self.input_source: return
        if self._input_lock is None: self._input_lock = asyncio.Lock()
        async with self._input_lock:
            for item in self.input_source():
                if self.input_router:
                    mode = await self.input_router(item)
                elif model is not None or self.input_model is not None:
                    from .live_inputs import route_input
                    try:
                        mode = await route_input(model if model is not None else self.input_model, self.input_goal, item)
                    except Exception:
                        accepted = self.input_handler(item, 'unresolved')
                        if accepted is False:
                            continue  # 分类期间已取消的输入不影响旧任务。
                        self.check()
                        raise
                else:
                    mode = 'queue'  # 非Agent兼容执行器没有语义模型，不伪造调整判断。
                self.input_handler(item, mode)
                self.check()

    async def next_event(self, queue):
        """让调度器等待后台事件时在有新输入时归还主循环，仍由边界处理器决定queue/steer。"""
        if not self.input_source:return await queue.get()
        if self.input_source():return None
        if self._wake is None:self._wake=asyncio.Event()
        self._wake.clear()
        item=asyncio.create_task(queue.get()); wake=asyncio.create_task(self._wake.wait())
        consumed = False
        try:
            done,_=await asyncio.wait((item,wake),return_when=asyncio.FIRST_COMPLETED)
            if item in done:
                consumed = True
                return item.result()
            return None
        finally:
            for task in (item,wake):
                if not task.done():task.cancel()
            await asyncio.gather(item,wake,return_exceptions=True)
            if not consumed and item.done() and not item.cancelled() and item.exception() is None:
                queue.put_nowait(item.result())

    def check(self):
        if self.stopped.is_set():
            raise asyncio.CancelledError()

    async def run(self, coroutine):
        with self.lock:
            self.loop = asyncio.get_running_loop()
            self.task = asyncio.current_task()
            self._wake = asyncio.Event()
        try:
            if self.stopped.is_set():
                coroutine.close()
                raise asyncio.CancelledError()
            return await coroutine
        finally:
            with self.lock:
                self.loop = self.task = None
