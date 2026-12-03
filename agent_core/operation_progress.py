"""Progress is measured from successful business receipts, independently of call IDs."""
import hashlib
import json

from .tool_policy import tool_policy


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def substantive_args(arguments):
    return {key: value for key, value in arguments.items()
            if key not in ('operation_key', 'tool_call_id', 'call_id')}


def document_evidence(name, payload):
    """Identify the source units returned by project document tools. No model report enters this path."""
    doc = payload.get('document_id')
    version = payload.get('version') or payload.get('source_sha256')
    if (not doc or not version or payload.get('knowledge_scope') == 'shared'
            or payload.get('query_status') in ('empty', 'failed', 'unavailable', 'not_queried')):
        return {}
    if name in ('document_prepare', 'document_outline'):
        units = ['prepared']
    elif name == 'document_read_sections':
        units = ['section:' + row['section_id'] for row in payload.get('sections', [])
                 if row.get('section_id') and isinstance(row.get('markdown'), str)]
    elif name in ('document_analysis_read', 'document_analysis_submit') and payload.get('analysis_id'):
        units = [name + ':' + payload['analysis_id']]
    elif name in ('document_page_source', 'document_formula_read') and payload.get('page'):
        units = [name + ':' + digest([payload['page'], payload.get('source_key'), payload.get('method')])]
    else:
        return {}
    return {'document_evidence': {'document_id': doc, 'version': version, 'units': units}} if units else {}


def stable_evidence(value):
    if isinstance(value, list):
        return [stable_evidence(item) for item in value]
    if isinstance(value, dict):
        return {key: stable_evidence(item) for key, item in substantive_args(value).items()}
    return value


def progress_fields(name, args, payload):
    policy = tool_policy(name, args)
    if policy.is_write and payload.get('saved') is True:
        return {'progress_key': digest([name, substantive_args(args), 'saved'])}
    if policy.kind != 'read' or name == 'activate_tools':
        return {}
    args = substantive_args(args)
    if isinstance(payload.get('query'), dict):
        args = {'action': args.get('action'), 'query': stable_evidence(payload['query'])}
    identity = [name, args, payload.get('query_status'), payload.get('count')]
    # 来源标识、实测版本及业务内容才是新证据。相同正文的工具调用编号或新日志时间无效。
    fields = ('source_version', 'version', 'revision', 'content_sha256', 'content', 'records',
              'sections', 'sources', 'documents', 'notes', 'plans', 'events', 'findings', 'results',
              'hits', 'items', 'candidates', 'latex_draft', 'answer')
    evidence = {key: payload[key] for key in fields if key in payload}
    return {'progress_key': digest(identity), 'evidence_digest': digest(stable_evidence(evidence))} if evidence else {
        'progress_key': digest(identity)}


def observe_operations(seen, result):
    """Old receipts can establish a read, but cannot establish unrecorded body versions or writes."""
    changed = False
    for proof in result.get('successful_operations', []):
        if not proof.get('tool_call_id'):
            continue
        source = proof.get('document_evidence') or {}
        for unit in source.get('units', []):
            key = digest(['document', source['document_id'], source['version'], unit])
            if key not in seen:
                seen[key] = set()
                changed = True
        key = proof.get('progress_key')
        if not key:
            req = proof.get('request') or {}
            args = req.get('arguments') or {}
            name = req.get('tool')
            if (proof.get('saved') is not False or name == 'activate_tools'
                    or tool_policy(name, args).kind != 'read'):
                continue
            key = digest([name, substantive_args(args), proof.get('query_status'), proof.get('count')])
        version = proof.get('evidence_digest')
        if key not in seen:
            seen[key] = set()
            changed = True
        elif version and seen[key] and version not in seen[key]:
            changed = True
        if version:
            seen[key].add(version)
    return changed
