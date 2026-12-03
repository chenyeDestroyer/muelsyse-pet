"""来源路径的最后校验：明确的章节边界不能被一个模型概括标题掩盖。"""
import re


def refine_sources(chunks,fragments,pages,materialize):
    by_id={f['id']:f for f in fragments};by_page={p['page']:p for p in pages}
    normalize=lambda s:re.sub(r'\s+','',s.strip().strip('#* ').rstrip('：:')).casefold()
    anchors={h['id']:h for c in chunks for h in c['heading_sources']}
    for f in fragments:
        page=by_page[f['page']];first=next((x for x in f['text'].splitlines() if x.strip()),'')
        hint=next((h for h in page.get('heading_hints',[]) if normalize(h['title'])==normalize(first)),None)
        if hint:
            anchors[f['id']]={'id':f['id'],'title':first.strip('#* ').rstrip('：:'),
                'level':hint['level'],'page':f['page'],'start':f['start'],'end':f['end']}
        elif re.match(r'^(?:表|图)\s*\d+',first.strip('#* ')):
            anchors.pop(f['id'],None)
    paths={};stack=[]
    for f in fragments:
        if f['id'] in anchors:
            h=anchors[f['id']];stack=[x for x in stack if x['level']<h['level']]+[h]
        paths[f['id']]=list(stack)
    def body(f):
        if not f['text'].strip():return False
        if f['id'] in anchors:
            lines=[line for line in f['text'].splitlines() if line.strip()]
            return len(lines)>1
        return True
    result=[]
    for c in chunks:
        groups=[];pending=[];path=[];has_body=False
        for identifier in c['fragment_ids']:
            f=by_id[identifier];new_path=paths[identifier]
            if pending and has_body and [h['id'] for h in path]!=[h['id'] for h in new_path]:
                groups.append((pending,path));pending=[];has_body=False
            pending.append(f);path=new_path;has_body|=body(f)
        if pending:groups.append((pending,path))
        for fs,hs in groups:
            title=c['title'] if len(groups)==1 else ((hs[-1]['title'] if hs else '正文')+'（按来源章节分段）')
            item=materialize({'fragments':fs,'heading_sources':hs,'title':title})
            if c.get('boundary_notice'):item['boundary_notice']=c['boundary_notice']
            result.append(item)
    # 模型若只给标题一个块，将其与紧接的正文合并；原文顺序、来源仍完全保留。
    merged=[];i=0
    while i<len(result):
        c=result[i];fs=[by_id[x] for x in c['fragment_ids']]
        if not any(body(f) for f in fs) and i+1<len(result):
            following=result[i+1]
            c=materialize({'fragments':fs+[by_id[x] for x in following['fragment_ids']],
                           'heading_sources':following['heading_sources'],'title':following['title']})
            i+=1
        merged.append(c);i+=1
    return merged
