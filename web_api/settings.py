"""设置与人设文件导入。设置本身的校验与密钥脱敏仍由 SettingsStore 负责。"""
import base64
import binascii
from typing import Any

from fastapi import APIRouter, Depends

from .dependencies import get_service
from .schemas import PersonaImport

router = APIRouter(tags=['设置'])


@router.get('/api/settings')
def get_settings(service=Depends(get_service)):
    return service.runtime.settings_get()


@router.post('/api/settings')
def save_settings(body: dict[str, Any], service=Depends(get_service)):
    return service.runtime.settings_save(body)


@router.post('/api/persona/import')
def import_persona(body: PersonaImport, service=Depends(get_service)):
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except (ValueError, binascii.Error):
        raise ValueError('导入文件编码无效') from None
    if len(content) > service.MAX_IMPORT_BYTES:
        raise OverflowError('导入文件请小于 1 MB')
    return {'text': service.runtime.import_persona(body.filename, content)}
