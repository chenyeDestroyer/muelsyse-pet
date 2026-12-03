"""确定性的结构分块：保留原文偏移，数学/代码整体保护；不调用模型。"""
import hashlib
import re

CHUNKER_VERSION = 'structure-math-v2'
CHUNK_CHARS = 1000  # 字符目标，不冒充 Token；完整数学区域允许超过目标。

_SECTION = re.compile(r'^[一二三四五六七八九十百]+[、．.]\s*\S+')
_QUESTION = re.compile(r'^(?:第\s*(\d{1,3})\s*题|(?:题目|题|Question)\s*(\d{1,3})\s*[:：、.]?|([0-9]{1,3})\s*(?:[、．]|\.(?!\d))\s*\S)', re.I)


def _escaped(text, index):
    start = index
    while start and text[start - 1] == '\\':
        start -= 1
    return (index - start) % 2 == 1


def protected_spans(text):
    """返回不能切入的 [start,end) 范围；缺闭合符号时拒绝，避免发布坏索引。

    支持 $/$$、\\(...\\)、\\[...\\]、配对 LaTeX 环境、Markdown 代码围栏。
    这是边界校验，不证明公式数学正确。
    """
    spans = []
    i = 0
    while i < len(text):
        if text.startswith(('```', '~~~'), i):
            match = re.match(r'(`{3,}|~{3,})', text[i:])
            fence = match.group()
            end = text.find(fence, i + len(fence))
            if end < 0:
                raise ValueError('代码围栏未闭合，不能安全分块')
            end += len(fence)
            spans.append((i, end)); i = end; continue
        if text[i] == '$' and not _escaped(text, i):
            delimiter = '$$' if text.startswith('$$', i) else '$'
            j = i + len(delimiter)
            while j < len(text):
                if text.startswith(delimiter, j) and not _escaped(text, j):
                    if delimiter == '$' and (text.startswith('$$', j) or text[j - 1] == '$'):
                        j += 2; continue
                    break
                j += 1
            if j >= len(text):
                raise ValueError('数学公式分隔符未闭合，不能安全分块')
            end = j + len(delimiter)
            spans.append((i, end)); i = end; continue
        if text.startswith(('\\(', '\\['), i) and not _escaped(text, i):
            closing = '\\)' if text.startswith('\\(', i) else '\\]'
            j = i + 2
            while j < len(text) and not (text.startswith(closing, j) and not _escaped(text, j)):
                j += 1
            if j >= len(text):
                raise ValueError('数学公式分隔符未闭合，不能安全分块')
            end = j + 2
            spans.append((i, end)); i = end; continue
        if text.startswith('\\begin{', i) and not _escaped(text, i):
            opening = re.match(r'\\begin\{([^{}]+)\}', text[i:])
            if opening:
                stack = [opening[1]]
                end = None
                for token in re.finditer(r'\\(begin|end)\{([^{}]+)\}', text[i + opening.end():]):
                    if token[1] == 'begin':
                        stack.append(token[2])
                    elif not stack or stack.pop() != token[2]:
                        raise ValueError('数学 LaTeX 环境未配对')
                    if not stack:
                        end = i + opening.end() + token.end(); break
                if end is None:
                    raise ValueError('数学 LaTeX 环境未闭合')
                spans.append((i, end)); i = end; continue
        i += 1
    return spans


def _inside(position, spans):
    return next(((start, end) for start, end in spans if start < position < end), None)


def marker(text):
    """规则识别显式标题和题号，不把步骤1、(1)、①当新题。"""
    first = text.strip().split('\n', 1)[0].strip()
    first = first.lstrip('*').strip()
    heading = re.match(r'^(#{1,6})\s+(.+)', first)
    if heading:
        return 'section', heading[2].strip('* '), len(heading[1])
    if _SECTION.match(first):
        return 'section', first.rstrip('*'), 2
    question = _QUESTION.match(first)
    if question:
        return 'question', '第' + next(g for g in question.groups() if g) + '题', 0
    return '', '', 0


def _split_long(text, start, end, spans, target):
    """优先句末/空白；连续无标点正文才退到字符边界，永不切保护区。"""
    while end - start > target:
        stop = start + target
        protected = _inside(stop, spans)
        if protected:
            stop = protected[0] if protected[0] > start else protected[1]
        candidates = [start + m.end() for m in re.finditer(r'[。！？；]|[.!?;](?:\s|$)|\s+', text[start:stop])
                      if not _inside(start + m.end(), spans)]
        if stop < end and candidates and candidates[-1] > start + target // 3:
            stop = candidates[-1]
        if stop <= start:
            raise ValueError('无法定位安全分块边界')
        yield start, stop
        start = stop
    if start < end:
        yield start, end


