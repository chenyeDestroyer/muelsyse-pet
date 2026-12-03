"""Descriptive facts from the complete CSV text already returned by an authorized reader."""
from decimal import Decimal, InvalidOperation
from itertools import chain
from pathlib import PurePath
import re


# Strict comma/double-quote records. This scanner has no process-wide csv.field_size_limit to change.
_FIELD = re.compile(r'(?:"([^"]*(?:""[^"]*)*)"|([^",\r\n]*))(,|\r\n|[\r\n]|\Z)')
_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?')


def _records(text):
    position = 0
    row = []
    while position < len(text) or row:
        field = _FIELD.match(text, position)
        if field is None:
            raise ValueError('invalid_csv_quoting')
        quoted, plain, separator = field.groups()
        row.append(plain if quoted is None else quoted.replace('""', '"'))
        position = field.end()
        if separator != ',':
            if any(value.strip() for value in row):
                yield row
            row = []


def _number(text):
    value = text.strip()
    if not _NUMBER.fullmatch(value):
        return None
    try:
        parsed = Decimal(value)
        return parsed if parsed.is_finite() else None
    except InvalidOperation:
        return None


def _extreme(bounds, value, row, *, minimum):
    if not bounds or (value < bounds[0] if minimum else value > bounds[0]):
        return value, [[row, row]]
    if value == bounds[0]:
        ranges = bounds[1]
        if ranges[-1][1] == row - 1:
            ranges[-1][1] = row
        else:
            ranges.append([row, row])
    return bounds


def _facts(text, include_extrema, has_header):
    records = _records(text)
    first = next(records, [])
    width = len(first)
    if first and not has_header:
        records = chain((first,), records)
    count = irregular = 0
    extrema = [[None, None] for _ in range(width)] if include_extrema else []
    for count, row in enumerate(records, 1):
        if len(row) != width:
            irregular += 1
            extrema = []  # No reliable full-column comparison for an irregular table.
        for column, bounds in enumerate(extrema):
            if bounds is None:
                continue
            value = _number(row[column])
            if value is None:
                extrema[column] = None
            else:
                bounds[0] = _extreme(bounds[0], value, count, minimum=True)
                bounds[1] = _extreme(bounds[1], value, count, minimum=False)
    facts = {'status': 'ragged' if irregular else 'ok' if first else 'empty',
             'header': first if has_header else [], 'column_count': width, 'data_row_count': count,
             'ragged_data_row_count': irregular,
             'row_convention': ('首个含非空字段的逻辑记录作为表头。其后含非空字段的数据记录从1编号。'
                                if has_header else '按无表头读取。含非空字段的逻辑记录从1编号。')}
    if include_extrema and count and not irregular:
        columns = []
        for index, bounds in enumerate(extrema, 1):
            if bounds is not None:
                column = {'column_1based': index}
                for name, (value, ranges) in zip(('min', 'max'), bounds):
                    column[name] = {'value': str(value), 'row_ranges_inclusive': ranges}
                columns.append(column)
        facts['numeric_columns'] = columns
    return facts


def attach_csv_facts(result, *, start=0, include_extrema=False, has_header=True):
    """Never fetch a source or compute facts from partial, unavailable or projected text."""
    if (start != 0 or 'section_view' in result or result.get('source') != 'attachments'
            or result.get('available') is not True or result.get('count') != 1
            or result.get('query_status') != 'found' or result.get('truncated') is not False
            or PurePath(result.get('filename', '')).suffix.lower() != '.csv'):
        return result
    content = result.get('content')
    if not isinstance(content, str) or result.get('total_chars', len(content)) != len(content):
        return result
    try:
        facts = _facts(content, include_extrema, has_header)
    except ValueError:
        facts = {'status': 'invalid_csv_quoting'}
    return {**result, 'csv_facts': facts}
