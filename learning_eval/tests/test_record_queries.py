"""Global SQL filtering and agent tool contracts; isolated data, no provider calls."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from companion_harness.workspace import ProjectWorkspace
from agent_core.tools import build_tools
from practice_repository import PracticeRepository
from learning_repository import LearningRepository


class RecordQueryTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[1]/'reports'
        base.mkdir(exist_ok=True)
        self.temporary = TemporaryDirectory(dir=base)
        self.addCleanup(self.temporary.cleanup)
        self.ws = ProjectWorkspace(Path(self.temporary.name), 'u', 'p', 't')
        self.practice, self.learning = self.ws.practice, self.ws.learning
        self.tools = {t.name: t for group in build_tools(self.ws).values() for t in group}
        # Stable timestamps, >20 records; all are real SQL rows, not mocked returns.
        for i in range(35):
            when = (datetime(2026, 1, 1, tzinfo=timezone.utc)+timedelta(days=i)).isoformat()
            record = self.learning.record('老主题 Gradient' if i == 0 else '普通主题', 'learning', f'detail-{i}')
            with closing(self.learning._connect()) as db, db:
                db.execute('UPDATE learning_records SET created_at=? WHERE user_id=? AND id=?', (when, 'u', record.record_id))
            with self.practice._connect() as db:
                db.execute('INSERT INTO practice_archives(user_id,archive_id,thread_id,source_key,question,topic,status,assessment,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                    ('u', f'a{i:02d}', 't', str(i), f'question-{i}', '旧题 Gradient' if i == 0 else '普通练习',
                     'assessed', json.dumps({'score': i}), when, when))

    def query_practice(self, **kwargs):
        self.assertTrue(callable(getattr(self.practice, 'query', None)), 'PracticeRepository.query 尚未实现')
        return self.practice.query(**kwargs)

    def query_learning(self, **kwargs):
        self.assertTrue(callable(getattr(self.learning, 'query', None)), 'LearningRepository.query 尚未实现')
        return self.learning.query(**kwargs)

    def test_learning_tool_finds_topic_before_recent_twenty(self):
        result = self.tools['learning_records'].invoke({'action':'list', 'topic':'gradient'})
        self.assertEqual(result['count'], 1, '先截取20条会漏掉真实旧主题')
        self.assertEqual(result['records'][0]['detail'], 'detail-0')

    def test_practice_earliest_and_latest_three(self):
        earliest = self.query_practice(order='asc', limit=3)
        latest = self.query_practice(order='desc', limit=3)
        self.assertEqual([r['archive_id'] for r in earliest['records']], ['a00','a01','a02'])
        self.assertEqual([r['archive_id'] for r in latest['records']], ['a34','a33','a32'])
        self.assertEqual(earliest['total_matches'], 35)

    def test_learning_earliest_and_casefold_filter_globally(self):
        page = self.query_learning(topic='GRADIENT', order='asc', limit=3)
        self.assertEqual([r['detail'] for r in page['records']], ['detail-0'])
        self.assertFalse(page['has_more'])

    def test_practice_topic_filter_is_applied_before_limit(self):
        page = self.query_practice(topic='gradient', limit=3)
        self.assertEqual([r['archive_id'] for r in page['records']], ['a00'])

    def test_attempts_are_separate_from_archive_latest_assessment(self):
        with self.practice._connect() as db:
            for i in range(4):
                db.execute('INSERT INTO practice_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    ('u','a00',f'attempt-{i}',f'answer-{i}',i+1,f'answer-{i}','assessed','feedback',
                     json.dumps({'score': 40+i}),f'2026-02-01T0{i}:00:00+00:00',f'2026-02-01T0{i}:10:00+00:00'))
        page = self.query_practice(record_type='attempts', topic='Gradient', filter_status='assessed', limit=3)
        self.assertEqual([r['assessment']['score'] for r in page['records']], [43,42,41])
        self.assertEqual({r['archive_id'] for r in page['records']}, {'a00'})
        self.assertEqual(page['query']['time_field'], 'submitted_at')

    def test_attempt_list_honors_existing_archive_id_argument(self):
        with self.practice._connect() as db:
            for i in range(2):
                db.execute('INSERT INTO practice_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    ('u',f'a{i:02d}',f'scoped-{i}',f'scoped-answer-{i}',1,'answer','assessed','feedback',
                     json.dumps({'score':50+i}),'2026-02-01T00:00:00+00:00','2026-02-01T00:00:00+00:00'))
        result = self.tools['practice_records'].invoke({'action':'list','record_type':'attempts','archive_id':'a00'})
        self.assertEqual([r['archive_id'] for r in result['records']], ['a00'])
        self.assertEqual(result['total_matches'], 1)

    def test_time_range_is_half_open_and_timezone_aware(self):
        page = self.query_practice(start_time='2026-01-01T08:00:00+08:00',
                                   end_time='2026-01-03T00:00:00+00:00', order='asc')
        self.assertEqual([r['archive_id'] for r in page['records']], ['a00','a01'])

    def test_pagination_has_more_count_and_stable_tie_order(self):
        with self.practice._connect() as db:
            db.execute("UPDATE practice_archives SET created_at='2026-01-01T00:00:00+00:00'")
        first = self.query_practice(order='asc', limit=20)
        second = self.query_practice(order='asc', limit=20, offset=first['next_offset'])
        self.assertTrue(first['has_more'])
        self.assertEqual(second['total_matches'], 35)
        self.assertFalse(second['has_more'])
        ids = [r['archive_id'] for r in first['records']+second['records']]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 35)

    def test_empty_page_does_not_claim_no_matching_records(self):
        page = self.query_learning(offset=100)
        self.assertEqual(page['records'], [])
        self.assertEqual(page['total_matches'], 35)
        self.assertFalse(page['has_more'])

    def test_literal_percent_underscore_and_sql_injection_text(self):
        self.learning.record('literal_%_topic', 'review')
        self.assertEqual(self.query_learning(topic='_%_')['total_matches'], 1)
        self.assertEqual(self.query_learning(topic="' OR 1=1 --")['total_matches'], 0)
        self.assertEqual(self.query_learning()['total_matches'], 36)

    def test_review_uses_latest_state_before_status_and_time_filters(self):
        self.learning.record('已解决', 'review')
        self.learning.record('已解决', 'understood')
        self.learning.record('仍待复习', 'review')
        result = self.tools['learning_records'].invoke({'action':'review', 'limit':100})
        self.assertEqual([r['topic'] for r in result['records']], ['仍待复习'])
        self.assertEqual(result['query']['latest_only'], True)

    def test_history_status_filter_can_include_older_states(self):
        self.learning.record('状态变化', 'review')
        self.learning.record('状态变化', 'understood')
        self.assertEqual(self.query_learning(topic='状态变化', filter_status='review')['total_matches'], 1)
        self.assertEqual(self.query_learning(topic='状态变化', filter_status='review', latest_only=True)['total_matches'], 0)

    def test_other_users_and_projects_are_excluded(self):
        other = LearningRepository(self.learning.database, 'other')
        other.record('他人独占主题', 'learning')
        self.assertEqual(self.query_learning(topic='他人独占主题')['total_matches'], 0)
        sibling = ProjectWorkspace(self.ws.base, 'u', 'other-project', 't2')
        sibling.learning.record('另一项目', 'learning')
        self.assertEqual(self.query_learning(topic='另一项目')['total_matches'], 0)

    def test_practice_attempt_join_is_scoped_to_current_user(self):
        other = PracticeRepository(self.practice.path, 'other')
        archive = other.start('other-thread', 'foreign', 'foreign question', 'foreign topic')
        other.begin_attempt(archive, 'foreign-answer', 'secret answer')
        self.assertEqual(self.query_practice(topic='foreign')['total_matches'], 0)
        self.assertEqual(self.query_practice(record_type='attempts', topic='foreign')['total_matches'], 0)

    def test_time_sort_compares_instants_not_iso_string_order(self):
        for topic, moment in [('Timezone','2026-01-01T02:00:00+08:00'), ('Timezone','2025-12-31T20:00:00+00:00')]:
            row = self.learning.record(topic, 'learning')
            with closing(self.learning._connect()) as db, db:
                db.execute('UPDATE learning_records SET created_at=? WHERE id=?', (moment,row.record_id))
        result = self.query_learning(topic='Timezone', order='asc')
        self.assertEqual(result['records'][0]['created_at'], '2026-01-01T02:00:00+08:00')

    def test_date_only_is_local_midnight_and_complete_time_requires_timezone(self):
        from record_queries import normalize_time
        expected = datetime(2026, 1, 1).astimezone().astimezone(timezone.utc)
        self.assertEqual(datetime.fromisoformat(normalize_time('2026-01-01')), expected)
        with self.assertRaises(ValueError):
            normalize_time('2026-01-01T00:00:00')

    def test_filter_status_is_independent_of_write_status_default(self):
        self.learning.record('已经理解', 'understood')
        result = self.tools['learning_records'].invoke({'action':'list','filter_status':'understood'})
        self.assertEqual([r['topic'] for r in result['records']], ['已经理解'])
        with self.assertRaises(ValueError):
            self.tools['learning_records'].invoke({'action':'review','filter_status':'understood'})

    def test_integer_limits_do_not_silently_accept_boolean_or_float(self):
        for args in [{'limit':True}, {'limit':1.2}, {'offset':True}, {'offset':10**30}]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.query_practice(**args)

    def test_invalid_queries_are_rejected_without_writes(self):
        for args in [{'limit':0}, {'limit':101}, {'offset':-1}, {'order':'desc; DROP TABLE x'},
                     {'start_time':'2026-01-05','end_time':'2026-01-01'},
                     {'start_time':'2026-01-01T10:00:00'}, {'filter_status':'invented'}]:
            with self.subTest(args=args):
                with self.assertRaises(ValueError):
                    self.query_learning(**args)
        self.assertEqual(len(self.learning.recent(100)), 35)

    def test_tool_exposes_query_parameters_and_preserves_legacy_defaults(self):
        result = self.tools['practice_records'].invoke({'action':'list','order':'asc','limit':3,'topic':'Gradient'})
        self.assertEqual([r['archive_id'] for r in result['records']], ['a00'])
        self.assertEqual(result['query']['record_type'], 'archives')
        legacy = self.tools['practice_records'].invoke({'action':'list'})
        self.assertEqual(legacy['count'], 20)
        self.assertTrue(legacy['has_more'])
        learning = self.tools['learning_records'].invoke({'action':'list'})
        self.assertEqual(learning['count'], 20)
        self.assertEqual(learning['total_matches'], 35)

    def test_both_executors_receive_same_extended_business_tools(self):
        from types import SimpleNamespace
        from agent_core.single import configure_single
        from agent_core.agents import make_runner
        from companion_harness.tools import build_extra_tools
        single, multi = SimpleNamespace(), SimpleNamespace()
        extras = build_extra_tools(self.ws)
        configure_single(self.ws, single, web=False, vision=False, semantic=False, extra_tools=extras)
        make_runner(None, self.ws, multi, web=False, vision=False, semantic=False, extra_tools=extras)
        single_tools = {t.name: t for group in single.business_groups.values() for t in group}
        multi_tools = {t.name: t for group in multi.tool_groups.values() for t in group}
        for name in ('learning_records','practice_records'):
            self.assertEqual(single_tools[name].get_input_schema().model_json_schema(),
                             multi_tools[name].get_input_schema().model_json_schema())
            result = single_tools[name].invoke({'action':'list','order':'asc','limit':3})
            self.assertEqual(result['count'], 3)
            self.assertEqual(result['total_matches'], 35)

    def test_queries_preserve_business_data(self):
        from companion_harness import store_backend
        from companion_harness.mysql_storage import export_rows
        def snapshot():
            return export_rows(self.practice.path) if store_backend.using_mysql() else self.practice.path.read_bytes()
        before = snapshot()
        self.query_learning(topic='Gradient')
        self.query_practice(order='asc')
        self.query_practice(record_type='attempts')
        self.assertEqual(snapshot(), before)


if __name__ == '__main__':
    unittest.main()
