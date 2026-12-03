"""原物理页分批解析；每批独立进程、原子回执、可复用缓存，不截断长书。"""
import asyncio
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

BATCH_PAGES=20
MAX_ARTIFACT_BYTES=256*1024*1024


def atomic_json(path,value):
    temp=path.with_name(path.name+'.'+uuid4().hex+'.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False),encoding='utf-8')
    temp.replace(path)


def run_batch(source,output,start,end,use_formula_ocr,check=None):
    from .pdf_parser import PARSE_TIMEOUT_SECONDS
    command=[sys.executable,'-m','companion_harness.pdf_parser','--batch-worker',str(source),str(output),
             str(start),str(end),'1' if use_formula_ocr else '0']
    process=subprocess.Popen(command,cwd=Path(__file__).resolve().parents[1],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                             creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    began=time.monotonic()
    try:
        while True:
            if check:check()
            try:
                process.communicate(timeout=.25)
                break
            except subprocess.TimeoutExpired:
                if time.monotonic()-began>PARSE_TIMEOUT_SECONDS:
                    raise ValueError(f'本批超过{PARSE_TIMEOUT_SECONDS}秒；已完成批次可复用')
        if process.returncode!=0 or not output.is_file():
            error=json.loads(output.read_text(encoding='utf-8')).get('error','') if output.is_file() else ''
            raise ValueError(error or '独立解析进程失败')
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)
        process.stdout.close();process.stderr.close()


def safe_file(directory,name):
    path=(directory/name).resolve()
    if not path.is_relative_to(directory.resolve()) or not path.is_file() or path.stat().st_size>16*1024*1024:
        raise ValueError('批次图像缓存缺失或范围无效')
    return path


def verify_batch(result,start,end,directory,source_sha256):
    if not isinstance(result,dict) or not isinstance(result.get('pages'),list) or any(not isinstance(p,dict) for p in result['pages']):
        raise ValueError('批次结构无效')
    if result.get('source_sha256')!=source_sha256:
        raise ValueError('批次原件哈希不匹配')
    if [p.get('page') for p in result.get('pages',[])]!=list(range(start+1,end+1)):
        raise ValueError('批次返回物理页不完整或次序错误')
    for page in result['pages']:
        safe_file(directory,page['_image_file'])
        for block in page.get('blocks',[]):
            if '_image_file' in block:safe_file(directory,block['_image_file'])


def parse_document(raw,name,cache_root,*,progress=None,check=None,batch_size=BATCH_PAGES,use_formula_ocr=True,source_file=None):
    import pymupdf
    from .pdf_parser import _validate_raw,MAX_PAGES,parser_profile
    _validate_raw(raw)
    if type(batch_size) is not int or not 1<=batch_size<=100:
        raise ValueError('解析批大小须为1～100页')
    with pymupdf.open(stream=raw,filetype='pdf') as doc:
        if doc.needs_pass:raise ValueError('请先解密PDF后导入')
        total=len(doc);bookmarks=[{'page':p,'title':t,'level':level,'status':'source_bookmark'} for level,t,p in doc.get_toc()]
    if not 1<=total<=MAX_PAGES:raise ValueError(f'正式解析支持1～{MAX_PAGES}个物理页，实际{total}页；不会截断')
    profile=parser_profile()
    key=hashlib.sha256(raw+json.dumps(profile,sort_keys=True).encode()+str((batch_size,use_formula_ocr)).encode()).hexdigest()
    from .blob_store import checked_path
    folder=checked_path(Path(cache_root),Path(cache_root)/key[:24]);folder.mkdir(parents=True,exist_ok=True)
    source=folder/'source.pdf'
    source_sha256=hashlib.sha256(raw).hexdigest()
    if source_file is not None:
        from .blob_store import link_source,checked_path
        checked_path(Path(cache_root),source)
        link_source(source_file,source,expected_hash=source_sha256,replace_cache=True)
    elif not source.exists() or hashlib.sha256(source.read_bytes()).hexdigest()!=source_sha256:
        # 缓存副本不是权威原件；进程可能死于首次写副本，用已核验输入原子重建。
        temporary=folder/('source-'+uuid4().hex+'.tmp')
        temporary.write_bytes(raw)
        temporary.replace(source)
    result={'parser':profile,'source_name':name,'source_sha256':hashlib.sha256(raw).hexdigest(),
            'page_count':total,'pages':[],'outline':bookmarks,'warnings':[],
            'formula_count':0,'formula_ocr_count':0,'status':'parsed_unverified'}
    began=time.monotonic();image_bytes=0
    for start in range(0,total,batch_size):
        if check:check()
        end=min(total,start+batch_size)
        receipt=folder/f'batch-{start+1:04d}-{end:04d}.json'
        cached=False
        try:
            bundle=json.loads(receipt.read_text(encoding='utf-8'))
            directory=(folder/bundle['directory']).resolve()
            if not directory.is_relative_to(folder.resolve()):raise ValueError('缓存路径越界')
            batch=bundle['result'];verify_batch(batch,start,end,directory,source_sha256);cached=True
        except (OSError,ValueError,KeyError,TypeError):
            directory=folder/('attempt-'+uuid4().hex)
            directory.mkdir()
            output=directory/'result.json'
            try:
                # 长书首先得到完整文字与公式原图；避免OCR预算只覆盖书前几十个公式。
                run_batch(source,output,start,end,use_formula_ocr and total<=100,check)
                batch=json.loads(output.read_text(encoding='utf-8'))
                verify_batch(batch,start,end,directory,source_sha256)
                atomic_json(receipt,{'directory':directory.name,'result':batch})
            except asyncio.CancelledError:
                atomic_json(folder/'progress.json',{'completed_pages':start,'total_pages':total,
                    'status':'cancelled','interrupted_range':[start+1,end]})
                raise
            except Exception as error:
                atomic_json(folder/'progress.json',{'completed_pages':start,'total_pages':total,'status':'failed',
                    'failed_range':[start+1,end],'error_type':type(error).__name__})
                raise ValueError(f'物理页{start+1}～{end}解析失败：{error}') from error
        # 兼容既有DocumentStore协议；只在回执发布后读取图像，缓存路径不能由模型指定。
        for page in batch['pages']:
            for item in [page,*page.get('blocks',[])]:
                if '_image_file' in item:
                    image=safe_file(directory,item.pop('_image_file')).read_bytes()
                    image_bytes+=len(image)
                    if image_bytes>MAX_ARTIFACT_BYTES:raise ValueError('解析图像工件超过256MB，请分段处理')
                    item['image_bytes']=image
            result['pages'].append(page)
        for field in ('formula_count','formula_ocr_count'):result[field]+=batch.get(field,0)
        result['warnings'].extend(w for w in batch.get('warnings',[]) if w not in result['warnings'])
        result['outline'].extend(row for row in batch.get('outline',[]) if row not in result['outline'])
        state={'completed_pages':end,'total_pages':total,'status':'ready' if end==total else 'processing',
               'last_range':[start+1,end],'cache_reused':cached}
        atomic_json(folder/'progress.json',state)
        if progress:progress(state)
    result['elapsed_seconds']=round(time.monotonic()-began,3)
    result['batch_count']=(total+batch_size-1)//batch_size
    result['formula_policy']='on_demand' if total>100 else 'bounded_local_drafts'
    if total>100:result['warnings'].append('长文已完成文字/原页提取；公式按需转写，未执行整书公式OCR，不能把ready理解为公式已核对。')
    return result
