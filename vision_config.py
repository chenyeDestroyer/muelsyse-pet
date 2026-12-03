"""统一视觉服务配置；空型号默认DeepSeek，不跨服务商复用聊天密钥。"""
import os
from urllib.parse import urlsplit

DEFAULT_VISION_MODEL='deepseek-flash'
DEFAULT_VISION_BASE='https://api.deepseek.com'


def _origin(url):
    parsed=urlsplit(url)
    if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('视觉服务地址须为有效HTTP(S)地址，不能包含用户名或密钥')
    return parsed.scheme,parsed.hostname,parsed.port or (443 if parsed.scheme=='https' else 80)


def resolve_vision_config(environment=None,*,require_key=True):
    env=os.environ if environment is None else environment
    main_base=(env.get('OPENAI_BASE_URL') or 'https://api.openai.com/v1').strip().rstrip('/')
    model=(env.get('VISION_MODEL') or '').strip()
    override=(env.get('VISION_BASE_URL') or '').strip().rstrip('/')
    if model:
        base=override or main_base
    else:
        model=DEFAULT_VISION_MODEL
        base=override or DEFAULT_VISION_BASE
        if _origin(base)!=_origin(DEFAULT_VISION_BASE):
            raise ValueError('自定义视觉服务地址需要填写视觉模型名称 VISION_MODEL')
    origin=_origin(base)
    key=(env.get('VISION_API_KEY') or '').strip()
    if not key and origin==_origin(main_base):
        key=(env.get('OPENAI_API_KEY') or '').strip()
    if require_key and not key:
        raise ValueError('请配置该视觉服务的 API 密钥；仅同一服务地址可复用聊天密钥')
    return {'model':model,'base_url':base,'api_key':key}
