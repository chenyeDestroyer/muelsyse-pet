"""从 PRTS 下载方舟干员基建动画，转换为本项目动画包并安装。

只做本地学习用途；资源版权与 PRTS 站内许可以原站为准。
"""

import base64
from copy import deepcopy
import functools
import http.server
import json
import math
import os
from pathlib import Path
import re
import shutil
import socketserver
import subprocess
import threading
from threading import Lock, Thread
import time
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4

from pet_config import PROJECT_DIR
from ui.ark_pack_adapter import load_ark_pack, MAX_STATES, MAX_TOTAL_FRAMES, MAX_MANIFEST_BYTES


PRTS_BASE = 'https://prts.wiki'
PRTS_API = PRTS_BASE + '/api.php'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36')
ANIMATIONS = ('Interact', 'Move', 'Relax', 'Sit', 'Sleep')
MODEL_PREFIXES = {'基建': '', '正面': 'battle_front_', '背面': 'battle_back_', '战斗': 'battle_'}


def downloadable_action(name):
    """Default 是占位姿态，排除下载；不影响名为“默认”的时装。"""
    return bool(str(name or '').strip()) and str(name).strip().casefold() != 'default'
STATE_NAMES = {
    'default': 'default',
    'interact': 'interact',
    'move': 'move',
    'relax': 'relax',
    'sit': 'sit',
    'sleep': 'sleep',
}

def action_state_name(action, model='基建'):
    """把 PRTS 动作名转成 manifest 使用的安全动作名。"""
    key = str(action or '').strip().lower()
    safe = re.sub(r'[^a-z0-9_]+', '_', key).strip('_')
    if not safe:
        return ''
    if not safe[0].isalpha():
        safe = 'action_' + safe
    return MODEL_PREFIXES[model] + safe[:40]


def normalize_selections(selections):
    """显式选择按模型分组；正面与背面的同名动作是两份素材。"""
    if not isinstance(selections, list) or not 1 <= len(selections) <= len(MODEL_PREFIXES):
        raise AssetError('请至少勾选一个模型的动作。')
    result, models, total = [], set(), 0
    for group in selections:
        if not isinstance(group, dict) or set(group) != {'model', 'actions'}:
            raise AssetError('动作选择格式无效。')
        model, actions = group['model'], group['actions']
        if not isinstance(model, str) or model not in MODEL_PREFIXES or model in models:
            raise AssetError('模型类别无效或重复。')
        if not isinstance(actions, list) or not actions:
            raise AssetError('请勾选需要下载的动作。')
        names = []
        for name in actions:
            if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_. -]{0,79}', name):
                raise AssetError('动作名称无效。')
            if downloadable_action(name) and name not in names:
                names.append(name)
        if not names:
            raise AssetError('没有可下载的动作，Default 为占位姿态。')
        total += len(names)
        if total > 64:
            raise AssetError('单次最多下载 64 个动作，请分批选择。')
        states = [action_state_name(name, model) for name in names]
        if len(set(states)) != len(states):
            raise AssetError('动作名称转换后重复，请分别下载。')
        result.append({'model': model, 'actions': names})
        models.add(model)
    return result
FPS = 60
SIZE = 1000
MIN_WEBM_BYTES = 1000
MAX_OPERATOR_NAME = 80
MAX_DOWNLOAD_BYTES = 80 * 1024 * 1024
_INVALID_FOLDER = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class AssetError(RuntimeError):
    pass


class TaskCancelled(AssetError):
    pass


def safe_component(value):
    """把角色名变成 Windows 下可用的目录名，同时保留中文与常见符号。"""
    text = str(value or '').strip()
    text = _INVALID_FOLDER.sub('_', text).strip(' .')
    return text[:80] or 'operator'


