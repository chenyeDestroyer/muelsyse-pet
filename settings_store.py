"""本地设置：API 隐藏密钥，原子保存覆盖项，环境参数在重启时加载。"""

from copy import deepcopy
import json
import math
import os
from pathlib import Path
from threading import RLock
import tempfile

from dotenv import dotenv_values, load_dotenv
from image_limits import DEFAULT_IMAGE_MAX_MB, MAX_CONFIGURABLE_IMAGE_MB

from character_profile import (
    _read_saved_document, active_character_id, character_ids, get_character,
    new_character_template, normalize_character, settings_file_path,
    validate_character_id,
)


PROJECT_DIR = Path(__file__).resolve().parent
_SAVE_LOCK = RLock()
_RUNTIME_RESOURCES = {}
LIVE_FIELDS = {
    'PET_IMAGE_MAX_MB',
    'PET_HEIGHT', 'PET_SLEEP_AFTER_MS', 'PET_UI_ANIMATIONS', 'PET_IDLE_INTERACTION_MS',
    'PET_CHAT_ORB_SIZE', 'PET_BUBBLE_WIDTH', 'PET_BUBBLE_PREVIEW_CHARS',
    'PET_BUBBLE_DISMISS_MS', 'PET_BUBBLE_FONT_FAMILY', 'PET_BUBBLE_FONT_SIZE',
    'PET_BUBBLE_TEXT_COLOR', 'PET_BUBBLE_BG_COLOR', 'PET_BUBBLE_BORDER_COLOR',
    'PET_BUBBLE_ACCENT_COLOR', 'PET_BUBBLE_RADIUS', 'PET_BUBBLE_SHADOW',
    'PET_BUBBLE_CHARS_PER_SECOND',
    'PET_OPENING_ANIMATIONS', 'PET_OPENING_TYPEWRITER_MS', 'PET_OPENING_DISMISS_MS',
    'PET_OPENING_BUBBLE_WIDTH', 'PET_OPENING_BUBBLE_HEIGHT', 'PET_OPENING_FONT_FAMILY',
    'PET_OPENING_FONT_SIZE', 'PET_OPENING_TEXT_COLOR', 'PET_OPENING_BG_COLOR',
    'PET_OPENING_BORDER_COLOR', 'PET_OPENING_BORDER_RADIUS', 'PET_OPENING_PADDING',
}


def _character_resources(character, character_id):
    return {'avatar': character['avatar'], 'animations': deepcopy(character['animations']),
            'animation_pack': character['animation_pack'],
            'animation_map': deepcopy(character['animation_map']), 'character_id': character_id}


def _field(key, label, group, kind='text', default='', minimum=None, maximum=None, options=None, secret=False):
    field = {'key': key, 'label': label, 'group': group, 'type': kind, 'default': default,
             'secret': secret, 'restart': key not in LIVE_FIELDS}
    if minimum is not None:
        field['min'] = minimum
    if maximum is not None:
        field['max'] = maximum
    if options is not None:
        field['options'] = [{'value': value, 'label': text} for value, text in options]
    return field


