"""Offline CSV evidence checks using registered attachment readers and their real model messages."""
import csv
import hashlib
import io
import json
from pathlib import Path
import random
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage

from agent_core.csv_facts import _records, attach_csv_facts
from agent_core.evidence import body_reference, current_body_version, query_result
from agent_core.tools import build_tools
from companion_harness.document_errors import DocumentError
from companion_harness.local_files import import_requested_files
from companion_harness.request_pipeline import run_turn
from companion_harness.tools import build_extra_tools
from companion_harness.workspace import ProjectWorkspace
from learning_eval.ablation import workspace_at
from learning_eval.tests.test_core_ablation import ScriptModel


def readers(ws):
    return {tool.name: tool for group in (build_tools(ws), build_extra_tools(ws))
            for tool in group['research'] if tool.name in ('read_attachment', 'document_read')}


def bound(value, *ranges):
    return {'value': value, 'row_ranges_inclusive': list(ranges)}


class CsvToolsTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ws = workspace_at(self.root / 'project')
        self.readers = readers(self.ws)

    def test_both_readers_preserve_original_and_compute_tied_logical_row_numbers(self):
        body = ('\r\n"Dock, name","Cargo (""t"")",Pressure,Flag\r\n'
                '"Dee,\r\nBay",2.00,8.000,Yes\r\nRook,4,9,3\r\n,,, \r\n'
                'North,2,9E0,=1+2\r\nMoon,6,6.5,No')
        raw = body.encode('utf-8-sig')
        asset = self.ws.import_attachment('berths.csv', raw)
        for tool in self.readers.values():
            for filename in ('berths.csv', asset['filename']):
                with self.subTest(tool=tool.name, filename=filename):
                    ordinary = tool.invoke({'filename': filename})
                    self.assertEqual(ordinary['content'], body)
                    self.assertEqual(ordinary['filename'], asset['filename'])
                    self.assertEqual(ordinary['source_version'], hashlib.sha256(raw).hexdigest())
                    ref = body_reference({'name': tool.name, 'args': {'filename': filename}}, ordinary)
                    self.assertEqual(current_body_version(self.ws, ref), ordinary['source_version'])
                    shape = ordinary['csv_facts']
                    self.assertEqual(shape['header'], ['Dock, name', 'Cargo ("t")', 'Pressure', 'Flag'])
                    self.assertEqual((shape['status'], shape['column_count'], shape['data_row_count']),
                                     ('ok', 4, 4))
                    self.assertNotIn('numeric_columns', shape)
                    detailed = tool.invoke({'filename': filename, 'csv_extrema': True})
                    self.assertEqual(detailed['content'], ordinary['content'])
                    self.assertEqual(detailed['csv_facts']['numeric_columns'], [
                        dict(column_1based=2, min=bound('2.00', [1, 1], [3, 3]), max=bound('6', [4, 4])),
                        dict(column_1based=3, min=bound('6.5', [4, 4]), max=bound('9', [2, 3]))])

    def test_header_and_data_rows_have_separate_counts_and_irregular_rows_invalidate_extrema(self):
        examples = [
            ('\r\n,  \n""\n', 'empty', [], 0, 0),
            ('pH,Lot\r\n', 'ok', ['pH', 'Lot'], 0, 0),
            ('A,B\nX,4\nY\nZ,10,extra\nW,0', 'ragged', ['A', 'B'], 4, 2),
            ('A,A,B\rX,7,\rY,7.0,9\r', 'ok', ['A', 'A', 'B'], 2, 0),
        ]
        for index, (body, status, header, count, ragged) in enumerate(examples):
            asset = self.ws.import_attachment(f'batch{index}.csv', body.encode())
            result = self.readers['document_read'].invoke({'filename': asset['filename'], 'csv_extrema': True})
            facts = result['csv_facts']
            self.assertEqual(result['content'], body)
            self.assertEqual((facts['status'], facts['header'], facts['data_row_count'],
                              facts['ragged_data_row_count']), (status, header, count, ragged))
            if header == ['A', 'A', 'B']:
                self.assertEqual(facts['numeric_columns'], [
                    dict(column_1based=2, min=bound('7', [1, 2]), max=bound('7', [1, 2]))])
            else:
                self.assertNotIn('numeric_columns', facts)

    def test_malformed_quotes_preserve_raw_read_without_reporting_counts_from_a_prefix(self):
        for end in ('"unterminated,3', 'bad"quote,3', '"closed"tail,3'):
            body = 'name,mass\r\nX,2\r\n' + end
            asset = self.ws.import_attachment('malformed.csv', body.encode())
            for tool in self.readers.values():
                result = tool.invoke({'filename': asset['filename'], 'csv_extrema': True})
                self.assertEqual(result['content'], body)
                self.assertEqual(result['csv_facts'], {'status': 'invalid_csv_quoting'})

    def test_declared_headerless_file_keeps_first_data_row_in_count_and_extrema(self):
        asset = self.ws.import_attachment('thermometer.csv', b'18,19\n20,21\n')
        for tool in self.readers.values():
            result = tool.invoke({'filename': asset['filename'], 'csv_has_header': False, 'csv_extrema': True})
            facts = result['csv_facts']
            self.assertEqual((facts['header'], facts['column_count'], facts['data_row_count']), ([], 2, 2))
            self.assertEqual(facts['numeric_columns'][0]['min'], bound('18', [1, 1]))

    def test_long_field_large_finite_number_and_non_numbers(self):
        body = ('label,reading,instruction,other\n' + 'x' * 190_000 +
                ',9007199254740993,=1+1,NaN\nTAIL,9007199254740992,3,Infinity')
        asset = self.ws.import_attachment('large.csv', body.encode())
        old_limit = csv.field_size_limit()
        for tool in self.readers.values():
            result = tool.invoke({'filename': asset['filename'], 'csv_extrema': True})
            self.assertEqual(result['content'], body)
            self.assertEqual(result['csv_facts']['numeric_columns'], [
                dict(column_1based=2, min=bound('9007199254740992', [2, 2]), max=bound('9007199254740993', [1, 1]))])
        self.assertEqual(csv.field_size_limit(), old_limit)

    def test_file_reference_and_nonzero_offset_cannot_expose_an_omitted_row_through_statistics(self):
        path = self.root / 'cargo.csv'
        hidden = 'HIDDEN,9081726'
        body = 'port,crates\n' + hidden + '\npublic_port,crates\nWest,2'
        path.write_bytes(body.encode())
        asset, = import_requested_files(self.ws, f'读取“{path}”', 'import', 'job', lambda *a, **kw: None)
        tool = self.readers['document_read']
        args = {'file_ref': asset['file_ref'], 'csv_extrema': True}
        self.assertEqual(tool.invoke(args)['csv_facts']['data_row_count'], 3)
        start = body.index('public_port')
        part = tool.invoke({**args, 'start': start})
        self.assertEqual(part['content'], body[start:])
        self.assertNotIn('csv_facts', part)
        self.assertNotIn('9081726', json.dumps(part))
        # A live section projector owns its result. Neither adapter may summarize the unprojected source.
        projected = query_result('attachments', 'selected', 1, filename='cargo.csv', content='West,2',
                                 section_view={'full_source_disclosed': False}, truncated=True)
        with patch('agent_core.section_view.scoped_text_result', return_value=projected):
            for reader in self.readers.values():
                self.assertEqual(reader.invoke({'filename': asset['filename'], 'csv_extrema': True}), projected)

    def test_other_project_or_character_and_missing_sources_cannot_supply_statistics(self):
        body = b'PRIVATE,V\nOnly,928461'
        other_project = ProjectWorkspace(self.root / 'project', 'ablation-user', 'foreign', 't', 'muelsyse')
        other_character = ProjectWorkspace(self.root / 'project', 'ablation-user', 'ablation-project', 't', 'foreign')
        sources = (other_project.import_attachment('one.csv', body),
                   other_character.import_attachment('two.csv', body, scope='character'))
        for filename in [sources[0]['filename'], sources[1]['filename'], 'missing.csv']:
            result = self.readers['read_attachment'].invoke({'filename': filename, 'csv_extrema': True})
            self.assertEqual(result['query_status'], 'empty')
            self.assertNotIn('csv_facts', result)
            with self.assertRaises(DocumentError) as catch:
                self.readers['document_read'].invoke({'filename': filename, 'csv_extrema': True})
            self.assertEqual(catch.exception.code, 'resource_not_found')
            self.assertNotIn('928461', str(catch.exception))
        foreign_path = self.root / 'other.csv'
        foreign_path.write_bytes(body)
        asset, = import_requested_files(other_project, f'读取“{foreign_path}”', 'import', 'job', lambda *a, **kw: None)
        with self.assertRaises(DocumentError) as catch:
            self.readers['document_read'].invoke({'file_ref': asset['file_ref'], 'csv_extrema': True})
        self.assertEqual(catch.exception.code, 'resource_not_found')

    def test_incomplete_or_inapplicable_receipts_never_gain_facts(self):
        result = query_result('attachments', 'file', 1, filename='public.csv', content='x\n2', truncated=False)
        for changes in ({'section_view': {}}, {'truncated': True}, {'available': False}, {'count': 0},
                        {'total_chars': 92}, {'query_status': 'empty'}, {'source': 'knowledge'},
                        {'filename': 'public.tsv'}, {'filename': 'public.csv.meta.json'}):
            partial = {**result, **changes}
            self.assertIs(attach_csv_facts(partial, include_extrema=True), partial)

    def test_valid_quoted_records_agree_with_standard_library(self):
        rng = random.Random(41)
        for _ in range(120):
            rows = [[''.join(rng.choices('ab ,"\n\r中', k=rng.randrange(10)))
                     for _ in range(rng.randrange(1, 6))] for _ in range(rng.randrange(1, 10))]
            output = io.StringIO(newline='')
            csv.writer(output).writerows(rows)
            body = output.getvalue()
            expected = [row for row in csv.reader(io.StringIO(body, newline=''), strict=True)
                        if any(field.strip() for field in row)]
            self.assertEqual(list(_records(body)), expected)


class CsvModelMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_complete_table_and_program_facts_reach_the_existing_tool_message(self):
        with TemporaryDirectory() as folder:
            ws = workspace_at(Path(folder))
            body = 'unit,pressure\nA,2\nB,2\nC,7'
            asset = ws.import_attachment('gauge.csv', body.encode())
            model = ScriptModel(responses=[
                AIMessage(content='', tool_calls=[{'name': 'read_attachment', 'id': 'one-read',
                          'args': {'filename': asset['filename'], 'csv_extrema': True}}]),
                AIMessage(content='已核对压力表。')])
            result = await run_turn(ws, '请核对 gauge.csv 的列、记录数和最小压力。', model,
                {'name': '离线测试', 'persona': '准确'}, {'id': 'test', 'policy': {}},
                executor='single', web=False, vision=False, learn_memory=False)
            self.assertEqual(result['status'], 'completed')
            self.assertEqual(len(model.seen), 2)
            message, = [m for m in model.seen[-1] if isinstance(m, ToolMessage)]
            payload = json.loads(message.content)
            self.assertEqual(payload['content_blocks'][0]['text'], body)
            facts = payload['facts']['csv_facts']
            self.assertEqual((facts['column_count'], facts['data_row_count']), (2, 3))
            self.assertEqual(facts['numeric_columns'][0]['min'], bound('2', [1, 2]))
