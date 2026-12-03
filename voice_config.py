"""独立语音配置：不改变聊天模型、角色人设或动画包。"""

from copy import deepcopy
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
from tempfile import NamedTemporaryFile
from threading import RLock
from urllib.parse import urlsplit


MAX_CONFIG_BYTES = 512 * 1024
MAX_PROVIDERS = 24
_SAVE_LOCK = RLock()


def gsv_provider_defaults(provider_id='gsv_tts', name='GPT-SoVITS'):
    return {
        'id': provider_id, 'name': name, 'enabled': True, 'kind': 'gsv',
        'base_url': 'http://127.0.0.1:9880', 'timeout': 60, 'api_key': '',
        'gpt_weights': '', 'sovits_weights': '', 'ref_audio_path': '', 'prompt_text': '',
        'prompt_lang': 'zh', 'text_lang': 'zh', 'aux_ref_audio_paths': [],
        'top_k': 5, 'top_p': 1.0, 'temperature': 1.0, 'text_split_method': 'cut2',
        'batch_size': 1, 'batch_threshold': 0.75, 'split_bucket': True,
        'speed_factor': 1.0, 'fragment_interval': 0.3, 'seed': -1,
        'parallel_infer': True, 'repetition_penalty': 1.35,
    }


def asr_provider_defaults(provider_id='asr_local', name='语音识别'):
    return {
        'id': provider_id, 'name': name, 'enabled': True, 'kind': 'openai_asr',
        'base_url': 'https://api.siliconflow.cn/v1', 'timeout': 60, 'api_key': '',
        'model': 'Qwen/Qwen3-ASR-1.7B', 'proxy': '', 'language': 'zh',
    }


def defaults():
    return {
        'schema_version': 1, 'tts_providers': [gsv_provider_defaults()], 'asr_providers': [],
        'active_tts': 'gsv_tts', 'active_asr': '', 'auto_speak': False,
        'output_volume': 80, 'voice_orb_size': 36, 'silence_ms': 900,
        'vad_threshold': 0.025, 'max_record_seconds': 30, 'input_device': '',
        'voice_waveform_style': 'pill',
    }


def _text(value, label, limit=4000):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise ValueError(f'{label}必须是有效文本')
    return value.strip()


def _number(value, label, lower, upper, integer=False):
    if isinstance(value, bool):
        raise ValueError(f'{label}必须是数字')
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f'{label}必须是数字') from None
    if not math.isfinite(number) or not lower <= number <= upper or (integer and not number.is_integer()):
        raise ValueError(f'{label}超出允许范围')
    return int(number) if integer else number


def _bool(value, label):
    if not isinstance(value, bool):
        raise ValueError(f'{label}必须选择开启或关闭')
    return value


def _url(value, label, optional=False):
    value = _text(value, label, 2000).rstrip('/')
    if not value and optional:
        return ''
    try:
        parsed = urlsplit(value)
        port = parsed.port
        valid = (parsed.scheme in ('http', 'https') and bool(parsed.hostname)
                 and parsed.username is None and parsed.password is None
                 and not parsed.query and not parsed.fragment and value.isascii()
                 and not any(c.isspace() for c in value))
        if port is not None and not 1 <= port <= 65535:
            valid = False
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f'{label}请填写完整的 HTTP 或 HTTPS 地址')
    return value


def _path(value, label):
    value = _text(value, label)
    if value and (value.startswith(('"', "'")) or value.endswith(('"', "'"))):
        raise ValueError(f'{label}两端不要填写引号')
    if value and not (Path(value).is_absolute() or PureWindowsPath(value).is_absolute()):
        raise ValueError(f'{label}请填写绝对路径')
    return value


