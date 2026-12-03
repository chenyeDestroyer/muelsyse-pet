"""版面映射失败的可追溯诊断；不把正文或服务密钥放入用户错误摘要。"""
from collections import Counter


class StructureValidationError(ValueError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details=details


def diagnostics(value,page,boxes):
    regions=value.get('regions',[]) if isinstance(value,dict) else []
    regions=regions if isinstance(regions,list) else []
    seen=[];empty=[];invalid=[]
    for index,r in enumerate(regions):
        if not isinstance(r,dict):invalid.append(index);continue
        ids=r.get('source_ids')
        if not isinstance(ids,list) or any(not isinstance(i,str) for i in ids):invalid.append(index)
        else:seen.extend(ids)
        if not isinstance(r.get('markdown'),str) or not r['markdown'].strip():empty.append(index)
    excluded=value.get('excluded_regions',[]) if isinstance(value,dict) else []
    for e in excluded if isinstance(excluded,list) else []:
        if isinstance(e,dict) and isinstance(e.get('source_ids'),list):
            seen.extend(i for i in e['source_ids'] if isinstance(i,str))
    counts=Counter(seen)
    return {'page':page['page'],'phase':'pdf_structure','expected_region_count':len(boxes),
        'returned_region_count':len(regions),'missing_ids':sorted(set(boxes)-set(seen)),
        'duplicate_ids':sorted(i for i,n in counts.items() if n>1),'unknown_ids':sorted(set(seen)-set(boxes)),
        'empty_region_indices':empty,'invalid_region_indices':invalid}
