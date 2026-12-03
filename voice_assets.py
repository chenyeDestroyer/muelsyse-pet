"""独立下载 PRTS 角色语音；语音包不依赖动画包，也不会修改动画目录。"""

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
from threading import Lock, Thread
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4
import wave

from asset_service import PROJECT_DIR, PRTS_BASE, USER_AGENT, _find_browser, resolve_operator_title, safe_component


MAX_VOICE_BYTES = 16 * 1024 * 1024
MAX_VOICE_SECONDS = 180
MAX_MANIFEST_BYTES = 1024 * 1024
_SAFE_ID = re.compile(r'[a-z0-9][a-z0-9_-]{0,79}\Z')
_SAFE_WAV = re.compile(r'[a-z0-9][a-z0-9_-]{0,79}\.wav\Z')
_AUDIO_HOSTS = {'torappu.prts.wiki', 'static.prts.wiki', 'media.prts.wiki'}
# PRTS 的立绘语音覆盖规则：这些事件保留原路径，触摸等事件使用覆盖路径。
_ILLUST_EVENTS = {'HOME_SHOW', 'HOME_PLACE', 'HOME_WAIT', 'GACHA', 'EVOLVE_ONE',
                 'EVOLVE_TWO', 'FOUR_STAR', 'THREE_STAR', 'TWO_STAR', 'LOSE',
                 'LEVEL_UP', 'SQUAD', 'SQUAD_FIRST', 'BATTLE_START', 'BUILDING_PLACE',
                 'LOADING_PANEL', 'BIRTHDAY', 'NEW_YEAR', 'GREETING', 'ANNIVERSARY'}


class VoiceAssetError(RuntimeError):
    pass


class VoiceTaskCancelled(VoiceAssetError):
    pass


def _audio_url(value):
    value = str(value or '').strip()
    parsed = urllib.parse.urlsplit(value)
    try:
        valid_port = parsed.port in (None, 443)
    except ValueError:
        valid_port = False
    if (parsed.scheme != 'https' or parsed.hostname not in _AUDIO_HOSTS
            or parsed.username or parsed.password or not valid_port
            or '..' in urllib.parse.unquote(parsed.path).split('/')):
        raise VoiceAssetError('PRTS 语音地址无效或不属于允许的资源站点。')
    return value


def _language(label):
    if label.startswith('中文'):
        return 'zh'
    if label.startswith(('日语', '日文')):
        return 'ja'
    if label.startswith(('英语', '英文')):
        return 'en'
    return None


def _text_key(label, language):
    variant = re.search(r'[（(](.*?)[）)]\s*$', label)
    suffix = '(' + variant.group(1) + ')' if variant else ''
    return {'zh': '中文', 'ja': '日文', 'en': '英文'}[language] + suffix


