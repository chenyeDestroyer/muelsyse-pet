"""源码冻结必须在遍历前排除报告树，不能进入并发创建/删除的评测临时目录。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from learning_eval.resume_experiment import source_hashes


class SourceFingerprintTests(unittest.TestCase):
    def test_report_tree_is_not_traversed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root/'learning_eval'; source.mkdir()
            reports = source/'reports'; reports.mkdir()
            (source/'actual.py').write_text('x = 1', encoding='utf-8')
            (reports/'generated.py').write_text('not source', encoding='utf-8')
            scandir = os.scandir
            def guarded(path):
                if Path(path) == reports:
                    raise AssertionError('不能进入可能被并发清理的reports目录')
                return scandir(path)
            with patch('learning_eval.resume_experiment.SOURCE_ROOT', root), patch('os.scandir', guarded):
                result = source_hashes()
            self.assertEqual(set(result), {'learning_eval/actual.py'})


if __name__ == '__main__': unittest.main()
