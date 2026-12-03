"""Deterministic startup races; no model, temporary configuration only."""
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from web_server import WebService


class LifecycleTests(unittest.TestCase):
    def exercise_race(self, second_operation):
        with TemporaryDirectory(prefix='pet-asgi-race-') as folder:
            runtime = SimpleNamespace(_settings=lambda: SimpleNamespace(project_dir=Path(folder)))
            service = WebService(runtime)
            paused, release = threading.Event(), threading.Event()
            failures, answers = [], []

            class PausingServerThread(threading.Thread):
                def start(self):
                    paused.set()
                    if not release.wait(3):
                        raise AssertionError('Test did not release startup')
                    super().start()

            def call(operation):
                try:
                    answers.append(operation())
                except BaseException as error:
                    failures.append(error)

            with patch('web_server.Thread', PausingServerThread):
                first = threading.Thread(target=call, args=(service.start,))
                second = threading.Thread(target=call, args=(getattr(service, second_operation),))
                try:
                    first.start()
                    self.assertTrue(paused.wait(2))
                    second.start()
                    time.sleep(.05)
                    release.set()
                    first.join(5)
                    second.join(5)
                    self.assertFalse(first.is_alive() or second.is_alive())
                    self.assertEqual(failures, [], 'Lifecycle operations must not observe an unstarted Thread')
                    self.assertIn(service.url, answers)
                finally:
                    release.set()
                    first.join(5)
                    if second.ident is not None:
                        second.join(5)
                    service.stop()

    def test_two_starts_publish_one_ready_service(self):
        self.exercise_race('start')

    def test_stop_during_start_waits_for_atomic_startup(self):
        self.exercise_race('stop')


if __name__ == '__main__':
    unittest.main()