def _http_json(url, timeout=15):
    request = urllib.request.Request(url, headers={
        'User-Agent': USER_AGENT,
        'Accept': 'application/json',
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(4 * 1024 * 1024)
    except (urllib.error.URLError, OSError, TimeoutError) as error:
        raise AssetError(f'无法连接 PRTS：{type(error).__name__}') from error
    try:
        return json.loads(raw.decode('utf-8-sig'))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise AssetError('PRTS 返回了无法解析的数据。') from error


def resolve_operator_title(name):
    """用户必须提供 PRTS 上完全一致的角色页面标题。"""
    name = str(name or '').strip()
    if not name or len(name) > MAX_OPERATOR_NAME or _INVALID_FOLDER.search(name) or not re.search(r'[\u3400-\u9fff]', name):
        raise AssetError('请输入有效的 PRTS 角色名。')
    return name


def _find_browser():
    candidates = [
        os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE', ''),
        r'C:\Program Files\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
        '/usr/bin/google-chrome',
        '/usr/bin/chromium',
    ]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def _select_option(page, select, text):
    select.click()
    page.wait_for_timeout(500)
    option = page.locator('.n-base-select-option', has_text=text).first
    if option.count() == 0:
        raise AssetError(f'PRTS 模型查看器里找不到选项：{text}')
    option.click()
    page.wait_for_timeout(1200)


def _find_download_button(page):
    locator = page.locator('button.n-button').filter(
        has=page.locator('svg path[d^="M19 9h-4V3H9v6H5l7 7l7-7z"]')
    )
    if locator.count() == 0:
        raise AssetError('PRTS 页面里找不到 WebM 下载按钮，站点结构可能已变化。')
    return locator.first


def _select_skin(page, skin):
    if not skin or skin == '默认':
        return
    chip = page.locator('.sv__chips button', has_text=skin).first
    if chip.count() == 0:
        raise AssetError(f'PRTS 中找不到时装：{skin}')
    chip.click()
    page.wait_for_timeout(3000)


def _set_transparent_background(page):
    """新版 PRTS 默认随网页主题使用实色背景，导出前必须切换透明。"""
    button = page.locator('.sv__bg button[data-bg="none"]')
    if button.count() != 1:
        raise AssetError('PRTS 透明背景选项未找到，停止导出，避免生成带灰色底的素材。')
    button.click()
    if button.get_attribute('aria-pressed') != 'true':
        raise AssetError('PRTS 透明背景未生效，请重新读取角色后重试。')


def _select_model(page, model):
    options = page.locator('select[aria-label="模型"] option').all_text_contents()
    if model not in [label.strip() for label in options]:
        raise AssetError(f'当前时装没有提供“{model}”模型。')
    page.select_option('select[aria-label="模型"]', label=model)
    page.wait_for_timeout(5000)


def _action_button(page, name):
    # Start / Skill_Start、Attack / Attack_Loop 不能用子串命中。
    buttons = page.locator('.sv__anims .sv__anim')
    for index in range(buttons.count()):
        if buttons.nth(index).inner_text().splitlines()[0].strip() == name:
            return buttons.nth(index)
    raise AssetError(f'当前模型中找不到动作：{name}')


def _parse_action_text(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not downloadable_action(lines[0]):
        return None
    count = next((int(match.group(1)) for line in lines[1:]
                  if (match := re.fullmatch(r'(\d+)\s*F', line))), None)
    label = next((line for line in lines[1:] if not re.fullmatch(r'\d+\s*F', line)), lines[0])
    return {'id': lines[0], 'label': label, 'count': count}


def _load_prts_viewer(page, title):
    page.goto(PRTS_BASE + '/w/' + urllib.parse.quote(title),
              wait_until='domcontentloaded', timeout=30000)
    page.wait_for_timeout(3000)
    load_btn = page.locator('button', has_text='载入模型').first
    if load_btn.count() == 0:
        raise AssetError('PRTS 页面没有找到模型查看器，角色名可能不正确。')
    load_btn.scroll_into_view_if_needed()
    load_btn.click()
    page.wait_for_timeout(8000)


def _export_timeline_frames(page, out_dir, state, progress=None):
    """从原动作时间轴取 [0, duration) 的 60 FPS PNG，不猜测或删除停顿帧。

    PRTS 的范围滑块使用 30 FPS 原始帧单位；PNG 导出会同步重绘 1000px
    透明画布。临时截获该画布的 toBlob，保存重绘结果，避免每帧触发下载。
    原方法在 finally 恢复，只有完整且透明的帧集才会发布到 timeline.json。
    """
    from io import BytesIO
    from PIL import Image

    if not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', str(state)):
        raise AssetError('时间轴动作名无效。')
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stage = out_dir / ('.timeline-' + state + '-' + uuid4().hex)
    stage.mkdir()
    try:
        native_count = page.evaluate("""() => {
          const root = document.querySelector('.sv');
          const seek = root?.querySelector('.sv__seek');
          const canvas = root?.querySelector('canvas.sv__canvas');
          const png = [...(root?.querySelectorAll('button') || [])]
            .find(button => button.textContent.trim() === 'PNG');
          if (!seek || !canvas || !png || png.disabled) throw Error('PRTS 时间轴或 PNG 导出不可用');
          return Number(seek.max);
        }""")
        if (not isinstance(native_count, (int, float)) or not math.isfinite(native_count)
                or native_count != int(native_count) or not 0 < native_count <= 1500):
            raise AssetError('PRTS 原动作帧数无效或时长超过 50 秒。')
        count = round(native_count / 30 * FPS)
        transparent = False
        visible = False
        for frame_index in range(count):
            if progress and (frame_index == 0 or frame_index % FPS == 0 or frame_index == count - 1):
                progress(5 + round(frame_index / max(1, count - 1) * 42),
                         f'正在精确采样 {state} · {frame_index + 1}/{count} 帧')
            data_url = page.evaluate("""({index, fps}) => {
              const root = document.querySelector('.sv');
              const seek = root.querySelector('.sv__seek');
              const canvas = root.querySelector('canvas.sv__canvas');
              const png = [...root.querySelectorAll('button')]
                .find(button => button.textContent.trim() === 'PNG');
              const original = canvas.toBlob;
              let captured = null;
              try {
                // step=1 会把半个原生帧四舍五入；any 允许 1/60 秒采样。
                seek.step = 'any'; seek.value = String(index * 30 / fps);
                seek.dispatchEvent(new Event('input', {bubbles: true}));
                canvas.toBlob = function () { captured = this.toDataURL('image/png'); };
                png.click();
                if (!captured) throw Error('PRTS PNG 导出未返回画布');
                return captured;
              } finally { canvas.toBlob = original; }
            }""", {'index': frame_index, 'fps': FPS})
            if not isinstance(data_url, str) or not data_url.startswith('data:image/png;base64,'):
                raise AssetError('PRTS 时间轴未返回 PNG。')
            data = base64.b64decode(data_url.partition(',')[2], validate=True)
            with Image.open(BytesIO(data)) as image:
                if image.format != 'PNG' or image.size != (SIZE, SIZE):
                    raise AssetError('PRTS PNG 格式或导出尺寸已变化。')
                alpha = image.convert('RGBA').getchannel('A')
                extrema = alpha.getextrema()
                if extrema[0] >= 240:
                    raise AssetError('PRTS 时间轴中出现不透明背景帧。')
                transparent = transparent or extrema[0] < 240
                visible = visible or extrema[1] > 10
            (stage / f'frame_{frame_index:04d}.png').write_bytes(data)
        if not transparent or not visible:
            raise AssetError('PRTS 时间轴动画没有透明背景或没有可见角色。')
        info = {'source': 'prts-timeline', 'fps': FPS, 'size': SIZE,
                'native_fps': 30, 'native_count': int(native_count),
                'count': count, 'duration': round(native_count / 30 * 1000)}
        meta_path = out_dir / 'timeline.json'
        document = {'states': {}}
        if meta_path.is_file():
            loaded = json.loads(meta_path.read_text(encoding='utf-8'))
            if isinstance(loaded, dict) and isinstance(loaded.get('states'), dict):
                document = loaded
        target = out_dir / 'timeline_frames' / state
        target.parent.mkdir(exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        stage.replace(target)
        document['states'][state] = info
        temporary_meta = out_dir / ('timeline-' + uuid4().hex + '.json')
        temporary_meta.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary_meta.replace(meta_path)
        return info
    except TaskCancelled:
        raise
    except AssetError:
        raise
    except Exception as error:
        raise AssetError(f'{state} 原时间轴采样失败：{error}') from error
    finally:
        if stage.exists():
            shutil.rmtree(stage)


def export_timeline_only(title, out_dir, progress=None, skin=None, actions=None):
    """只重新采样当前 PRTS 原时间轴；已有 WebM 可原样保留作兼容。

    参数与 export_webm 一致，actions 可指定 Relax/Move/Sit/Sleep 等动作。
    返回成功导出的 {state: metadata}；任一明确请求未完成时不假报成功。
    """
    from playwright.sync_api import sync_playwright

    requested = {str(item).strip().lower() for item in actions if downloadable_action(item)} if actions else None
    if actions and not requested:
        raise AssetError('没有可采样的动作。')
    browser_path = _find_browser()
    results = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True,
            **({'executable_path': browser_path} if browser_path else {}))
        try:
            page = browser.new_page(viewport={'width': 1400, 'height': 1000}, user_agent=USER_AGENT)
            _load_prts_viewer(page, title)
            if page.locator('select[aria-label="模型"]').count() == 0:
                raise AssetError('当前 PRTS 查看器不支持原时间轴 PNG 采样；请保留 WebM 原播放。')
            _select_skin(page, skin)
            page.select_option('select[aria-label="模型"]', '基建')
            page.wait_for_timeout(8000)
            _set_transparent_background(page)
            locator = page.locator('.sv__anims .sv__anim')
            names = [locator.nth(index).inner_text().splitlines()[0].strip()
                     for index in range(locator.count())]
            names = [name for name in names if downloadable_action(name)
                     and (requested is None or name.lower() in requested)]
            for index, action in enumerate(names):
                state = action_state_name(action)
                locator.filter(has_text=action).first.click()
                page.wait_for_timeout(200)
                def report(percent, message, action_index=index):
                    if progress:
                        progress(5 + round((action_index + (percent - 5) / 42) / max(1, len(names)) * 90), message)
                results[state] = _export_timeline_frames(page, out_dir, state, report)
        finally:
            browser.close()
    missing = {action_state_name(name) for name in requested} - set(results) if requested else set()
    if not results or missing:
        raise AssetError('PRTS 原时间轴未完成动作：' + '、'.join(sorted(missing or requested or {'无可用动作'})))
    if progress:
        progress(100, '原时间轴采样完成；保留动作自然停顿')
    return results


def export_webm(title, out_dir, progress=None, skin=None, actions=None, selections=None, model='基建'):
    """导出实际选择的模型，旧调用不传类别时仍只导出基建。"""
    if selections is not None:
        groups = normalize_selections(selections)
        exported = []
        for index, group in enumerate(groups):
            def report(percent, message, index=index):
                if progress:
                    progress(5 + round((index + max(0, min(1, (percent-5)/42))) / len(groups) * 42), message)
            exported.extend(export_webm(title, out_dir, report, skin=skin,
                                        actions=group['actions'], model=group['model']))
        return exported
    if model not in MODEL_PREFIXES:
        raise AssetError('未知模型类别。')
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise AssetError('缺少 Playwright，请先安装：python -m pip install playwright') from error

    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    requested = {str(item).strip().lower() for item in actions if downloadable_action(item)} if actions else None
    if actions and not requested:
        raise AssetError('没有可下载的动作。Default 已被排除，请重新读取并选择其他动作。')
    browser_path = _find_browser()
    exported = []
    with sync_playwright() as playwright:
        if browser_path:
            browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        else:
            browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(
            accept_downloads=True,
            viewport={'width': 1400, 'height': 1000},
            user_agent=USER_AGENT,
        )
        page = context.new_page()
        try:
            _load_prts_viewer(page, title)

            current_model = page.locator('select[aria-label="模型"]')
            if current_model.count() > 0:
                _select_skin(page, skin)
                _select_model(page, model)
                _set_transparent_background(page)
                actions_locator = page.locator('.sv__anims .sv__anim')
                action_names = []
                for index in range(actions_locator.count()):
                    name = actions_locator.nth(index).inner_text().splitlines()[0].strip()
                    if downloadable_action(name):
                        action_names.append(name)
                selected_names = [name for name in action_names
                                  if requested is None or name.lower() in requested]
                total = len(selected_names)
                completed = 0
                for action in selected_names:
                    state = action_state_name(action, model)
                    if not state:
                        continue
                    completed += 1
                    if progress:
                        progress(5 + int((completed - 1) / max(1, total) * 42),
                                 f'正在导出 {action} ({completed}/{total})')
                    try:
                        button = _action_button(page, action)
                        if button.count() == 0:
                            continue
                        button.click()
                        page.wait_for_timeout(4000)
                        webm_button = page.locator('button', has_text='WebM').first
                        if webm_button.count() == 0 or webm_button.is_disabled():
                            continue
                        with page.expect_download(timeout=120000) as download_info:
                            webm_button.click()
                        download = download_info.value
                        path = out_dir / f'{state}.webm'
                        download.save_as(str(path))
                        if path.stat().st_size >= MIN_WEBM_BYTES:
                            exported.append(path)
                            try:
                                def report(percent, message):
                                    if progress:
                                        progress(5 + int(((completed - 1) + (percent - 5) / 42) /
                                                         max(1, total) * 42), message)
                                _export_timeline_frames(page, out_dir, state, report)
                            except TaskCancelled:
                                raise
                            except AssetError:
                                # 查看器接口变动也不能抛弃已经成功导出的合法视频。
                                if progress:
                                    progress(5 + int(completed / max(1, total) * 42),
                                             f'{action} 时间轴接口不可用，保留完整 WebM 兼容播放')
                    except TaskCancelled:
                        raise
                    except Exception:
                        continue
            else:
                # 兼容 Ark-codex-skill 里记录的旧版 Naive UI 查看器。
                if model != '基建':
                    raise AssetError('旧版查看器暂不支持战斗导出，请等待新版查看器可用。')
                _select_option(page, page.locator('.n-select').nth(0), skin or '默认')
                _select_option(page, page.locator('.n-select').nth(1), '基建')
                animations = [name for name in ANIMATIONS
                              if requested is None or name.lower() in requested]
                total = len(animations)
                completed = 0
                for animation in animations:
                    completed += 1
                    if progress:
                        progress(5 + int((completed - 1) / max(1, total) * 42),
                                 f'正在导出 {animation} ({completed}/{total})')
                    state = action_state_name(animation)
                    try:
                        _select_option(page, page.locator('.n-select').nth(2), animation)
                        page.wait_for_timeout(4000)
                        download_btn = _find_download_button(page)
                        with page.expect_download(timeout=120000) as download_info:
                            download_btn.click()
                        download = download_info.value
                        path = out_dir / f'{state}.webm'
                        download.save_as(str(path))
                        if path.stat().st_size >= MIN_WEBM_BYTES:
                            exported.append(path)
                    except TaskCancelled:
                        raise
                    except Exception:
                        continue
        finally:
            browser.close()
    if not exported:
        raise AssetError('PRTS 没有导出可用的动画，页面结构可能已变化。')
    if requested:
        missing = {action_state_name(name, model) for name in requested} - {path.stem for path in exported}
        if missing:
            raise AssetError('以下勾选动作未能导出有效 WebM：' + '、'.join(sorted(missing)) +
                             '。可能是空视频或导出失败，请取消这些动作后重试；未安装不完整动画包。')
    return exported


def probe_operator(title, progress=None):
    """读取每套时装真实提供的基建、战斗正面／背面模型与动作。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise AssetError('缺少 Playwright，请先安装：python -m pip install playwright') from error

    browser_path = _find_browser()
    result = {'title': title, 'skins': [], 'default_skin': '默认'}
    with sync_playwright() as playwright:
        if browser_path:
            browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        else:
            browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 1400, 'height': 1000}, user_agent=USER_AGENT)
        page = context.new_page()
        try:
            url = PRTS_BASE + '/w/' + urllib.parse.quote(title)
            page.goto(url, wait_until='domcontentloaded', timeout=30000)
            page.wait_for_timeout(3000)
            load_btn = page.locator('button', has_text='载入模型').first
            if load_btn.count() == 0:
                raise AssetError('PRTS 页面没有找到模型查看器，角色名可能不正确。')
            load_btn.scroll_into_view_if_needed()
            load_btn.click()
            page.wait_for_timeout(8000)

            model_select = page.locator('select[aria-label="模型"]')
            if model_select.count() > 0:
                chips = page.locator('.sv__chips button')
                skins = [chips.nth(index).inner_text().strip() for index in range(chips.count())]
                skins = [name for name in skins if name]
                if not skins:
                    skins = ['默认']
                for skin_index, skin_name in enumerate(skins):
                    if progress:
                        progress(int(skin_index / max(1, len(skins)) * 95),
                                 f'正在读取 {skin_name}')
                    if skin_index > 0:
                        chips.nth(skin_index).click()
                        page.wait_for_timeout(5000)
                    models = []
                    labels = page.locator('select[aria-label="模型"] option').all_text_contents()
                    available_models = [label.strip() for label in labels if label.strip() in MODEL_PREFIXES]
                    for model_index, model in enumerate(available_models):
                        if progress:
                            progress(int((skin_index + model_index / max(1, len(available_models))) / max(1, len(skins)) * 95),
                                     f'正在读取 {skin_name} · {model}')
                        _select_model(page, model)
                        action_locator = page.locator('.sv__anims .sv__anim')
                        actions = []
                        for action_index in range(action_locator.count()):
                            action = _parse_action_text(action_locator.nth(action_index).inner_text())
                            if action:
                                actions.append(action)
                        if actions:
                            models.append({'id': model, 'label': model, 'category': 'base' if model == '基建' else 'battle',
                                           'actions': actions})
                    base = next((m['actions'] for m in models if m['id'] == '基建'), [])
                    result['skins'].append({'name': skin_name, 'actions': base, 'models': models})
            else:
                result['skins'] = [{
                    'name': '默认',
                    'actions': [{'id': name, 'label': name, 'count': ''} for name in ANIMATIONS],
                }]
        finally:
            browser.close()
    if not result['skins']:
        raise AssetError('PRTS 没有读取到可用动作。')
    result['default_skin'] = result['skins'][0]['name']
    return result


_HTML_TEMPLATE = r"""<!doctype html>
<html>
<body style="margin:0">
<video id="v" muted playsinline preload="auto"></video>
<canvas id="c"></canvas>
<script>
const SIZE = %d;
const v = document.getElementById('v');
const c = document.getElementById('c');
c.width = SIZE;
c.height = SIZE;
const ctx = c.getContext('2d');
async function capture(src) {
  v.src = src;
  if (v.readyState < 1) {
    await new Promise((res) => v.addEventListener('loadedmetadata', res, { once: true }));
  }
  const frames = [];
  let minX = SIZE, minY = SIZE, maxX = -1, maxY = -1;
  let done;
  const ended = new Promise((res) => { done = res; });
  v.addEventListener('ended', done, { once: true });
  function step(now, meta) {
    ctx.clearRect(0, 0, SIZE, SIZE);
    ctx.drawImage(v, 0, 0, SIZE, SIZE);
    const data = ctx.getImageData(0, 0, SIZE, SIZE).data;
    for (let y = 0; y < SIZE; y += 2) {
      for (let x = 0; x < SIZE; x += 2) {
        const a = data[(y * SIZE + x) * 4 + 3];
        if (a > 10) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }
    frames.push({ t: meta.mediaTime, url: c.toDataURL('image/png') });
    if (!v.ended) v.requestVideoFrameCallback(step);
  }
  v.requestVideoFrameCallback(step);
  await v.play();
  await ended;
  return {
    duration: v.duration,
    frames,
    bbox: maxX >= 0 ? [minX, minY, maxX, maxY] : null
  };
}
window.capture = capture;
</script>
</body>
</html>
""" % SIZE


class _MediaHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self):
        if self.path in ('/', '/index.html'):
            data = _HTML_TEMPLATE.encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        super().do_GET()

    def log_message(self, format, *args):
        pass


def _pick_frames(count, duration, frames):
    if not frames or not 0 < duration <= 50:
        raise AssetError('WebM 无法解码、没有有效帧或时长超过 50 秒。请重新导出该动作。')
    max_t = max(0.01, duration - 0.02)
    result = []
    for index in range(count):
        target = (index / max(1, count)) * max_t
        best = min(frames, key=lambda item: abs(item['t'] - target))
        result.append(best['url'])
    return result


def _finish_manifest(out_dir, manifest, progress):
    # 单独补装战斗动作时绝不能把“部署”变成 idle 并覆盖原来的待机。
    base_states = [state for state in manifest['states'] if not state.startswith('battle_')]
    if base_states:
        base_state = 'relax' if 'relax' in base_states else base_states[0]
        manifest['states']['idle'] = {**manifest['states'][base_state], 'folder': base_state}
    (out_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    if progress:
        progress(94, '60 FPS 动画帧处理完成')
    return out_dir


def _process_ffmpeg(executable, state_files, out_dir, progress):
    """离线解码，不依赖浏览器实时播放速度；libvpx 解码保留 WebM alpha。"""
    from PIL import Image
    manifest = {'fps': FPS, 'size': SIZE, 'states': {}}
    for index, (state, source) in enumerate(state_files.items()):
        if progress:
            progress(52 + int(index / len(state_files) * 40), f'正在处理 {state} · 60 FPS ({index + 1}/{len(state_files)})')
        folder = out_dir / 'frames' / state
        folder.mkdir(parents=True, exist_ok=True)
        filters = (f'fps={FPS},scale={SIZE}:{SIZE}:force_original_aspect_ratio=decrease,'
                   f'pad={SIZE}:{SIZE}:(ow-iw)/2:(oh-ih)/2:color=black@0,format=rgba')
        for decoder in ('libvpx-vp9', 'libvpx'):
            for old in folder.glob('frame_*.png'):
                old.unlink()
            try:
                result = subprocess.run([executable, '-v', 'error', '-y', '-c:v', decoder,
                    '-i', str(source), '-frames:v', '3001', '-vf', filters, '-start_number', '0',
                    str(folder / 'frame_%04d.png')], capture_output=True, timeout=180,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except subprocess.TimeoutExpired as error:
                raise AssetError(f'{state} 解码超时，请检查视频。') from error
            if result.returncode == 0:
                break
        else:
            raise AssetError(f'{state} 无法用 FFmpeg 解码，请检查原 WebM 是否损坏。')
        frames = sorted(folder.glob('frame_*.png'))
        if not frames or len(frames) > 3000:
            raise AssetError(f'{state} 帧数无效或时长超过 50 秒。')
        bbox = None
        for frame_index, path in enumerate(frames):
            with Image.open(path) as image:
                alpha = image.convert('RGBA').getchannel('A')
                if frame_index == 0 and alpha.getextrema()[0] >= 240:
                    raise AssetError(f'{state} 的背景不透明，请重新从 PRTS 导出。')
                bounds = alpha.point([0 if value <= 10 else 255 for value in range(256)]).getbbox()
                if bounds:
                    bbox = bounds if bbox is None else (min(bbox[0], bounds[0]), min(bbox[1], bounds[1]),
                                                       max(bbox[2], bounds[2]), max(bbox[3], bounds[3]))
        if bbox is None:
            raise AssetError(f'{state} 没有可见角色。')
        manifest['states'][state] = {'count': len(frames), 'duration': round(len(frames) / FPS * 1000),
            'bbox': [bbox[0], bbox[1], bbox[2] - 1, bbox[3] - 1], 'source': source.name}
    return _finish_manifest(out_dir, manifest, progress)


def _read_timeline_frames(src_dir, state, document):
    """读取已完整发布的精确采样帧；任何缺帧/损坏都不能作为有效时间轴使用。"""
    from PIL import Image

    info = document.get('states', {}).get(state)
    if not isinstance(info, dict) or info.get('source') != 'prts-timeline':
        return None
    count = info.get('count')
    native_count = info.get('native_count')
    if (info.get('fps') != FPS or info.get('size') != SIZE or info.get('native_fps') != 30
            or not isinstance(count, int) or not 0 < count <= 3000
            or not isinstance(native_count, int) or count != round(native_count / 30 * FPS)
            or info.get('duration') != round(native_count / 30 * 1000)):
        return None
    folder = src_dir / 'timeline_frames' / state
    frames = [folder / f'frame_{index:04d}.png' for index in range(count)]
    if not folder.is_dir() or len(list(folder.glob('frame_*.png'))) != count:
        return None
    bbox = None
    transparent = False
    try:
        for path in frames:
            with Image.open(path) as image:
                if image.format != 'PNG' or image.size != (SIZE, SIZE):
                    return None
                alpha = image.convert('RGBA').getchannel('A')
                if alpha.getextrema()[0] >= 240:
                    return None
                transparent = transparent or alpha.getextrema()[0] < 240
                bounds = alpha.point([0 if value <= 10 else 255 for value in range(256)]).getbbox()
                if bounds:
                    bbox = bounds if bbox is None else (min(bbox[0], bounds[0]), min(bbox[1], bounds[1]),
                                                       max(bbox[2], bounds[2]), max(bbox[3], bounds[3]))
    except (OSError, ValueError):
        return None
    if not transparent or bbox is None:
        return None
    return frames, {**info, 'bbox': [bbox[0], bbox[1], bbox[2] - 1, bbox[3] - 1]}


def process_webm(src_dir, out_dir, progress=None):
    """优先用原时间轴透明帧；旧查看器/缺帧时完整解码 WebM，不猜测删除停顿。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise AssetError('缺少 Playwright，请先安装：python -m pip install playwright') from error

    src_dir = Path(src_dir).resolve()
    out_dir = Path(out_dir).resolve()
    frames_root = out_dir / 'frames'
    webm_out = out_dir / 'webm'
    frames_root.mkdir(parents=True, exist_ok=True)
    webm_out.mkdir(parents=True, exist_ok=True)

    state_files = {}
    for path in sorted(src_dir.glob('*.webm')):
        if path.stat().st_size < MIN_WEBM_BYTES:
            continue
        stem = path.stem.lower()
        if re.fullmatch(r'[a-z][a-z0-9_]*', stem):
            state_files.setdefault(stem, path)
            continue
        for token, state in STATE_NAMES.items():
            if token in stem:
                state_files.setdefault(state, path)
                break
    if not state_files:
        raise AssetError('没有找到可用的 WebM 动画文件。')

    for path in state_files.values():
        shutil.copy2(path, webm_out / path.name)

    timeline_manifest = {'fps': FPS, 'size': SIZE, 'states': {}}
    timeline_path = src_dir / 'timeline.json'
    try:
        timeline = json.loads(timeline_path.read_text(encoding='utf-8')) if timeline_path.is_file() else {}
        if not isinstance(timeline, dict) or not isinstance(timeline.get('states'), dict):
            timeline = {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        timeline = {}
    for state in list(state_files):
        loaded = _read_timeline_frames(src_dir, state, timeline)
        if loaded is None:
            continue
        frames, info = loaded
        folder = frames_root / state
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir(parents=True)
        for path in frames:
            shutil.copy2(path, folder / path.name)
        timeline_manifest['states'][state] = {
            'count': info['count'], 'duration': info['duration'], 'bbox': info['bbox'],
            'source': state_files[state].name, 'timeline_source': info['source'],
            'native_fps': info['native_fps'], 'native_count': info['native_count'],
        }
        del state_files[state]
        if progress:
            progress(52, f'{state} 已使用原时间轴 · {info["count"]} 帧；保留动作自然停顿')
    if not state_files:
        return _finish_manifest(out_dir, timeline_manifest, progress)

    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg:
        result = _process_ffmpeg(ffmpeg, state_files, out_dir, progress)
        if timeline_manifest['states']:
            manifest = json.loads((out_dir / 'manifest.json').read_text(encoding='utf-8'))
            manifest['states'].update(timeline_manifest['states'])
            return _finish_manifest(out_dir, manifest, progress)
        return result

    browser_path = _find_browser()
    manifest = timeline_manifest
    with sync_playwright() as playwright:
        if browser_path:
            browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        else:
            browser = playwright.chromium.launch(headless=True)
        handler = functools.partial(_MediaHandler, directory=str(src_dir))
        server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), handler)
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_address[1]}/'
        try:
            page = browser.new_page(viewport={'width': 900, 'height': 900})
            page.goto(base, wait_until='domcontentloaded')
            total = len(state_files)
            for index, (state, path) in enumerate(state_files.items()):
                if progress:
                    progress(52 + int(index / max(1, total) * 40), f'正在处理 {state} ({index + 1}/{total})')
                source_url = '/' + urllib.parse.quote(path.name)
                result = page.evaluate('(src) => window.capture(src)', source_url)
                duration = float(result.get('duration') or 0)
                count = max(1, round(duration * FPS))
                urls = _pick_frames(count, duration, result.get('frames') or [])
                state_dir = frames_root / state
                if state_dir.exists():
                    shutil.rmtree(state_dir)
                state_dir.mkdir(parents=True, exist_ok=True)
                for frame_index, data_url in enumerate(urls):
                    png = base64.b64decode(data_url.split(',', 1)[1])
                    if frame_index == 0:
                        from io import BytesIO
                        from PIL import Image
                        with Image.open(BytesIO(png)) as image:
                            if image.convert('RGBA').getchannel('A').getextrema()[0] >= 240:
                                raise AssetError(f'{state} 的背景不透明；请使用新版下载流程重新从 PRTS 导出。')
                    (state_dir / f'frame_{frame_index:04d}.png').write_bytes(png)
                bbox = result.get('bbox') or [0, 0, SIZE - 1, SIZE - 1]
                manifest['states'][state] = {
                    'duration': round(duration * 1000),
                    'count': len(urls),
                    'bbox': bbox,
                    'source': path.name,
                }
        finally:
            server.shutdown()
            server.server_close()
            browser.close()

    return _finish_manifest(out_dir, manifest, progress)


def install_pack(source_dir, operators_root, title, progress=None, folder_name=None):
    """把处理好的动画包安装到 assets/operators/<角色>，同角色则合并更新。"""
    source_dir = Path(source_dir).resolve()
    operators_root = Path(operators_root).resolve()
    pack = load_ark_pack(source_dir)
    from PIL import Image
    checked = set()
    for state in pack.states.values():
        for frame in state.frames:
            if frame in checked:
                continue
            try:
                with Image.open(frame) as image:
                    if image.format != 'PNG' or image.size != (pack.size, pack.size):
                        raise ValueError('格式或尺寸不符')
                    image.verify()
            except (OSError, ValueError) as error:
                raise AssetError(f'动画帧损坏，未安装：{frame.name}') from error
            checked.add(frame)
    target = operators_root / safe_component(folder_name or title)
    operators_root.mkdir(parents=True, exist_ok=True)
    source_manifest = json.loads((source_dir / 'manifest.json').read_text(encoding='utf-8-sig'))

    if not target.exists():
        shutil.copytree(source_dir, target)
    else:
        target_manifest_path = target / 'manifest.json'
        target_manifest = {}
        if target_manifest_path.is_file():
            try:
                target_manifest = json.loads(target_manifest_path.read_text(encoding='utf-8-sig'))
            except (OSError, UnicodeError, json.JSONDecodeError):
                target_manifest = {}
        if not isinstance(target_manifest, dict):
            target_manifest = {}
        if target_manifest.get('states') and any(target_manifest.get(key) != source_manifest.get(key) for key in ('fps', 'size')):
            raise AssetError('新旧动画包的 FPS 或画布尺寸不同，未覆盖原素材；请先统一资源规格。')
        target_manifest.setdefault('states', {})
        if not isinstance(target_manifest['states'], dict):
            raise AssetError('原动画包的动作清单无效，未覆盖原素材。')
        merged_states = {**target_manifest['states'], **source_manifest['states']}
        if len(merged_states) > MAX_STATES:
            raise AssetError(f'合并后动作数超过 {MAX_STATES}，未覆盖原素材；请改用独立目录。')
        total_frames = 0
        for info in merged_states.values():
            count = info.get('count') if isinstance(info, dict) else None
            if isinstance(count, bool) or not isinstance(count, int) or count < 1:
                raise AssetError('原动画包的帧数无效，未覆盖原素材。')
            total_frames += count
        if total_frames > MAX_TOTAL_FRAMES:
            raise AssetError(f'合并后总帧数超过 {MAX_TOTAL_FRAMES}，未覆盖原素材；请改用独立目录。')
        target_manifest['fps'] = source_manifest.get('fps', FPS)
        target_manifest['size'] = source_manifest.get('size', SIZE)
        target_manifest['states'] = merged_states
        encoded_manifest = json.dumps(target_manifest, ensure_ascii=False, indent=2)
        if len(encoded_manifest.encode('utf-8')) > MAX_MANIFEST_BYTES:
            raise AssetError('合并后的动画清单过大，未覆盖原素材。')
        # 先验证完整的合并结果，再触碰原素材；分批补装不能绕过整包容量限制。
        for name, info in source_manifest.get('states', {}).items():
            folder = info.get('folder', name) if isinstance(info, dict) else name
            source_folder = source_dir / 'frames' / folder
            target_folder = target / 'frames' / folder
            if source_folder.is_dir():
                if target_folder.exists():
                    shutil.rmtree(target_folder)
                shutil.copytree(source_folder, target_folder)
        webm_source = source_dir / 'webm'
        if webm_source.is_dir():
            webm_target = target / 'webm'
            webm_target.mkdir(parents=True, exist_ok=True)
            for file_path in webm_source.iterdir():
                if file_path.is_file():
                    shutil.copy2(file_path, webm_target / file_path.name)
        referenced = {info.get('folder', name) for name, info in target_manifest['states'].items()
                      if isinstance(info, dict)}
        frames_dir = target / 'frames'
        if frames_dir.is_dir():
            for child in frames_dir.iterdir():
                if child.is_dir() and child.name not in referenced:
                    shutil.rmtree(child)
        (target / 'manifest.json').write_text(encoded_manifest, encoding='utf-8')

    (target / 'SOURCE.md').write_text(
        '# ' + str(title) + ' PRTS 动画素材来源\n\n'
        '- PRTS 页面：' + PRTS_BASE + '/w/' + urllib.parse.quote(str(title)) + '\n'
        '- 导出动作：以 manifest.json 为准，不下载 Default 占位姿态。\n'
        '- 新版查看器优先按原动作时间轴采样透明 PNG，不删除动作内的正常停顿。\n'
        '- 保留 PNG 帧、manifest.json、来源记录和兼容用的原始 WebM。\n'
        '- 素材版权与使用许可请以 PRTS 和游戏权利方为准，仅供个人学习自用。\n',
        encoding='utf-8')
    if progress:
        progress(98, '正在写入资源目录')
    return target


class PrtsAssetService:
    """管理 PRTS 读取/下载任务，并串行执行导出、抽帧和安装。"""

    def __init__(self, operators_root, cache_root=None):
        self.operators_root = Path(operators_root).resolve()
        self.cache_root = Path(cache_root or (PROJECT_DIR / 'data' / 'asset_cache')).resolve()
        self._tasks = {}
        self._cancelled = set()
        self._lock = Lock()

    def list_operators(self):
        if not self.operators_root.is_dir():
            return []
        names = []
        for path in self.operators_root.rglob('manifest.json'):
            if path.is_file():
                names.append(str(path.parent.relative_to(self.operators_root)).replace('\\', '/'))
        return sorted(set(names))

    def status(self, task_id):
        with self._lock:
            task = self._tasks.get(str(task_id))
            return deepcopy(task) if task is not None else None

    def _start_task(self, operator_name, kind, skin=None, actions=None, selections=None):
        name = str(operator_name or '').strip()
        if not name or len(name) > MAX_OPERATOR_NAME or _INVALID_FOLDER.search(name):
            raise AssetError('请输入有效的 PRTS 角色名。')
        if selections is not None:
            selections = normalize_selections(selections)
        with self._lock:
            if any(task.get('status') == 'running' for task in self._tasks.values()):
                raise AssetError('已有资源任务正在运行，请等待完成。')
            task_id = uuid4().hex
            self._tasks[task_id] = {
                'id': task_id,
                'kind': kind,
                'name': name,
                'skin': skin or '默认',
                'actions': list(actions or []),
                'selections': selections,
                'status': 'running',
                'progress': 1,
                'message': '准备连接 PRTS...',
                'target': '',
                'result': None,
                'error': '',
            }
        target = self._run_probe if kind == 'probe' else self._run
        Thread(target=target, args=(task_id, name, skin, actions, selections), daemon=True).start()
        return task_id

    def start(self, operator_name, skin=None, actions=None, selections=None):
        return self._start_task(operator_name, 'download', skin=skin, actions=actions, selections=selections)

    def start_probe(self, operator_name):
        return self._start_task(operator_name, 'probe')

    def cancel(self, task_id):
        with self._lock:
            task = self._tasks.get(str(task_id))
            if task is None:
                raise KeyError('资源任务不存在。')
            if task.get('status') == 'running':
                self._cancelled.add(str(task_id))
                task['message'] = '正在取消...'
            return deepcopy(task)

    def _update(self, task_id, **changes):
        with self._lock:
            task = self._tasks.get(task_id)
            if task is None:
                return
            task.update(changes)

    def _check_cancel(self, task_id):
        with self._lock:
            if task_id in self._cancelled:
                raise TaskCancelled('已取消资源任务')

    def _run(self, task_id, operator_name, skin=None, actions=None, selections=None):
        work_dir = self.cache_root / task_id
        try:
            self._check_cancel(task_id)
            self._update(task_id, progress=2, message='正在连接 PRTS...')
            title = resolve_operator_title(operator_name)
            self._update(task_id, name=title, progress=4, message=f'已找到：{title}')
            self._check_cancel(task_id)
            webm_dir = work_dir / 'webm'
            pack_dir = work_dir / 'pack'
            selection_args = {'selections': selections} if selections is not None else {}
            export_webm(title, webm_dir, lambda percent, message: self._progress(task_id, percent, message),
                        skin=skin, actions=actions, **selection_args)
            self._check_cancel(task_id)
            process_webm(webm_dir, pack_dir, lambda percent, message: self._progress(task_id, percent, message))
            self._check_cancel(task_id)
            self._update(task_id, progress=96, message='正在安装到桌宠资源目录...')
            folder_name = title if (not skin or skin == '默认') else f'{title}_{skin}'
            target = install_pack(pack_dir, self.operators_root, title, folder_name=folder_name,
                                  progress=lambda percent, message: self._progress(task_id, percent, message))
            self._update(task_id, status='complete', progress=100, message='下载完成',
                         target=target.relative_to(self.operators_root).as_posix())
            shutil.rmtree(work_dir, ignore_errors=True)
        except TaskCancelled:
            self._update(task_id, status='cancelled', message='已取消下载')
        except Exception as error:
            message = str(error) or type(error).__name__
            self._update(task_id, status='error', message='下载失败', error=message)

    def _run_probe(self, task_id, operator_name, skin=None, actions=None, selections=None):
        try:
            self._check_cancel(task_id)
            self._update(task_id, progress=2, message='正在连接 PRTS...')
            title = resolve_operator_title(operator_name)
            self._update(task_id, name=title, progress=5, message=f'正在读取 {title} 的时装和动作...')
            result = probe_operator(title, lambda percent, message: self._progress(task_id, percent, message))
            self._update(task_id, status='complete', progress=100, message='读取完成', result=result)
        except TaskCancelled:
            self._update(task_id, status='cancelled', message='已取消读取')
        except Exception as error:
            message = str(error) or type(error).__name__
            self._update(task_id, status='error', message='读取失败', error=message)

    def _progress(self, task_id, percent, message):
        self._check_cancel(task_id)
        self._update(task_id, progress=max(0, min(100, int(percent))), message=str(message or '处理中...'))