def atoms(text, target=CHUNK_CHARS):
    """完整覆盖原文，包括空白；每个元素是原文的连续区间。"""
    spans = protected_spans(text)
    boundaries = {0, len(text)}
    for match in re.finditer(r'\n[ \t]*\n+', text):
        if not _inside(match.end(), spans):
            boundaries.add(match.end())
    position = 0
    for line in text.splitlines(keepends=True):
        if marker(line)[0] and not _inside(position, spans):
            boundaries.add(position)
        position += len(line)
    ordered = sorted(boundaries)
    result = []
    for start, end in zip(ordered, ordered[1:]):
        for a, b in _split_long(text, start, end, spans, target):
            kind, label, level = marker(text[a:b])
            result.append({'start': a, 'end': b, 'text': text[a:b], 'marker': kind,
                           'label': label, 'level': level,
                           'warnings': ['oversized_atom'] if b - a > target else []})
    return result


def build_index(identifier, title, pages):
    """pages: 已存页面编号、正文、物理页与正文在 documents.content 中的偏移。

    返回父级和小块；小块不跨页，父级在显式下一题/下一标题前可以跨页。
    """
    parents = []
    headings = []
    current = None
    for page in pages:
        if current is not None and current['kind'] == 'text':
            current = None
        for atom in atoms(page['text']):
            kind = atom['marker']
            if kind == 'section':
                level = atom['level']
                headings = [h for h in headings if h[0] < level] + [(level, atom['label'])]
            if current is None or kind:
                path = ' / '.join(h[1] for h in headings)
                label = atom['label'] if kind else '正文'
                current = {'kind': kind or 'text', 'title': title + (' / ' + path if path else '') +
                           (' / ' + label if kind != 'section' else ''),
                           'heading_path': path, 'atoms': []}
                parents.append(current)
            current['atoms'].append({**atom, 'document_id': page['document_id'], 'page': page['page'],
                                     'char_start': page['offset'] + atom['start'],
                                     'char_end': page['offset'] + atom['end']})
    chunks = []
    parts = {}
    for parent in parents:
        source = parent.pop('atoms')
        fingerprint = CHUNKER_VERSION + ''.join(f'{a["document_id"]}:{a["char_start"]}:' + a['text'] for a in source)
        parent['id'] = identifier + ':ctx-' + hashlib.sha256(fingerprint.encode()).hexdigest()[:20]
        parent['document_id'] = identifier
        parent['page_start'] = source[0]['page']
        parent['page_end'] = source[-1]['page']
        parent['source_spans'] = []
        content_parts = []
        last_page = object()
        pending = []

        def flush():
            if not pending:
                return
            first, last = pending[0], pending[-1]
            document_id = first['document_id']
            part = parts.get(document_id, 0); parts[document_id] = part + 1
            chunks.append({'document_id': document_id, 'part': part,
                           'text': ''.join(a['text'] for a in pending), 'parent_id': parent['id'],
                           'page_start': first['page'], 'page_end': last['page'],
                           'char_start': first['char_start'], 'char_end': last['char_end'],
                           'heading_path': parent['heading_path'], 'kind': parent['kind'],
                           'warnings': sorted({w for a in pending for w in a['warnings']}),
                           'chunker_version': CHUNKER_VERSION})
            pending.clear()

        for atom in source:
            if atom['page'] != last_page:
                if content_parts:
                    content_parts.append('\n\n')
                if atom['page'] is not None:
                    content_parts.append(f'[物理页 {atom["page"]}]\n\n')
                parent['source_spans'].append({'document_id': atom['document_id'], 'page': atom['page'],
                                              'start': atom['char_start'], 'end': atom['char_end']})
                last_page = atom['page']
            else:
                parent['source_spans'][-1]['end'] = atom['char_end']
            content_parts.append(atom['text'])
            if pending and (pending[0]['document_id'] != atom['document_id'] or
                            sum(len(a['text']) for a in pending) + len(atom['text']) > CHUNK_CHARS):
                flush()
            pending.append(atom)
        flush()
        parent['content'] = ''.join(content_parts)
    return parents, chunks


def read_window(text, start=0, length=None):
    """预算内返回连续原文，宁可提前结束也不截断数学；显式回报被阻挡的大单元。"""
    start = min(len(text), max(0, int(start)))
    length = len(text) if length is None else max(0, int(length))
    spans = protected_spans(text)
    protected = _inside(start, spans)
    if protected:
        start = protected[0]
    end = min(len(text), start + length)
    blocked = _inside(end, spans)
    if blocked:
        end = blocked[0]
    # 截止点尽量落在段落/句末，且不能退回到窗口起点之前。
    if not blocked and end < len(text) and end > start:
        candidates = [start + m.end() for m in re.finditer(r'\n\s*\n|[。！？；]|[.!?;](?:\s|$)', text[start:end])
                      if not _inside(start + m.end(), spans)]
        if candidates and candidates[-1] > start:
            end = candidates[-1]
    required = next((b - a for a, b in spans if a == start and end == start), 0)
    return {'content': text[start:end], 'start': start, 'next_start': end if end < len(text) else None,
            'total_chars': len(text), 'truncated': end < len(text), 'complete': start == 0 and end == len(text),
            'required_chars': required}
