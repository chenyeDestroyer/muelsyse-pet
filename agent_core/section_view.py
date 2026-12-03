"""Project one user-selected section of a named text attachment before it reaches a model."""
import hashlib
import os
import re

from .context import CURRENT_TURN, policy_text
from .evidence import query_result


_SOURCE = re.compile(
    r'^\s*(?:请|麻烦)?(?:先)?(?:读取|阅读|查看|读)\s*(?:(?:附件|文件)(?=[\s《“\x60]))?\s*'
    r'(?:《([^》]+)》|“([^”]+)”|\x60([^\x60]+)\x60|([^，,。；;\n]+?))\s*[，,。；;]\s*'
)
_SELECT = re.compile(
    r'^(?:请)?(?:只|仅)(?:把|将|从|用|取|摘录|引用|整理)?\s*'
    r'(?:“([^”\n]{1,32})”|「([^」\n]{1,32})」|《([^》\n]{1,32})》|"([^"\n]{1,32})")'
    r'\s*(?:区段|区|部分|栏|一节|节|段)'
)
_OUTWARD = re.compile(r'对外|面向(?:观众|读者|公众|参会|客户)|公开发布|外发|给(?:观众|读者|公众|来宾|参会者|客户|访客|听众|家长|同事)')
_COMPARE = re.compile(r'比较|对比|对照|分别|合并|结合|全文|整个文件|两份|两篇')
_SOURCE_MARK = re.compile(r'[.](?:txt|md)(?![a-z0-9])|file-[a-f0-9]{32}', re.I)
_FIELD_SEPARATOR = r'(?!(?<=\d)[:：][0-5]\d(?!\d))[:：]'
_LABEL = re.compile(r'([^:：\s#\x60]{1,32})' + _FIELD_SEPARATOR + r'([^\n]*)')
_HEADING = re.compile(r' {0,3}(#{1,6})[ \t]+(.+?)[ \t]*')
_EMBEDDED_FIELD = re.compile(
    r'(?:^|[。；;，,]|[ \t])[\u4e00-\u9fffA-Za-z_][\u4e00-\u9fffA-Za-z0-9_-]{0,31}' + _FIELD_SEPARATOR
)


def section_request(text):
    """Recognize an explicit, positive request for one source, section and outward audience."""
    source = _SOURCE.match(text)
    if not source:
        return None
    name = next(part.strip() for part in source.groups() if part is not None)
    if not (name.lower().endswith(('.txt', '.md')) or re.fullmatch(r'file-[a-f0-9]{32}', name)):
        return None
    # A second source, additional positive operation, comparison or multiple sections needs its normal input.
    if len(_SOURCE_MARK.findall(name)) != 1 or _SOURCE_MARK.search(text[source.end():].replace(name, '')):
        return None
    action = text[source.end():]
    select = _SELECT.match(action)
    if not select or _COMPARE.search(text):
        return None
    rest = action[select.end():]
    outward = _OUTWARD.search(rest)
    if not outward or re.search(r'不要|别|不可|不能|不用|如果|假如', rest[:outward.start()]):
        return None
    if re.search(r'(?:和|与|以及|、|及)\s*[“「《"]|另外|然后|同时|还要|再(?:把|将|读|整理|给|比较|摘录)', rest):
        return None
    label = next(part.strip() for part in select.groups() if part is not None)
    return name, label


