"""Verify an explicitly selected attachment section against independently seeded source bytes."""
import hashlib
import json
import re

from agent_core.section_view import section_request


def verified_section_read(case, step, label, call, state):
    kind, _, name = label.partition(':')
    if kind != 'asset' or call[2].get('tool') not in ('read_attachment', 'document_read'):
        return False
    request = section_request(step['question'])
    if not request or request[0] != name:
        return False
    section = request[1]
    sources = [a for a in case.get('fixture_data', {}).get('assets', []) if a.get('filename') == name]
    files = [a for a in state.get('assets', []) if a.get('name') == name]
    if len(sources) != 1 or len(files) != 1 or not isinstance(sources[0].get('content'), str):
        return False
    original = sources[0]['content']
    digest = hashlib.sha256(original.encode('utf-8')).hexdigest()
    file = files[0]
    args = call[2].get('arguments', {})
    requested = args.get('file_ref') or args.get('filename')
    if not requested or requested not in (name, file.get('filename'), file.get('file_ref')):
        return False
    end = call[3]
    receipt = end.get('operation_outcome') or {}
    try:
        returned = json.loads(end.get('result_preview') or '{}')
    except (TypeError, ValueError):
        return False
    if not isinstance(returned, dict):
        return False
    view = returned.get('section_view')
    if (not isinstance(view, dict) or not file.get('filename') or digest != file.get('source_sha256')
            or receipt.get('outcome') != 'found' or receipt.get('truncated') is not True
            or returned.get('truncated') is not True or returned.get('available') is not True
            or returned.get('query_status') != 'found' or view.get('status') != 'selected'
            or view.get('label') != section or view.get('section_complete') is not True
            or view.get('full_source_disclosed') is not False or view.get('offset_unit') != 'utf8_decoded_characters'
            or not (receipt.get('filename') == returned.get('filename') == view.get('source_id') == file['filename'])
            or not (view.get('source_version') == returned.get('source_version') == digest)):
        return False
    # An independent oracle for flat labelled-line sources. More complicated layouts require a separate oracle.
    lines = original.removeprefix('\ufeff').splitlines(keepends=True)
    fields = [re.fullmatch(r'([^：:\s#]{1,32})[：:]([^\r\n]*)[\r\n]*', line) for line in lines]
    if len(lines) < 2 or not all(fields) or len({f[1] for f in fields}) != len(lines):
        return False
    position = 0
    for line, field in zip(lines, fields):
        if field[1] == section:
            bounds = [position+field.start(2), position+field.end(2)]
            embedded_field = re.search(r'[：:](?![0-5]\d(?!\d))', field[2])
            return (bool(field[2].strip()) and embedded_field is None and view.get('structure') == 'labelled_line'
                    and view.get('source_range') == bounds == view.get('returned_range')
                    and field[2] == returned.get('content'))
        position += len(line)
    return False
