"""Run the migration acceptance suite and save reproducible, model-free evidence."""
from contextlib import redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
from io import StringIO
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
REPORTS = ROOT / 'learning_eval' / 'reports'
TESTS = [
    'learning_eval.tests.' + name for name in (
        'test_fastapi_web', 'test_fastapi_docs', 'test_fastapi_media', 'test_fastapi_entrypoint',
        'test_fastapi_lifecycle', 'test_fastapi_aux', 'test_fastapi_body',
        'test_fastapi_docs_browser', 'test_run_control', 'test_delivery',
        'browser_delivery', 'test_trace_translation', 'test_run_control_browser')
]


def main():
    REPORTS.mkdir(exist_ok=True)
    log = StringIO()
    with redirect_stdout(log), redirect_stderr(log):
        suite = unittest.defaultTestLoader.loadTestsFromNames(TESTS)
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    sources = [ROOT/'web_server.py', ROOT/'web_main.py', ROOT/'requirements.txt',
        *sorted((ROOT/'web_api').glob('*.py')), *sorted((ROOT/'web/vendor/swagger-ui').glob('*'))]
    hashes = {str(path.relative_to(ROOT)).replace('\\','/'):
        hashlib.sha256(path.read_bytes()).hexdigest() for path in sources if path.is_file()}
    report = {
        'generated_at':datetime.now(timezone.utc).isoformat(),
        'mode':'real local FastAPI/Uvicorn/SQLite/Chromium; scripted runners and models; no live inference',
        'tests_run':result.testsRun, 'successful':result.wasSuccessful(),
        'failures':[{'test':str(test),'trace':trace} for test,trace in result.failures],
        'errors':[{'test':str(test),'trace':trace} for test,trace in result.errors],
        'skipped':[{'test':str(test),'reason':reason} for test,reason in result.skipped],
        'versions':{name:version(name) for name in ('fastapi','uvicorn','starlette','httpx','pydantic')},
        'source_sha256':hashes, 'test_targets':TESTS,
        'limits':['No real model quality or cost benchmark', 'Desktop Qt interaction is not automated here'],
    }
    (REPORTS/'fastapi_acceptance.log').write_text(log.getvalue(),encoding='utf-8')
    target = REPORTS/'fastapi_acceptance.json'
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'tests_run':result.testsRun,'successful':result.wasSuccessful(),
        'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),
        'report':str(target)},ensure_ascii=False))
    if not result.wasSuccessful():
        print(log.getvalue()[-18000:])
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())
