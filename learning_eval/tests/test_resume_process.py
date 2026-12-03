"""Kill only the Popen child created by this test, then recover from disk."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from companion_harness.jobs import JobStore
from companion_harness.workspace import ProjectWorkspace
from companion_harness.request_pipeline import run_turn
from agent_core.run_control import RunControl
from agent_core.durable import DurableContext
from .test_resume_execution import PausingModel


def worker(root, job_id, phase, kind):
    root = Path(root)
    store = JobStore(root/'jobs.sqlite', 'u')
    job = store.get(job_id, 's')
    ws = ProjectWorkspace(root/'work', 'u', 'p', 't')
    control = RunControl()
    if phase == 'resume-natural':
        current = store.get(job_id, 's')
        text = '接着处理已有资料，回答时补充操作核对情况。'
        pending = store.create('s','p','t',text,'natural-input', extra={
            'followup_candidates':[{'job_id':job_id,'revision':current['revision']}]})
        claim = store.claim(pending['job_id'],'s',pending['revision'],'natural-command')
        context = DurableContext(claim, control, 'followup', text)
    else:
        claim = store.claim(job_id, 's', job['revision'], phase)
        context = DurableContext(claim, control, 'resume' if phase == 'resume' else 'new', '继续原任务' if phase == 'resume' else job['original_text'])
        context.configure(ws, {'strategy':'fixture','character':ws.character_id,'protocol':1})

    def signal_and_wait():
        (root/'ready').write_text('ready', encoding='utf-8')
        time.sleep(120)

    original_put = store.put
    def put(identifier, key, value):
        if phase == 'kill-file' and key.startswith('note:') and value.get('status') == 'committed':
            signal_and_wait()  # Target published, commit receipt deliberately not saved.
        return original_put(identifier, key, value)

    original_create = ws.workflow.create
    def create(*args, **kwargs):
        result = original_create(*args, **kwargs)
        if phase == 'kill-sql':
            signal_and_wait()  # Business rows + SQL receipt committed; graph receipt not saved.
        return result

    async def execute():
        with context.bind(), patch.object(store, 'put', side_effect=put), patch.object(ws.workflow, 'create', side_effect=create):
            return await control.run(run_turn(ws, context.intent_text if phase == 'resume-natural' else job['original_text'], PausingModel(write_kind=kind),
                {'name':'测试'}, {'id':'fixture'}, message_id='attempt-' + phase, executor='single',
                web=False, vision=False, learn_memory=False))
    try:
        result = asyncio.run(execute())
        store.finish(claim, result)
        (root/'result.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    finally:
        claim.close()


class ProcessTests(unittest.TestCase):
    def check_kill(self, kind, phase, natural=False):
        reports = Path(__file__).resolve().parents[1]/'reports'
        reports.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=reports) as folder:
            root = Path(folder)
            store = JobStore(root/'jobs.sqlite', 'u')
            job = store.create('s', 'p', 't', '保存一篇笔记' if kind == 'note' else '保存一道练习', 'origin')
            # On Windows the venv executable is a redirector. Own the real worker's process handle.
            environment = {**os.environ, 'PYTHONPATH': str(Path(sys.prefix)/'Lib'/'site-packages') + os.pathsep + str(Path(__file__).resolve().parents[2])}
            args = [sys._base_executable, '-u', '-X', 'utf8', '-B', '-m', 'learning_eval.tests.test_resume_process',
                    '--worker', str(root), job['job_id'], phase, kind]
            with (root/'child.log').open('w', encoding='utf-8') as log:
                process = subprocess.Popen(args, stdout=log, stderr=log, env=environment)
                try:
                    limit = time.monotonic() + 35
                    while not (root/'ready').exists() and process.poll() is None and time.monotonic() < limit:
                        time.sleep(.05)
                    self.assertTrue((root/'ready').exists(), (root/'child.log').read_text(encoding='utf-8'))
                    process.kill()
                    process.wait(10)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait(10)
                interrupted = store.list('s')[0]
                self.assertEqual(interrupted['status'], 'interrupted')
                self.assertFalse(interrupted['attempts'][0]['usage']['complete'])
                args[-2] = 'resume-natural' if natural else 'resume'
                resumed = subprocess.run(args, stdout=log, stderr=log, timeout=35, env=environment)
            self.assertEqual(resumed.returncode, 0, (root/'child.log').read_text(encoding='utf-8'))
            result = json.loads((root/'result.json').read_text(encoding='utf-8'))
            self.assertEqual(result['status'], 'completed', result)
            ws = ProjectWorkspace(root/'work', 'u', 'p', 't')
            count = len(ws.notes.list()) if kind == 'note' else len(ws.practice.recent())
            self.assertEqual(count, 1)
            attempts = store.get(job['job_id'], 's')['attempts']
            self.assertEqual([item['status'] for item in attempts], ['interrupted', 'completed'])
            if natural:
                self.assertIn('补充操作核对情况', store.load(job['job_id'], 'user_updates')[-1]['text'])
            self.assertGreater(result['usage']['total_tokens'], 0)
            evidence = {'scenario':phase, 'original_attempt':'interrupted', 'resumed':'completed',
                        'artifact_count':count, 'origin_message_id':job['origin_message_id'],
                        'real_provider_calls':0}
            (reports/(phase + ('_natural' if natural else '') + '_resume_evidence.json')).write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')

    def test_file_published_receipt_missing(self):
        self.check_kill('note', 'kill-file')

    def test_sql_committed_graph_receipt_missing(self):
        self.check_kill('practice', 'kill-sql')

    def test_natural_message_after_file_process_kill(self):
        self.check_kill('note', 'kill-file', natural=True)

    def test_natural_message_after_sql_process_kill(self):
        self.check_kill('practice', 'kill-sql', natural=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        worker(*sys.argv[2:])
    else:
        unittest.main()
