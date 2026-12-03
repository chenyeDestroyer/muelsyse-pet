"""从用户明确限定新增学习记录的指令中提取主题；查阅的其他主题不提供写入权限。"""
import re


_QUOTATION = re.compile(r'```[\s\S]*?```|`[^`]*`|“[^”]*”|「[^」]*」|《[^》]*》|‘[^’]*’|"[^"\n]*"')
_APPEND = re.compile(r'^(?:(?:然后|随后|接着|再|现在|这次|本次|本轮|请)\s*)*'
                     r'(?P<exclusive>只|仅仅|仅)?(?:给|为|向|针对)\s*(?P<topic>.+?)\s*'
                     r'(?:新增|添加|追加|新建|保存|记下|记)(?:一[条项笔份]|1条)?'
                     r'(?:新的?)?(?:待复习|学习进度|学习|复习|进度)?(?:学习)?记录')


def requests_assessment_evidence(text):
    """Recognize a request to persist grading evidence while leaving separately requested manual records available."""
    from .permissions import instruction_text
    command = instruction_text(text)
    if not re.search(r'批改|评阅|评分|判分', command):
        return False
    if not re.search(r'(?:保存|留存|同步|写入|登记|记下|更新)[^，,。；;！？!?\n]*(?:学习证据|进度证据)', command):
        return False
    return not re.search(r'(?:学习|复习|进度|独立|手动)记录|(?:再|另|额外|分别).{0,18}(?:记一条|登记一条|加一条|记录)|'
                         r'(?:标为|标成|标记为|设为)(?:待复习|学习中|已掌握|已理解)', command)


def limited_record_topics(text):
    """返回明确限制下本轮点名的追加目标；引文、代码及非指令中的语句不产生限制。"""
    literals = {}
    marker = '\ue000'
    while marker in text:
        marker += '\ue000'

    def quote(match):
        token = f'{marker}{len(literals)}{marker}'
        literals[token] = match[0]
        return token

    command = _QUOTATION.sub(quote, text)
    topics = []
    exclusive = False
    for clause in re.finditer(r'([^，,。；;！？!?\n]+)([，,。；;！？!?\n]|$)', command):
        if clause[2] in ('?', '？'):
            continue
        part = _APPEND.match(clause[1].strip())
        if not part:
            continue
        target = re.sub(r'(?:这个|该|这一)主题(?:下)?$|主题下$', '', part['topic']).strip()
        per_topic = target.endswith('各') or target.endswith('分别')
        target = re.sub(r'(?:各|分别)$', '', target).strip() if per_topic else target
        names = re.split(r'\s*(?:以及|和|与|及|、)\s*', target)
        # 无枚举标记的复合概念保留全名，不让名称中的“和”额外授权写入子串主题。
        if not per_topic and '、' not in target and not all(name in literals for name in names):
            names = [target]
        for name in names:
            if name in literals:
                name = literals[name][1:-1].strip()
            if not name or marker in name:
                return []
            topics.append(name)
        exclusive = exclusive or bool(part['exclusive'])
    return list(dict.fromkeys(topics)) if exclusive else []
