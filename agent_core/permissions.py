"""本轮明确写限制：按真实原文中的资源和动作核验，不由子 Agent 自授权限。"""
import re

RESOURCES = {
    'plans': r'计划|规划|阶段|草案|学习安排|学习方案',
    'notes': r'笔记', 'practice': r'练习|题目|题干|习题|作答|批改',
    'records': r'学习记录|学习进度|复习记录|复习状态|知识点状态|进度证据|(?:更新|修改|删除|保存)记录|记录进度',
    'memory': r'记忆|画像|偏好', 'knowledge': r'知识库|索引|RAG',
    'outputs': r'导出|输出文件', 'assets': r'原文件|原件|附件|源文件', 'tasks': r'待办|任务清单',
    'analysis': r'研究分析|资料分析',
}
TOOL_RESOURCES = {
    'write_note': 'notes', 'save_practice_note': 'notes', 'note_delete': 'notes', 'study_plan': 'plans',
    'practice_records': 'practice', 'learning_records': 'records', 'learning_progress': 'records',
    'memory_profile': 'memory', 'knowledge_manage': 'knowledge', 'document_write': 'outputs',
    'task_board': 'tasks', 'document_analysis_submit': 'analysis',
}
VERBS = r'保存|写入|持久化|落库|记录|登记|修改|改动|更改|更新|覆盖|创建|新建|新增|建立|推进|跳过|删除|移除|清空|确认|启动|生效|改|写'
NEGATIVE = r'不需要|不允许|不要|请勿|禁止|不许|无需|不必|不用|暂不|先不|别|不'
DENY_SETTING_EXERCISE = re.compile(r'(?:'+NEGATIVE+r')\s*(?:再|另外|继续)?'
    r'(?:出|建|生成|布置)(?:新的?|其他的?|额外的?|任何|一[道组套]|下一道|第二道)*'
    r'(?:练习题?|习题|题目|题)(?!外|材|干|库)')
PREDICATE = re.compile(r'(?:(?:'+NEGATIVE+r')|或者|以及|或|和|与|并|及)\s*('+VERBS+r')')

# Recognize the destination of an instruction, separately from source materials it mentions.
# The rightmost noun is the head in compounds such as 练习笔记, 笔记练习 and 练习计划.
_DESTINATIONS = {
    'plans': r'计划(?:草案)?|规划|学习安排|学习方案|草案',
    'notes': r'笔记(?:文件)?',
    'practice': r'练习(?:题|档案|记录)?|作答(?:记录)?|批改(?:结果|记录)?|习题|题目|题干|(?:[一二两三四五六七八九十\d]+道[^，。；]*)题|^题',
    'records': r'学习记录|复习记录|学习进度|复习状态|知识点状态|进度证据',
    'tasks': r'待办(?:事项)?|任务清单',
    'knowledge': r'知识库|知识条目|索引',
    'memory': r'记忆|画像|偏好',
    'outputs': r'导出文件|输出文件|报告|文档|文件',
    'analysis': r'研究分析|资料分析',
}
_DESTINATION = re.compile('(?:' + '|'.join(f'(?P<{name}>{pattern})' for name, pattern in _DESTINATIONS.items()) + r')(?:中|里)?$')
_WRITE_VERB = r'创建|新建|新增|建立|建|保存|另存|存成|存为|存入|存|复制成|复制为|复制到|抄成|整理成|整理为|写入|写成|写下|添加|修改|更新|导出|生成|布置|出|写'
_COMMAND = re.compile(
    r'^(?:(?:请你?|本轮|本次|这次|现在|改为|改成|先|再|还要|也要|另外|之后|然后|帮我|给我|同时|也)\s*)*'
    r'(?P<only>仅仅|只(?:需要|需|允许)?|仅(?:需|允许)?)?\s*'
    r'(?:(?:把|将)[^，,；;。！？\n]+?)?(?:' + _WRITE_VERB + r')(?P<object>.*)$'
)
_NEXT_OPERATION = re.compile(r'[，,。；;\n]|但是|不过|(?:然后|随后|接着|同时|并且|另外|后|再|并)(?=(?:把|将|参考|阅读|读取|查|核对|'
                             + _WRITE_VERB + '))')


def _explicit_destinations(text):
    """Return allowed result types only for a direct, exclusive persistence instruction."""
    if not isinstance(text, str) or not re.search(r'只|仅', text):
        return None
    # Quoted examples, titles and fenced/quoted material must not widen or establish the set.
    text = re.sub(r"~~~[\s\S]*?~~~|(?m:^[ \t]*>[^\n]*)|《[^》]*》|『[^』]*』|'[^'\n]*'|\x60[^\x60\n]*\x60", '', instruction_text(text))
    requested, restricted = set(), False
    for message in re.split(r'\n后续真实用户消息[：:]\s*\n', text):
        outputs, exclusive = set(), False
        for clause in _NEXT_OPERATION.split(message):
            command = _COMMAND.fullmatch(clause.strip())
            if not command:
                continue
            obj = command['object'].strip()
            if not obj or obj.startswith(('了', '过')) or '?' in obj or '？' in obj:
                continue
            # The coordinated nouns in “关于笔记和记录的练习” are subjects of the exercise.
            obj = re.sub(r'(?:关于|围绕|包含|引用|依据|根据|参考|讲解|针对|基于).*?的', '', obj)
            obj = re.split(r'以便|以供|供我|用于|用来|作为|参考|取材于', obj, maxsplit=1)[0].strip()
            matches = [_DESTINATION.search(part.strip()) for part in re.split(r'以及|和|与|及|、', obj)]
            if all(matches):
                outputs.update(match.lastgroup for match in matches)
                exclusive |= command['only'] is not None
        if exclusive:
            requested = outputs  # A later bound user instruction may replace the earlier set.
            restricted = True
        else:
            requested.update(outputs)
    return requested if restricted else None


