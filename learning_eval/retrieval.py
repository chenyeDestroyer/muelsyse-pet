"""20 题检索评估。semantic/both 会调用配置的 embedding 接口。"""

import argparse
import json
from pathlib import Path

from note_retrieval import get_retriever
from notes_repository import NotesRepository
from .paths import CASES_ROOT, REPORTS_ROOT, resolve_path


def evaluate(retriever, cases):
    rows = []
    for case in cases:
        ids = [hit.note.note_id for hit in retriever.search(case['query'], limit=3)]
        rank = ids.index(case['expected']) + 1 if case['expected'] in ids else 0
        rows.append({**case, 'retrieved': ids, 'rank': rank})
    total = len(rows)
    return {'count':total, 'hit_at_3':sum(bool(r['rank']) for r in rows)/total,
            'mrr_at_3':sum(1/r['rank'] if r['rank'] else 0 for r in rows)/total, 'details':rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['keyword','semantic','both'], default='keyword')
    parser.add_argument('--notes', type=Path, default=CASES_ROOT/'retrieval_notes')
    parser.add_argument('--cases', type=Path, default=CASES_ROOT/'retrieval.json')
    args = parser.parse_args()
    cases = json.loads(resolve_path(args.cases).read_text(encoding='utf-8'))
    if not cases:
        parser.error('评估题不能为空')
    repository = NotesRepository(resolve_path(args.notes))
    modes = ['keyword','semantic'] if args.mode=='both' else [args.mode]
    report = {}
    for mode in modes:
        report[mode] = evaluate(get_retriever(repository,mode=mode), cases)
        print(f"{mode}: Hit@3={report[mode]['hit_at_3']:.1%}, MRR@3={report[mode]['mrr_at_3']:.3f}")
    output = REPORTS_ROOT/'retrieval_evaluation.json'
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('逐题结果已写入',output)


if __name__=='__main__':
    main()
