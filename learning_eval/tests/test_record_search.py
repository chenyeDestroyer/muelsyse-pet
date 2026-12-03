"""候选定位与原表事实分开；真实隔离SQLite，向量替身仅验证算法/故障分支。"""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from companion_harness.workspace import ProjectWorkspace
from agent_core.tools import build_tools
from agent_core.tool_catalog import CURRENT_ACTOR, union_tools
from learning_repository import LearningRepository


class SemanticFixture:
    """人为向量，不是模型效果证明。"""
    def __init__(self):
        self.document_batches = []
        self.queries = []

    def embed_documents(self, texts):
        self.document_batches.append(list(texts))
        return [self.vector(t) for t in texts]

    def embed_query(self, text):
        self.queries.append(text)
        return self.vector(text)

    @staticmethod
    def vector(text):
        if any(x in text for x in ('for语句', '反复执行', '循环')):
            return [1., 0., 0.]
        if '函数' in text:
            return [0., 1., 0.]
        return [0., 0., 1.]


class RecordSearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/'reports')
        self.addCleanup(self.tmp.cleanup)
        self.ws = ProjectWorkspace(Path(self.tmp.name), 'u', 'p', 't')
        self.old = self.ws.learning.record('迭代控制', 'review', 'for语句与while语句；核对标记：青鹭。')
        for i in range(34):
            self.ws.learning.record(f'无关主题{i}', 'learning', '普通信息')
        self.archive = self.ws.practice.start('t', 'first', 'for语句求和，处理终点边界', '循环')
        self.other_archive = self.ws.practice.start('t2', 'second', '函数求和，检查递归终点', '函数')
        with self.ws.practice._connect() as db:
            for i, score in enumerate((41, 58, 69, 83, 97), 1):
                when = f'2026-01-0{i}T00:00:00+00:00'
                db.execute('INSERT INTO practice_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    ('u', self.archive, f'at-{i}', f'source-{i}', i, f'作答{i}', 'assessed',
                     '缺少终点处理' if i == 1 else '已补全', json.dumps({'score':score}), when, when))
        self.groups = build_tools(self.ws)
        self.tools = {t.name:t for t in union_tools(self.groups)}

    def service(self):
        self.assertIsNotNone(importlib.util.find_spec('record_search'), '缺少业务候选定位服务')
        from record_search import RecordSearch
        return RecordSearch(self.ws.learning.database, 'u')

    def invoke(self, name, args, actor='learning'):
        self.assertIn(name, self.tools, '尚未给子Agent装配候选工具')
        token = CURRENT_ACTOR.set(actor)
        try:
            return self.tools[name].invoke(args)
        finally:
            CURRENT_ACTOR.reset(token)

    def test_tool_only_assigned_to_corresponding_children(self):
        self.assertIn('record_search', {t.name for t in self.groups['learning']})
        self.assertIn('record_search', {t.name for t in self.groups['practice']})
        self.assertNotIn('record_search', {t.name for t in self.groups['research']})

    def test_fuzzy_semantic_search_finds_record_older_than_twenty(self):
        result = self.service().search('反复执行代码', 'learning_record', embeddings=SemanticFixture(), signature='fake-v1')
        self.assertEqual(result['candidates'][0]['resource_id'], str(self.old.record_id))
        self.assertEqual(result['candidates'][0]['resource_type'], 'learning_record')
        self.assertTrue(result['candidate_only'])
        self.assertFalse(result['semantic_complete'])  # 每次最多补32片，仍有待补片段。

    def test_learning_reads_real_id_not_semantic_excerpt(self):
        schema = self.tools['learning_records'].get_input_schema().model_json_schema()
        self.assertIn('read', schema['properties']['action']['enum'], '学习记录尚不支持按编号回读')
        result = self.invoke('learning_records', {'action':'read', 'record_id':self.old.record_id})
        self.assertEqual(result['records'][0]['detail'], self.old.detail)
        self.assertEqual(result['records'][0]['record_id'], self.old.record_id)

    def test_exact_topic_scope_is_not_substring_and_preserves_global_sort(self):
        self.ws.learning.record('循环', 'review', 'old')
        self.ws.learning.record('嵌套循环', 'review', 'different')
        self.ws.learning.record('循环', 'understood', 'latest')
        result = self.ws.learning.query(topics_exact=['循环'], order='desc', limit=1)
        self.assertEqual(result['total_matches'], 2)
        self.assertEqual(result['records'][0]['detail'], 'latest')
        result = self.ws.practice.query(record_type='attempts', topics_exact=['循环'], limit=3)
        self.assertEqual([r['assessment']['score'] for r in result['records']], [97,83,69])

    def test_exact_attempt_read_returns_that_submission(self):
        result = self.invoke('practice_records', {'action':'read','record_type':'attempts','attempt_id':'at-1'}, 'practice')
        self.assertEqual(result['records'][0]['assessment']['score'], 41)

    def test_roles_cannot_expand_record_type_with_tool_parameter(self):
        for actor, kind in [('learning','practice_archive'),('practice','learning_record'),('research','learning_record'),('supervisor','learning_record')]:
            with self.subTest(actor=actor), self.assertRaises(ValueError):
                self.invoke('record_search', {'query':'循环', 'resource_type':kind}, actor)

    def test_wrong_role_feedback_names_correct_owner_without_source_access(self):
        from companion_harness.document_errors import tool_error
        try:
            self.invoke('record_search', {'query':'循环','resource_type':'practice_archive'}, 'learning')
        except ValueError as error:
            feedback = tool_error(error)
        self.assertEqual(feedback.get('error',{}).get('required_owner'),'practice')
        self.assertEqual(feedback['error']['code'],'record_role_mismatch')

    def test_lexical_fallback_searches_detail_and_question(self):
        result = self.service().search('青鹭', 'learning_record')
        self.assertEqual(result['candidates'][0]['resource_id'], str(self.old.record_id))
        self.assertEqual(result['mode'], 'lexical')
        self.assertFalse(result['semantic_available'])
        result = self.service().search('终点边界', 'practice_archive')
        self.assertEqual(result['candidates'][0]['resource_id'], self.archive)

    def test_matching_span_reaches_role_and_recalled_snapshot_with_source_boundaries(self):
        service=self.service()
        for prefix, marker, partial in ((500,'ZENITH_QV77',False),(1050,'GARNET_QV79',True)):
            with self.subTest(partial=partial):
                detail='光谱'*prefix+' '+marker+' 位于视野左侧。'
                record=self.ws.learning.record('恒星观测','review',detail)
                result=self.invoke('record_search',{'query':marker,'resource_type':'learning_record'})
                hit=result['candidates'][0]
                self.assertEqual(hit['resource_id'],str(record.record_id))
                self.assertTrue(result['candidate_only'])
                with service.connect() as db:
                    matched=db.execute('SELECT text FROM record_search_chunks WHERE user_id=? AND resource_type=? '
                        'AND resource_id=? AND part=?',('u','learning_record',hit['resource_id'],hit['matched_part'])).fetchone()[0]
                self.assertGreater(matched.index(marker),450)
                self.assertEqual(hit['excerpt'],matched)
                self.assertIs(hit['excerpt_truncated'],partial)
                recalled=self.invoke('record_search',{'action':'recall','resource_type':'learning_record'})
                self.assertEqual(recalled['snapshots'][0]['candidates'][0],hit)
                self.assertEqual(service.read('learning_record',hit['resource_id'],hit['source_version'])['detail'],detail)

    def test_attempt_feedback_is_searchable_and_keeps_typed_id(self):
        result = self.service().search('缺少终点处理', 'practice_attempt')
        self.assertEqual(result['candidates'][0]['resource_id'], 'at-1')
        self.assertEqual(result['candidates'][0]['archive_id'], self.archive)

    def test_changed_and_deleted_sources_do_not_leave_old_candidates(self):
        service = self.service()
        first = service.search('青鹭', 'learning_record')['candidates'][0]
        with closing(self.ws.learning._connect()) as db, db:
            db.execute('UPDATE learning_records SET detail=? WHERE id=?', ('新标记：丹顶鹤', self.old.record_id))
        with self.assertRaises(ValueError):
            service.read('learning_record', first['resource_id'], first['source_version'])
        self.assertFalse(service.search('青鹭', 'learning_record')['candidates'])
        with closing(self.ws.learning._connect()) as db, db:
            db.execute('DELETE FROM learning_records WHERE id=?', (self.old.record_id,))
        self.assertFalse(service.search('丹顶鹤', 'learning_record')['candidates'])
        with self.assertRaises(ValueError):
            service.read('learning_record', str(self.old.record_id))

    def test_semantic_cache_survives_service_reopen_and_model_change_invalidates(self):
        backend = SemanticFixture()
        self.service().search('循环', 'practice_archive', embeddings=backend, signature='one')
        self.assertEqual(len(backend.document_batches), 1)
        self.service().search('循环', 'practice_archive', embeddings=backend, signature='one')
        self.assertEqual(len(backend.document_batches), 1)
        self.service().search('循环', 'practice_archive', embeddings=backend, signature='two')
        self.assertEqual(len(backend.document_batches), 2)

    def test_parallel_searches_do_not_reembed_same_source_batch(self):
        class Slow(SemanticFixture):
            def embed_documents(self,texts):
                time.sleep(.15)
                return super().embed_documents(texts)
        backend = Slow()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda q:self.service().search(q,'practice_archive',embeddings=backend,signature='parallel'),
                                    ['循环','for语句']))
        self.assertEqual(sum(map(len,backend.document_batches)),2,'并发查询不应重复支付同一源文本的向量费用')
        self.assertTrue(all(r['candidates'] for r in results))

    def test_vector_failure_is_explicit_and_lexical_result_survives(self):
        class Broken(SemanticFixture):
            def embed_documents(self, texts):
                raise TimeoutError('provider unavailable')
        result = self.service().search('青鹭', 'learning_record', embeddings=Broken(), signature='broken')
        self.assertEqual(len(result['candidates']), 1)
        self.assertTrue(result['warning'])
        self.assertFalse(result['semantic_complete'])
        self.assertFalse(result['semantic_available'], '配置了服务不等于本次语义搜索成功可用')

    def test_nonfinite_and_zero_query_vectors_are_rejected(self):
        for vector in ([float('nan'),0.,1.], [0.,0.,0.], [1.], [float('inf'),0.,1.]):
            class Invalid(SemanticFixture):
                def embed_query(self, text):
                    return vector
            result = self.service().search('青鹭', 'practice_archive', embeddings=Invalid(), signature='invalid')
            self.assertEqual(result['mode'], 'lexical')
            self.assertTrue(result['warning'])

    def test_candidates_persist_but_do_not_leak_between_users_or_threads(self):
        result = self.service().search('青鹭', 'learning_record', thread_id='t', original_text='之前那个学习点')
        recalled = self.service().recent('t')
        self.assertEqual(recalled[0]['search_id'], result['search_id'])
        self.assertEqual(recalled[0]['original_text'], '之前那个学习点')
        self.assertFalse(self.service().recent('other-thread'))
        from record_search import RecordSearch
        self.assertFalse(RecordSearch(self.ws.learning.database, 'other-user').recent('t'))

    def test_other_user_and_project_content_never_enters_candidates(self):
        LearningRepository(self.ws.learning.database, 'other-user').record('绝密主题', 'learning', '绝密详情')
        other = ProjectWorkspace(self.ws.base, 'u', 'other-project', 't')
        other.learning.record('绝密主题', 'learning', '绝密详情')
        self.assertFalse(self.service().search('绝密', 'learning_record')['candidates'])

    def test_invalid_query_inputs_are_rejected(self):
        service = self.service()
        for query,kind,limit in [('', 'learning_record',5), ('x','invented',5), ('x','learning_record',True), ('x','learning_record',0), ('x','learning_record',11)]:
            with self.subTest(kind=kind,limit=limit), self.assertRaises(ValueError):
                service.search(query,kind,limit=limit)

    def test_search_does_not_mutate_business_tables(self):
        def state():
            with self.ws.practice._connect() as db:
                return {t:[dict(r) for r in db.execute(f'SELECT * FROM {t} ORDER BY rowid')]
                        for t in ('learning_records','practice_archives','practice_attempts')}
        before = state()
        self.service().search('循环', 'practice_archive', embeddings=SemanticFixture(), signature='fake')
        self.assertEqual(state(), before)

    def test_candidate_observation_does_not_claim_precise_records_queried(self):
        from agent_core.evidence import query_observation
        payload = self.invoke('record_search', {'query':'青鹭','resource_type':'learning_record'})
        observation = query_observation('record_search', {'resource_type':'learning_record'}, payload)
        self.assertIsNotNone(observation)
        self.assertEqual(observation['source'], 'record_candidates')
        self.assertTrue(observation['candidate_only'])

    def test_original_tool_reads_validate_candidate_versions(self):
        for kind,actor in [('learning_record','learning'),('practice_archive','practice'),('practice_attempt','practice')]:
            query = '青鹭' if actor=='learning' else '终点'
            candidate = self.service().search(query,kind)['candidates'][0]
            if actor=='learning':
                args = {'action':'read','record_id':int(candidate['resource_id'])}
                tool = 'learning_records'
            else:
                args = {'action':'read','archive_id':candidate['archive_id']}
                if kind=='practice_attempt':
                    args.update(record_type='attempts',attempt_id=candidate['resource_id'])
                tool = 'practice_records'
            args['expected_source_version'] = candidate['source_version']
            result = self.invoke(tool,args,actor)
            self.assertEqual(result['count'],1)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.invoke(tool,{**args,'expected_source_version':'stale'},actor)

    def test_both_execution_modes_share_search_tool(self):
        from types import SimpleNamespace
        from agent_core.single import configure_single
        from agent_core.agents import make_runner
        single,multi = SimpleNamespace(),SimpleNamespace()
        configure_single(self.ws,single)
        make_runner(None,self.ws,multi)
        a = {t.name:t for t in single.business_tools}['record_search']
        b = {t.name:t for t in union_tools(multi.tool_groups)}['record_search']
        self.assertEqual(a.get_input_schema().model_json_schema(),b.get_input_schema().model_json_schema())
        result = self.invoke('record_search',{'query':'青鹭','resource_type':'learning_record'},'single')
        self.assertEqual(result['count'],1)

    def test_prior_candidates_become_scoped_reference_context_after_reopen(self):
        from types import SimpleNamespace
        from agent_core.context_assembly import RequestContext
        self.service().search('青鹭','learning_record',thread_id='t',original_text='之前那个学习点')
        context = RequestContext(self.ws,'第二个',{'record_search_context':self.service().recent('t')},SimpleNamespace())
        sources = [s for s in context.assembler.sources if s.kind=='record_search_context']
        self.assertEqual(len(sources),1)
        self.assertEqual(sources[0].representation,'prior_candidates_not_selection')
        self.assertNotIn('practice',sources[0].roles)

    def test_interrupted_process_keeps_committed_vector_batches(self):
        # 真实子进程在第二批网络替身中阻塞，强制结束后检查第一批已提交缓存。
        service = self.service()
        marker = Path(self.tmp.name)/'second-batch-started'
        script = '''import sys,time
from pathlib import Path
from record_search import RecordSearch
class Backend:
    calls=0
    def embed_documents(self,texts):
        self.calls+=1
        if self.calls==2:
            Path(sys.argv[2]).write_text('ready')
            time.sleep(60)
        return [[1.,0.,0.] for _ in texts]
    def embed_query(self,text):return [1.,0.,0.]
RecordSearch(Path(sys.argv[1]),'u').search('loop','learning_record',embeddings=Backend(),signature='resume')
'''
        process = subprocess.Popen([sys.executable,'-c',script,str(self.ws.learning.database),str(marker)],
                                   stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                                   creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            deadline = time.monotonic()+20
            while not marker.exists() and process.poll() is None and time.monotonic()<deadline:
                time.sleep(.05)
            self.assertTrue(marker.exists(),'子进程没有进入第二批；'+(process.stderr.read().decode() if process.poll() is not None else 'timeout'))
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
            process.stderr.close()
        with service.connect() as db:
            stored = db.execute("SELECT count(*) FROM record_search_chunks WHERE signature='resume' AND vector IS NOT NULL").fetchone()[0]
        self.assertEqual(stored,16)
        backend = SemanticFixture()
        result = self.service().search('反复执行','learning_record',embeddings=backend,signature='resume')
        self.assertEqual(sum(map(len,backend.document_batches)),19)
        self.assertTrue(result['semantic_complete'])


class EmbeddingAccountingTests(unittest.TestCase):
    def test_generic_embedding_calls_and_failures_record_unknown_usage(self):
        from agent_core.usage import CURRENT_USAGE, UsageLedger
        from record_embeddings import embed
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        try:
            embed(SemanticFixture(),['循环'])
            class Broken(SemanticFixture):
                def embed_query(self,text):raise TimeoutError('no provider')
            with self.assertRaises(TimeoutError):
                embed(Broken(),['循环'],query=True)
        finally:
            CURRENT_USAGE.reset(token)
        summary = ledger.snapshot()
        self.assertEqual(summary['calls'],2)
        self.assertEqual(summary['missing_calls'],2)
        self.assertEqual([r['status'] for r in summary['details']],['completed','failed'])
        self.assertTrue(all(r['label']=='record_embedding' for r in summary['details']))

    def test_openai_compatible_provider_usage_is_preserved(self):
        from agent_core.usage import CURRENT_USAGE, UsageLedger
        from langchain_openai import OpenAIEmbeddings
        from record_embeddings import embed
        class Client:
            def create(self,**args):
                return {'data':[{'index':i,'embedding':[1.,0.]} for i in reversed(range(len(args['input'])))],
                        'usage':{'prompt_tokens':17,'total_tokens':17}}
        backend = OpenAIEmbeddings.model_construct(client=Client(),model='test-model',model_kwargs={},
                                                   check_embedding_ctx_length=False,dimensions=None)
        ledger = UsageLedger()
        token = CURRENT_USAGE.set(ledger)
        try:
            self.assertEqual(len(embed(backend,['a','b'])),2)
        finally:
            CURRENT_USAGE.reset(token)
        summary = ledger.snapshot()
        self.assertEqual(summary['total_tokens'],17)
        self.assertTrue(summary['complete'])


if __name__ == '__main__':
    unittest.main()
