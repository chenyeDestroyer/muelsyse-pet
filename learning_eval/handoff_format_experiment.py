"""等信息交接格式对照；仅在独立评测进程修改模型可见的交接表达。"""
import argparse
import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import json
from pathlib import Path
import random
import hashlib
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import resume_experiment as runner
from . import resume_controls as controls
from agent_core.context_assembly import ContextAssembler, input_digest
from agent_core.budget import estimate_input_tokens
from langchain_core.utils.function_calling import convert_to_openai_tool

ARM = ContextVar('handoff_format_arm', default='multi')


def prose(value):
    """不摘要、不省略；保留键名、标量类型、空值、顺序和逐字字符串。"""
    if isinstance(value, dict):
        return '这份记录没有字段。' if not value else '这份记录包含以下信息：' + ''.join(
            '关于“' + key + '”，' + prose(child) for key, child in value.items()) + '这份记录结束。'
    if isinstance(value, list):
        return '列表没有项目。' if not value else f'列表共有{len(value)}项。' + ''.join(
            f'第{i}项：' + prose(child) for i, child in enumerate(value, 1)) + '列表结束。'
    if isinstance(value, str):
        return '文本原文为：' + json.dumps(value, ensure_ascii=False) + '。'
    if value is None:
        return '没有提供值（null）。'
    if isinstance(value, bool):
        return '布尔值为' + ('true。' if value else 'false。')
    return '数值为' + json.dumps(value) + '。'


def embedded_json(text):
    decoder = json.JSONDecoder()
    pieces, cursor, count = [], 0, 0
    while cursor < len(text):
        positions = [p for p in (text.find('{', cursor), text.find('[', cursor)) if p >= 0]
        if not positions:
            pieces.append(text[cursor:]); break
        start = min(positions)
        pieces.append(text[cursor:start])
        try:
            value, length = decoder.raw_decode(text[start:])
        except ValueError:
            pieces.append(text[start]); cursor = start + 1; continue
        pieces.append(prose(value)); count += 1; cursor = start + length
    return ''.join(pieces), count


ORIGINAL_ASSEMBLE = ContextAssembler.assemble


def assemble(self, messages, **kwargs):
    actual, manifest = ORIGINAL_ASSEMBLE(self, messages, **kwargs)
    if kwargs['actor'] in ('single', 'supervisor'):
        return actual, manifest
    actual = deepcopy(actual)
    targets = []
    for message in actual:
        kind = message.additional_kwargs.get('context_origin', {}).get('kind')
        if kind not in ('delegated_task', 'assembled_background'):
            continue
        header, separator, body = message.content.partition('\n')
        if not separator:
            continue
        packet = json.loads(body)
        changed = 0
        if kind == 'delegated_task' and packet.get('handoff_reference_only'):
            original = packet['handoff_reference_only']
            converted, changed = embedded_json(original)
            targets.append({'channel': kind, 'original': original, 'prose': converted, 'parts': changed})
            if ARM.get() == 'prose': packet['handoff_reference_only'] = converted
        elif kind == 'assembled_background':
            for source in packet:
                if not isinstance(source, dict): continue
                producer = source.get('producer_task')
                if source.get('kind') == 'task_handoff' or (producer and producer != kwargs.get('task_id')):
                    original = source['content']
                    if isinstance(original, str):
                        converted, number = embedded_json(original)
                    else:
                        converted, number = prose(original), 1
                    targets.append({'channel': source['kind'], 'original': original, 'prose': converted, 'parts': number})
                    changed += number
                    if ARM.get() == 'prose': source['content'] = converted
        if changed and ARM.get() == 'prose':
            message.content = header + '\n' + json.dumps(packet, ensure_ascii=False)
    schemas = [convert_to_openai_tool(t) for t in kwargs.get('tools', ())]
    cost = estimate_input_tokens(([kwargs['system']] if kwargs.get('system') else []) + actual, {'tools': schemas})
    manifest['format_ablation'] = {'arm': ARM.get(), 'targets': targets, 'parts': sum(t['parts'] for t in targets),
        'actual_estimated_input_tokens': cost, 'actual_input_digest': input_digest(actual),
        'selection': '原始内容先选择，再等信息转换；不改变调度状态'}
    return actual, manifest


ORIGINAL_SCOPE = controls.variant_scope
ORIGINAL_SUMMARY = runner.write_summary