def _provider(raw, group, old=None):
    if not isinstance(raw, dict):
        raise ValueError('语音提供商配置无效')
    provider_id = _text(raw.get('id', ''), '提供商 ID', 64)
    if not re.fullmatch(r'[\w-]{1,64}', provider_id):
        raise ValueError('提供商 ID 只支持字母、数字、中文、下划线和短横线')
    kind = 'gsv' if group == 'tts' else 'openai_asr'
    if raw.get('kind', kind) != kind:
        raise ValueError('目前语音生成支持 GPT-SoVITS，识别支持 OpenAI 兼容接口')
    result = gsv_provider_defaults(provider_id) if group == 'tts' else asr_provider_defaults(provider_id)
    known = set(result) | {'api_key_configured'}
    if set(raw) - known:
        raise ValueError('语音提供商包含未支持的字段')
    result.update({key: value for key, value in raw.items() if key != 'api_key_configured'})
    result['name'] = _text(result['name'], '提供商名称', 80) or provider_id
    result['enabled'] = _bool(result['enabled'], '提供商启用状态')
    result['base_url'] = _url(result['base_url'], '服务地址')
    result['timeout'] = _number(result['timeout'], '超时时间', 2, 300, integer=True)
    key = _text(result['api_key'], 'API Key', 2000)
    if key and (not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
        raise ValueError('API Key 请填写真实密钥，不能包含中文或空格')
    result['api_key'] = key or (old or {}).get('api_key', '')
    if group == 'asr':
        result['model'] = _text(result['model'], '识别模型名称', 256)
        result['proxy'] = _url(result['proxy'], '代理地址', optional=True)
        result['language'] = _text(result['language'], '识别语言', 32)
        return result
    for field, label in [('gpt_weights', 'GPT 模型路径'), ('sovits_weights', 'SoVITS 模型路径'),
                         ('ref_audio_path', '参考音频路径')]:
        result[field] = _path(result[field], label)
    result['prompt_text'] = _text(result['prompt_text'], '参考音频文本', 8000)
    for field in ('prompt_lang', 'text_lang'):
        value = _text(result[field], '语言标识', 32)
        if not re.fullmatch(r'[A-Za-z_-]{1,32}', value):
            raise ValueError('语言标识请填写 zh、en、ja 等代码')
        result[field] = value
    paths = result['aux_ref_audio_paths']
    if not isinstance(paths, list) or len(paths) > 24:
        raise ValueError('辅助参考音频最多配置 24 个绝对路径')
    result['aux_ref_audio_paths'] = [_path(item, '辅助参考音频路径') for item in paths if item != '']
    ranges = {
        'top_k': (1, 100, True), 'top_p': (0.01, 1, False),
        'temperature': (0.01, 2, False), 'batch_size': (1, 32, True),
        'batch_threshold': (0.01, 1, False), 'speed_factor': (0.25, 4, False),
        'fragment_interval': (0, 5, False), 'seed': (-1, 2**31 - 1, True),
        'repetition_penalty': (0.5, 3, False),
    }
    for field, (minimum, maximum, integer) in ranges.items():
        result[field] = _number(result[field], field, minimum, maximum, integer)
    for field in ('split_bucket', 'parallel_infer'):
        result[field] = _bool(result[field], field)
    if result['text_split_method'] not in {f'cut{i}' for i in range(6)}:
        raise ValueError('文本切分方式必须选择 cut0 到 cut5')
    return result


class VoiceConfigStore:
    def __init__(self, project_dir):
        self.project_dir = Path(project_dir)
        self.path = self.project_dir / 'data' / 'voice_settings.json'

    def _read(self):
        if not self.path.is_file():
            return defaults()
        try:
            if self.path.stat().st_size > MAX_CONFIG_BYTES:
                raise ValueError()
            saved = json.loads(self.path.read_text(encoding='utf-8-sig'))
            return self._validate(saved)
        except (OSError, ValueError, TypeError, KeyError):
            # 不静默覆盖损坏文件；用户可修复原配置或明确重新配置。
            raise ValueError('语音配置文件损坏，请检查 data/voice_settings.json') from None

    def _validate(self, payload, previous=None):
        if not isinstance(payload, dict) or set(payload) - set(defaults()):
            raise ValueError('语音设置格式无效')
        result = deepcopy(previous or defaults())
        result.update(payload)
        if result['schema_version'] != 1:
            raise ValueError('语音配置版本不受支持')
        for group in ('tts', 'asr'):
            field = group + '_providers'
            raw = result[field]
            if not isinstance(raw, list) or len(raw) > MAX_PROVIDERS:
                raise ValueError(f'每类最多配置 {MAX_PROVIDERS} 个语音提供商')
            old = {item['id']: item for item in (previous or {}).get(field, [])}
            providers = [_provider(item, group, old.get(item.get('id')) if isinstance(item, dict) else None)
                         for item in raw]
            ids = [item['id'] for item in providers]
            if len(set(ids)) != len(ids):
                raise ValueError('同类语音提供商 ID 不能重复')
            result[field] = providers
            active = _text(result['active_' + group], '当前语音提供商', 64)
            if active and active not in ids:
                if 'active_' + group in payload:
                    raise ValueError('当前选择的语音提供商不存在')
                active = next((item['id'] for item in providers if item['enabled']), '')
            result['active_' + group] = active
        result['auto_speak'] = _bool(result['auto_speak'], '自动朗读')
        style = result['voice_waveform_style']
        if not isinstance(style, str) or style not in {'pill', 'bare'}:
            raise ValueError('语音波形外观必须选择条状边框或无边框')
        for key, low, high in [('output_volume', 0, 100), ('voice_orb_size', 24, 64),
                               ('silence_ms', 300, 5000), ('max_record_seconds', 5, 60)]:
            result[key] = _number(result[key], key, low, high, integer=True)
        result['vad_threshold'] = _number(result['vad_threshold'], '语音检测阈值', 0.001, 0.5)
        result['input_device'] = _text(result['input_device'], '麦克风设备', 200)
        return result

    def _write(self, values):
        encoded = json.dumps(values, ensure_ascii=False, indent=2).encode('utf-8')
        if len(encoded) > MAX_CONFIG_BYTES:
            raise ValueError('语音配置过大')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, prefix='.voice-', suffix='.tmp', delete=False) as file:
                temporary = Path(file.name)
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def public(self):
        with _SAVE_LOCK:
            values = self._read()
            for field in ('tts_providers', 'asr_providers'):
                for provider in values[field]:
                    provider['api_key_configured'] = bool(provider['api_key'])
                    provider['api_key'] = ''
            return values

    def save(self, payload):
        with _SAVE_LOCK:
            self._write(self._validate(payload, self._read()))
            return self.public()

    def provider(self, kind, provider_id=None):
        if kind not in ('tts', 'asr'):
            raise ValueError('语音模块类型无效')
        with _SAVE_LOCK:
            values = self._read()
            target = provider_id if provider_id is not None else values['active_' + kind]
            provider = next((item for item in values[kind + '_providers'] if item['id'] == target), None)
            if provider is None:
                raise ValueError('请先在设置中选择语音提供商')
            if not provider['enabled']:
                raise ValueError('当前语音提供商尚未启用')
            return deepcopy(provider)

    def clear_key(self, kind, provider_id):
        if kind not in ('tts', 'asr'):
            raise ValueError('语音模块类型无效')
        with _SAVE_LOCK:
            values = self._read()
            provider = next((item for item in values[kind + '_providers'] if item['id'] == provider_id), None)
            if provider is None:
                raise ValueError('语音提供商不存在')
            provider['api_key'] = ''
            self._write(values)
            return self.public()


