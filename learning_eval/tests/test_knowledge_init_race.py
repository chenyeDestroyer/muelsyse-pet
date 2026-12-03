"""网页查询与聊天同时初始化同一知识库，迁移不得重复 ALTER。"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from companion_harness.knowledge import KnowledgeStore


class InitializationTests(unittest.TestCase):
    def test_concurrent_schema_initialization(self):
        with TemporaryDirectory(dir=Path('learning_eval/reports').resolve()) as folder:
            barrier=Barrier(8)
            def create(_):
                barrier.wait(timeout=10)
                return KnowledgeStore(folder)
            with ThreadPoolExecutor(max_workers=8) as pool:
                stores=list(pool.map(create,range(8)))
            with stores[0].connect() as db:
                names=[r['name'] for r in db.execute('PRAGMA table_info(chunks)')]
            db.close()
            self.assertEqual(names.count('page_end'),1)
            self.assertIn('next_chunk',names)
