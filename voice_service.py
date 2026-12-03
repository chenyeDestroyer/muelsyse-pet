"""GPT-SoVITS 合成、OpenAI 兼容识别和适合逐段朗读的文本缓冲。"""

from io import BytesIO
from http.client import HTTPException
import json
import re
from threading import Lock, RLock
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4
import wave


MAX_AUDIO_BYTES = 20 * 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024
_LOCK_GUARD = Lock()
_SERVER_LOCKS = {}
_SERVER_WEIGHTS = {}


class VoiceError(RuntimeError):
    """只携带可公开的错误说明，禁止放入服务原文或用户密钥。"""


class NoSpeechError(VoiceError):
    """接口正常返回空文字：没听清，不代表麦克风或网络坏了。"""


def _server_lock(base_url):
    with _LOCK_GUARD:
        return _SERVER_LOCKS.setdefault(base_url, RLock())


def wav_info(audio, maximum_seconds=120):
    if not isinstance(audio, bytes) or not 44 <= len(audio) <= MAX_AUDIO_BYTES:
        raise VoiceError('语音必须是非空且大小合理的 WAV 音频')
    try:
        with wave.open(BytesIO(audio), 'rb') as file:
            channels, width, rate, frames = file.getnchannels(), file.getsampwidth(), file.getframerate(), file.getnframes()
            if (file.getcomptype() != 'NONE' or channels not in (1, 2) or width not in (1, 2, 3, 4)
                    or not 8000 <= rate <= 192000 or frames <= 0 or frames / rate > maximum_seconds
                    or frames * channels * width > MAX_AUDIO_BYTES):
                raise ValueError()
            raw = file.readframes(frames)
            if len(raw) != frames * channels * width:
                raise ValueError()
            return {'channels': channels, 'sample_width': width, 'sample_rate': rate,
                    'frames': frames, 'duration_seconds': round(frames / rate, 3)}
    except (wave.Error, EOFError, ValueError, OSError):
        raise VoiceError('语音 WAV 格式无效、损坏或时长超限') from None


def spoken_text(text):
    """朗读正文；网页仍保留完整 Markdown 和代码。"""
    if not isinstance(text, str):
        return ''
    text = re.sub(r'```[\s\S]*?```', '代码部分请查看文字回答。', text)
    text = re.sub(r'!\[([^\]]*)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'\[([^\]]+)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'https?://\S+', '', text)
    text = re.sub(r'</?[A-Za-z][^>]*>', '', text)
    text = re.sub(r'^\s{0,3}(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)', '', text, flags=re.M)
    text = text.replace('**', '').replace('__', '').replace('`', '').replace('~~', '')
    text = re.sub(r'(?<!\w)([*_])([^*_\n]+)\1(?!\w)', r'\2', text)
    text = re.sub(r'\\([*_`\[\]#])', r'\1', text)
    return re.sub(r'\s+', ' ', text).strip()


