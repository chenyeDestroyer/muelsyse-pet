"""评测位置的唯一来源：移动项目后仍生效，兼容已知历史位置。"""
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent
CASES_ROOT = PACKAGE_ROOT / 'cases'
REPORTS_ROOT = PACKAGE_ROOT / 'reports'
TESTS_ROOT = PACKAGE_ROOT / 'tests'


def resolve_path(value):
    """输入新或旧路径；返回现用绝对路径。只映射已知评测目录，不改动普通业务路径。"""
    path = Path(value).resolve()
    files = {
        PROJECT_ROOT / 'agent_eval_lab' / 'cases.jsonl': CASES_ROOT / 'legacy.jsonl',
        PROJECT_ROOT / 'evaluation' / 'retrieval_cases.json': CASES_ROOT / 'retrieval.json',
        PROJECT_ROOT / 'evaluation' / 'cases' / 'S4-learning-diagnosis.json': CASES_ROOT / 'S4-learning-diagnosis.json',
        PROJECT_ROOT / 'data' / 'retrieval_evaluation.json': REPORTS_ROOT / 'retrieval_evaluation.json',
    }
    if path in files:
        return files[path]
    directories = {
        PROJECT_ROOT / 'agent_eval_lab' / 'runs': REPORTS_ROOT,
        PROJECT_ROOT / 'data' / 'learning-eval': REPORTS_ROOT,
        PROJECT_ROOT.parent / 'muelsyse-pet-ablation-runs': REPORTS_ROOT,
        PROJECT_ROOT / 'evaluation' / 'demo_notes': CASES_ROOT / 'retrieval_notes',
    }
    for old, new in directories.items():
        if path.is_relative_to(old):
            return new / path.relative_to(old)
    return path
