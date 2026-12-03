"""网页日志分类的实际JavaScript验证；Node本地执行，无浏览器服务。"""
import json
from pathlib import Path
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[2]

class TraceTests(unittest.TestCase):
    def translate(self, records):
        script="global.window={};"+(ROOT/'web/trace-view.js').read_text(encoding='utf-8')
        script+="\nprocess.stdout.write(JSON.stringify(window.TraceView.translate("+json.dumps(records)+")));"
        result=subprocess.run(['node','-e',script],capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode,0,result.stderr)
        return json.loads(result.stdout)

    def test_expected_negative_is_warning_then_round_can_complete(self):
        rows=self.translate([{'event':'tool_finished','tool':'read_note','status':'error',
            'operation_outcome':{'outcome':'invalid_reference'}},
            {'event':'request_finished','status':'completed'}])
        self.assertEqual(rows[0]['tone'],'warning')
        self.assertIn('引用无效',rows[0]['text'])
        self.assertIn('处理完成',rows[1]['text'])

    def test_invalid_save_receipt_never_looks_saved(self):
        rows=self.translate([{'event':'tool_finished','tool':'write_note','status':'success',
            'result_preview':'{"saved":true}', 'operation_outcome':{'outcome':'unknown_write'}}])
        self.assertEqual(rows[0]['tone'],'error')
        self.assertIn('尚未确认',rows[0]['text'])
        self.assertNotIn('笔记已保存',rows[0]['text'])

    def test_menu_names_render_without_raw_tool_object(self):
        rows=self.translate([{'event':'task_tool_scope','agent':'research','tools':[{'name':'read_note'}]}])
        self.assertIn('读取笔记',rows[0]['text'])
        self.assertNotIn('[object Object]',rows[0]['text'])

if __name__=='__main__':unittest.main()
