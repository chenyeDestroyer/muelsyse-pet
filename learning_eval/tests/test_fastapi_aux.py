"""Auxiliary HTTP contracts: real FastAPI, temporary files, offline business fixtures."""

import base64
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.parse import quote

from fastapi.testclient import TestClient

from web_server import WebService


PNG_BASE64 = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+'
              'jRZkAAAAASUVORK5CYII=')


class FastAPIAuxiliaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='fastapi-aux-')
        self.root = Path(self.temp.name)
        self.output = self.root / '学习结果 说明.md'
        self.output.write_text('临时学习结果', encoding='utf-8')
        self.harness = SimpleNamespace(
            state=Mock(return_value={'workspace': 'offline'}),
            action=Mock(return_value={'done': True}),
            download=Mock(return_value=self.output),
        )
        self.runtime = SimpleNamespace(
            _settings=lambda: SimpleNamespace(project_dir=self.root),
            repository=SimpleNamespace(get=Mock(return_value={'session_id': 'active-session'})),
            active_session_id='active-session', study_preview=True,
            settings_get=Mock(return_value={'character': {'avatar': ''}, 'theme': 'rhine'}),
            settings_save=Mock(return_value={'settings': {'theme': 'codex'}, 'restart_required': False}),
            import_persona=Mock(return_value='人设内容'),
            study_view=Mock(return_value={'focus': '离线学习目标'}),
            side_snapshot=Mock(return_value={'quotes': [], 'messages': []}),
            side_quote=Mock(return_value={'quote_id': 'quote-one'}),
            side_remove_quote=Mock(), side_submit=Mock(return_value='side-run'),
            submit=Mock(return_value='main-run'), harness=self.harness,
        )
        self.service = WebService(self.runtime)
        self.client = TestClient(self.service.app, base_url=self.service.url,
                                 client=('127.0.0.1', 50001), raise_server_exceptions=False)
        self.assertEqual(self.client.get('/').status_code, 200)

    def tearDown(self):
        self.client.close()
        self.service.stop()
        self.temp.cleanup()

    def mutate(self, path, body, method='POST'):
        return self.client.request(method, path, json=body, headers={'X-Pet-Request': '1'})

    def test_chat_requires_message_even_when_image_or_attachment_is_valid(self):
        image = {'content_base64': PNG_BASE64}
        attachments = [{'name': 'lesson.txt',
                        'content_base64': base64.b64encode(b'offline lesson').decode('ascii')}]
        for upload in ({'image': image}, {'attachments': attachments}):
            with self.subTest(upload_kind=next(iter(upload))):
                self.runtime.submit.reset_mock()
                response = self.mutate('/api/chat', {'session_id': 'active-session', **upload})
                self.assertEqual(response.status_code, 400)
                self.assertIn('error', response.json())
                self.runtime.submit.assert_not_called()

    def test_chat_keeps_explicit_empty_message_with_an_upload(self):
        for upload in ({'image': {'content_base64': PNG_BASE64}},
                       {'attachments': [{'name': 'lesson.txt', 'content_base64': 'bGVzc29u'}]}):
            with self.subTest(upload_kind=next(iter(upload))):
                self.runtime.submit.reset_mock()
                response = self.mutate('/api/chat', {'session_id': 'active-session', 'message': '', **upload})
                self.assertEqual((response.status_code, response.json()), (202, {'run_id': 'main-run'}))
                self.assertEqual(self.runtime.submit.call_args.args[:2], ('active-session', ''))

    def test_settings_get_and_post_preserve_business_result_and_payload(self):
        response = self.client.get('/api/settings')
        self.assertEqual((response.status_code, response.json()),
                         (200, {'character': {'avatar': ''}, 'theme': 'rhine'}))
        self.runtime.settings_get.assert_called_once_with()
        body = {'values': {'PET_HEIGHT': 360}, 'theme': 'codex', 'character_profiles': {'demo': {}}}
        response = self.mutate('/api/settings', body)
        self.assertEqual((response.status_code, response.json()),
                         (200, {'settings': {'theme': 'codex'}, 'restart_required': False}))
        self.runtime.settings_save.assert_called_once_with(body)

    def test_auxiliary_routes_use_real_cookie_and_mutation_header_boundary(self):
        with TestClient(self.service.app, base_url=self.service.url,
                        client=('127.0.0.1', 50002), raise_server_exceptions=False) as anonymous:
            self.assertEqual(anonymous.get('/api/settings').status_code, 403)
            self.assertEqual(anonymous.get('/api/harness/state').status_code, 403)
        self.runtime.settings_get.assert_not_called()
        self.harness.state.assert_not_called()
        response = self.client.post('/api/settings', json={'theme': 'codex'})
        self.assertEqual((response.status_code, response.json()), (403, {'error': '请求标记缺失'}))
        self.runtime.settings_save.assert_not_called()

    def test_persona_import_decodes_base64_before_calling_business(self):
        raw = '一起慢慢学习。'.encode('utf-8')
        response = self.mutate('/api/persona/import',
                               {'filename': '人设.txt', 'content_base64': base64.b64encode(raw).decode('ascii')})
        self.assertEqual((response.status_code, response.json()), (200, {'text': '人设内容'}))
        self.runtime.import_persona.assert_called_once_with('人设.txt', raw)

    def test_persona_invalid_base64_and_filename_do_not_reach_business(self):
        for body in ({'filename': 'persona.txt', 'content_base64': '%%%'},
                     {'filename': 'x' * 181, 'content_base64': 'eA=='},
                     {'filename': 'persona.txt', 'content_base64': 7}):
            with self.subTest(body=body):
                response = self.mutate('/api/persona/import', body)
                self.assertEqual(response.status_code, 400)
                self.assertIn('error', response.json())
                self.runtime.import_persona.assert_not_called()

    def test_persona_decoded_size_limit_includes_exact_boundary(self):
        raw = b'x' * self.service.MAX_IMPORT_BYTES
        response = self.mutate('/api/persona/import',
                               {'filename': 'persona.txt', 'content_base64': base64.b64encode(raw).decode('ascii')})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.runtime.import_persona.call_args.args[1]), self.service.MAX_IMPORT_BYTES)
        self.runtime.import_persona.reset_mock()
        response = self.mutate('/api/persona/import',
                               {'filename': 'persona.txt', 'content_base64': base64.b64encode(raw + b'x').decode('ascii')})
        self.assertEqual((response.status_code, response.json()),
                         (413, {'error': '请求内容超过允许大小'}))
        self.runtime.import_persona.assert_not_called()

    def test_harness_state_and_action_forward_session_and_extra_fields(self):
        response = self.client.get('/api/harness/state')
        self.assertEqual((response.status_code, response.json()), (200, {'workspace': 'offline'}))
        self.harness.state.assert_called_once_with(None)
        self.client.get('/api/harness/state?session=requested&session=ignored')
        self.harness.state.assert_called_with('requested')
        self.client.get('/api/harness/state?session=requested&tab=memory')
        self.harness.state.assert_called_with('requested', 'memory')
        body = {'action': 'fixture', 'session_id': 'requested', 'name': '资料.txt',
                'nested': {'option': True}}
        response = self.mutate('/api/harness/action', body)
        self.assertEqual((response.status_code, response.json()), (200, {'done': True}))
        self.harness.action.assert_called_once_with(body)

    def test_harness_download_keeps_chinese_attachment_name_and_query_forwarding(self):
        response = self.client.get('/api/harness/download',
                                   params={'name': self.output.name, 'session': 'requested', 'kind': 'asset'})
        self.assertEqual((response.status_code, response.content), (200, self.output.read_bytes()))
        self.assertEqual(response.headers['content-disposition'],
                         "attachment; filename*=UTF-8''" + quote(self.output.name))
        self.assertEqual(response.headers['cache-control'], 'no-store')
        self.harness.download.assert_called_once_with(self.output.name, 'requested', 'asset')
        self.client.get('/api/harness/download', params={'name': self.output.name})
        self.harness.download.assert_called_with(self.output.name, None, 'output')

    def test_harness_download_limit_is_sixteen_mebibytes(self):
        large = self.root / 'large.bin'
        with large.open('wb') as stream:
            stream.truncate(16 * 1024 * 1024)
        self.harness.download.return_value = large
        response = self.client.get('/api/harness/download?name=large.bin')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.content), 16 * 1024 * 1024)
        with large.open('ab') as stream:
            stream.write(b'x')
        response = self.client.get('/api/harness/download?name=large.bin')
        self.assertEqual((response.status_code, response.json()), (404, {'error': '文件不存在'}))

    def test_harness_download_missing_directory_and_rejected_name_stay_unavailable(self):
        for target in (self.root / 'missing.bin', self.root):
            with self.subTest(target=target.name):
                self.harness.download.return_value = target
                response = self.client.get('/api/harness/download?name=missing.bin')
                self.assertEqual((response.status_code, response.json()), (404, {'error': '文件不存在'}))
        # Path authorization belongs to HarnessService; exercise its rejection through HTTP.
        self.harness.download.side_effect = ValueError('非法文件名')
        response = self.client.get('/api/harness/download', params={'name': '../private.md'})
        self.assertEqual((response.status_code, response.json()), (400, {'error': '请求参数无效'}))
        self.harness.download.assert_called_with('../private.md', None, 'output')

    def test_study_defaults_to_active_session_and_exposes_preview_flag(self):
        response = self.client.get('/api/study')
        self.assertEqual((response.status_code, response.json()),
                         (200, {'focus': '离线学习目标', 'preview': True}))
        self.runtime.study_view.assert_called_once_with('active-session')
        self.client.get('/api/study?session=')
        self.runtime.study_view.assert_called_with('active-session')
        self.runtime.study_preview = False
        response = self.client.get('/api/study?session=requested')
        self.assertFalse(response.json()['preview'])
        self.runtime.study_view.assert_called_with('requested')

    def test_side_snapshot_quote_remove_and_chat_preserve_shapes_and_codes(self):
        response = self.client.get('/api/side/requested')
        self.assertEqual((response.status_code, response.json()), (200, {'quotes': [], 'messages': []}))
        self.runtime.side_snapshot.assert_called_once_with('requested')
        response = self.mutate('/api/side/quotes',
                               {'session_id': 'requested', 'source_position': 2, 'quote': '选中的解释'})
        self.assertEqual((response.status_code, response.json()), (201, {'quote': {'quote_id': 'quote-one'}}))
        self.runtime.side_quote.assert_called_once_with('requested', 2, '选中的解释')
        response = self.mutate('/api/side/quotes',
                               {'session_id': 'requested', 'quote_id': 'quote-one'}, method='DELETE')
        self.assertEqual((response.status_code, response.json()), (200, {'removed': True}))
        self.runtime.side_remove_quote.assert_called_once_with('requested', 'quote-one')
        response = self.mutate('/api/side/chat',
                               {'session_id': 'requested', 'message': '请解释', 'quote_ids': ['quote-one']})
        self.assertEqual((response.status_code, response.json()), (202, {'run_id': 'side-run'}))
        self.runtime.side_submit.assert_called_once_with('requested', '请解释', ['quote-one'])

    def test_folder_picker_is_patched_and_rejects_parameters_before_gui_call(self):
        with patch('companion_harness.folder_picker.choose_directory', return_value=str(self.root)) as picker:
            response = self.mutate('/api/project-folder-picker', {})
            self.assertEqual((response.status_code, response.json()), (200, {'parent_dir': str(self.root)}))
            picker.assert_called_once_with()
            picker.reset_mock()
            response = self.mutate('/api/project-folder-picker', {'path': str(self.root)})
            self.assertEqual(response.status_code, 400)
            picker.assert_not_called()
            picker.return_value = None
            response = self.mutate('/api/project-folder-picker', {})
            self.assertEqual((response.status_code, response.json()), (200, {'parent_dir': None}))


if __name__ == '__main__':
    unittest.main()