FIELDS = [
    _field('PET_IMAGE_MAX_MB', '单张图片上限（MB）', '图片上传', 'number',
           DEFAULT_IMAGE_MAX_MB, 1, MAX_CONFIGURABLE_IMAGE_MB),
    _field('OPENAI_BASE_URL', '模型服务地址', '聊天模型'),
    _field('OPENAI_API_KEY', '模型 API 密钥', '聊天模型', 'password', secret=True),
    _field('OPENAI_MODEL', '聊天模型名称', '聊天模型'),
    _field('PET_MODEL_FALLBACK_ENABLED', '主模型服务故障时切换备用模型', '备用模型', 'checkbox', False),
    _field('FALLBACK_BASE_URL', '备用模型服务地址', '备用模型', default='https://api.minimax.cn/v1'),
    _field('FALLBACK_API_KEY', '备用模型 API 密钥', '备用模型', 'password', secret=True),
    _field('FALLBACK_MODEL', '备用模型名称', '备用模型', default='MiniMax-M3.1-Flash'),
    _field('FALLBACK_TIMEOUT_SECONDS', '备用模型单次请求超时（秒）', '备用模型', 'number', 45, 1, 180),
    _field('PET_SUPERVISOR_STRICT_TOOLS', '主 Agent 工具格式约束（强制开启须服务支持）', '聊天模型', 'select', 'auto',
           options=[('auto', '自动（已知支持的官方地址）'), ('on', '开启（服务须支持 strict）'), ('off', '关闭服务端约束（保留本地校验与纠错）')]),
    _field('PET_MEMORY_PROJECT_TOP_K', '项目事实卡最多返回条数', '上下文装配', 'number', 8, 0, 50),
    _field('PET_MEMORY_SESSION_TOP_K', '会话事实卡最多返回条数', '上下文装配', 'number', 4, 0, 50),
    _field('PET_L1_PREFERENCE_TOP_K', 'L1 通用偏好最多召回条数', '上下文装配', 'number', 4, 0, 50),
    _field('PET_L1_RELATIONSHIP_TOP_K', 'L1 当前角色约定最多召回条数', '上下文装配', 'number', 4, 0, 50),
    _field('PET_L1_TOP_K', 'L1 跨范围合计最多召回条数', '上下文装配', 'number', 8, 0, 50),
    _field('PET_L1_TOKENS', 'L1/L2/L3 合计材料 Token 预算', '上下文装配', 'number', 3000, 256, 32000),
    _field('PET_L3_TOKENS', 'L3 长期要求材料预算', '上下文装配', 'number', 900, 128, 4000),
    _field('PET_L2_TOKENS', 'L2 场景材料预算', '上下文装配', 'number', 1200, 128, 8000),
    _field('PET_L2_TOP_K', 'L2 最多召回场景数（0关闭）', '上下文装配', 'number', 2, 0, 5),
    _field('PET_L2_MIN_FACTS', 'L2 首次整理相关事实数', '上下文装配', 'number', 5, 3, 12),
    _field('PET_L2_NEW_FACTS', 'L2 重建所需新增事实数', '上下文装配', 'number', 3, 1, 12),
    _field('PET_AGENT_CONCURRENCY', '同时执行的专业子任务数', 'Agent执行', 'number', 3, 1, 8),
    _field('VISION_BASE_URL', '视觉服务地址（全空默认DeepSeek；指定型号时可沿用聊天地址）', '视觉模型'),
    _field('VISION_API_KEY', '视觉 API 密钥（仅同服务可沿用聊天密钥）', '视觉模型', 'password', secret=True),
    _field('VISION_MODEL', '视觉模型名称（留空默认 deepseek-flash）', '视觉模型'),
    _field('BAIDU_SEARCH_API_KEY', '百度千帆 AppBuilder 搜索密钥（空为关闭搜索）', '联网搜索', 'password', secret=True),
    _field('CHAT_THREAD_ID', '默认会话 ID', '会话与存储', default='muelsyse-default'),
    _field('PET_USER_ID', '学习记录用户 ID', '会话与存储', default='local-user'),
    _field('PET_NOTES_DIR', '笔记与文件工作目录（空为 data/notes）', '会话与存储', 'path'),
    _field('PET_LEARNING_DB', '学习记录数据库（空为 data/learning.sqlite）', '会话与存储', 'path'),
    _field('PET_SESSIONS_DB', '会话数据库（空为 data/sessions.sqlite）', '会话与存储', 'path'),
    _field('PET_RETRIEVAL_MODE', '笔记检索方式', '笔记检索', 'select', 'keyword',
           options=[('keyword', '关键词（无需向量模型）'), ('semantic', '语义（需要向量模型）')]),
    _field('EMBEDDING_BASE_URL', '向量模型服务地址', '笔记检索'),
    _field('EMBEDDING_API_KEY', '向量模型 API 密钥', '笔记检索', 'password', secret=True),
    _field('EMBEDDING_MODEL', '向量模型名称', '笔记检索'),
    _field('PET_KNOWLEDGE_LEXICAL_SCORER', '关键词评分方式', '知识库检索', 'select', 'basic',
           options=[('basic', '基础词项评分'), ('bm25', 'BM25')]),
    _field('PET_KNOWLEDGE_RERANK_ENABLED', '知识库搜索使用专用重排（失败保留原排序）', '知识库重排', 'checkbox', False),
    _field('RERANK_BASE_URL', '重排服务地址', '知识库重排', default='https://api.siliconflow.cn/v1'),
    _field('RERANK_API_KEY', '重排 API 密钥', '知识库重排', 'password', secret=True),
    _field('RERANK_MODEL', '重排模型名称', '知识库重排', default='Qwen/Qwen3-Reranker-8B'),
    _field('RERANK_TIMEOUT_SECONDS', '重排单次超时（秒；不自动重试）', '知识库重排', 'number', 8, 1, 30),
    _field('KNOWLEDGE_MAX_PAGES', 'AI分块每批最多物理页', '知识库分块', 'number', 4, 1, 30),
    _field('KNOWLEDGE_MAX_CHUNK_CHARS', 'AI单块目标上限（完整公式表格可独立超出）', '知识库分块', 'number', 4000, 500, 20000),
    _field('PET_SEMANTIC_MIN_SCORE', '语义相似度阈值', '笔记检索', 'number', 0.35, -1, 1),
    _field('PET_HEIGHT', '桌宠高度（动画包以待机姿态为基准）', '桌宠与窗口', 'number', 360, 100, 900),
    _field('PET_CHAT_ORB_SIZE', '对话小球大小（像素）', '桌宠与窗口', 'number', 36, 24, 64),
    _field('PET_SLEEP_AFTER_MS', '无互动后睡觉（仅动画包，毫秒）', '桌宠与窗口', 'number', 60000, 10000, 600000),
    _field('PET_UI_ANIMATIONS', '界面动画', '桌宠与窗口', 'checkbox', True),
    _field('PET_UI_FONT_FAMILY', '聊天窗口字体（空为系统字体）', '桌宠与窗口'),
    _field('PET_IDLE_INTERACTION_MS', '桌宠闲置互动间隔（毫秒）', '桌宠与窗口', 'number', 90000, 30000, 600000),
    _field('PET_WEB_PORT', '网页界面端口（0 为自动选择）', '桌宠与窗口', 'number', 0, 0, 65535),
    _field('PET_BUBBLE_WIDTH', '聊天气泡宽度', '聊天气泡', 'number', 340, 220, 420),
    _field('PET_BUBBLE_PREVIEW_CHARS', '聊天气泡预览字数', '聊天气泡', 'number', 100, 40, 160),
    _field('PET_BUBBLE_DISMISS_MS', '聊天气泡收起时间（毫秒，0 为保留）', '聊天气泡', 'number', 8000, 0, 60000),
    _field('PET_BUBBLE_CHARS_PER_SECOND', '聊天气泡显示速度（字/秒，0 为即时）', '聊天气泡', 'number', 10, 0, 60),
    _field('PET_BUBBLE_FONT_FAMILY', '聊天气泡字体（空为系统字体）', '聊天气泡'),
    _field('PET_BUBBLE_FONT_SIZE', '聊天气泡字号', '聊天气泡', 'number', 13, 9, 30),
    _field('PET_BUBBLE_TEXT_COLOR', '聊天气泡文字颜色（空为跟随主题）', '聊天气泡'),
    _field('PET_BUBBLE_BG_COLOR', '聊天气泡背景颜色（空为跟随主题）', '聊天气泡'),
    _field('PET_BUBBLE_BORDER_COLOR', '聊天气泡边框颜色（空为跟随主题）', '聊天气泡'),
    _field('PET_BUBBLE_ACCENT_COLOR', '聊天气泡强调颜色（空为跟随主题）', '聊天气泡'),
    _field('PET_BUBBLE_RADIUS', '聊天气泡圆角', '聊天气泡', 'number', 26, 0, 32),
    _field('PET_BUBBLE_SHADOW', '聊天气泡阴影强度（0 为关闭）', '聊天气泡', 'number', 10, 0, 24),
    _field('PET_OPENING_GREETING_ENABLED', '启动时显示问候', '启动问候', 'checkbox', True),
    _field('PET_OPENING_MODE', '启动问候方式', '启动问候', 'select', 'memory',
           options=[('memory', '依据会话记忆生成'), ('fixed', '使用角色固定问候语')]),
    _field('PET_OPENING_ANIMATIONS', '启动问候动画', '启动问候', 'select', '',
           options=[('', '继承界面动画'), ('true', '开启'), ('false', '关闭')]),
    _field('PET_OPENING_GREETING_DELAY_MS', '启动问候延迟（毫秒）', '启动问候', 'number', 1200, 0, 60000),
    _field('PET_OPENING_TYPEWRITER_MS', '问候逐字显示间隔（毫秒）', '启动问候', 'number', 45, 0, 1000),
    _field('PET_OPENING_DISMISS_MS', '启动问候收起时间（毫秒，0 为保留）', '启动问候', 'number', 12000, 0, 120000),
    _field('PET_OPENING_BUBBLE_WIDTH', '启动问候气泡宽度', '启动问候外观', 'number', 340, 220, 700),
    _field('PET_OPENING_BUBBLE_HEIGHT', '启动问候卡片高度上限', '启动问候外观', 'number', 240, 90, 500),
    _field('PET_OPENING_FONT_FAMILY', '启动问候字体（空为继承）', '启动问候外观'),
    _field('PET_OPENING_FONT_SIZE', '启动问候字号', '启动问候外观', 'number', 13, 9, 30),
    _field('PET_OPENING_TEXT_COLOR', '启动问候文字颜色（空为跟随聊天气泡与主题）', '启动问候外观'),
    _field('PET_OPENING_BG_COLOR', '启动问候背景颜色（空为跟随聊天气泡与主题）', '启动问候外观'),
    _field('PET_OPENING_BORDER_COLOR', '启动问候边框颜色（空为跟随聊天气泡与主题）', '启动问候外观'),
    _field('PET_OPENING_BORDER_RADIUS', '启动问候边框圆角', '启动问候外观', 'number', 26, 0, 40),
    _field('PET_OPENING_PADDING', '启动问候内边距', '启动问候外观', 'number', 22, 4, 40),
]
_FIELD_MAP = {field['key']: field for field in FIELDS}


