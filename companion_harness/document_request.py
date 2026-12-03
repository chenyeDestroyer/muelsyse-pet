"""每轮请求的资料绑定与完成检查；文件内容不能自行授权创建计划。"""
import json
import re
from .document_store import save_json, digest
from .document_errors import DocumentError
from agent_core.context import writes_forbidden

DOCUMENT_INSTRUCTIONS = '''资料学习规划按依赖顺序处理：research 对尚未准备好的PDF先用 document_prepare，再用 document_outline/document_read_sections 分批读完，
按真实 section_id 归并知识主题、先修关系与局限，调用 document_analysis_submit 保存分析并交回 analysis_id。
learning 等分析成功后，document_analysis_read 读取完整依据，再用 study_plan(create/revise) 创建待确认草案。
阶段必须带 day、title、objective、activity、check、source_sections；天数匹配用户要求，覆盖分析纳入的单元。
不把所有引用堆到最后一天：各天引用应与当天学习内容相关。重复译文、封面、参考文献可说明排除理由。
用户只指定天数时可以采用“每天约90分钟、基础待确认”的显式假设，给可调整草案，不必先停下来收集全部背景。
每日活动注明时间与必做/选做，三天优先建立论文主线与核验关键结论；不要把完整专业复现塞进短时精读。
不得将三天精读描述成已掌握专业能力。公式识别未经逐式人工校对，疑似错误应依据原页检查或报告。
工具返回错误时按具体字段修正；没有保存成功回执不能声称计划已创建。不要索取资料已提供的内容。'''


def bind_documents(workspace, question):
    """输入工作区和真实用户原文；冻结当前资料/天数。正文不在这里注入模型。"""
    candidates = list(dict.fromkeys(workspace.request_document_ids))
    catalog = workspace.documents.catalog()
    # 兼容升级前已经保存的 PDF：只有本轮需要资料时才登记项目资产，绝不加载其他项目。
    is_plan = bool(re.search(r'计划|规划|安排', question)) and bool(re.search(r'做|定|建|设计|给我|为我|帮我|调整|修改|修订|改成|改为|安排', question))
    refers_to_document = bool(re.search(r'资料|[Pp][Dd][Ff]|论文|文档|这份|这篇|该文', question))
    has_attachment = bool(candidates)
    if not catalog and is_plan:
        for asset in workspace.attachments:
            if asset.get('format') == 'pdf' and asset.get('scope', 'project') == 'project':
                path = workspace.asset(asset['filename'])
                workspace.documents.register(asset['name'], path.read_bytes())
        catalog = workspace.documents.catalog()
    explicit = [d['document_id'] for d in catalog if d['document_id'] in question or d['name'] in question]
    if explicit:
        candidates = explicit
        refers_to_document = True
    current = workspace.plan_service.snapshot(workspace.thread_id)['plan']
    revising = bool(is_plan and current and current.get('grounding') and re.search(r'调整|修改|修订|改成|改为', question))
    if revising and not re.search(r'新建|创建另一|重新创建', question):
        if not explicit and not has_attachment:
            candidates = current['grounding']['document_ids']
        is_plan = True
        refers_to_document = True
    binding = workspace.documents.root / ('session-' + digest(workspace.thread_id)[:24] + '.json')
    if candidates:
        save_json(binding, {'document_ids': candidates})
    elif is_plan and refers_to_document and binding.exists():
        candidates = json.loads(binding.read_text(encoding='utf-8'))['document_ids']
    elif len(catalog) == 1 and is_plan and refers_to_document:
        candidates = [catalog[0]['document_id']]
    match = re.search(r'(?<!\d)(\d+)\s*天', question)
    days = int(match[1]) if match else None
    if days is None:
        chinese = re.search(r'([零〇一二两三四五六七八九十百]+)\s*天', question)
        if chinese:
            numbers = {'零':0,'〇':0,'一':1,'二':2,'两':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'九':9}
            value = chinese[1]
            if '百' in value:
                days = 100  # 超出当前上限，明确拒绝而不是截成“一天”。
            elif '十' in value:
                tens, _, ones = value.partition('十')
                days = numbers.get(tens, 1)*10 + numbers.get(ones, 0)
            else:
                days = numbers.get(value)
    grounded = is_plan and (has_attachment or refers_to_document) and bool(candidates or catalog)
    if grounded and len(candidates) != 1:
        raise DocumentError('choose_document', '当前有多份 PDF，请指定这次要规划哪份资料；本轮尚未创建计划。')
    if grounded and days is not None and not 1 <= days <= 12:
        raise DocumentError('unsupported_duration', '当前资料计划支持1～12天，请缩小范围或拆分计划；本轮未创建草案。', 'duration_days')
    requirement = {'document_ids': candidates, 'duration_days': days,
                   'required': grounded and not writes_forbidden(question, 'plans', 'create'),
                   'read_only': writes_forbidden(question)} if candidates else {}
    workspace.document_requirement = requirement
    return requirement


def completion_issue(workspace, turn):
    """输入真实请求；返回未满足的依据要求或None。主模型的成功声明不能代替计划回执。"""
    requirement = turn.document_requirement
    if not requirement.get('required'):
        return None
    plan = workspace.plan_service.snapshot(turn.thread_id)['plan']
    if not plan or (plan.get('grounding') or {}).get('created_for_message') != turn.message_id:
        return '本轮资料规划尚未保存。先由research提交真实分析，再由learning读取analysis_id并保存符合天数的草案。'
    try:
        workspace.documents.validate_plan(plan['grounding']['analysis_id'], plan['stages'], plan['duration_days'], turn, requirement)
    except DocumentError as error:
        return str(error)
    return None
