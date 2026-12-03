"""输入结构会进入 OpenAPI；跨字段规则继续由业务层作最终检查。"""
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr


class ImageUpload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    content_base64: StrictStr


class AttachmentUpload(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr
    content_base64: StrictStr


class ExecutorPreference(BaseModel):
    session_id: StrictStr
    executor: Literal['single', 'multi']


class SkillSave(BaseModel):
    session_id: StrictStr
    markdown: StrictStr
    roles: list[Literal['research','practice','learning']] | None = None
    expected_hash: StrictStr | None = None


class ChatRequest(BaseModel):
    selected_skill_ids: list[StrictStr] = Field(default_factory=list)
    executor: Literal['single', 'multi'] | None = None
    session_id: StrictStr
    message: StrictStr
    image: ImageUpload | None = None
    attachments: list[AttachmentUpload] | None = None
    task_action: Literal['auto', 'new', 'resume', 'restart'] = 'auto'
    job_id: StrictStr | None = None
    expected_revision: StrictInt | None = None
    command_id: StrictStr | None = None
    input_mode: Literal['auto', 'queue', 'steer'] = 'auto'
    expected_run_id: StrictStr | None = None


class InputQueueRequest(BaseModel):
    session_id: StrictStr


class InputCancelRequest(InputQueueRequest):
    input_id: StrictStr


class ReviewReminderCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    session_id: StrictStr
    topic: StrictStr = Field(min_length=1, max_length=200)
    due_at: StrictStr = Field(max_length=64)
    operation_key: StrictStr = Field(min_length=1, max_length=100)


class ReviewReminderComplete(InputQueueRequest):
    model_config = ConfigDict(extra='forbid')
    reminder_id: StrictInt = Field(gt=0)


class RunAccepted(BaseModel):
    run_id: str


class StopRequest(BaseModel):
    session_id: StrictStr
    run_id: StrictStr


class CreateProject(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr
    parent_dir: StrictStr = ''


class RenameProject(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: StrictStr


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')


class CreateSession(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: StrictStr = '新会话'
    project_id: StrictStr | None = None


class PatchSession(BaseModel):
    # 原普通重命名/切换分支忽略额外字段；移动/归档分支另外检查。
    model_config = ConfigDict(extra='allow')
    title: StrictStr | None = None
    project_id: StrictStr | None = None
    archived: StrictBool | None = None
    active: StrictBool | None = None


class SideQuoteRequest(BaseModel):
    session_id: StrictStr
    source_position: StrictInt
    quote: StrictStr


class RemoveQuoteRequest(BaseModel):
    session_id: StrictStr
    quote_id: StrictStr


class SideChatRequest(BaseModel):
    session_id: StrictStr
    message: StrictStr
    quote_ids: list[StrictStr] | None = None


class PersonaImport(BaseModel):
    filename: StrictStr = Field(max_length=180)
    content_base64: StrictStr


class HarnessAction(BaseModel):
    model_config = ConfigDict(extra='allow')
    action: StrictStr
