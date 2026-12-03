"""伙伴的行为配置和抽签规则；这里不接触 Qt 窗口、网络或模型。"""
from copy import deepcopy
import math
import random
import re

ACTION_NAME = re.compile(r'^[a-z][a-z0-9_]{0,99}$')
DEFAULT_BEHAVIOR = {
    'enabled': True,
    'actions': [{'name': name, 'weight': weight} for name, weight in
                [('idle', 4), ('sit', 3), ('move', 2), ('special', 1), ('sleep', 1)]],
    'interval_min_ms': 10000, 'interval_max_ms': 25000,
    'sleep_min_ms': 20000, 'sleep_max_ms': 45000,
    'walk_enabled': True, 'walk_speed_px_s': 35, 'walk_distance_px': 160,
}
DEFAULT_OPENING = {'enabled': None, 'mode': '', 'delay_ms': None,
                   'action': '', 'playback': 'once'}


def bounded_number(value, label, low, high):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not low <= value <= high):
        raise ValueError(f'{label}必须是 {low} 到 {high} 之间的数字。')
    return value


def normalize_behavior(changes=None, base=None):
    changes = {} if changes is None else changes
    if not isinstance(changes, dict) or set(changes) - set(DEFAULT_BEHAVIOR):
        raise ValueError('自由行为配置包含未知字段。')
    result = deepcopy(DEFAULT_BEHAVIOR)
    if base:
        result.update(deepcopy(base))
    for key in ('enabled', 'walk_enabled'):
        if key in changes:
            if not isinstance(changes[key], bool):
                raise ValueError('自由行为开关必须是布尔值。')
            result[key] = changes[key]
    for key, low, high in [
        ('interval_min_ms', 1000, 600000), ('interval_max_ms', 1000, 600000),
        ('sleep_min_ms', 1000, 300000), ('sleep_max_ms', 1000, 300000),
        ('walk_speed_px_s', 5, 200), ('walk_distance_px', 10, 1000),
    ]:
        if key in changes:
            result[key] = bounded_number(changes[key], key, low, high)
    for prefix in ('interval', 'sleep'):
        if result[prefix + '_min_ms'] > result[prefix + '_max_ms']:
            raise ValueError('动作间隔或睡眠时长的最小值不能大于最大值。')
    if 'actions' in changes:
        actions = changes['actions']
        if not isinstance(actions, list) or len(actions) > 64:
            raise ValueError('随机动作池最多支持 64 个动作。')
        seen = set()
        result['actions'] = []
        for entry in actions:
            if (not isinstance(entry, dict) or set(entry) != {'name', 'weight'}
                    or not isinstance(entry['name'], str)
                    or not ACTION_NAME.fullmatch(entry['name']) or entry['name'] in seen):
                raise ValueError('随机动作名称无效或重复。')
            weight = bounded_number(entry['weight'], '动作权重', 1, 100)
            result['actions'].append({'name': entry['name'], 'weight': weight})
            seen.add(entry['name'])
    return result


def normalize_opening(changes=None, base=None):
    changes = {} if changes is None else changes
    if not isinstance(changes, dict) or set(changes) - set(DEFAULT_OPENING):
        raise ValueError('登场表现包含未知字段。')
    result = deepcopy(DEFAULT_OPENING)
    if base:
        result.update(base)
    result.update(changes)
    if result['enabled'] is not None and not isinstance(result['enabled'], bool):
        raise ValueError('登场问候开关必须为布尔值或继承。')
    if result['mode'] not in ('', 'fixed', 'memory'):
        raise ValueError('登场问候方式无效。')
    if result['delay_ms'] is not None:
        bounded_number(result['delay_ms'], '登场延迟', 0, 60000)
    if (not isinstance(result['action'], str)
            or result['action'] and not ACTION_NAME.fullmatch(result['action'])):
        raise ValueError('登场动作名称无效。')
    if result['playback'] not in ('once', 'during'):
        raise ValueError('登场动作应选择播放一次或问候期间播放。')
    return result


def action_kind(name):
    """以后基建动作带 base_ 前缀时，仍能认出行走与睡眠。"""
    return 'sleep' if name == 'sleep' or name.endswith('_sleep') else (
        'move' if name == 'move' or name.endswith('_move') else 'pose')


def eligible_actions(settings, available, *, allow_sleep=True):
    """available 是动作名→帧目录身份；两个名字同一目录只参加一次抽签。"""
    candidates, seen = [], set()
    for item in settings['actions']:
        name = item['name']
        identity = available.get(name)
        if identity is None or identity in seen or (not allow_sleep and action_kind(name) == 'sleep'):
            continue
        candidates.append(item)
        seen.add(identity)
    return candidates


def choose_action(settings, available, *, previous=None, allow_sleep=True, rng=None):
    rng = rng or random
    candidates = eligible_actions(settings, available, allow_sleep=allow_sleep)
    alternate = [item for item in candidates
                 if available[item['name']] != available.get(previous)]
    candidates = alternate or candidates  # 只选一个动作时，允许重复。
    if not candidates:
        return None
    return rng.choices([item['name'] for item in candidates],
                       weights=[item['weight'] for item in candidates], k=1)[0]
