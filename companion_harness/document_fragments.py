"""原文基础片段：编号与偏移由程序生成，数学/表格整体保护，不调用模型。"""
import re
from .knowledge_chunking import protected_spans, _split_long


def atomic_spans(text):
    spans = protected_spans(text)
    # 保留 Markdown 表格及 HTML 合并单元格；过大表格显式报预算不足，不截坏行列。
    spans += [(m.start(), m.end()) for m in re.finditer(
        r'(?im)^\s*\|[^\n]*\|[^\n]*(?:\n[ \t]*\|[^\n]*\|[^\n]*)+|<table\b[\s\S]*?</table>', text)]
    spans.sort(); merged=[]
    for a,b in spans:
        if merged and a <= merged[-1][1]: merged[-1]=(merged[-1][0],max(b,merged[-1][1]))
        else: merged.append((a,b))
    return merged


def make_fragments(pages, target=800):
    result=[]
    for page in pages:
        text=page['markdown']; spans=atomic_spans(text)
        boundaries={0,len(text)}
        for m in re.finditer(r'\n[ \t]*\n+|(?m:^#{1,6}[^\n]*\n)',text):
            if not any(a<m.end()<b for a,b in spans): boundaries.add(m.end())
        ordered=sorted(boundaries);number=0
        for start,end in zip(ordered,ordered[1:]):
            for a,b in _split_long(text,start,end,spans,target):
                if a==b:continue
                number+=1; value=text[a:b]
                # 视觉转写后的坐标不能借用旧文字层 bbox；只有精确映射才声明区域来源。
                regions=[r for r in page.get('regions',[]) if r.get('start',-1)<b and r.get('end',-1)>a]
                def normalized(s):return re.sub(r'\s+','',s.lstrip('#').strip()).casefold()
                hint=next((h for h in page.get('heading_hints',[]) if any(normalized(h['title'])==normalized(line) for line in value.splitlines() if line.strip())),None)
                kind='table' if re.search(r'(?m)^\s*\||<table\b',value) else (regions[0]['kind'] if len(regions)==1 else 'text')
                result.append({'id':f'p{page["page"]:04d}-f{number:05d}', 'page':page['page'],
                    'start':a,'end':b,'text':value,'kind':kind,'heading_hint':hint,
                    'regions':[{'id':r['id'],'bbox':r.get('bbox'),'kind':r.get('kind')} for r in regions],
                    'source_precision':'region' if regions and all(r.get('bbox') for r in regions) else 'page_text'})
    return result