def _base_environment(project_dir) -> dict:
    path = Path(project_dir) / '.env'
    file_values = dotenv_values(path, encoding='utf-8-sig', interpolate=False) if path.is_file() else {}
    values = {field['key']: field['default'] for field in FIELDS}
    for key, value in file_values.items():
        if key in _FIELD_MAP and value is not None:
            values[key] = value
    for key in _FIELD_MAP:
        if key in os.environ:
            values[key] = os.environ[key]
    return values


def _typed_value(field, raw):
    if field['type'] == 'checkbox':
        if isinstance(raw, bool):
            return raw
        if str(raw).strip().lower() in ('true', '1', 'yes', 'on'):
            return True
        if str(raw).strip().lower() in ('false', '0', 'no', 'off'):
            return False
        if raw == '':
            return field['default']
        raise ValueError(f"{field['label']}必须选择开启或关闭。")
    if field['type'] == 'number':
        try:
            if isinstance(raw, bool):
                raise ValueError
            value = float(raw)
            if not math.isfinite(value):
                raise ValueError
            if isinstance(field['default'], int):
                if not value.is_integer():
                    raise ValueError
                value = int(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{field['label']}必须填写有效数字。") from None
        if value < field['min'] or value > field['max']:
            raise ValueError(f"{field['label']}范围为 {field['min']} 到 {field['max']}。")
        return value
    if not isinstance(raw, str):
        raise ValueError(f"{field['label']}必须填写文本。")
    if '\x00' in raw or len(raw) > 8000:
        raise ValueError(f"{field['label']}文本过长或包含无效字符。")
    value = raw if field['secret'] else raw.strip()
    if field['type'] == 'select' and value not in {item['value'] for item in field['options']}:
        raise ValueError(f"{field['label']}的选项无效。")
    return value


def _environment_text(field, value):
    if field['type'] == 'checkbox':
        return 'true' if value else 'false'
    return str(value)


def _display_value(field, raw):
    try:
        return _typed_value(field, raw)
    except ValueError:
        # 手工 .env 的无效数值与运行时配置一致回退，不把损坏值当成已校验的新配置。
        return field['default']


def load_settings_environment(project_dir=None) -> None:
    """启动时先加载 .env，再应用用户保存的已校验覆盖项；不在保存时调用。"""
    root = Path(project_dir if project_dir is not None else PROJECT_DIR).resolve()
    document = _read_saved_document(root)
    overrides = document.get('values', {})
    if not isinstance(overrides, dict):
        raise ValueError('设置文件中的参数格式不正确。')
    validated = {}
    for key, raw in overrides.items():
        if key in _FIELD_MAP:
            field = _FIELD_MAP[key]
            validated[key] = _environment_text(field, _typed_value(field, raw))
    resources = _character_resources(get_character(root), active_character_id(document))
    load_dotenv(root / '.env', override=False, encoding='utf-8-sig', interpolate=False)
    os.environ.update(validated)
    # 初始化运行角色；网页保存角色后会同步更新该值。
    os.environ['PET_RUNTIME_CHARACTER_ID'] = active_character_id(document)
    with _SAVE_LOCK:
        _RUNTIME_RESOURCES[str(settings_file_path(root))] = resources


class SettingsStore:
    def __init__(self, project_dir=PROJECT_DIR):
        self.project_dir = Path(project_dir).resolve()
        self.path = settings_file_path(self.project_dir)
        self._runtime_values = _base_environment(self.project_dir)
        with _SAVE_LOCK:
            initial_document = _read_saved_document(self.project_dir)
            initial = _character_resources(get_character(self.project_dir),
                                           active_character_id(initial_document))
            self._runtime_resources = deepcopy(_RUNTIME_RESOURCES.setdefault(str(self.path), initial))
            self._runtime_character = deepcopy(get_character(
                self.project_dir, self._runtime_resources['character_id']))

    def _desired_values(self, document):
        values = _base_environment(self.project_dir)
        overrides = document.get('values', {})
        if not isinstance(overrides, dict):
            raise ValueError('设置文件中的参数格式不正确。')
        for key, raw in overrides.items():
            if key in _FIELD_MAP:
                values[key] = _typed_value(_FIELD_MAP[key], raw)
        return values

    def public(self) -> dict:
        document = _read_saved_document(self.project_dir)
        values = self._desired_values(document)
        fields = []
        for definition in FIELDS:
            field = {key: deepcopy(value) for key, value in definition.items() if key != 'default'}
            raw = values[field['key']]
            field['configured'] = raw is not None and str(raw).strip() != ''
            field['value'] = '' if field['secret'] else _display_value(definition, raw)
            fields.append(field)
        theme = document.get('theme', 'rhine')
        if theme not in ('rhine', 'codex'):
            theme = 'rhine'
        selected = active_character_id(document)
        desired_character = get_character(self.project_dir)
        running_character = (desired_character if selected == self._runtime_resources['character_id']
                             else deepcopy(self._runtime_character))
        ids = character_ids(document)
        return {'theme': theme, 'character': desired_character,
                'running_character': running_character,
                'active_character': active_character_id(document),
                'character_profiles': {key: get_character(self.project_dir, key, document) for key in ids},
                'fields': fields}

    def save(self, payload) -> dict:
        if not isinstance(payload, dict) or set(payload) - {
                'values', 'theme', 'character', 'active_character', 'character_profiles'}:
            raise ValueError('设置请求包含未知字段或格式不正确。')
        with _SAVE_LOCK:
            document = _read_saved_document(self.project_dir)
            values = payload.get('values', {})
            if not isinstance(values, dict):
                raise ValueError('设置参数必须是对象。')
            if set(values) - set(_FIELD_MAP):
                raise ValueError('设置参数包含未知字段。')
            overrides = deepcopy(document.get('values', {}))
            if not isinstance(overrides, dict):
                raise ValueError('设置文件中的参数格式不正确。')
            for key, raw in values.items():
                definition = _FIELD_MAP[key]
                if definition['secret'] and (raw is None or raw == ''):
                    continue  # 空白密钥表示保留，不向 UI 返回原值，也不误清除已有值。
                value = _typed_value(definition, raw)
                if key == 'BAIDU_SEARCH_API_KEY' and value and (
                    not value.isascii() or not value.isprintable()
                ):
                    raise ValueError('百度搜索密钥只能填写可打印的 ASCII 字符；请填写 AppBuilder API Key。')
                overrides[key] = value
            document['values'] = overrides
            if 'theme' in payload:
                if payload['theme'] not in ('rhine', 'codex'):
                    raise ValueError('主题必须选择 rhine 或 codex。')
                document['theme'] = payload['theme']
            profiles = deepcopy(document.get('character_profiles', {}))
            if not isinstance(profiles, dict):
                raise ValueError('角色资料格式不正确。')
            incoming = payload.get('character_profiles', {})
            if not isinstance(incoming, dict):
                raise ValueError('角色资料格式不正确。')
            for key, changes in incoming.items():
                validate_character_id(key)
                if key in character_ids(document):
                    base = get_character(self.project_dir, key, document)
                else:
                    proposed_name = changes.get('name') if isinstance(changes, dict) else ''
                    base = new_character_template(proposed_name)
                profiles[key] = normalize_character(changes, base)
            document['character_profiles'] = profiles
            selected = payload.get('active_character', active_character_id(document))
            validate_character_id(selected)
            if selected not in character_ids(document):
                raise ValueError('角色选择无效。')
            if 'character' in payload:
                current = get_character(self.project_dir, selected, document)
                profiles[selected] = normalize_character(payload['character'], current)
            document['active_character'] = selected
            desired = self._desired_values(document)
            restart_fields = [field['label'] for field in FIELDS
                              if field['restart'] and _display_value(field, desired[field['key']])
                              != _display_value(field, self._runtime_values[field['key']])]
            character = get_character(self.project_dir, selected, document)
            resources = _character_resources(character, selected)
            self._atomic_write(document)
            self._runtime_resources = deepcopy(resources)
            _RUNTIME_RESOURCES[str(self.path)] = deepcopy(resources)
            self._runtime_character = deepcopy(character)
            for field in FIELDS:
                if not field['restart']:
                    self._runtime_values[field['key']] = desired[field['key']]
                    if self.project_dir == PROJECT_DIR:
                        value = desired[field['key']]
                        os.environ[field['key']] = str(value).lower() if isinstance(value, bool) else str(value)
            if self.project_dir == PROJECT_DIR:
                os.environ['PET_RUNTIME_CHARACTER_ID'] = selected
            return {'settings': self.public(), 'restart_required': bool(restart_fields), 'restart_fields': restart_fields}

    def _atomic_write(self, document):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.settings-', suffix='.json', dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
                json.dump(document, stream, ensure_ascii=False, indent=2)
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