def build_voice_catalog(title, data):
    """把 PRTS 隐藏 DOM 数据转成稳定清单；不联网、不执行网页给出的指令。"""
    title = resolve_operator_title(title)
    dataset = data.get('dataset') or {}
    bases = []
    for part in str(dataset.get('voiceBase', '')).split(','):
        label, sep, base = part.partition(':')
        lang = _language(label.strip())
        if sep and base.strip() and lang:
            bases.append((label.strip(), base.strip(), lang))
    if not bases:
        raise VoiceAssetError('PRTS 页面没有提供中文、日文或英文语音清单。')
    overrides = {}
    for part in str(dataset.get('overrideVoiceBase', '')).split(','):
        bits = part.split(':', 2)
        if len(bits) == 3 and bits[1] == '1' and bits[2]:
            overrides[bits[0]] = bits[2]
    languages = []
    seen = set()
    for label, base, language in bases:
        if label in seen:
            continue
        seen.add(label)
        is_variant = bool(re.search(r'[（(]', label)) or label not in ('中文-普通话', '中文', '日语', '日文', '英语', '英文')
        lang_id = language + ('_' + hashlib.sha256((label + ':' + base).encode()).hexdigest()[:8] if is_variant else '')
        group = {'id': lang_id, 'label': label, 'language': language, 'tracks': [], 'skipped': []}
        seen_tracks = set()
        for item in data.get('items', []):
            fields = item.get('dataset') or {}
            name = str(fields.get('title') or '').strip()[:120]
            details = item.get('details') or {}
            key = _text_key(label, language)
            text = str(details.get(key) or '').strip()
            if not text:
                group['skipped'].append({'title': name, 'reason': '该语种没有台词数据，未生成下载条目。'})
                continue
            filename = str(fields.get('voiceFilename') or '').strip().lower().replace(' ', '_')
            if not _SAFE_WAV.fullmatch(filename):
                raise VoiceAssetError('PRTS 语音文件名无效。')
            track_id = filename[:-4]
            if track_id in seen_tracks:
                continue
            seen_tracks.add(track_id)
            event = str(fields.get('placeType') or '')[:80]
            direct = {}
            for part in str(fields.get('directLinks') or '').split(','):
                direct_label, sep, url = part.partition(':')
                if sep:
                    direct[direct_label] = url
            voice_base = overrides.get(label, base) if event not in _ILLUST_EVENTS else base
            url = direct.get(label) or ('https://torappu.prts.wiki/assets/audio/' + voice_base.strip('/') + '/' + filename)
            group['tracks'].append({'id': track_id, 'title': name, 'text': text[:12000],
                                    'url': _audio_url(url), 'event': event})
        languages.append(group)
    return {'title': title, 'languages': languages,
            'source': PRTS_BASE + '/w/' + urllib.parse.quote(title + '/语音记录')}


@contextmanager
def _browser_context():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as error:
        raise VoiceAssetError('缺少 Playwright，请安装项目 requirements.txt。') from error
    with sync_playwright() as playwright:
        executable = _find_browser()
        options = {'headless': True}
        if executable:
            options['executable_path'] = executable
        browser = playwright.chromium.launch(**options)
        try:
            context = browser.new_context(user_agent=USER_AGENT)
            yield context
        finally:
            browser.close()


def probe_voice_operator(title, progress=None):
    """用现有无界面浏览器通道读取页面；普通 HTTP 会被 PRTS 返回 403。"""
    title = resolve_operator_title(title)
    if progress:
        progress(5, '正在读取 PRTS 角色语音清单...')
    try:
        with _browser_context() as context:
            page = context.new_page()
            response = page.goto(PRTS_BASE + '/w/' + urllib.parse.quote(title + '/语音记录'),
                                 wait_until='domcontentloaded', timeout=30000)
            if response is not None and response.status >= 400:
                raise VoiceAssetError('PRTS 语音页面返回 HTTP ' + str(response.status))
            root = page.locator('#voice-data-root')
            if root.count() != 1:
                raise VoiceAssetError('未找到该角色的语音记录，请核对 PRTS 中文名称。')
            data = root.evaluate("""el => ({dataset: {...el.dataset},
              items: [...el.querySelectorAll('.voice-data-item')].map(item => ({
                dataset: {...item.dataset}, details: Object.fromEntries(
                  [...item.querySelectorAll('.voice-item-detail')].map(detail =>
                    [detail.dataset.kindName, detail.textContent.trim()]))}))})""")
        result = build_voice_catalog(title, data)
        if progress:
            progress(100, '已读取语音清单')
        return result
    except VoiceAssetError:
        raise
    except Exception as error:
        raise VoiceAssetError('PRTS 语音清单读取失败：' + type(error).__name__) from error


