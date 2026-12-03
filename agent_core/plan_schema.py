"""文档计划的参数契约：像填表时的必填格，检查形状但不冒充来源核验。"""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StringConstraints, TypeAdapter, ValidationError


ShortText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=200)]
StageText = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
StageId = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]
NOTE_IDS_DESCRIPTION = '字符串编号列表；每个元素使用已查证的真实笔记编号，无来源填空列表。不要包在 item 对象中。'
DurationDays = Annotated[StrictInt, Field(ge=1, le=365, description='学习天数，必须为 1～365 的整数；目前计划最多 12 阶段，按天排程最多 12 天。不接受字符串、布尔值或小数。')]


class PlanValidationError(ValueError):
    """只承载程序写定的修正说明，不把用户参数、文件路径或底层堆栈带回模型。"""

    def __init__(self, code, message, field):
        super().__init__(message)
        self.code, self.field = code, field

    def as_tool_error(self):
        return {'ok': False, 'error': {'code': self.code, 'field': self.field, 'message': str(self)}}


class DocumentStage(BaseModel):
    """一个有原文依据的学习阶段；章节是否读过由文档仓库另行校验。"""

    model_config = ConfigDict(extra='forbid', strict=True)

    id: StageId | None = None
    title: ShortText
    objective: StageText
    activity: StageText
    check: StageText
    source_note_ids: list[ShortText] = Field(default_factory=list)
    day: Annotated[StrictInt, Field(ge=1)]
    source_sections: list[ShortText] = Field(min_length=1,
                                           description='必须引用已保存分析所覆盖的真实章节编号。')


class StagePatch(BaseModel):
    """局部修改的明确菜单；省略字段保持原值，不允许任意字典。"""
    model_config = ConfigDict(extra='forbid', strict=True)
    title: ShortText | None = None
    objective: StageText | None = None
    activity: StageText | None = None
    check: StageText | None = None
    source_note_ids: list[ShortText] | None = Field(default=None, description=NOTE_IDS_DESCRIPTION)
    day: Annotated[StrictInt, Field(ge=1)] | None = None
    source_sections: list[ShortText] | None = Field(default=None, min_length=1)


class PlanStage(StagePatch):
    """普通阶段允许省略教学说明；PDF保存前仍须通过完整DocumentStage及来源校验。"""
    title: ShortText
    id: StageId | None = None
    source_note_ids: list[ShortText] = Field(default_factory=list, description=NOTE_IDS_DESCRIPTION)


Stages = Annotated[list[PlanStage | ShortText], Field(min_length=1, max_length=12)]


def validate_stage_arguments(arguments):
    """纯结构检查先于意图模型和写入；也保护直接调用服务的入口。"""
    result = dict(arguments)
    for field, adapter in (('stages', TypeAdapter(Stages)), ('stage', TypeAdapter(StagePatch))):
        if field not in result or result[field] is None:
            continue
        try:
            value = adapter.validate_python(result[field], strict=True)
        except ValidationError as error:
            errors = [{**item, 'loc': (field, *item['loc'])} for item in error.errors(include_url=False)]
            raise ValidationError.from_exception_data('StudyPlan', errors) from None
        result[field] = ([v.model_dump(exclude_none=True) if isinstance(v, PlanStage) else v for v in value]
                         if field == 'stages' else value.model_dump(exclude_none=True))
    return result
