"""项目内的 PDF 原件、解析版本、读取回执和分析依据；模型不能指定任意磁盘路径。"""
from agent_core.context import policy_text
import asyncio
import hashlib
import json
import re
import threading
import zipfile
from pathlib import Path
from uuid import uuid4

from .document_errors import DocumentError

_LOCKS, _GUARD = {}, threading.Lock()


def digest(value):
    """输入字节或 JSON 数据；返回稳定 SHA256，用于原件、解析及分析版本。"""
    raw = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    return hashlib.sha256(raw).hexdigest()


def save_json(path, data):
    """输入受程序控制的路径和数据；临时文件原子替换，避免半份 JSON 被并发读取。"""
    temporary = path.with_name(path.name + '.' + uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def content_material(value):
    """内容版本不受缓存命中及运行耗时影响；这些运行信息仍保存在原记录。"""
    if isinstance(value,dict):
        return {key:content_material(item) for key,item in value.items()
                if key not in {'elapsed_seconds','ocr_seconds','cache_reused'}}
    if isinstance(value,list):return [content_material(item) for item in value]
    return value


class DocumentStore:
    def __init__(self, root, *, blobs=None):
        """输入当前项目目录；只在 documents 子目录管理资料，分析不会跨项目可见。"""
        from .blob_store import checked_path
        self.root = checked_path(Path(root),Path(root)/'documents')
        self.root.mkdir(parents=True, exist_ok=True)
        if blobs is None:
            from .blob_store import BlobStore
            blobs=BlobStore(Path(root),Path(root)/'learning.sqlite')
        self.blobs=blobs

    def _folder(self, document_id):
        if not re.fullmatch(r'doc-[a-f0-9]{24}', document_id):
            raise DocumentError('invalid_document_id', '从 document_catalog 获取真实资料编号。', 'document_id')
        folder = self.root / document_id
        if not folder.resolve().is_relative_to(self.root.resolve()):
            raise DocumentError('invalid_scope', '资料目录不属于当前项目。', 'document_id')
        if not (folder / 'source.pdf').is_file():
            raise DocumentError('document_not_found', '当前项目没有该资料。', 'document_id')
        if not (folder / 'source.pdf').resolve().is_relative_to(folder.resolve()):
            raise DocumentError('invalid_scope', '原件链接超出当前资料目录。', 'document_id')
        return folder

    def _lock(self, document_id):
        with _GUARD:
            return _LOCKS.setdefault(str(self.root / document_id), threading.RLock())

    def register(self, name, raw):
        """输入已校验的 PDF 名称与原件；保存原件并返回元数据，相同原件只注册一次。"""
        document_id = 'doc-' + digest(raw)[:24]
        with self._lock(document_id):
            from .blob_store import checked_path
            folder = checked_path(self.blobs.root,self.root/document_id)
            if not folder.resolve().is_relative_to(self.root.resolve()):
                raise DocumentError('invalid_scope', '资料目录不属于当前项目。', 'document_id')
            folder.mkdir(exist_ok=True)
            fresh=not (folder/'source.pdf').exists()
            self.blobs.bind(raw,folder/'source.pdf')
            if fresh:
                save_json(folder / 'meta.json', {'document_id': document_id, 'name': name,
                    'source_sha256': digest(raw), 'status': 'registered', 'size': len(raw)})
        return self.metadata(document_id)

    def metadata(self, document_id):
        return json.loads((self._folder(document_id) / 'meta.json').read_text(encoding='utf-8'))

    def catalog(self):
        return [self.metadata(p.name) for p in sorted(self.root.glob('doc-*'))
                if (p / 'source.pdf').exists() and p.resolve().is_relative_to(self.root.resolve())]

    def prepare(self, document_id, *, progress=None, check=None, force=False, transcribe_all=False):
        """输入资料编号；运行本地解析或复用已成功版本。返回目录，失败保留原件及错误状态。"""
        from .pdf_parser import parse_pdf, parser_profile
        from .pdf_transcription import transcribe_document,transcription_profile
        from .pdf_structure import organize_pages,STRUCTURE_VERSION,STRUCTURE_RECOVERY_VERSION
        with self._lock(document_id):
            if check:check()
            folder = self._folder(document_id)
            meta = self.metadata(document_id)
            profile = parser_profile()
            profile={**profile,'page_transcription':transcription_profile(),'structure_version':STRUCTURE_VERSION,
                     'structure_recovery_version':STRUCTURE_RECOVERY_VERSION,'fragment_source_version':2}
            if digest((folder / 'source.pdf').read_bytes()) != meta['source_sha256']:
                raise DocumentError('source_changed', '保存的原件内容发生变化，请重新导入，不能沿用旧来源编号。')
            if not force and not transcribe_all and meta['status'] in ('ready', 'partial') and meta.get('parser_profile') == profile and (folder / 'document.json').exists():
                if 'unreadable_pages' not in meta:
                    data = self.manifest(document_id)
                    meta['unreadable_pages'] = [p['page'] for p in data['pages'] if any('无可提取文本' in str(w) for w in p.get('warnings', []))]
                    save_json(folder / 'meta.json', meta)
                return self.outline(document_id)
            meta.update(status='processing', error=None)
            save_json(folder / 'meta.json', meta)
            try:
                def report(state):
                    meta['parse_progress']=state
                    save_json(folder/'meta.json',meta)
                    if progress:progress(state)
                parsed = parse_pdf((folder / 'source.pdf').read_bytes(), meta['name'],
                                   cache_directory=folder/'parse-cache',progress=report,check=check,use_formula_ocr=False,
                                   source_file=folder/'source.pdf')
                organize_pages((folder/'source.pdf').read_bytes(),parsed,folder/'structure-cache',check=check,progress=report)
                transcribe_document((folder/'source.pdf').read_bytes(),parsed,folder/'transcription-cache',
                                    all_pages=transcribe_all,check=check,progress=report)
                sections = []
                for page in parsed['pages']:
                    if check:check()
                    number = page['page']
                    # 字节图像单独存文件；JSON 保留相对路径，便于核对公式与原页。
                    def persist_images(value, prefix):
                        if isinstance(value, dict):
                            out = {}
                            for key, item in value.items():
                                if isinstance(item, bytes):
                                    image_id = str(value.get('id') or (f'page-{number:04d}' if value is page else prefix))
                                    if not re.fullmatch(r'[A-Za-z0-9_-]+', image_id):
                                        raise DocumentError('invalid_image_id', '解析器返回了无效图像编号。')
                                    filename = image_id + '.png'
                                    (folder / filename).write_bytes(item)
                                    out[key.replace('_bytes', '_file')] = filename
                                else:
                                    out[key] = persist_images(item, prefix + '-' + str(key))
                            return out
                        if isinstance(value, list):
                            return [persist_images(item, prefix + '-' + str(i)) for i, item in enumerate(value)]
                        return value
                    stored = persist_images(page, f'p{number:04d}')
                    page.clear(); page.update(stored)
                    text = page.get('markdown', '').strip()
                    text = re.sub(r'(?<=[(])assets/([A-Za-z0-9_-]+\.png)(?=[)])', r'\1', text)
                    page['markdown'] = text
                    page['heading_hints']=[{'title':h['title'],'level':h['level']} for h in parsed.get('outline',[])
                        if isinstance(h,dict) and h.get('page')==number and h.get('status')=='source_bookmark']
                    headings = re.findall(r'^#{1,6}\s+(.+)$', text, re.M)
                    chapter = self._chapter(parsed.get('outline', []), number)
                    # 单页过长时拆成读取单元；单元仍保存物理页、章节和页内小标题。
                    from .document_fragments import make_fragments
                    reading_units=[{'text':text}] if len(text)<=10000 else make_fragments([page],target=10000)
                    for index, unit in enumerate(reading_units):
                        sections.append({'section_id': f'{document_id}:p{number:04d}:s{index+1}',
                            'page': number, 'title': chapter or (headings[0] if headings else f'物理第 {number} 页'),
                            'headings': headings, 'markdown': unit['text'],
                            'warnings': page.get('warnings', [])})
                if not sections or not any(s['markdown'] for s in sections):
                    raise DocumentError('no_readable_content', '未提取到可阅读正文，请检查扫描识别依赖。')
                version = digest({'source': meta['source_sha256'], 'parsed': content_material(parsed), 'sections': sections})
                manifest = {**parsed, 'document_id': document_id, 'name': meta['name'],
                            'version': version, 'source_sha256': meta['source_sha256'], 'sections': sections}
                if check:check()
                save_json(folder / 'document.json', manifest)
                md = '# ' + meta['name'] + '\n\n> 来源为原件物理页码。公式识别未经人工逐式校对；以原页为准。\n\n'
                md += '\n\n'.join(f'<!-- {s["section_id"]} | 物理页 {s["page"]} | {s["title"]} -->\n' + s['markdown'] for s in sections)
                md_temporary=folder/('document-'+uuid4().hex+'.md.tmp')
                md_temporary.write_text(md,encoding='utf-8');md_temporary.replace(folder/'document.md')
                meta.update(status='partial' if parsed.get('truncated') else 'ready', version=version,
                            pages=len(parsed['pages']), sections=len(sections),
                            parser=parsed.get('parser'), parser_profile=profile, warnings=parsed.get('warnings', []))
                meta['page_transcription']=parsed.get('page_transcription',{})
                meta['unreadable_pages'] = [p['page'] for p in parsed['pages']
                    if any('无可提取文本' in str(w) for w in p.get('warnings', []))]
                save_json(folder / 'meta.json', meta)
                return self.outline(document_id)
            except asyncio.CancelledError:
                meta.update(status='cancelled', error={'type':'CancelledError',
                    'message':'解析已停止；原件及已完成批次保留，再次解析会复用批次。'})
                save_json(folder / 'meta.json', meta)
                raise
            except Exception as error:
                meta.update(status='failed', error={'type': type(error).__name__,
                    'message':str(error) if isinstance(error,ValueError) else '解析失败；原件已保留。',
                    'code':getattr(error,'code','parse_failed'),'details':getattr(error,'details',{})})
                save_json(folder / 'meta.json', meta)
                if isinstance(error, DocumentError):
                    raise
                hint = str(error)[:500] if isinstance(error, (ValueError, ImportError)) else type(error).__name__
                raise DocumentError('parse_failed', 'PDF 解析失败，原件保留：' + hint, error_type=type(error).__name__) from error

    @staticmethod
    def _chapter(outline, page):
        """输入书签及物理页；返回最近的书签标题，兼容字典及 PyMuPDF 的三元组。"""
        candidates = []
        for item in outline:
            if isinstance(item, dict):
                p, title = item.get('page', 0), item.get('title', '')
            elif isinstance(item, (list, tuple)) and len(item) >= 3:
                _, title, p = item[:3]
            else:
                continue
            if isinstance(p, int) and 0 < p <= page:
                candidates.append((p, title))
        return max(candidates, default=(0, ''), key=lambda x: x[0])[1]

    def manifest(self, document_id):
        path = self._folder(document_id) / 'document.json'
        if not path.exists():
            raise DocumentError('not_parsed', '先调用 document_prepare，再读取目录与正文。', 'document_id')
        return json.loads(path.read_text(encoding='utf-8'))

    def outline(self, document_id):
        data = self.manifest(document_id)
        return {**self.metadata(document_id), 'outline': data.get('outline', []),
            'sections': [{k: v for k, v in s.items() if k != 'markdown'} | {'chars': len(s['markdown'])} for s in data['sections']],
            'notice': 'section_id 是带物理页来源的读取单元；headings/outline 保留原章节。ready 仅代表解析结束，不证明公式正确。'}

    def read(self, document_id, start, turn, role, limit=None):
        """从单元索引读到结尾；可显式指定单元个数，仅为实际返回的完整单元登记回执。"""
        data = self.manifest(document_id)
        if type(start) is not int or start < 0 or start >= len(data['sections']):
            raise DocumentError('invalid_cursor', 'start 必须为目录范围内的整数索引，首批为0。', 'start')
        if limit is not None and (type(limit) is not int or limit < 1):
            raise DocumentError('invalid_parameters', 'limit 必须为正整数单元个数。', 'limit')
        selected = data['sections'][start:None if limit is None else start + limit]
        if turn is not None:
            with self._lock(document_id):
                path = self._folder(document_id) / 'reads.json'
                reads = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
                key = self._read_key(turn, data['version'], role)
                reads[key] = sorted(set(reads.get(key, [])) | {s['section_id'] for s in selected})
                save_json(path, reads)
        end = start + len(selected)
        return {'document_id': document_id, 'version': data['version'], 'sections': selected,
                'next_start': end if end < len(data['sections']) else None, 'total_sections': len(data['sections']),
                'warnings': data.get('warnings', []), 'query_status': 'found'}

    @staticmethod
    def _read_key(turn, version, role):
        return digest([turn.user_id, turn.thread_id, turn.message_id, version, role])

    def submit_analysis(self, document_id, version, findings, exclusions, limitations, turn):
        """输入研究结果与引用；检查实际阅读、版本及覆盖后保存分析，返回真实 analysis_id。"""
        if turn is None:
            raise DocumentError('no_request', '缺少真实请求上下文。')
        from agent_core.context import writes_forbidden
        if writes_forbidden(policy_text(turn), 'analysis', 'create'):
            raise DocumentError('read_only', '用户要求只读，未保存研究分析；可直接返回阅读结论。')
        if not findings or any(not str(f.get('summary', '')).strip() or not str(f.get('topic', '')).strip() for f in findings):
            raise DocumentError('empty_analysis', '分析主题和摘要不能为空白。', 'findings')
        if any(not str(e.get('reason', '')).strip() for e in exclusions):
            raise DocumentError('empty_exclusion', '排除单元必须有具体理由。', 'exclusions')
        data = self.manifest(document_id)
        if version != data['version']:
            raise DocumentError('stale_document', '资料版本已变化，请重新读取与分析。', 'version')
        all_ids = {s['section_id'] for s in data['sections']}
        included = {s for f in findings for s in f['section_ids']}
        excluded = {e['section_id'] for e in exclusions}
        covered = included | excluded
        if covered - all_ids or included & excluded:
            raise DocumentError('invalid_citations', '引用不存在或同一单元既纳入又排除。', 'findings', invalid=sorted((covered-all_ids)|(included&excluded)))
        if covered != all_ids:
            raise DocumentError('analysis_coverage', '还未覆盖完整资料；请继续读正文，再分析或明确说明为何排除。', 'findings', missing=sorted(all_ids-covered))
        path = self._folder(document_id) / 'reads.json'
        reads = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        unread = covered - (set(reads.get(self._read_key(turn, version, 'research'), [])) | set(reads.get(self._read_key(turn, version, 'single'), [])))
        if unread:
            raise DocumentError('unread_sources', '本轮 research 尚未实际读取这些单元，请用 document_read_sections 继续。', 'findings', unread=sorted(unread))
        analysis = {'document_id': document_id, 'version': version, 'findings': findings,
                    'exclusions': exclusions, 'limitations': limitations,
                    'user_id': turn.user_id, 'thread_id': turn.thread_id, 'message_id': turn.message_id}
        identifier = 'analysis-' + digest(analysis)[:24]
        analysis['analysis_id'] = identifier
        save_json(self._folder(document_id) / (identifier + '.json'), analysis)
        return {'saved': True, 'analysis_id': identifier, 'document_id': document_id, 'version': version,
                'included_sections': sorted(included), 'excluded_sections': sorted(excluded), 'coverage': 1.0,
                'notice': '程序核验引用和阅读覆盖；研究结论及公式仍需内容质量复核。'}

    def analysis(self, analysis_id, turn=None, role=''):
        if not re.fullmatch(r'analysis-[a-f0-9]{24}', analysis_id):
            raise DocumentError('invalid_analysis_id', '使用 document_analysis_submit 返回的 analysis_id。', 'analysis_id')
        matches = list(self.root.glob('doc-*/' + analysis_id + '.json'))
        matches = [p for p in matches if p.resolve().is_relative_to(self.root.resolve())
                   and self._folder(p.parent.name) == p.parent]
        if not matches:
            raise DocumentError('analysis_not_found', '当前项目没有这份分析。', 'analysis_id')
        analysis = json.loads(matches[0].read_text(encoding='utf-8'))
        if turn is not None:
            folder = self._folder(analysis['document_id'])
            with self._lock(analysis['document_id']):
                path = folder / 'analysis_reads.json'
                reads = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
                key = self._read_key(turn, analysis_id + ':' + analysis['version'], role)
                reads[key] = True
                save_json(path, reads)
        return analysis

    def validate_plan(self, analysis_id, stages, duration_days, turn, requirement):
        """输入学习计划与当前真实要求；验证分析、时长、引用覆盖，返回可持久化的 grounding。"""
        if not analysis_id:
            raise DocumentError('analysis_required', '先委派 research 读取资料并提交分析，再由 learning 制定计划。', 'analysis_id')
        analysis = self.analysis(analysis_id)
        doc = analysis['document_id']; manifest = self.manifest(doc)
        if self.metadata(doc)['status'] != 'ready':
            raise DocumentError('incomplete_parse', '资料尚未完整解析；不得声称覆盖完整资料制定计划。', 'analysis_id')
        if self.metadata(doc).get('unreadable_pages'):
            raise DocumentError('unreadable_pages', '存在只有图像而无正文的页面；目前须先补充OCR文字或可阅读版本再制作有完整依据的计划。',
                                'analysis_id', pages=self.metadata(doc)['unreadable_pages'])
        if analysis['version'] != manifest['version']:
            raise DocumentError('stale_analysis', '分析依据已过期，请重新分析。', 'analysis_id')
        if turn is not None:
            path = self._folder(doc) / 'analysis_reads.json'
            reads = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
            if not any(reads.get(self._read_key(turn, analysis_id + ':' + analysis['version'], actor))
                       for actor in ('learning', 'single')):
                raise DocumentError('analysis_not_read', 'learning本轮必须先用document_analysis_read读取完整分析，再保存计划。', 'analysis_id')
        required = requirement.get('document_ids', [])
        if required and set(required) != {doc}:
            raise DocumentError('wrong_document', '计划依据与本轮指定资料不一致。', 'analysis_id', required=required)
        if type(duration_days) is not int or not 1 <= duration_days <= 12:
            raise DocumentError('invalid_duration', '当前资料规划支持1～12天；duration_days 必须是整数。', 'duration_days')
        if requirement.get('duration_days') and duration_days != requirement['duration_days']:
            raise DocumentError('duration_mismatch', '计划天数与用户原文要求不一致。', 'duration_days', expected=requirement['duration_days'])
        if {s.get('day') for s in stages} != set(range(1, duration_days + 1)):
            raise DocumentError('missing_days', '每一天都必须有阶段，不得缺天或超出要求。', 'stages.day')
        included = {s for f in analysis['findings'] for s in f['section_ids']}
        cited = {s for stage in stages for s in stage.get('source_sections', [])}
        if cited - included or included - cited:
            raise DocumentError('plan_coverage', '阶段必须引用分析中纳入的所有阅读单元，不能引用不存在或已排除的单元。', 'stages.source_sections',
                                invalid=sorted(cited-included), missing=sorted(included-cited))
        return {'analysis_id': analysis_id, 'document_ids': [doc], 'versions': {doc: analysis['version']},
                'duration_days': duration_days, 'coverage': 1.0, 'source_sections': sorted(cited),
                'exclusions': analysis['exclusions'], 'limitations': analysis['limitations'],
                'created_for_message': turn.message_id if turn else ''}

    def artifact(self, document_id, filename):
        """输入资料编号和工件名；返回项目内可下载原件/Markdown/JSON/PNG，拒绝路径越界。"""
        if Path(filename).name != filename or '/' in filename or '\\' in filename or ':' in filename:
            raise DocumentError('invalid_artifact', '工件名称不能含路径。')
        folder = self._folder(document_id)
        path = folder / filename
        if filename == 'bundle.zip':
            with self._lock(document_id):
                files = [folder / n for n in ('source.pdf','document.md','document.json')] + list(folder.glob('*.png'))
                if not all(p.is_file() and p.resolve().is_relative_to(folder.resolve()) for p in files):
                    raise DocumentError('bundle_not_ready', '资料尚未解析完成，暂不能打包。')
                with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                    for item in files:
                        archive.write(item, item.name)
        if filename not in ('source.pdf', 'document.md', 'document.json', 'bundle.zip') and not filename.endswith('.png'):
            raise DocumentError('invalid_artifact', '该内部文件不能通过下载接口读取。')
        if not path.is_file() or not path.resolve().is_relative_to(folder.resolve()):
            raise DocumentError('artifact_not_found', '当前资料没有该工件。')
        return path
