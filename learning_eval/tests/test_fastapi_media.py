"""FastAPI media contracts with temporary files and offline resource fixtures."""

import base64
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from web_server import WebService


class ImageRepository:
    user_id = 'media-fixture'

    def __init__(self, root):
        self.path = root / 'images.sqlite'
        with self.connect() as db:
            db.execute('CREATE TABLE session_messages (user_id TEXT, session_id TEXT, image_ref TEXT)')
            db.execute('INSERT INTO session_messages VALUES (?, ?, ?)',
                       (self.user_id, 'session-one', 'image-one'))

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get(self, session_id):
        if session_id != 'session-one':
            raise KeyError(session_id)
        return {'session_id': session_id}


class VoiceStore:
    def __init__(self):
        self.values = {'tts_providers': [{'id': 'offline'}], 'active_tts': 'offline',
                       'output_volume': 0.5, 'voice_waveform_style': 'bars', 'voice_orb_size': 40}
        self.clear_key = Mock(return_value={'cleared': True})

    def _read(self):
        return deepcopy(self.values)

    def public(self):
        return deepcopy(self.values)

    def save(self, data):
        self.values.update(deepcopy(data))
        return self.public()


class FastAPIMediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix='fastapi-media-')
        self.root = Path(self.temp.name)
        self.public_settings = {'character': {'avatar': ''}}
        self.published = []
        self.runtime = SimpleNamespace(
            _settings=lambda: SimpleNamespace(project_dir=self.root),
            settings_get=lambda: deepcopy(self.public_settings),
            repository=ImageRepository(self.root),
            _publish=lambda kind, data: self.published.append((kind, data)),
        )
        self.service = WebService(self.runtime)
        self.service.voice_store = VoiceStore()
        self.service.voice_service = SimpleNamespace(
            reset_backend=Mock(), test=Mock(return_value={'ok': True}),
            transcribe=Mock(return_value='离线语音文字'),
        )
        self.audio = self.root / 'voice.wav'
        self.audio.write_bytes(b'RIFF-offline-audio')
        self.service.voice_assets = SimpleNamespace(
            list_packs=Mock(return_value=[{'id': 'pack-one'}]),
            tracks=Mock(return_value={'tracks': [{'id': 'track-one'}]}),
            resolve_track=Mock(return_value=self.audio),
            status=Mock(return_value={'id': 'voice-task', 'status': 'done'}),
            start_probe=Mock(return_value='voice-probe'),
            start=Mock(return_value='voice-download'),
            cancel=Mock(return_value={'cancelled': True}),
        )
        self.service.assets = SimpleNamespace(
            list_operators=Mock(return_value=['缪尔赛思']),
            status=Mock(return_value={'id': 'prts-task', 'status': 'done'}),
            start_probe=Mock(return_value='prts-probe'),
            start=Mock(return_value='prts-download'),
            cancel=Mock(return_value={'cancelled': True}),
        )
        self._client = None

    def tearDown(self):
        if self._client is not None:
            self._client.close()
        self.service.stop()
        self.temp.cleanup()

    @property
    def client(self):
        self.assertTrue(hasattr(self.service, 'app'), 'WebService must expose its real FastAPI app')
        if self._client is None:
            self._client = TestClient(self.service.app, base_url=self.service.url,
                                      client=('127.0.0.1', 50000), raise_server_exceptions=False)
            self.assertEqual(self._client.get('/').status_code, 200)
        return self._client

    def post(self, path, data):
        return self.client.post(path, json=data, headers={'X-Pet-Request': '1'})

    def test_media_routes_are_explicit_in_real_app_openapi(self):
        self.assertTrue(hasattr(self.service, 'app'), 'WebService must expose its real FastAPI app')
        paths = self.service.app.openapi()['paths']
        expected = {
            '/api/voice/settings': {'get', 'post'},
            '/api/voice/settings/clear-key': {'post'}, '/api/voice/test': {'post'},
            '/api/voice/packs': {'get'}, '/api/voice/tracks': {'get'}, '/api/voice/audio': {'get'},
            '/api/voice/assets/{task_id}': {'get'}, '/api/voice/assets/probe': {'post'},
            '/api/voice/assets/download': {'post'}, '/api/voice/assets/{task_id}/cancel': {'post'},
            '/api/voice/transcribe': {'post'}, '/api/assets/operators': {'get'},
            '/api/assets/actions': {'get'}, '/api/assets/prts/{task_id}': {'get'},
            '/api/assets/prts/probe': {'post'}, '/api/assets/prts': {'post'},
            '/api/assets/prts/{task_id}/cancel': {'post'}, '/character/avatar': {'get'},
            '/api/images/{session_id}/{image_id}': {'get'},
        }
        for path, methods in expected.items():
            with self.subTest(path=path):
                self.assertIn(path, paths)
                self.assertTrue(methods.issubset(paths[path]))

    def test_voice_reads_keep_response_shapes_and_query_values(self):
        self.assertEqual(self.client.get('/api/voice/settings').json(), self.service.voice_store.public())
        self.assertEqual(self.client.get('/api/voice/packs').json(), {'packs': [{'id': 'pack-one'}]})
        self.assertEqual(self.client.get('/api/voice/tracks?pack=pack-one').json(),
                         {'tracks': [{'id': 'track-one'}]})
        self.service.voice_assets.tracks.assert_called_once_with('pack-one')
        self.assertEqual(self.client.get('/api/voice/assets/voice-task').json()['status'], 'done')
        self.service.voice_assets.status.assert_called_once_with('voice-task')
        audio = self.client.get('/api/voice/audio?pack=pack-one&track=track-one')
        self.assertEqual(audio.status_code, 200)
        self.assertEqual(audio.content, self.audio.read_bytes())
        self.service.voice_assets.resolve_track.assert_called_once_with('pack-one', 'track-one')

    def test_visual_voice_settings_publish_without_restarting_backend_or_call(self):
        response = self.post('/api/voice/settings', {'output_volume': 0.75, 'voice_orb_size': 50})
        self.assertEqual(response.status_code, 200)
        self.service.voice_service.reset_backend.assert_not_called()
        kind, payload = self.published[-1]
        self.assertEqual(kind, 'voice_settings')
        self.assertFalse(payload['call_restart_required'])
        self.assertNotIn('call_restart_required', response.json())

    def test_tts_voice_settings_reset_backend_and_mark_call_restart(self):
        response = self.post('/api/voice/settings', {'active_tts': 'other'})
        self.assertEqual(response.status_code, 200)
        self.service.voice_service.reset_backend.assert_called_once_with()
        self.assertTrue(self.published[-1][1]['call_restart_required'])

    def test_clear_key_and_provider_test_dispatch_without_network(self):
        self.assertEqual(self.post('/api/voice/settings/clear-key',
                                   {'kind': 'tts', 'provider_id': 'offline'}).json(), {'cleared': True})
        self.service.voice_store.clear_key.assert_called_once_with('tts', 'offline')
        self.assertEqual(self.published[-1], ('voice_settings', {'cleared': True}))
        self.assertEqual(self.post('/api/voice/test', {'kind': 'tts', 'provider_id': 'offline',
                                                     'text': '测试'}).json(), {'ok': True})
        self.service.voice_service.test.assert_called_once_with('tts', 'offline', '测试')

    def test_voice_asset_job_status_download_and_cancellation(self):
        probe = self.post('/api/voice/assets/probe', {'name': '缪尔赛思'})
        self.assertEqual((probe.status_code, probe.json()), (202, {'task_id': 'voice-probe'}))
        self.service.voice_assets.start_probe.assert_called_once_with('缪尔赛思')
        download = self.post('/api/voice/assets/download',
                             {'name': '缪尔赛思', 'languages': ['中文'], 'tracks': {'中文': ['hello']}})
        self.assertEqual((download.status_code, download.json()), (202, {'task_id': 'voice-download'}))
        self.service.voice_assets.start.assert_called_once_with(
            '缪尔赛思', languages=['中文'], tracks={'中文': ['hello']})
        self.assertEqual(self.post('/api/voice/assets/voice-task/cancel', {}).json(), {'cancelled': True})
        self.service.voice_assets.cancel.assert_called_once_with('voice-task')

    def test_voice_transcribe_decodes_base64_and_rejects_invalid_input(self):
        content = base64.b64encode(b'offline-recording').decode('ascii')
        response = self.post('/api/voice/transcribe', {'content_base64': content, 'provider_id': 'offline'})
        self.assertEqual((response.status_code, response.json()), (200, {'text': '离线语音文字'}))
        self.service.voice_service.transcribe.assert_called_once_with(b'offline-recording', 'offline')
        for body in ({}, {'content_base64': 1}, {'content_base64': '%%%'}):
            with self.subTest(body=body):
                response = self.post('/api/voice/transcribe', body)
                self.assertEqual(response.status_code, 400)
                self.assertIn('error', response.json())

    def test_transcription_keeps_existing_plain_request_size_limit(self):
        encoded = base64.b64encode(b'x' * (50 * 1024)).decode('ascii')
        response = self.post('/api/voice/transcribe', {'content_base64': encoded})
        self.assertEqual((response.status_code, response.json()),
                         (413, {'error': '请求内容超过允许大小'}))
        self.service.voice_service.transcribe.assert_not_called()

    def test_operator_metadata_resolves_configured_paths_without_serving_directory(self):
        self.assertEqual(self.client.get('/api/assets/operators').json(), {'operators': ['缪尔赛思']})
        pack = SimpleNamespace(states={'Idle': SimpleNamespace(count=3), 'Walk': SimpleNamespace(count=5)})
        with patch('ui.ark_pack_adapter.load_ark_pack', return_value=pack) as load:
            response = self.client.get('/api/assets/actions', params={'path': 'assets/operators/demo'})
            self.assertEqual(response.json(), {'actions': [
                {'id': 'Idle', 'label': 'Idle', 'count': 3}, {'id': 'Walk', 'label': 'Walk', 'count': 5}]})
            load.assert_called_once_with((self.root / 'assets/operators/demo').resolve())
        self.assertEqual(self.client.get('/api/assets/actions?path=').status_code, 400)

    def test_prts_asset_jobs_keep_accepted_codes_and_skin_action_fallbacks(self):
        probe = self.post('/api/assets/prts/probe', {'name': '缪尔赛思'})
        self.assertEqual((probe.status_code, probe.json()), (202, {'task_id': 'prts-probe'}))
        self.service.assets.start_probe.assert_called_once_with('缪尔赛思')
        response = self.post('/api/assets/prts', {'name': '缪尔赛思', 'skin': None, 'actions': 'Idle',
                                                 'selections': {'picked': True}})
        self.assertEqual((response.status_code, response.json()), (202, {'task_id': 'prts-download'}))
        self.service.assets.start.assert_called_once_with('缪尔赛思', skin='默认', actions=[],
                                                          selections={'picked': True})
        self.assertEqual(self.client.get('/api/assets/prts/prts-task').json()['status'], 'done')
        self.assertEqual(self.post('/api/assets/prts/prts-task/cancel', {}).json(), {'cancelled': True})
        self.service.assets.cancel.assert_called_once_with('prts-task')
        for path in ('/api/assets/prts/probe', '/api/assets/prts'):
            self.assertEqual(self.post(path, {'name': 1}).status_code, 400)

    def test_missing_asset_tasks_return_existing_not_found_error_contract(self):
        self.service.voice_assets.status.return_value = None
        self.service.assets.status.return_value = None
        for path in ('/api/voice/assets/missing', '/api/assets/prts/missing'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual((response.status_code, response.json()), (404, {'error': '会话不存在'}))

    def test_avatar_uses_running_character_and_checks_magic_bytes(self):
        avatar = self.root / 'avatar.png'
        avatar.write_bytes(b'\x89PNG\r\n\x1a\n' + b'fixture')
        self.public_settings.update(character={'avatar': 'missing.png'},
                                    running_character={'avatar': 'avatar.png'})
        response = self.client.get('/character/avatar')
        self.assertEqual((response.status_code, response.content), (200, avatar.read_bytes()))
        self.assertTrue(response.headers['content-type'].startswith('image/png'))
        avatar.write_bytes(b'fake-png-content')
        response = self.client.get('/character/avatar')
        self.assertEqual((response.status_code, response.json()),
                         (404, {'error': '未配置可显示的角色头像'}))

    def test_avatar_rejects_unknown_extensions_and_files_over_eight_mebibytes(self):
        for filename, content in (('avatar.svg', b'<svg/>'),
                                  ('avatar.png', b'\x89PNG\r\n\x1a\n' + b'x' * (8 * 1024 * 1024))):
            with self.subTest(filename=filename):
                (self.root / filename).write_bytes(content)
                self.public_settings['character']['avatar'] = filename
                self.assertEqual(self.client.get('/character/avatar').status_code, 404)

    def test_images_require_session_ownership_and_registered_reference(self):
        target = self.root / 'message.png'
        target.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        with patch('web_api.media.image_file', return_value=target) as resolve:
            response = self.client.get('/api/images/session-one/image-one')
            self.assertEqual((response.status_code, response.content), (200, target.read_bytes()))
            resolve.assert_called_once_with('media-fixture', 'session-one', 'image-one')
            resolve.reset_mock()
            response = self.client.get('/api/images/session-one/unregistered')
            self.assertEqual((response.status_code, response.json()), (404, {'error': '图片不存在'}))
            self.assertEqual(self.client.get('/api/images/other-session/image-one').status_code, 404)
            resolve.assert_not_called()


if __name__ == '__main__':
    unittest.main()
