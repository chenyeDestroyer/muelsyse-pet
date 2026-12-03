"""Metadata-only material location. No model calls, file-body reads or writes.

Repository adapters provide trusted identifiers. Selection explains why an index
is a candidate; ContextAssembler remains responsible for final input capacity.
"""
import re
from pathlib import PurePath


CATALOGS = ('attachments', 'current_local_files', 'document_catalog', 'note_catalog', 'note_title_candidates')
IDENTIFIERS = ('document_id', 'note_id', 'file_ref', 'attachment_id', 'filename')
_NOISE = re.compile(r'帮我|请问|一下|之前|以前|上次|有关|关于|相关|资料|文档|笔记|文件|内容|查找|寻找|搜索|看看|比较|解释|介绍|一下|什么|怎么|如何|我的|这个|那个|一份|一篇|一下')
_FOLLOW = re.compile(r'第\s*([0-9]+|[一二三四五六七八九十])\s*(?:份|篇|个|项)|(?:刚才|上面|前面|刚刚)(?:那|这|的)?(?:份|篇|个|提到|列出|找到|推荐)|(?:这|那)(?:份|篇)(?:资料|文件|文档|笔记)?', re.I)


def words(text):
    text = _NOISE.sub(' ', str(text).casefold())
    result = set(re.findall(r'[a-z][a-z0-9_-]*', text)) - {'the', 'a', 'of', 'please', 'file', 'note'}
    for run in re.findall(r'[\u4e00-\u9fff]+', text):
        result.update(run[i:i+2] for i in range(len(run)-1))
    return result


def _mentions(value, text):
    value = str(value).strip().casefold()
    if not value:return False
    # ASCII identifiers must not match a longer identifier (D1 vs D10).
    pattern = re.escape(value)
    if re.match(r'[a-z0-9_]', value):pattern = r'(?<![a-z0-9_-])' + pattern
    if re.search(r'[a-z0-9_]$', value):pattern += r'(?![a-z0-9_-])'
    return bool(re.search(pattern, text.casefold()))


def normalize_catalog(references):
    """Unify metadata; allowlist fields so extracted bodies never enter the index."""
    merged = {}
    for catalog in CATALOGS:
        rows = references.get(catalog, [])
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):continue
            refs = {key: row[key] for key in IDENTIFIERS if isinstance(row.get(key), str) and row[key].strip()}
            if not refs:continue
            kind = 'note' if refs.get('note_id') else 'document' if refs.get('document_id') else 'attachment'
            identifier = refs.get('note_id') if kind == 'note' else refs.get('document_id') if kind == 'document' else refs.get('file_ref') or refs.get('attachment_id') or refs['filename']
            scope = row.get('scope', 'project')
            if scope not in ('project', 'character'):continue
            key = (scope, kind, identifier)
            title = str(row.get('title') or row.get('name') or row.get('filename') or identifier)
            item = merged.setdefault(key, {'resource_type': kind, 'resource_id': identifier,
                'scope': scope, 'title': title, 'aliases': [], 'catalogs': [], **refs})
            item.update(refs)
            if catalog not in item['catalogs']:item['catalogs'].append(catalog)
            for alias in (title, *refs.values()):
                if alias not in item['aliases']:item['aliases'].append(alias)
            for field in ('status', 'format', 'size', 'modified_at', 'version', 'source_sha256', 'summary', 'description', 'tags'):
                value = row.get(field)
                if value is not None:
                    item[field] = value
    return list(merged.values())


def _explicit(item, text):
    ids = [item.get(k) for k in IDENTIFIERS if k != 'filename']
    if any(v and _mentions(v, text) for v in ids):return 'explicit_id'
    names = [*item['aliases']]
    # File suffixes are optional when the user refers to a title.
    names += [PurePath(s).stem for s in names if '.' in s]
    if any(len(n.strip()) >= 2 and _mentions(n, text) for n in names):return 'explicit_name'
    return None


def _continuation(catalog, question, recent):
    """Use actual public history, revalidated against the current scoped catalog.

    Ordinals resolve only against explicit numbered lines, never retrieval rank.
    An ambiguous line keeps all matching records for the supervisor to clarify.
    """
    match = _FOLLOW.search(question)
    if not match:return {}, 'not_requested'
    recent = recent[-6:]
    last_answer = next((r for r in reversed(recent) if r.get('role') == 'assistant'), None)
    if not last_answer:return {}, 'unresolved'
    text = str(last_answer.get('content', ''))
    ordinal = match.group(1)
    if ordinal:
        n = int(ordinal) if ordinal.isdigit() else '一二三四五六七八九十'.index(ordinal)+1
        options = []
        for line in text.splitlines():
            found = re.match(r'^\s*(?:[-*]\s*)?(?:\*\*)?(\d+|[一二三四五六七八九十])[.、．)）]\s*(.*)', line)
            if found:
                number = int(found[1]) if found[1].isdigit() else '一二三四五六七八九十'.index(found[1])+1
                if number == n:options.append(found[2])
        # Repeated numbering in separate lists cannot identify one option.
        if len(options) != 1:return {}, 'unresolved'
        text = options[0]
    found = {i: {'code': 'conversation_reference', 'message_id': last_answer.get('message_id', ''),
                 'ordinal': int(ordinal) if ordinal and ordinal.isdigit() else ordinal or None}
             for i, item in enumerate(catalog) if _explicit(item, text)}
    return found, 'matched' if len(found) == 1 else 'ambiguous' if found else 'unresolved'


def select_material_candidates(catalog, question, *, current_ids=(), bound_ids=(), recent=(), limit=20):
    """Select catalog metadata by explicit links, names, lexical content or dialogue.

    Content search is over titles/tags/existing descriptions, not original bodies.
    Strong links and ambiguities are retained; only broad lexical hits are capped.
    """
    current_ids = set(current_ids)
    carry, dialogue_status = _continuation(catalog, question, list(recent))
    query = words(question)
    strong, lexical = [], []
    for i, item in enumerate(catalog):
        reasons = []
        if 'current_local_files' in item['catalogs'] or any(item.get(k) in current_ids for k in IDENTIFIERS):
            reasons.append({'code': 'current_attachment'})
        if item.get('document_id') in bound_ids:
            reasons.append({'code': 'task_reference'})
        explicit = _explicit(item, question)
        if explicit:reasons.append({'code': explicit})
        if i in carry:reasons.append(carry[i])
        fields = {}
        for field in ('title', 'summary', 'description', 'tags'):
            overlap = query & words(item.get(field, ''))
            if overlap:fields[field] = sorted(overlap)
        if fields:reasons.append({'code': 'metadata_match', 'matched_fields': fields})
        if not reasons:continue
        candidate = {**item, 'selection_reasons': reasons}
        if any(r['code'] != 'metadata_match' for r in reasons):strong.append(candidate)
        else:lexical.append(candidate)
    lexical.sort(key=lambda item: (-sum(len(v) for r in item['selection_reasons'] for v in r.get('matched_fields', {}).values()), item['title'], item['resource_id']))
    selected = strong + lexical[:limit]
    report = {'status': 'matched' if selected else 'no_catalog_match', 'catalog_count': len(catalog),
              'candidate_count': len(selected), 'deferred_count': max(0, len(lexical)-limit),
              'dialogue_status': dialogue_status, 'search_scope': 'current_project_and_character_metadata',
              'body_read': False, 'retrieval_method': 'metadata_lexical',
              'notice': '目录仅提供定位线索；无匹配时可继续调用资料工具查询。'}
    return selected, report