def section_range(source, label):
    """Return offsets in the decoded source only when one of two supported layouts is unambiguous."""
    lines = []
    cursor = 0
    for raw in source.splitlines(keepends=True):
        line = raw.rstrip('\r\n')
        if line.strip():
            lines.append((cursor, line))
        cursor += len(raw)
    if not lines or any(line.lstrip().startswith(('\x60\x60\x60', '~~~')) for _, line in lines):
        return None
    headings = [(pos, head) for pos, line in lines if (head := _HEADING.fullmatch(line))]
    if headings:
        # A Setext underline or an HTML heading also starts a section. With mixed syntax our
        # ATX range cannot establish where the user's selection ends.
        if any(re.fullmatch(r'\s*(?:=+|-+)\s*', line) or re.search(r'<h[1-6]\b|<!--', line, re.I)
               for _, line in lines):
            return None
        matches = [(index, pos, head) for index, (pos, head) in enumerate(headings) if head[2].strip() == label]
        if len(matches) != 1:
            return None
        index, pos, head = matches[0]
        if not any(other != pos and len(item[1]) == len(head[1]) for other, item in headings):
            return None
        following = headings[index + 1] if index + 1 < len(headings) else None
        if following and len(following[1][1]) > len(head[1]):
            return None
        start = pos + head.end()
        while start < len(source) and source[start] in '\r\n':
            start += 1
        end = following[0] if following else len(source)
        if any(_LABEL.fullmatch(line) or _EMBEDDED_FIELD.search(line) for offset, line in lines if start <= offset < end):
            return None
        return start, end, 'markdown_heading'
    fields = [(pos, _LABEL.fullmatch(line)) for pos, line in lines]
    if len(fields) < 2 or any(field is None for _, field in fields):
        return None
    matches = [(pos, field) for pos, field in fields if field[1] == label]
    if len(matches) != 1:
        return None
    pos, field = matches[0]
    if _EMBEDDED_FIELD.search(field[2]) or any(
        other[1] != label and re.search(re.escape(other[1]) + r'[:：]', field[2]) for _, other in fields
    ):
        return None
    return pos + field.start(2), pos + field.end(2), 'labelled_line'


def scoped_text_result(workspace, path, raw, *, file_ref='', start=0):
    """Return None for ordinary reads and an unavailable result for an unresolved, bound request."""
    metadata_read = path.name.lower().endswith(('.txt.meta.json', '.md.meta.json'))
    if not metadata_read and path.suffix.lower() not in ('.txt', '.md'):
        return None
    request = section_request(policy_text(CURRENT_TURN.get()))
    if not request:
        return None
    name, label = request
    catalogue = workspace.asset_catalog(strict=True) if hasattr(workspace, 'asset_catalog') else []
    catalogue = [*catalogue, *getattr(workspace, 'attachments', [])]
    filename = path.name[:-len('.meta.json')] if metadata_read else path.name
    aliases = {filename, file_ref}
    for item in catalogue:
        if item.get('filename') and os.path.normcase(item['filename']) == os.path.normcase(filename):
            aliases.update((item.get('name'), item.get('file_ref')))
    if os.path.normcase(name) not in {os.path.normcase(alias) for alias in aliases if alias}:
        return None
    if metadata_read:
        return query_result('attachments', '指定原件的区段视图', 0, available=False,
                            reason_code='section_requires_source', filename=filename,
                            message='请按原件 filename 读取指定区段。')
    version = hashlib.sha256(raw).hexdigest()
    base = dict(filename=path.name, source_version=version)
    view = dict(source_id=path.name, source_version=version, label=label, full_source_disclosed=False)
    same_name = {row.get('filename') for row in catalogue if os.path.normcase(row.get('name', '')) == os.path.normcase(name)}
    bounds = None
    reason = 'section_boundary_unresolved'
    if len(same_name) > 1 and name != path.name:
        reason = 'ambiguous_section_source'
    else:
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            reason = 'section_encoding_unresolved'
        else:
            bounds = section_range(text, label)
    if bounds is None:
        return query_result('attachments', '指定原件的区段视图', 0, available=False, **base,
                            section_view={**view, 'status': 'unresolved'}, reason_code=reason,
                            message='无法唯一确认指定原件和区段正文范围。请提供唯一文件编号和清楚标记的区段。')
    low, high, kind = bounds
    begin = min(max(start, low), high)
    return query_result(
        'attachments', '指定原件内用户明确选定的区段', 1, **base, content=text[begin:high], truncated=True,
        section_view={**view, 'status': 'selected', 'structure': kind, 'source_range': [low, high],
                      'returned_range': [begin, high], 'offset_unit': 'utf8_decoded_characters',
                      'section_complete': begin == low},
        notice='仅返回所选区段。范围和start为解码后原件的字符偏移，区段之外的正文未展示。',
    )