class SentenceBuffer:
    """收到 token 不立刻合成：完整句子或 140 字达到上限才交给 TTS。"""
    def __init__(self, max_chars=140):
        if not isinstance(max_chars, int) or not 20 <= max_chars <= 140:
            raise ValueError('语音分句上限需要在 20 到 140 字之间')
        self.max_chars = max_chars
        self._buffer = ''
        self._raw = ''
        self._in_code = False

    def _drain(self, final=False):
        result = []
        while self._buffer:
            self._buffer = re.sub(r'!?\[([^\]]*)\]\([^)]*\)', r'\1', self._buffer)
            # 链接括号里的句点不是正文的句号，尽量等链接结束再清理。
            square = round_depth = 0
            boundary = None
            for index, char in enumerate(self._buffer):
                if char == '[':
                    square += 1
                elif char == ']':
                    square = max(0, square - 1)
                elif char == '(':
                    round_depth += 1
                elif char == ')':
                    round_depth = max(0, round_depth - 1)
                if square or round_depth:
                    continue
                if char in '。！？!?；;\n':
                    boundary = index + 1
                    break
                if char == '.' and index + 1 < len(self._buffer):
                    previous = self._buffer[index - 1] if index else ''
                    following = self._buffer[index + 1]
                    if following.isspace() and not (previous.isdigit() and following.isdigit()):
                        boundary = index + 1
                        break
            if boundary is None and len(self._buffer) >= self.max_chars:
                pending_link = re.search(r'\[[^\]]*(?:\]\([^)]*)?$', self._buffer)
                if pending_link and pending_link.start() < self.max_chars and not final:
                    # 一个 token 可能停在 URL 中间，等闭合后只朗读链接标题。
                    if len(self._buffer) <= 16384:
                        break
                    self._buffer = re.sub(r'\[([^\]]*)\]?\(?[^)]*$', r'\1', self._buffer)
                boundary = self.max_chars
            if boundary is None:
                if not final:
                    break
                boundary = len(self._buffer)
            raw, self._buffer = self._buffer[:boundary], self._buffer[boundary:]
            clean = spoken_text(raw)
            if clean:
                result.extend(clean[offset:offset + self.max_chars]
                              for offset in range(0, len(clean), self.max_chars))
        return result

    def _consume(self, final=False):
        while self._raw:
            if self._in_code:
                closing = self._raw.find('```')
                if closing == -1:
                    # 代码不进入朗读缓冲；只保留可能跨 token 的两个反引号。
                    self._raw = '' if final else self._raw[-2:]
                    break
                self._raw = self._raw[closing + 3:]
                self._in_code = False
            else:
                opening = self._raw.find('```')
                if opening != -1:
                    self._buffer += self._raw[:opening] + '代码部分请查看文字回答。'
                    self._raw = self._raw[opening + 3:]
                    self._in_code = True
                    continue
                trailing = len(self._raw) - len(self._raw.rstrip('`')) if not final else 0
                self._buffer += self._raw[:-trailing] if trailing else self._raw
                self._raw = self._raw[-trailing:] if trailing else ''
                break
        return self._drain(final)

    def feed(self, text):
        if not isinstance(text, str):
            raise ValueError('流式语音内容必须是文本')
        self._raw += text
        return self._consume()

    def flush(self):
        result = self._consume(final=True)
        self._raw = ''
        self._in_code = False
        return result


