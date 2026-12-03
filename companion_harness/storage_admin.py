"""维护入口：只读盘点 → 带备份迁移 → 选择性恢复；不会请求模型。"""
import argparse
import json
import os
from pathlib import Path

from .jobs import JobConflict
from .project_storage import SessionPaths,harness_directory
from .storage_inventory import inspect_storage
from .storage_migration import apply_plan,atomic_json,restore


def main(argv=None):
    project=Path(__file__).resolve().parents[1]
    from dotenv import load_dotenv
    load_dotenv(project/'.env',override=False)
    parser=argparse.ArgumentParser(description=__doc__)
    commands=parser.add_subparsers(dest='command',required=True)
    inspect=commands.add_parser('inspect',help='只读检查业务数据，写出不含聊天正文的迁移计划')
    inspect.add_argument('--sessions-db',type=Path,default=SessionPaths.configured(project).sessions)
    inspect.add_argument('--harness-root',type=Path,default=harness_directory(project))
    inspect.add_argument('--user-id',default=os.getenv('PET_USER_ID','local-user'))
    inspect.add_argument('--output',type=Path,required=True,help='新计划文件；已有文件不会覆盖')
    migrate=commands.add_parser('migrate',help='按计划备份、迁移、核验；同一输出目录可中断续跑')
    migrate.add_argument('--plan',type=Path,required=True)
    migrate.add_argument('--output',type=Path,required=True,help='新的业务备份目录，不要放入评测报告目录')
    recovery=commands.add_parser('restore',help='核对冲突后选择性恢复，不整库覆盖后来的数据')
    recovery.add_argument('--manifest',type=Path,required=True)
    args=parser.parse_args(argv)
    try:
        if args.command=='inspect':
            if args.output.exists():raise ValueError('计划文件已存在，请使用新文件名')
            plan=inspect_storage(args.sessions_db,args.user_id,args.harness_root)
            args.output.parent.mkdir(parents=True,exist_ok=True)
            atomic_json(args.output,plan)
            result={'status':'inspected','summary':plan['summary'],'skipped':len(plan['skipped']),
                    'plan':str(args.output.resolve())}
        elif args.command=='migrate':
            result=apply_plan(json.loads(args.plan.read_text(encoding='utf-8')),args.output)
            result={'status':result['status'],'summary':result['summary'],
                    'manifest':str((args.output/'manifest.json').resolve())}
        else:
            result=restore(args.manifest)
            result={'status':result['status'],'manifest':str(args.manifest.resolve())}
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    except (OSError,ValueError,JobConflict) as error:
        print('存储维护未完成：'+str(error));return 2


if __name__=='__main__':raise SystemExit(main())
