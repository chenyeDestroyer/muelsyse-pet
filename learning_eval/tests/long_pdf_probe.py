"""合成/获准PDF的进程恢复探针；真实资料输出仅放data等私有目录。

--pause-after 仅供中断实验：批次已提交后挂起，测试父进程强制终止它。
不调用远程模型。普通用户通过现有上传及document_prepare使用正式管线。
"""
import argparse
import json
from pathlib import Path
import time

from companion_harness.pdf_pipeline import parse_document


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('source',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--batch-size',type=int,default=20)
    parser.add_argument('--pause-after',type=int,default=0)
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    def progress(state):
        with (args.output/'events.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(state)+'\n')
        if state['completed_pages']==args.pause_after:
            (args.output/'paused.marker').write_text('committed',encoding='utf-8')
            time.sleep(120)  # 故障注入；正式解析器没有这个等待。
    result=parse_document(args.source.read_bytes(),args.source.name,args.output/'cache',
                          batch_size=args.batch_size,progress=progress)
    summary={k:result[k] for k in ('page_count','batch_count','formula_count','elapsed_seconds')}
    summary['physical_pages']=[p['page'] for p in result['pages']]
    (args.output/'completed.json').write_text(json.dumps(summary),encoding='utf-8')


if __name__=='__main__':main()
