"""业务记录查询的公共边界：条件校验、时间归一与有范围说明的分页。

SQL 的表名、字段名和排序表达式只能由仓库代码提供；用户条件全部绑定为参数。
本模块没有模型依赖，不接受任意 SQL，也不进行语义检索。
"""
from datetime import date, datetime, time, timezone
import re


def normalize_time(value):
    """日期按本机当地零点解释；完整时间必须带时区，统一为 UTC 供 SQL 比较。"""
    if value in ('', None):
        return None
    if not isinstance(value, str) or len(value) > 80:
        raise ValueError('时间须为YYYY-MM-DD或带时区的ISO时间')
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            instant = datetime.combine(date.fromisoformat(value), time.min).astimezone()
        else:
            instant = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise ValueError('完整时间必须带时区，例如2026-01-01T08:00:00+08:00')
        return instant.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError) as error:
        raise ValueError('时间无效；使用YYYY-MM-DD或带时区的ISO时间') from error


def query_options(*, topic='', filter_status=None, allowed_statuses=(), start_time='', end_time='',
                  order='desc', limit=20, offset=0):
    """校验读条件；不把无效参数悄悄改成默认值。时间上界不包含在结果中。"""
    if not isinstance(topic, str) or len(topic) > 200:
        raise ValueError('主题筛选须为最多200字符的文字')
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('limit须为1～100的整数')
    if type(offset) is not int or not 0 <= offset <= 9223372036854775807:
        raise ValueError('offset须为非负且不超过SQLite整数范围的整数')
    if order not in ('asc', 'desc'):
        raise ValueError('order只能为asc（最早在前）或desc（最近在前）')
    if filter_status is not None and filter_status not in allowed_statuses:
        raise ValueError('筛选状态不适用于此类记录')
    start, end = normalize_time(start_time), normalize_time(end_time)
    if start and end and datetime.fromisoformat(start) >= datetime.fromisoformat(end):
        raise ValueError('start_time必须早于end_time；结束边界不包含在内')
    return {'topic': topic.strip(), 'filter_status': filter_status, 'start_time': start,
            'end_time': end, 'order': order, 'limit': limit, 'offset': offset,
            'time_bounds': '[start_time,end_time)'}


def conditions(options, *, topic_column, status_column, time_column):
    """仅接受仓库固定的列名；返回SQL片段及绑定参数。instr让%和_保持字面意义。"""
    clauses, values = [], []
    if options['topic']:
        clauses.append(f'instr(record_casefold({topic_column}),?)>0')
        values.append(options['topic'].casefold())
    if options['filter_status'] is not None:
        clauses.append(f'{status_column}=?')
        values.append(options['filter_status'])
    for name, sign in (('start_time', '>='), ('end_time', '<')):
        if options[name]:
            clauses.append(f'julianday({time_column}){sign}julianday(?)')
            values.append(options[name])
    return clauses, values


def page(db, *, source, columns, clauses, values, time_column, tie_column, options):
    """在同一读快照统计匹配总数并取一页；source/columns等仅由业务代码提供。"""
    if hasattr(db, 'create_function'):
        db.create_function('record_casefold', 1, lambda value: (value or '').casefold(), deterministic=True)
    # total和records属于同一SQLite快照；不同分页请求之间仍可能出现并发写入漂移。
    db.execute('BEGIN')
    where = ' AND '.join(clauses)
    total = db.execute(f'SELECT count(*) FROM {source} WHERE {where}', values).fetchone()[0]
    direction = options['order'].upper()  # 上游仅允许asc/desc，不接收任意排序表达式。
    rows = db.execute(f'SELECT {columns} FROM {source} WHERE {where} '
                      f'ORDER BY julianday({time_column}) {direction},{tie_column} {direction} LIMIT ? OFFSET ?',
                      [*values, options['limit'], options['offset']]).fetchall()
    records = [dict(row) for row in rows]
    next_offset = options['offset'] + len(records)
    has_more = next_offset < total
    return {'records': records, 'total_matches': total, 'has_more': has_more,
            'next_offset': next_offset if has_more else None,
            'query': {**options, 'ordering': 'time_then_stable_id',
                      'filter_scope': 'all_authorized_rows_before_pagination'},
            'pagination_consistency': 'single_page_snapshot; concurrent changes may shift offset pages'}
