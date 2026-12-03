import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from agent_core.project_skills import ProjectSkills
from agent_core.skill_registry import InvalidSkillError
from agent_core.skill_runtime import SkillRuntime


class ProjectSkillTests(unittest.TestCase):
    def test_legacy_project_reopen_idempotency_revision_and_isolation(self):
        with TemporaryDirectory() as tmp:
            ws = SimpleNamespace(root=Path(tmp))
            with closing(sqlite3.connect(ws.root/'skills.sqlite')) as db, db:
                db.execute('CREATE TABLE legacy(value TEXT)')
                db.execute("INSERT INTO legacy VALUES('preserve')")
            doc = '---\nname: red-label\ndescription: 标签\n---\n输出 R1'
            a = ProjectSkills(ws)
            first = a.save(doc,['research'])
            runtime = SkillRuntime(a)
            runtime.activate('red-label')
            b = ProjectSkills(ws)
            self.assertEqual(b.save(doc,['research']),first)
            new = b.save(doc.replace('R1','R2'), ['practice'], expected_hash=first['content_sha256'])
            self.assertEqual(new['version'],'2')
            self.assertIn('R1',runtime.read_resource('red-label','SKILL.md')['content'])
            with self.assertRaises(InvalidSkillError):
                a.save(doc+'wrong',['research'],expected_hash=first['content_sha256'])
            reopened = SkillRuntime(ProjectSkills(ws))
            reopened.restore_and_verify(runtime.snapshot())
            self.assertEqual(reopened.read_resource('red-label','SKILL.md'),runtime.read_resource('red-label','SKILL.md'))
            from companion_harness import store_backend
            with closing(store_backend.connect(ws.root/'skills.sqlite')) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM skill_versions').fetchone()[0],2)
            with closing(sqlite3.connect(ws.root/'skills.sqlite')) as db:
                self.assertEqual(db.execute('SELECT value FROM legacy').fetchone()[0],'preserve')
            other = ws.root/'other'
            other.mkdir()
            self.assertNotIn('red-label',ProjectSkills(SimpleNamespace(root=other)).custom)

    def test_registration_serializes_model_fields_and_refuses_conflicting_overwrite(self):
        import asyncio
        from agent_core.coordination import TaskManager, manager_tools
        with TemporaryDirectory() as tmp:
            ws = SimpleNamespace(root=Path(tmp))
            manager = TaskManager(ws.root/'request')
            manager.skill_runtime = SkillRuntime(ProjectSkills(ws))
            register = next(t for t in manager_tools(manager) if t.name=='register_skill')
            args = dict(name='redwood-label', description='红杉: 核查', instructions='# 提交步骤\n输出 RV-714', roles=['research'])
            receipt = asyncio.run(register.ainvoke(args))
            self.assertEqual(receipt['version'], '1')
            saved = ProjectSkills(ws).get('redwood-label')
            self.assertEqual((saved.description,saved.body), (args['description'],args['instructions']))
            self.assertEqual(asyncio.run(register.ainvoke(args))['version'],'1')
            with self.assertRaises(InvalidSkillError):
                asyncio.run(register.ainvoke({**args,'instructions':'换一个版本'}))

    def test_import_and_send_via_real_browser(self):
        from playwright.sync_api import sync_playwright, expect
        from learning_eval.tests.test_fastapi_web import FastAPIWebTests
        fixture = FastAPIWebTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.service.assets_dir = Path(__file__).resolve().parents[2]/'web'
        fixture.service.desktop_mode = True
        fixture.service.start()
        fixture.started = True
        doc = '---\nname: quiz-label\ndescription: 练习标签\nmetadata:\n  muelsyse.roles: practice\n---\n带上标记。'
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(extra_http_headers={'X-Pet-Desktop':fixture.service._cookie})
            page.goto(fixture.service.url)
            expect(page.locator(".session-row.active").first).to_be_visible(timeout=15000)
            page.locator('#manage-skills').click()
            page.locator('#skill-import').set_input_files({'name':'SKILL.md','mimeType':'text/markdown','buffer':doc.encode()})
            expect(page.locator('#skill-source')).to_have_value(doc)
            expect(page.locator('[name=skill-role][value=research]')).not_to_be_checked()
            page.locator('#skill-save').click()
            expect(page.locator('#skill-notice')).to_contain_text('v1')
            page.locator('#skill-source').fill(doc+'新增一行')
            page.locator('#skill-save').click()
            expect(page.locator('#skill-notice')).to_contain_text('v2')
            page.locator('#skill-close').click()
            page.locator('#attach-image').click()
            page.locator('#attach-skills').click()
            page.locator('#skill-list button').filter(has_text='quiz-label').click()
            page.locator('#skill-close').click()
            expect(page.locator('#skill-chips')).to_contain_text('quiz-label')
            page.locator('#message-input').fill('使用所选技能')
            page.locator('#send-button').click()
            expect(page.locator('#skill-chips')).to_be_empty()
            self.assertTrue(fixture.runtime.wait_idle(10))
            jobs = fixture.runtime.jobs
            with jobs.connect() as db:
                import json
                row = db.execute('SELECT extra FROM resume_jobs ORDER BY rowid DESC LIMIT 1').fetchone()
                pins = json.loads(row[0])['selected_skill_versions']
                self.assertEqual(list(pins),['quiz-label'])
                self.assertEqual(pins['quiz-label'],ProjectSkills(fixture.runtime.harness.workspace(fixture.session)).get('quiz-label').content_sha256)
            browser.close()

