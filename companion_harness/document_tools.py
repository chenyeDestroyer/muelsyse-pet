"""把资料服务装配成各角色的工具；模型看到签名/说明，执行权仍由程序校验。"""
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints
from agent_core.tool_contracts import tool
from agent_core.context import CURRENT_TURN
from agent_core.evidence import query_result

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Identifier = Annotated[str, Field(min_length=1)]


class Finding(BaseModel):
    """一个知识主题的分析及其真实来源；章节编号不能用自然语言代替。"""
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    topic: Text
    summary: Text
    prerequisites: list[Text] = Field(default_factory=list)
    section_ids: list[Identifier] = Field(min_length=1)


class Exclusion(BaseModel):
    """已阅读但不纳入有限学习天数的单元，例如封面、参考文献或重复译文。"""
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    section_id: Identifier
    reason: Text


def document_tools(workspace, role, *, shared=False):
    """输入固定工作区和角色；返回工具列表，只有 research 获得提交分析的能力。"""
    allow_submit = role == 'research'
    if shared:
        role = None
    store = workspace.documents
    from agent_core.tool_catalog import CURRENT_ACTOR
    # Shared implementations use the trusted execution actor, never a model argument.


    @tool
    def document_catalog() -> dict:
        """列出当前项目 PDF 的真实 document_id、解析状态与版本。不读取正文。"""
        documents = store.catalog()
        return query_result('attachments','当前项目PDF目录（尚未读取正文）',len(documents),
                            documents=documents, requirement=getattr(workspace,'document_requirement',{}))

    @tool
    def document_prepare(document_id: str, transcribe_all: bool = False) -> dict:
        """准备PDF正文：本地保留原页；乱码/公式/无文字层页面使用视觉模型按顺序转写文字与美元LaTeX，写回同一JSON/MD。成功页缓存复用。用户明确要求整份重新识别时transcribe_all=true；会发送页面图片给已配置视觉服务并产生用量，默认DeepSeek。结果仍未经人工校核。"""
        return workspace.prepare_document(document_id,transcribe_all=transcribe_all)

    @tool
    def document_outline(document_id: str) -> dict:
        """查看PDF原章节、物理页及section_id目录；目录不是已阅读正文的证据。"""
        result = store.outline(document_id)
        return query_result('attachments','指定PDF章节目录（尚未读取正文）',len(result['sections']),**result)

    @tool
    def document_read_sections(document_id: str, start: Annotated[StrictInt, Field(ge=0)] = 0,
                               limit: Annotated[StrictInt, Field(ge=1)] | None = None) -> dict:
        """按目录单元索引start读取PDF的Markdown与公式，默认读到结尾。只需一段可传limit=1，指定数量后可用next_start继续。保留真实section_id作为分析和计划依据。"""
        result = store.read(document_id, start, CURRENT_TURN.get(), CURRENT_ACTOR.get() or role, limit=limit)
        from agent_core.content_blocks import section_bodies
        return section_bodies(query_result('attachments','指定PDF范围内的完整正文单元',len(result['sections']),**result))

    @tool
    def document_analysis_submit(document_id: str, version: str,
            findings: Annotated[list[Finding], Field(min_length=1)],
            exclusions: Annotated[list[Exclusion], Field()] = [],
            limitations: Annotated[list[Text], Field()] = []) -> dict:
        """research读完后提交主题、先修知识与来源；每个单元必须纳入findings或说明排除理由。返回analysis_id供learning使用。只核验依据，不自动认定理解或公式正确。"""
        return store.submit_analysis(document_id, version,
            [item.model_dump() for item in findings], [item.model_dump() for item in exclusions], limitations, CURRENT_TURN.get())

    @tool
    def document_analysis_read(analysis_id: str) -> dict:
        """读取research实际提交的完整分析。learning须据此构造study_plan的day/source_sections/analysis_id/duration_days。"""
        return query_result('attachments','已保存的资料研究分析',1,**store.analysis(analysis_id,CURRENT_TURN.get(),role))

    @tool
    def document_page_source(document_id: str, page: Annotated[StrictInt, Field(ge=1)],
                             source: Literal['project', 'shared'] = 'project') -> dict:
        """查看原PDF物理页、公式bbox、LaTeX草稿状态及原图工件名；不声称已用视觉模型核对图片。"""
        from .document_errors import DocumentError
        selected_store = workspace.shared_document_store(document_id) if source == 'shared' else store
        manifest = selected_store.manifest(document_id)
        pages = [p for p in manifest['pages'] if p['page']==page]
        if not pages:
            raise DocumentError('invalid_page','物理页码超出资料范围。','page')
        item = pages[0]
        return query_result('attachments','原页及公式来源元数据（不等于视觉核对）',1,document_id=document_id,version=manifest['version'],page=page,
                knowledge_scope=source,
                page_image=item.get('image_file'), warnings=item.get('warnings',[]),
                formula_regions=[b for b in item.get('blocks',[]) if b.get('label')=='formula'],
                notice='图像工件可从工作台下载原图核对。这里返回来源记录，不等于视觉理解或人工验证。')

    @tool
    async def document_formula_read(document_id: str, page: Annotated[StrictInt,Field(ge=1)],
                                    method: Literal['source','local','vision'] = 'source', block_id: str = '', bbox: list[float] | None = None,
                                    source: Literal['project','shared'] = 'project') -> dict:
        """按需读取数学公式或原页，不把整本PDF发送给模型。method=source保留原图和原生文字层；local做本地OCR草稿；vision调用已配置的通用视觉模型转写，缺配置明确不可用。优先用document_page_source返回的真实block_id，或给页内bbox=[x0,y0,x1,y1]（PDF point）；两者只传一种，均省略则查看整页。返回latex_draft/uncertain_symbols及原图编号，任何结果都未自动核对，不能冒称全书公式正确；缓存命中不重复调用视觉接口，调用usage记入本轮账本。"""
        from .formula_tools import read_formula
        selected_store = workspace.shared_document_store(document_id) if source == 'shared' else store
        result=await read_formula(selected_store,document_id,page,bbox=bbox,block_id=block_id,method=method)
        return query_result('attachments','指定PDF物理页/公式的按需来源与转写草稿',1,
                            knowledge_scope=source, **result)

    common = [document_catalog, document_prepare, document_outline, document_read_sections, document_analysis_read, document_page_source, document_formula_read]
    return common + ([document_analysis_submit] if allow_submit else [])
