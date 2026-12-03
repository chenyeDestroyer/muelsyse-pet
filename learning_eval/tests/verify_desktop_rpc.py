"""一次执行桌面 RPC 验收并留存报告；全部使用临时资料和固定回包。"""
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest


def main():
    root=Path(__file__).resolve().parents[2]
    reports=root/'learning_eval'/'reports';reports.mkdir(exist_ok=True)
    modules = ['test_rpc_transport', 'test_rpc_browser', 'test_fastapi_web', 'test_fastapi_entrypoint']
    names = ['learning_eval.tests.' + name for name in modules]
    started=time.monotonic()
    with (reports/'desktop_rpc_tests.log').open('w',encoding='utf-8') as output:
        suite=unittest.defaultTestLoader.loadTestsFromNames(names)
        result=unittest.TextTestRunner(stream=output,verbosity=2).run(suite)
    # Qt owns a native event loop: run it in its own process after Chromium exits.
    native=subprocess.run([sys.executable,'-B','-X','utf8','-m','unittest',
                           'learning_eval.tests.test_rpc_native','-v'],cwd=root,
                          capture_output=True,text=True,encoding='utf-8',timeout=60)
    (reports/'desktop_rpc_native.log').write_text(native.stdout+native.stderr,encoding='utf-8')
    report={'passed':result.wasSuccessful() and native.returncode==0,'elapsed':round(time.monotonic()-started,3),
            'scope':'真实回环 WebSocket、Chromium、Qt；临时 SQLite 与固定模型回包',
            'real_model_calls':0,'tests_run':result.testsRun+1,'skipped':len(result.skipped),
            'failures':[{'test':str(test),'detail':detail} for test,detail in result.failures+result.errors],
            'native_exit_code':native.returncode,'native_output':native.stdout+native.stderr,
            'evidence':['desktop_rpc_tests.log','desktop_rpc_native.log','desktop_rpc_native.png','desktop_rpc_browser.png']}
    (reports/'desktop_rpc_acceptance.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k not in ('failures','native_output')},ensure_ascii=False,indent=2))
    if not report['passed']:
        print(json.dumps(report['failures'],ensure_ascii=False));print(report['native_output'])
    return 0 if report['passed'] else 1


if __name__=='__main__':raise SystemExit(main())