class VoiceService:
    def __init__(self, store):
        self.store = store

    def reset_backend(self, provider_id=None):
        """配置更新或用户点测试后重新确认权重；不会擅自重启 GSV 服务。"""
        values = self.store.public()
        target = provider_id if provider_id is not None else values['active_tts']
        provider = next((item for item in values['tts_providers'] if item['id'] == target), None)
        if provider is None:
            return False
        with _server_lock(provider['base_url']):
            _SERVER_WEIGHTS.pop(provider['base_url'], None)
        return True

    def _request(self, provider, path, *, body=None, headers=None, maximum=MAX_JSON_BYTES):
        base = provider['base_url'].rstrip('/')
        request_headers = dict(headers or {})
        key = provider.get('api_key', '')
        if key:
            request_headers['Authorization'] = 'Bearer ' + key
        request = Request(base + '/' + path.lstrip('/'), data=body, headers=request_headers,
                          method='POST' if body is not None else 'GET')
        proxy = provider.get('proxy', '')
        opener = build_opener(ProxyHandler({'http': proxy, 'https': proxy} if proxy else {}))
        try:
            with opener.open(request, timeout=provider['timeout']) as response:
                raw = response.read(maximum + 1)
                if len(raw) > maximum:
                    raise VoiceError('语音接口返回内容超过大小限制')
                return raw
        except HTTPError as error:
            code = int(error.code)
            error.close()
            raise VoiceError(f'语音接口返回 HTTP {code}，请检查地址、模型和授权配置') from None
        except (URLError, OSError, TimeoutError, ValueError, HTTPException):
            raise VoiceError('语音接口连接失败或超时，请检查服务是否启动') from None

    @staticmethod
    def _json(raw):
        try:
            result = json.loads(raw.decode('utf-8'))
            if not isinstance(result, dict):
                raise ValueError()
            return result
        except (ValueError, UnicodeDecodeError):
            raise VoiceError('语音接口返回了无效数据格式') from None

    def synthesize(self, text, provider_id=None):
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise VoiceError('语音合成文本不能为空或超过 8000 字符')
        text = spoken_text(text)
        if not text:
            raise VoiceError('当前内容没有可朗读的正文')
        provider = self.store.provider('tts', provider_id)
        if not provider['ref_audio_path'] or not provider['prompt_text']:
            raise VoiceError('请先配置 GPT-SoVITS 的参考音频路径和参考音频文本')
        base = provider['base_url']
        # 同一 GSV 服务只有一套当前权重，切换与生成必须一起锁定。
        with _server_lock(base):
            try:
                signature = (provider['gpt_weights'], provider['sovits_weights'])
                if _SERVER_WEIGHTS.get(base) != signature:
                    for field, endpoint in [('gpt_weights', 'set_gpt_weights'), ('sovits_weights', 'set_sovits_weights')]:
                        if provider[field]:
                            reply = self._json(self._request(provider, endpoint + '?' + urlencode({'weights_path': provider[field]})))
                            if reply.get('message') != 'success':
                                raise VoiceError('GPT-SoVITS 模型切换未成功，请检查模型路径')
                    _SERVER_WEIGHTS[base] = signature
                fields = ('ref_audio_path', 'prompt_text', 'prompt_lang', 'text_lang', 'aux_ref_audio_paths',
                          'top_k', 'top_p', 'temperature', 'text_split_method', 'batch_size', 'batch_threshold',
                          'split_bucket', 'speed_factor', 'fragment_interval', 'seed', 'parallel_infer', 'repetition_penalty')
                payload = {field: provider[field] for field in fields}
                # 第一版按句得到完整 WAV，避免把不完整音频头交给系统播放器。
                payload.update(text=text, media_type='wav', streaming_mode=False)
                audio = self._request(provider, 'tts', body=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                                      headers={'Content-Type': 'application/json'}, maximum=MAX_AUDIO_BYTES)
                wav_info(audio)
                return audio
            except Exception as error:
                # 端口可能刚重启或切换失败，下次不得继续相信之前的权重缓存。
                _SERVER_WEIGHTS.pop(base, None)
                if isinstance(error, VoiceError):
                    raise
                raise VoiceError('语音合成未完成，请检查服务配置') from None

    def transcribe(self, wav, provider_id=None):
        wav_info(wav, maximum_seconds=60)
        provider = self.store.provider('asr', provider_id)
        if not provider['model']:
            raise VoiceError('请先配置语音识别模型名称')
        boundary = 'pet-audio-' + uuid4().hex
        pieces = []
        for name, value in [('model', provider['model']), ('response_format', 'json'), ('language', provider['language'])]:
            if value:
                pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode('utf-8'))
        pieces.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="speech.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode('ascii'))
        pieces.extend((wav, f'\r\n--{boundary}--\r\n'.encode('ascii')))
        reply = self._json(self._request(provider, 'audio/transcriptions', body=b''.join(pieces),
                                       headers={'Content-Type': 'multipart/form-data; boundary=' + boundary}))
        text = reply.get('text')
        if not isinstance(text, str):
            raise VoiceError('语音识别没有返回有效文字，请重试或检查模型')
        if not text.strip():
            raise NoSpeechError('本段语音没有识别出文字')
        return text.strip()

    def test(self, kind, provider_id=None, text=None):
        if kind == 'tts':
            provider = self.store.provider('tts', provider_id)
            self.reset_backend(provider['id'])
            audio = self.synthesize(text or '你好，这是桌宠语音合成测试。', provider['id'])
            return {'ok': True, 'kind': kind, 'provider_id': provider['id'], 'bytes': len(audio),
                    'duration_seconds': wav_info(audio)['duration_seconds'], 'synthesis_verified': True}
        if kind != 'asr':
            raise VoiceError('请选择语音合成或语音识别模块')
        provider = self.store.provider('asr', provider_id)
        settings = self.store.public()
        if settings['active_tts']:
            self.reset_backend()
            audio = self.synthesize('你好，这是桌宠语音识别测试。')
            recognized = self.transcribe(audio, provider['id'])
            return {'ok': True, 'kind': kind, 'provider_id': provider['id'],
                    'recognition_verified': True, 'text': recognized, 'bytes': len(audio)}
        reply = self._json(self._request(provider, 'models'))
        models = reply.get('data')
        if not isinstance(models, list):
            raise VoiceError('语音接口模型列表格式无效')
        available = any(isinstance(item, dict) and item.get('id') == provider['model'] for item in models)
        if not available:
            raise VoiceError('服务可连接，但当前语音识别模型不在模型列表中')
        return {'ok': True, 'kind': kind, 'provider_id': provider['id'], 'recognition_verified': False,
                'connection_verified': True, 'model_available': True,
                'message': '连接与模型列表验证通过；尚未验证语音识别，请先启用语音合成或录音测试。'}
