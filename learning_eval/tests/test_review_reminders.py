"""复习到期事件：只使用隔离数据库与固定时钟。"""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace

from learning_repository import LearningRepository


class ReviewReminderTests(unittest.TestCase):
    def test_http_creates_lists_due_and_completes_in_current_workspace(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from web_api.chat import router
        from web_api.dependencies import get_service
        with TemporaryDirectory() as folder:
            repo = LearningRepository(Path(folder) / 'learning.sqlite', 'u')
            runtime = SimpleNamespace(active_session_id='s', harness=SimpleNamespace(
                workspace=lambda session: SimpleNamespace(learning=repo)))
            app = FastAPI()
            app.include_router(router)
            app.dependency_overrides[get_service] = lambda: SimpleNamespace(runtime=runtime)
            client = TestClient(app)
            created = client.post('/api/study/reminders', json={'session_id':'s', 'topic':'速写',
                'due_at':'2020-01-01T12:00:00+08:00','operation_key':'request-1'})
            self.assertEqual(created.status_code, 200, created.text)
            reminder_id = created.json()['reminder']['id']
            listed = client.get('/api/study/reminders', params={'session':'s'}).json()['reminders']
            self.assertEqual(listed[0]['status'], 'due')
            self.assertEqual(client.post('/api/study/reminders/complete', json={
                'session_id':'s','reminder_id':reminder_id}).status_code, 200)
            self.assertEqual(client.get('/api/study/reminders', params={'session':'s'}).json()['reminders'], [])

    def test_due_event_is_persistent_idempotent_and_user_scoped(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'learning.sqlite'
            repo = LearningRepository(path, 'u1')
            other = LearningRepository(path, 'u2')
            first = repo.create_review_reminder('植物观察', '2026-11-01T12:00:00+08:00', 'operation-1')
            again = repo.create_review_reminder('植物观察', '2026-11-01T12:00:00+08:00', 'operation-1')
            self.assertEqual(first['id'], again['id'])
            self.assertEqual(repo.review_reminders(now=datetime(2026,11,1,3,59,tzinfo=timezone.utc))[0]['status'], 'scheduled')
            due = repo.review_reminders(now=datetime(2026,11,1,4,0,tzinfo=timezone.utc))
            self.assertEqual(due[0]['status'], 'due')
            self.assertEqual(repo.review_reminders(now=datetime(2026,11,1,4,1,tzinfo=timezone.utc))[0]['id'], first['id'])
            self.assertEqual(other.review_reminders(now=datetime(2026,11,1,4,1,tzinfo=timezone.utc)), [])
            self.assertFalse(other.complete_review_reminder(first['id']))
            self.assertTrue(repo.complete_review_reminder(first['id']))
            self.assertEqual(repo.review_reminders(now=datetime(2026,11,1,4,1,tzinfo=timezone.utc)), [])

    def test_reminder_requires_timezone_and_stable_key(self):
        with TemporaryDirectory() as folder:
            repo = LearningRepository(Path(folder) / 'learning.sqlite', 'u')
            with self.assertRaises(ValueError):
                repo.create_review_reminder('绘画', '2026-11-01T12:00:00', 'one')
            repo.create_review_reminder('绘画', '2026-11-01T12:00:00+08:00', 'one')
            with self.assertRaises(ValueError):
                repo.create_review_reminder('钢琴', '2026-11-01T12:00:00+08:00', 'one')