def summary(root, rows, metadata):
    metadata['controls'] = {'single': '正式单Agent', 'multi': '正式多Agent结构化交接',
        'prose': '仅下游可见的跨任务成果以确定性句子表达；调度依赖、状态和权限不变'}
    metadata['limitations'].extend(x for x in [
        '开发集试跑，每案例有限重复；不能作统计显著性结论',
        '自然语言采用保留字段名的模板，不代表所有自由文本交接',
        '全流程独立运行，上游轨迹可能不同；不是固定上游快照的严格配对因果实验',
        '单Agent不是交接格式消融组；只与完整多Agent作架构比较'] if x not in metadata['limitations'])
    for row in rows:
        path = Path(root) / row['path'] / 'model-inputs.json'
        captures = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []
        audits = [c['manifest'].get('format_ablation', {}) for c in captures]
        row['format_exposure_calls'] = sum(a.get('parts', 0) > 0 for a in audits)
        row['format_exposure_parts'] = sum(a.get('parts', 0) for a in audits)
    ORIGINAL_SUMMARY(root, rows, metadata)


@contextmanager
def scope(variant, captures):
    token = ARM.set(variant)
    try:
        with ORIGINAL_SCOPE('multi' if variant == 'prose' else variant, captures):
            yield
    finally:
        ARM.reset(token)


def schedule(repetitions=1, seed=41):
    rng = random.Random(seed)
    rows = []
    for identifier in runner.IDS:
        for repetition in range(1, repetitions + 1):
            variants = ['single', 'multi', 'prose']; rng.shuffle(variants)
            rows.extend({'family': 'format_pilot', 'case_id': identifier, 'repetition': repetition,
                         'variant': variant} for variant in variants)
    return rows


def frozen_run(root, repetitions, live):
    args = ['--root',str(root.resolve()),'--repetitions',str(repetitions)]
    if live:
        args.append('--live')
    return run_frozen_module(root, 'learning_eval.handoff_format_experiment', args)


def run_frozen_module(root, module, arguments):
    """从只含评测依赖的副本执行；工作区改动不会混入运行到一半的批次。"""
    from .paths import REPORTS_ROOT
    reports = REPORTS_ROOT.resolve()
    reports.mkdir(parents=True, exist_ok=True)
    root = root.resolve()
    if root.exists():
        raise FileExistsError(root)
    # 只复制 source_hashes 列入的源码、案例、配置模板及技能，模型配置由项目原入口加载。
    with TemporaryDirectory(prefix='frozen-format-', dir=reports) as folder:
        frozen = Path(folder).resolve()
        if frozen.parent != reports:
            raise ValueError('冻结目录超出评测报告根目录')
        fingerprints = runner.source_hashes()
        for name, expected in fingerprints.items():
            source = runner.SOURCE_ROOT / name
            destination = frozen / name
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != expected:
                raise ValueError('冻结过程中源码发生变化，请重试：' + name)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        if runner.source_hashes() != fingerprints:
            raise ValueError('冻结过程中案例或源码清单发生变化，请重试')
        worker = ("import importlib,sys; from pathlib import Path; "
                  "sys.path.insert(0,sys.argv.pop(1)); import settings_store; "
                  "settings_store.PROJECT_DIR=Path(sys.argv.pop(1)); "
                  "importlib.import_module(sys.argv.pop(1)).main(frozen=True)")
        args = [sys.executable, '-B','-X','utf8','-u','-c',worker,str(frozen),
                str(runner.SOURCE_ROOT),module,*arguments]
        import os
        env = dict(os.environ)
        env.setdefault('PET_MYSQL_DATABASE', 'muelsyse')
        env.setdefault('PET_MYSQL_PASSWORD_FILE', str(runner.SOURCE_ROOT/'.secrets/mysql/muelsyse'))
        subprocess.run(args, check=True, cwd=runner.SOURCE_ROOT, env=env)


def main(*, frozen=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--repetitions', type=int, choices=range(1,6), default=1)
    args = parser.parse_args()
    if not frozen:
        frozen_run(args.root,args.repetitions,args.live)
        return
    with patch.object(runner, 'schedule', schedule), patch.object(runner, 'variant_scope', scope), \
            patch.object(ContextAssembler, 'assemble', assemble), patch.object(runner, 'write_summary', summary):
        asyncio.run(runner.run_batch(args.root, live=args.live, repetitions=args.repetitions,
                                    model_source='configured_fallback'))


if __name__ == '__main__':
    main()