def affected_resources(obj):
    # “不要新建练习笔记” names a note even though its subject is an exercise.
    obj = re.sub(r'练习(?:题)?笔记|习题笔记', '笔记', obj)
    obj = obj.replace('笔记练习', '练习')
    selected={name for name,pattern in RESOURCES.items() if re.search(pattern,obj)}
    if '记录' in obj and not re.search('记录(?:卡|本|表|笔记)',obj):
        selected.add('records')
    if '文件' in obj and not re.search(r'原文件|源文件|输出文件|导出|笔记文件',obj):
        return {'*'}
    return selected


def instruction_text(text):
    """输入真实原文；返回除去代码及明确引述的指令候选。引文中的禁令/确认不是新授权。"""
    text = re.sub(r'```.*?```', '', str(text), flags=re.S)
    return re.sub(r'“[^”]*”|「[^」]*」|"[^"\n]*"|‘[^’]*’', '', text)


def _actions(verb):
    if verb in ('创建', '新建', '新增', '建立'):
        return {'create', 'begin', 'import', 'remember', 'record','insert_stage'}
    if verb in ('修改', '改动', '更改', '更新', '覆盖', '改'):
        return {'update', 'revise', 'update_intake', 'assess', 'sync', 'advance', 'confirm', 'use', 'link_practice','jump','edit_stage','insert_stage','ask','answer'}
    if verb in ('推进', '跳过'):
        return {'advance','jump'}
    if verb in ('删除', '移除', '清空'):
        return {'delete', 'forget'}
    if verb in ('确认', '启动', '生效'):
        return {'confirm'}
    return {'*'}  # 保存/写入是不限定操作的资源写限制。


def write_restrictions(text):
    """按真实原文返回写限制。明确限定成果种类时，限制其他种类的写入，读取仍可用。

    没有明确对象的禁写从严当作全局限制。肯定语句不能覆盖全局只读。
    识别的中文句式有限；数量、具体条目及公开答复另由各层检查。
    """
    rules = []
    allowed = _explicit_destinations(text)
    if allowed:
        rules.append({'resources': set(RESOURCES) - allowed, 'actions': {'*'}})
    clauses = re.split(r'[，,。；;\n！？!?]|但是|不过|随后|然后|同时|并且|但', instruction_text(text))
    for clause in clauses:
        if DENY_SETTING_EXERCISE.search(clause):
            rules.append({'resources':{'practice'},'actions':{'create'}})
            clause=DENY_SETTING_EXERCISE.sub('',clause)
        if '只读' in clause:
            rules.append({'resources':affected_resources(clause) or {'*'},'actions':{'*'}})
            continue
        first=re.search(r'(?:'+NEGATIVE+r')\s*(?:'+VERBS+r')',clause)
        if not first:
            continue
        # “改旧记录” has one predicate. Treating its object as a second verb forbids valid appends.
        body=clause[first.start():]
        heads=list(PREDICATE.finditer(body))
        next_object=set()
        for i in reversed(range(len(heads))):
            verb=heads[i].group(1)
            obj=body[heads[i].end():heads[i+1].start() if i+1<len(heads) else len(body)]
            targets=affected_resources(obj)
            if (allowed and not targets and re.fullmatch(r'\s*(?:任何)?(?:其他|其它|别的)(?:的)?(?:内容|东西|成果|材料)?\s*', obj)):
                targets = set(RESOURCES) - allowed
            if not obj.strip():
                targets=next_object
            if not targets:
                targets={'plans'} if verb in ('确认','启动','生效','推进','跳过') else {'*'}
            rules.append({'resources':targets,'actions':_actions(verb)})
            next_object=targets
    return rules


def writes_forbidden(text, resource=None, action=None):
    """输入原文、可选资源/动作；返回是否禁止。旧单参数调用仅表示全局只读。

    资源指定后检查局部禁令；未知写工具遇到任何明确限制均从严拒绝，避免漏配目录绕过。
    """
    for rule in write_restrictions(text):
        targets, actions = rule['resources'], rule['actions']
        if resource is None and actions != {'*'}:
            continue  # 禁止确认/推进不等于本轮禁止所有业务写入。
        if (('*' in targets or resource == '*' or resource in targets)
                and (action is None or '*' in actions or action in actions)):
            return True
    return False


def ensure_write_allowed(text, resource, action):
    """输入真实原文和程序指定的业务动作；允许返回None，禁止抛可读错误，无任何写入。"""
    if writes_forbidden(text, resource, action):
        raise ValueError(f'本轮明确限制了 {resource}/{action} 写入，未执行；其他已授权资源不受此限制。')
