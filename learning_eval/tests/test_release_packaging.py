"""Release boundaries: no credentials, private data, personal notes or history."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import prepare_release as release


class ReleaseTests(unittest.TestCase):
    def test_private_paths_are_excluded_even_if_tracked(self):
        for path in ('.env', '.env.local', '.secrets/mysql/root', 'data/settings.json',
                     'lab-data/demo.txt', '.venv-harbor/bin/python', 'a.pem', 'x.lnk',
                     'docs/lessons/lesson 1.md', 'learning_eval/reports/x.json',
                     'assets/operators/a/frames/idle/1.png', 'assets/voices/a/hello.wav',
                     'credentials.json', '.git/config'):
            with self.subTest(path=path): self.assertFalse(release.allowed(path))
        self.assertTrue(release.allowed('.env.example'))
        self.assertTrue(release.allowed('assets/default-pet.svg'))
        self.assertTrue(release.allowed('companion_harness/request_pipeline.py'))

    def test_known_secret_blocks_export_without_printing_value(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'; root.mkdir()
            value = b'private-test-credential-123456789'
            (root / 'app.py').write_bytes(value)
            output = Path(temp) / 'output'; log = io.StringIO()
            with patch.object(release, 'ROOT', root), \
                    patch.object(release.subprocess, 'check_output', return_value=b'app.py\0'), \
                    patch.object(release, 'local_secrets', return_value={value}), \
                    contextlib.redirect_stdout(log), self.assertRaises(SystemExit):
                release.export(output)
            self.assertFalse(output.exists())
            self.assertNotIn(value.decode(), log.getvalue())
            self.assertIn('app.py', log.getvalue())

    def test_export_keeps_source_and_rejects_existing_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / 'source'; root.mkdir()
            (root / 'app.py').write_text('print(1)', encoding='utf-8')
            output = Path(temp) / 'output'
            with patch.object(release, 'ROOT', root), \
                    patch.object(release.subprocess, 'check_output', return_value=b'app.py\0.env\0'), \
                    patch.object(release, 'local_secrets', return_value=set()), \
                    contextlib.redirect_stdout(io.StringIO()):
                release.export(output)
                self.assertEqual((output / 'app.py').read_text(), 'print(1)')
                self.assertFalse((output / '.git').exists())
                self.assertFalse((output / '.env').exists())
                with self.assertRaises(ValueError): release.export(output)


if __name__ == '__main__':
    unittest.main()