def gsv_preset_from_text(path):
    """仅供显式导入工具使用；默认配置不会自动读取任何人的桌面文件。"""
    lines = [line.strip() for line in Path(path).read_text(encoding='utf-8-sig').splitlines()]
    result = gsv_provider_defaults()
    skip = ('必填', '即', '请填写', '默认为', 'provider_group.', '1为', '可选值', '超时时间，',
            '辅助参考音频文件，', '用于结果的', '建议用')

    def value_after(label):
        for index, line in enumerate(lines):
            if line == label:
                for value in lines[index + 1:]:
                    if value and not value.startswith(skip):
                        return value
        return ''

    result['id'] = value_after('ID') or result['id']
    for label, key in [('API Base URL', 'base_url'), ('GPT模型文件路径', 'gpt_weights'),
                       ('SoVITS模型文件路径', 'sovits_weights'), ('参考音频文件路径', 'ref_audio_path'),
                       ('参考音频文本', 'prompt_text'), ('参考音频文本语言', 'prompt_lang'),
                       ('文本语言', 'text_lang'), ('切分文本的方法', 'text_split_method')]:
        value = value_after(label)
        if value:
            result[key] = value
    auxiliary = value_after('辅助参考音频文件路径')
    if auxiliary and (Path(auxiliary).is_absolute() or PureWindowsPath(auxiliary).is_absolute()):
        directory = Path(auxiliary)
        result['aux_ref_audio_paths'] = ([str(item) for item in sorted(directory.rglob('*'))
                                         if item.is_file() and item.suffix.lower() in ('.wav', '.mp3', '.flac', '.ogg', '.m4a')
                                         and item.resolve().is_relative_to(directory.resolve())][:24]
                                        if directory.is_dir() else [auxiliary])
    for label, key in [('超时时间', 'timeout'), ('生成语音的多样性', 'top_k'),
                       ('核采样的阈值', 'top_p'), ('生成语音的随机性', 'temperature'),
                       ('批处理大小', 'batch_size'), ('批处理阈值', 'batch_threshold'),
                       ('语音播放速度', 'speed_factor'), ('语音片段之间的间隔时间', 'fragment_interval'),
                       ('随机种子', 'seed'), ('重复惩罚因子', 'repetition_penalty')]:
        value = value_after(label)
        try:
            result[key] = float(value)
        except ValueError:
            pass
    return _provider(result, 'tts')