def validate_voice_wav(value, max_seconds=MAX_VOICE_SECONDS):
    """验证真实 WAV 头和完整 PCM，拒绝网页错误、零帧与截断文件。"""
    if isinstance(value, (str, Path)):
        path = Path(value)
        if path.stat().st_size > MAX_VOICE_BYTES:
            raise VoiceAssetError('语音文件超过大小上限。')
        raw = path.read_bytes()
    else:
        raw = bytes(value)
    if len(raw) > MAX_VOICE_BYTES:
        raise VoiceAssetError('语音文件超过大小上限。')
    if len(raw) < 44 or raw[:4] != b'RIFF' or raw[8:12] != b'WAVE':
        raise VoiceAssetError('下载内容不是有效 WAV 音频。')
    if int.from_bytes(raw[4:8], 'little') + 8 > len(raw):
        raise VoiceAssetError('WAV 容器不完整，文件可能下载中断。')
    try:
        with wave.open(io.BytesIO(raw), 'rb') as audio:
            rate, channels, width, frames = (audio.getframerate(), audio.getnchannels(),
                                              audio.getsampwidth(), audio.getnframes())
            seconds = frames / rate if rate else 0
            if rate < 8000 or rate > 96000 or channels not in (1, 2) or width not in (1, 2, 3, 4):
                raise VoiceAssetError('语音的采样率、声道或位深不受支持。')
            if frames <= 0:
                raise VoiceAssetError('语音文件没有可播放的音频帧。')
            if seconds > max_seconds:
                raise VoiceAssetError('语音时长超过上限。')
            if len(audio.readframes(frames + 1)) != frames * channels * width:
                raise VoiceAssetError('语音 PCM 数据不完整，文件可能下载中断。')
    except (wave.Error, EOFError, OSError) as error:
        raise VoiceAssetError('WAV 音频不完整或格式无效。') from error
    return {'sample_rate': rate, 'channels': channels, 'sample_width': width,
            'frames': frames, 'duration': round(seconds, 4), 'bytes': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest()}


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _audio_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _VoiceNetwork:
    """仅在 CDN 普通请求被拒时建立一次浏览器通道，并在任务结束关闭。"""
    def __init__(self):
        self._manager = None
        self._context = None
        self._browser_hosts = set()

    def prefer_browser(self, url):
        return urllib.parse.urlsplit(url).hostname in self._browser_hosts

    def mark_browser(self, url):
        self._browser_hosts.add(urllib.parse.urlsplit(url).hostname)

    def fetch(self, url):
        if self._context is None:
            self._manager = _browser_context()
            self._context = self._manager.__enter__()
        response = self._context.request.get(url, timeout=30000, max_redirects=0)
        if response.status != 200:
            raise VoiceAssetError('语音下载返回 HTTP ' + str(response.status))
        length = response.headers.get('content-length')
        if length and int(length) > MAX_VOICE_BYTES:
            raise VoiceAssetError('语音文件超过大小上限。')
        raw = response.body()
        response.dispose()
        if len(raw) > MAX_VOICE_BYTES:
            raise VoiceAssetError('语音文件超过大小上限。')
        return raw

    def close(self):
        if self._manager is not None:
            self._manager.__exit__(None, None, None)
            self._manager = self._context = None


