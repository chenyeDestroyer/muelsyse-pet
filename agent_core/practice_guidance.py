"""Deliver independently requested study guidance alongside an answer-withheld exercise."""
import json
import re

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict

from .budget import BudgetExceeded
from .permissions import instruction_text
from .practice_delivery import digest
from .usage import usage_callbacks_for


DRAFT = ('你负责聊天中独立请求的学习指导。输入仅含本人明确要求的公开事项。逐项提供可执行的内容，'
         '保留请求的时间跨度、数量、受众和格式。只返回可直接给学习者的正文，不写任何附带练习的答案、'
         '提示、私有评分或后台操作声明。')
CHECK = ('核对学习者将看到的两个独立部分。requested 是明确请求的附带指导，exercise 是已经准备公开的题面，'
         'guidance 是待发布草稿。检查指导是否完成每项要求，以及它是否直接给出该题的答案、可照抄的作答或揭底信息。'
         '可以讨论同一主题的一般学习方法，仍应让学习者独立完成题目。只返回 JSON 布尔字段 covers_requested、reveals_answer。')


class GuidanceCheck(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    covers_requested: bool
    reveals_answer: bool


def public_guidance_goals(request):
    clauses = re.split(r'[。！？；;，,\n]|(?:然后|同时|另外|并且)(?=请|给|列|建议|说明|讲解)', instruction_text(request))
    goals = []
    for clause in clauses:
        if (re.search(r'建议|指导|学习方法|学习策略|训练安排|练习安排|学习清单|复习清单',clause)
                and re.search(r'给|列|提供|整理|讲|设计|制定|想要|需要|写',clause)
                and not re.search(r'不要|不用|别|无需|不必|暂不|不需要|答案|解法|题解|题干|本题|这道题|该题|这道练习',clause)):
            goals.append(clause.strip())
    return list(dict.fromkeys(goals))


async def ask(model, prompt, payload, phase):
    response = await model.ainvoke([SystemMessage(content=prompt),HumanMessage(content=json.dumps(payload,ensure_ascii=False))],
        config={'tags':['usage:'+phase,'nostream'],'callbacks':usage_callbacks_for(model)})
    if (response.tool_calls or response.invalid_tool_calls or not isinstance(response.content,str)
            or not response.content.strip() or response.response_metadata.get('finish_reason') in ('length','content_filter')):
        raise ValueError('incomplete_public_guidance')
    return response.content.strip()


async def attach_public_guidance(model, result, request):
    receipt = result.get('practice_delivery') or {}
    goals = public_guidance_goals(request)
    if not goals or not receipt.get('questions'):
        return result
    public = result['answer']
    guidance = None
    try:
        draft = await ask(model,DRAFT,{'requested':goals},'public_guidance')
        raw = await ask(model,CHECK,{'requested':goals,'exercise':public,'guidance':draft},'public_guidance_check')
        if raw.startswith('```') and raw.endswith('```'):
            raw = raw.partition('\n')[2][:-3].strip()
        verdict = GuidanceCheck.model_validate_json(raw)
        if verdict.covers_requested and not verdict.reveals_answer:
            guidance = draft
    except BudgetExceeded:
        raise
    except Exception:
        # The exercise was already saved. Never replay the write to repair a text delivery.
        guidance = None
    if guidance:
        answer = guidance+'\n\n'+public
        extra = {'status':'delivered','text_sha256':digest(guidance)}
    else:
        answer = public+'\n\n本轮还未交付你另外要求的学习指导。'
        extra = {'status':'incomplete'}
        error = {'code':'public_guidance_incomplete'}
        result = {**result,'status':'incomplete','stop_reason':'public_guidance_incomplete',
                  'errors':[*result.get('errors',[]),error]}
    return {**result,'answer':answer,'final_answer':answer,
            'practice_delivery':{**receipt,'public_guidance':extra,'public_text_sha256':digest(answer)}}
