"""Fixed baseline dialogue rules used by production chat and evaluation."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from types import MappingProxyType


DIALOGUE_POLICY_FIELDS = frozenset({"teaching", "retrieval", "expression"})
DEFAULT_DIALOGUE_POLICY: Mapping[str, str] = MappingProxyType({
    "teaching": "按学习者已有知识解释问题；先用生活例子，再介绍术语，给出少量步骤并检查理解。",
    "retrieval": "需要资料时先检索当前用户允许的笔记；依据实际检索结果回答并标明来源。资料不足时说明未知。",
    "expression": "保持当前角色的语气，清楚区分事实、推测和建议。尊重会话、角色与用户的记忆边界，未经授权不写入。",
})


class DialoguePolicyValidationError(ValueError):
    """The fixed prompt data does not satisfy the natural-language schema."""


def validate_dialogue_policy(policy: Mapping[str, str]) -> dict[str, str]:
    """Return a clean three-field policy copy or reject malformed prompt data."""
    if not isinstance(policy, Mapping) or set(policy) != DIALOGUE_POLICY_FIELDS:
        raise DialoguePolicyValidationError("对话策略字段无效")
    result = {}
    for key, value in policy.items():
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000:
            raise DialoguePolicyValidationError("每段对话策略必须是 1 到 4000 字符的字符串")
        if any(ord(char) < 32 and char not in "\n\t" for char in value):
            raise DialoguePolicyValidationError("对话策略不允许隐藏控制字符")
        if "```" in value or "<script" in value.casefold() or re.search(
            r"(?im)^\s*(?:#!|import\s+\w|from\s+\w+\s+import|def\s+\w+\s*\(|class\s+\w+\s*[:(])",
            value,
        ):
            raise DialoguePolicyValidationError("对话策略只允许自然语言说明，不允许代码片段")
        result[key] = value.strip()
    if sum(map(len, result.values())) > 10_000:
        raise DialoguePolicyValidationError("对话策略总长度超出限制")
    return result


def dialogue_policy_hash(policy: Mapping[str, str]) -> str:
    """Hash the validated policy with the historical canonical JSON encoding."""
    serialized = json.dumps(
        validate_dialogue_policy(policy),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def static_policy_snapshot() -> dict:
    """Return an isolated snapshot with the checkpoint-compatible version shape."""
    policy = validate_dialogue_policy(DEFAULT_DIALOGUE_POLICY)
    digest = dialogue_policy_hash(policy)
    return {"id": "v-" + digest, "sha256": digest, "policy": policy}