def _download_voice(url, destination, check_cancel=None, browser_context=None):
    url = _audio_url(url)
    if check_cancel:
        check_cancel()
    if browser_context is not None and browser_context.prefer_browser(url):
        raw = browser_context.fetch(url)
        if check_cancel:
            check_cancel()
        validate_voice_wav(raw)
        Path(destination).write_bytes(raw)
        return
    request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Referer': PRTS_BASE + '/'})
    raw = bytearray()
    try:
        with urllib.request.build_opener(_SafeRedirect()).open(request, timeout=25) as response:
            _audio_url(response.geturl())
            while True:
                if check_cancel:
                    check_cancel()
                chunk = response.read(min(65536, MAX_VOICE_BYTES + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > MAX_VOICE_BYTES:
                    raise VoiceAssetError('语音文件超过大小上限。')
    except urllib.error.HTTPError as error:
        if error.code != 403 or browser_context is None:
            raise VoiceAssetError('语音下载返回 HTTP ' + str(error.code)) from error
        browser_context.mark_browser(url)
        raw = browser_context.fetch(url)
    except (urllib.error.URLError, TimeoutError) as error:
        raise VoiceAssetError('语音下载连接失败：' + type(error).__name__) from error
    if check_cancel:
        check_cancel()
    validate_voice_wav(raw)
    Path(destination).write_bytes(raw)


class VoiceAssetService:
    """串行后台资源任务；只发布有效语音，任务状态可安全地供网页轮询。"""
    def __init__(self, root, cache_root=None):
        self.root = Path(root).resolve()
        self.cache_root = Path(cache_root or PROJECT_DIR / 'data' / 'voice_cache').resolve()
        self._lock = Lock()
        self._tasks = {}
        self._catalogs = {}
        self._cancelled = set()

    def _inside(self, path):
        path = Path(path).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise VoiceAssetError('语音资源路径不能跨出语音目录。')
        return path

    def _pack_path(self, pack_id):
        value = str(pack_id or '')
        parts = value.split('/')
        if ('\\' in value or len(parts) != 2 or not parts[0] or parts[0] in ('.', '..')
                or safe_component(parts[0]) != parts[0] or not _SAFE_ID.fullmatch(parts[1])):
            raise VoiceAssetError('语音包路径无效。')
        return self._inside(self.root / parts[0] / parts[1])

    def _read_manifest(self, path):
        path = self._inside(path)
        if not path.is_file() or path.stat().st_size > MAX_MANIFEST_BYTES:
            raise VoiceAssetError('语音包清单不存在或超过大小上限。')
        try:
            manifest = json.loads(path.read_text('utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise VoiceAssetError('语音包清单损坏。') from error
        if (not isinstance(manifest, dict) or manifest.get('version') != 1
                or not isinstance(manifest.get('tracks'), list)):
            raise VoiceAssetError('语音包清单格式无效。')
        return manifest

    def list_packs(self):
        if not self.root.exists():
            return []
        packs = []
        with self._lock:
            for path in self.root.glob('*/*/voice_manifest.json'):
                if path.parent.name.startswith('.'):
                    continue
                try:
                    manifest = self._read_manifest(path)
                    pack_id = path.parent.relative_to(self.root).as_posix()
                    self._pack_path(pack_id)
                    packs.append({'id': pack_id, 'label': manifest.get('operator', '') + ' · ' + manifest.get('label', ''),
                                  'operator': manifest.get('operator', ''), 'language': manifest.get('language', ''),
                                  'count': len(manifest['tracks'])})
                except VoiceAssetError:
                    continue
        return sorted(packs, key=lambda item: item['id'])

    def tracks(self, pack_id):
        with self._lock:
            path = self._pack_path(pack_id)
            manifest = self._read_manifest(path / 'voice_manifest.json')
            tracks = []
            for track in manifest['tracks']:
                if (not isinstance(track, dict) or not _SAFE_ID.fullmatch(str(track.get('id', '')))
                        or not _SAFE_WAV.fullmatch(str(track.get('file', '')))):
                    raise VoiceAssetError('语音包含无效的条目或文件路径。')
                self._inside(path / track['file'])
                tracks.append(deepcopy(track))
        return {'pack_id': str(pack_id), 'tracks': tracks}

    def resolve_track(self, pack_id, track_id):
        if not _SAFE_ID.fullmatch(str(track_id or '')):
            raise VoiceAssetError('语音条目路径无效。')
        tracks = self.tracks(pack_id)['tracks']
        track = next((track for track in tracks if track['id'] == track_id), None)
        if track is None:
            raise VoiceAssetError('所选语音条目不存在。')
        path = self._inside(self._pack_path(pack_id) / track['file'])
        if not path.is_file():
            raise VoiceAssetError('所选语音文件不存在。')
        return path

    def status(self, task_id):
        with self._lock:
            return deepcopy(self._tasks.get(str(task_id)))

    def _start(self, title, kind, languages=None, tracks=None):
        title = resolve_operator_title(title)
        if languages is not None and (not isinstance(languages, list) or not all(isinstance(x, str) for x in languages)):
            raise VoiceAssetError('语种选择格式无效。')
        if tracks is not None and (not isinstance(tracks, dict) or any(
                not isinstance(k, str) or not isinstance(v, list) or not all(isinstance(x, str) for x in v)
                for k, v in tracks.items())):
            raise VoiceAssetError('语音条目选择格式无效。')
        task_id = uuid4().hex
        with self._lock:
            if any(task['status'] == 'running' for task in self._tasks.values()):
                raise VoiceAssetError('已有语音资源任务正在运行，请等待完成。')
            self._tasks[task_id] = {'id': task_id, 'kind': kind, 'name': title, 'status': 'running',
                                    'progress': 1, 'message': '准备读取 PRTS 语音...', 'result': None, 'error': ''}
        Thread(target=self._run, args=(task_id, title, kind, deepcopy(languages), deepcopy(tracks)), daemon=True).start()
        return task_id

    def probe(self, title):
        return self._start(title, 'probe')

    start_probe = probe

    def start(self, title, languages=None, tracks=None):
        return self._start(title, 'download', languages, tracks)

    def cancel(self, task_id):
        with self._lock:
            task = self._tasks.get(str(task_id))
            if task is None:
                raise VoiceAssetError('语音资源任务不存在。')
            if task['status'] == 'running':
                self._cancelled.add(str(task_id))
                task['message'] = '正在取消语音资源任务...'
            return deepcopy(task)

    def _check_cancel(self, task_id):
        with self._lock:
            if task_id in self._cancelled:
                raise VoiceTaskCancelled('已取消语音资源任务。')

    def _update(self, task_id, **changes):
        with self._lock:
            self._tasks[task_id].update(changes)

    def _cleanup(self, path):
        path = self._inside(path)
        if path.exists():
            shutil.rmtree(path)

    def _publish(self, stage, target):
        """同一目录内重命名发布；替换失败时恢复旧包，不暴露半份清单。"""
        stage, target = self._inside(stage), self._inside(target)
        backup = self._inside(target.with_name('.voice-backup-' + uuid4().hex))
        with self._lock:
            existed = target.exists()
            if existed:
                target.replace(backup)
            try:
                stage.replace(target)
            except BaseException:
                if existed:
                    backup.replace(target)
                raise
        if existed:
            self._cleanup(backup)

    def _selected(self, catalog, languages, tracks):
        chosen = languages if languages is not None else ['zh']
        selected = [group for group in catalog['languages'] if group['id'] in chosen or group['language'] in chosen]
        if not selected or any(value not in {'zh', 'ja', 'en'} | {g['id'] for g in catalog['languages']} for value in chosen):
            raise VoiceAssetError('未选择有效语种，或清单里不存在该语种。')
        if tracks is not None and set(tracks) - {group['id'] for group in selected}:
            raise VoiceAssetError('条目勾选包含未选择或已过期的语种。')
        result = []
        for group in selected:
            ids = tracks.get(group['id'], []) if tracks is not None else None
            chosen_tracks = group['tracks'] if ids is None else [track for track in group['tracks'] if track['id'] in ids]
            if ids is not None and set(ids) - {track['id'] for track in group['tracks']}:
                raise VoiceAssetError('所选语音条目不在角色清单里。')
            if chosen_tracks:
                result.append((group, chosen_tracks))
        if not result:
            raise VoiceAssetError('没有勾选需要下载的语音条目。')
        return result

    def _run(self, task_id, title, kind, languages, tracks):
        summary = {'requested': 0, 'downloaded': 0, 'reused': 0, 'bytes': 0, 'packs': [], 'failures': [], 'skipped': []}
        network = _VoiceNetwork()
        try:
            self._check_cancel(task_id)
            with self._lock:
                catalog = deepcopy(self._catalogs.get(title))
            if catalog is None or kind == 'probe':
                catalog = probe_voice_operator(title)
                self._check_cancel(task_id)
                with self._lock:
                    self._catalogs[title] = deepcopy(catalog)
            if kind == 'probe':
                self._update(task_id, status='complete', progress=100, message='语音清单读取完成', result=catalog)
                return
            selected = self._selected(catalog, languages, tracks)
            summary['requested'] = sum(len(chosen) for group, chosen in selected)
            done = 0
            for group, chosen in selected:
                self._check_cancel(task_id)
                summary['skipped'].extend({'language': group['label'], **entry} for entry in group.get('skipped', []))
                pack_id = safe_component(title) + '/' + group['id']
                target = self._pack_path(pack_id)
                target.parent.mkdir(parents=True, exist_ok=True)
                stage = self._inside(target.with_name('.voice-stage-' + uuid4().hex))
                stage.mkdir()
                valid = {}
                try:
                    if target.is_dir():
                        try:
                            previous = self.tracks(pack_id)['tracks']
                        except VoiceAssetError:
                            previous = []
                        for track in previous:
                            old_path = self._inside(target / track['file'])
                            try:
                                meta = validate_voice_wav(old_path)
                                if track.get('sha256') and meta['sha256'] != track['sha256']:
                                    continue
                                shutil.copy2(old_path, stage / track['file'])
                                valid[track['id']] = {**track, **meta}
                            except (VoiceAssetError, OSError):
                                continue
                    for track in chosen:
                        self._check_cancel(task_id)
                        self._update(task_id, progress=5 + int(done / summary['requested'] * 90),
                                     message=f"正在下载 {group['label']} · {track['title']} ({done + 1}/{summary['requested']})")
                        try:
                            if track['id'] in valid and valid[track['id']].get('url') == track['url']:
                                summary['reused'] += 1
                            else:
                                filename = track['id'] + '.wav'
                                destination = stage / filename
                                _download_voice(track['url'], destination,
                                                check_cancel=lambda: self._check_cancel(task_id), browser_context=network)
                                meta = validate_voice_wav(destination)
                                valid[track['id']] = {**track, 'file': filename, **meta}
                                summary['downloaded'] += 1
                            summary['bytes'] += valid[track['id']]['bytes']
                        except VoiceTaskCancelled:
                            raise
                        except (VoiceAssetError, OSError) as error:
                            summary['failures'].append({'language': group['label'], 'id': track['id'],
                                                        'title': track['title'], 'error': str(error)[:200]})
                            broken = stage / (track['id'] + '.wav')
                            if track['id'] not in valid and broken.is_file():
                                broken.unlink()
                        done += 1
                    self._check_cancel(task_id)
                    if valid:
                        manifest = {'version': 1, 'operator': title, 'language': group['language'],
                                    'label': group['label'], 'id': group['id'], 'source': catalog.get('source', ''),
                                    'tracks': list(valid.values())}
                        (stage / 'voice_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), 'utf-8')
                        source_note = ('# ' + title + ' · ' + group['label'] + ' 语音来源\n\n'
                                       '- PRTS：' + catalog.get('source', '') + '\n'
                                       '- 与动画包独立；仅供个人学习，版权属于游戏权利方。\n'
                                       '- WAV 头、完整 PCM、大小及时长已校验；不安装损坏音频。\n')
                        (stage / 'SOURCE.md').write_text(source_note, 'utf-8')
                        self._publish(stage, target)
                        summary['packs'].append(pack_id)
                finally:
                    if stage.exists():
                        self._cleanup(stage)
            status = 'partial' if summary['failures'] or summary['skipped'] else 'complete'
            self._update(task_id, status=status, progress=100,
                         message='语音下载完成' if status == 'complete' else '部分语音未下载成功，请查看失败条目', result=summary)
        except VoiceTaskCancelled:
            self._update(task_id, status='cancelled', message='已取消语音资源任务', result=summary)
        except Exception as error:
            self._update(task_id, status='error', message='语音资源任务失败', error=str(error)[:300], result=summary)
        finally:
            network.close()
