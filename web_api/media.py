"""Explicit voice, animation-resource, avatar, and message-image routes."""

import base64
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse

from pet_config import PROJECT_DIR
from vision_service import image_file

from .dependencies import get_service
from .files import file_response


router = APIRouter()


def _query(request: Request, name: str, default: str = ''):
    # Keep the former first-value and blank-value behavior of parse_qs.
    return parse_qs(request.url.query).get(name, [default])[0]


def _project_dir(service):
    return Path(getattr(service.runtime._settings(), 'project_dir', PROJECT_DIR)).resolve()


@router.get('/api/voice/settings')
def voice_settings_get(service: Any = Depends(get_service)):
    return service.voice_store.public()


@router.post('/api/voice/settings')
def voice_settings_save(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    before = service.voice_store._read()
    public = service.voice_store.save(data)
    after = service.voice_store._read()
    if before['tts_providers'] != after['tts_providers'] or before['active_tts'] != after['active_tts']:
        service.voice_service.reset_backend()
    visual_fields = {'voice_waveform_style', 'voice_orb_size', 'output_volume'}
    restart_call = any(before.get(key) != after.get(key)
                       for key in set(before) | set(after) if key not in visual_fields)
    service.runtime._publish('voice_settings', {**public, 'call_restart_required': restart_call})
    return public


@router.post('/api/voice/settings/clear-key')
def voice_settings_clear_key(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    public = service.voice_store.clear_key(data.get('kind'), data.get('provider_id'))
    service.runtime._publish('voice_settings', public)
    return public


@router.post('/api/voice/test')
def voice_test(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    return service.voice_service.test(data.get('kind'), data.get('provider_id'), data.get('text'))


@router.get('/api/voice/packs')
def voice_packs(service: Any = Depends(get_service)):
    return {'packs': service.voice_assets.list_packs()}


@router.get('/api/voice/tracks')
def voice_tracks(request: Request, service: Any = Depends(get_service)):
    return service.voice_assets.tracks(_query(request, 'pack'))


@router.get('/api/voice/audio')
def voice_audio(request: Request, service: Any = Depends(get_service)):
    target = service.voice_assets.resolve_track(_query(request, 'pack'), _query(request, 'track'))
    return file_response(service, target)


@router.get('/api/voice/assets/{task_id}')
def voice_asset_status(task_id: str, service: Any = Depends(get_service)):
    task = service.voice_assets.status(task_id)
    if task is None:
        raise KeyError('语音下载任务不存在')
    return task


@router.post('/api/voice/assets/probe', status_code=202)
def voice_asset_probe(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    return {'task_id': service.voice_assets.start_probe(data.get('name'))}


@router.post('/api/voice/assets/download', status_code=202)
def voice_asset_download(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    task_id = service.voice_assets.start(data.get('name'), languages=data.get('languages'),
                                         tracks=data.get('tracks'))
    return {'task_id': task_id}


@router.post('/api/voice/assets/{task_id}/cancel')
def voice_asset_cancel(task_id: str, data: dict[str, Any] = Body(...),
                       service: Any = Depends(get_service)):
    return service.voice_assets.cancel(task_id)


@router.post('/api/voice/transcribe')
def voice_transcribe(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    encoded = data.get('content_base64')
    if not isinstance(encoded, str) or len(encoded) > 4 * 1024 * 1024:
        raise ValueError('语音内容过大或格式无效')
    content = base64.b64decode(encoded, validate=True)
    return {'text': service.voice_service.transcribe(content, data.get('provider_id'))}


@router.get('/api/assets/operators')
def operators(service: Any = Depends(get_service)):
    return {'operators': service.assets.list_operators()}


@router.get('/api/assets/actions')
def operator_actions(request: Request, service: Any = Depends(get_service)):
    configured = _query(request, 'path').strip()
    if not configured:
        raise ValueError('缺少动画包路径')
    target = Path(configured).expanduser()
    if not target.is_absolute():
        target = _project_dir(service) / target
    from ui.ark_pack_adapter import load_ark_pack
    pack = load_ark_pack(target.resolve())
    return {'actions': [{'id': name, 'label': name, 'count': state.count}
                        for name, state in pack.states.items()]}


@router.get('/api/assets/prts/{task_id}')
def operator_asset_status(task_id: str, service: Any = Depends(get_service)):
    if not task_id or '/' in task_id:
        raise ValueError('下载任务标识无效')
    task = service.assets.status(task_id)
    if task is None:
        raise KeyError('下载任务不存在')
    return task


@router.post('/api/assets/prts/probe', status_code=202)
def operator_asset_probe(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    name = data.get('name')
    if not isinstance(name, str):
        raise ValueError('角色名参数无效')
    return {'task_id': service.assets.start_probe(name)}


@router.post('/api/assets/prts', status_code=202)
def operator_asset_download(data: dict[str, Any] = Body(...), service: Any = Depends(get_service)):
    name = data.get('name')
    if not isinstance(name, str):
        raise ValueError('角色名参数无效')
    skin = data.get('skin') if isinstance(data.get('skin'), str) else '默认'
    actions = data.get('actions') if isinstance(data.get('actions'), list) else []
    task_id = service.assets.start(name, skin=skin, actions=actions, selections=data.get('selections'))
    return {'task_id': task_id}


@router.post('/api/assets/prts/{task_id}/cancel')
def operator_asset_cancel(task_id: str, data: dict[str, Any] = Body(...),
                          service: Any = Depends(get_service)):
    if not task_id or '/' in task_id:
        raise ValueError('下载任务标识无效')
    return service.assets.cancel(task_id)


@router.get('/character/avatar')
def character_avatar(service: Any = Depends(get_service)):
    settings = service.runtime.settings_get()
    character = settings.get('running_character') or settings.get('character', {})
    configured = character.get('avatar', '')
    avatar = Path(configured)
    if not avatar.is_absolute():
        avatar = _project_dir(service) / avatar
    avatar = avatar.resolve()
    suffix = avatar.suffix.lower()
    valid = False
    if (configured and suffix in ('.png', '.jpg', '.jpeg', '.gif', '.webp')
            and avatar.is_file() and avatar.stat().st_size <= 8 * 1024 * 1024):
        with avatar.open('rb') as stream:
            header = stream.read(12)
        valid = ((suffix == '.png' and header.startswith(b'\x89PNG\r\n\x1a\n'))
                 or (suffix in ('.jpg', '.jpeg') and header.startswith(b'\xff\xd8\xff'))
                 or (suffix == '.gif' and header[:6] in (b'GIF87a', b'GIF89a'))
                 or (suffix == '.webp' and header[:4] == b'RIFF' and header[8:12] == b'WEBP'))
    if not valid:
        return JSONResponse({'error': '未配置可显示的角色头像'}, status_code=404)
    return file_response(service, avatar)


@router.get('/api/images/{session_id}/{image_id}')
def message_image(session_id: str, image_id: str, service: Any = Depends(get_service)):
    repository = service.runtime.repository
    repository.get(session_id)
    with repository.connect() as db:
        found = db.execute(
            'SELECT 1 FROM session_messages WHERE user_id=? AND session_id=? AND image_ref=? LIMIT 1',
            (repository.user_id, session_id, image_id)).fetchone()
    if not found:
        return JSONResponse({'error': '图片不存在'}, status_code=404)
    return file_response(service, image_file(repository.user_id, session_id, image_id))
