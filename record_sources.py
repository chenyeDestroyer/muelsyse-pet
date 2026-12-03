"""业务搜索的固定源适配；原表事实和编号不由模型创造。"""
import hashlib
import json
import re

KINDS = ('learning_record', 'practice_archive', 'practice_attempt')
OWNERS = {'learning_record':'learning', 'practice_archive':'practice', 'practice_attempt':'practice'}


class RecordSearchError(ValueError):
    """仅承载明确业务校验字段，沿用现有安全工具错误协议。"""
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details

    def as_tool_error(self):
        return {'ok':False,'error':{'code':self.code,'message':str(self),**self.details}}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def source_rows(db, user_id, kind, resource_id=None):
    """固定SQL与归属条件；同一连接可在读快照内使用。"""
    if kind not in KINDS:
        raise ValueError('不支持的业务记录类型')
    if kind == 'learning_record':
        sql = 'SELECT id AS record_id,topic,topic_key,status,detail,created_at FROM learning_records WHERE user_id=?'
        key, values = 'id', [user_id]
    elif kind == 'practice_archive':
        sql = 'SELECT * FROM practice_archives WHERE user_id=?'
        key, values = 'archive_id', [user_id]
    else:
        sql = ('SELECT t.*,a.topic,a.question FROM practice_attempts t JOIN practice_archives a '
               'ON a.user_id=t.user_id AND a.archive_id=t.archive_id WHERE t.user_id=? AND a.user_id=?')
        key, values = 't.attempt_id', [user_id, user_id]
    if resource_id is not None:
        if not isinstance(resource_id, str) or not resource_id or len(resource_id) > 200:
            raise ValueError('需要真实的资源编号')
        if kind == 'learning_record' and (not re.fullmatch(r'[1-9][0-9]{0,18}', resource_id) or int(resource_id) > 2**63-1):
            raise ValueError('学习记录编号须为正整数')
        sql += f' AND {key}=?'
        values.append(resource_id)
    rows = []
    for row in db.execute(sql, values):
        record = dict(row)
        record.pop('user_id', None)
        if 'assessment' in record:
            record['assessment'] = json.loads(record['assessment'])
        id_key = {'learning_record':'record_id', 'practice_archive':'archive_id', 'practice_attempt':'attempt_id'}[kind]
        fields = {'learning_record':('topic','detail'), 'practice_archive':('topic','question'),
                  'practice_attempt':('topic','question','answer','feedback')}[kind]
        text = '\n'.join(f'{field}: {record.get(field, "")}' for field in fields)
        rows.append({'resource_type':kind, 'resource_id':str(record[id_key]), 'topic':record['topic'],
                     'archive_id':record.get('archive_id',''), 'created_at':record['created_at'],
                     'source_version':fingerprint(record), 'text':text, 'record':record})
    return rows


def exact_topics(topics):
    if topics is None:
        return []
    if not isinstance(topics, list) or not 1 <= len(topics) <= 50:
        raise ValueError('topics_exact须为1～50个真实主题组成的列表')
    if any(not isinstance(t,str) or not t.strip() or len(t)>200 for t in topics):
        raise ValueError('精确主题须为1～200字符')
    return list(dict.fromkeys(t.strip().casefold() for t in topics))
