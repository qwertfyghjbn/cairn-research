from __future__ import annotations

import re
from typing import Literal, Mapping

from pydantic import BaseModel, Field, field_validator, model_serializer

# 台账里的 Next 引用形如 <hypothesisId>/next@<N>；hypothesisId 本身是
# "<session>:<slug>" 形式，所以这里只约束后缀形状，不重新定义 id 语法。
SOURCE_NEXT_RE = re.compile(r"^\S+/next@[0-9]+$")


class Settings(BaseModel):
    intent_timeout: int = Field(ge=5)
    reason_timeout: int = Field(ge=5)


class Fact(BaseModel):
    id: str
    description: str
    verification: Literal["unverified"] | None = None
    claim: Literal["unverified", "verified"] | None = None
    evidence: str | None = None
    promotion_rejected: str | None = None

    @model_serializer(mode="wrap")
    def serialize_fact(self, handler, info):
        data = handler(self)
        if isinstance(data, dict):
            for key in ("verification", "claim", "evidence", "promotion_rejected"):
                if data.get(key) is None:
                    data.pop(key, None)
        return data


def columns_for_commit(
    verification: str | None,
    claim: str | None,
    evidence: str | None,
    promotion_rejected: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """sidecar 不能把 verification 写成 verified。没有 v2 字段时保持旧的空列。"""
    if verification is None and claim is None and evidence is None and promotion_rejected is None:
        return None, None, None, None
    rejected = promotion_rejected
    if verification == "verified" and not rejected:
        rejected = "label_is_not_evidence"
    return "unverified", claim, evidence, rejected


def public_commit_state(
    verification: str | None,
    claim: str | None,
    evidence: str | None,
    promotion_rejected: str | None,
) -> dict[str, str]:
    """读出时同样不展示 verified。写入图谱用的是这份状态。"""
    if verification not in (None, "", "unverified"):
        verification = "unverified"
        if not promotion_rejected:
            promotion_rejected = "label_is_not_evidence"
    elif not verification:
        verification = None
    state: dict[str, str] = {}
    if verification:
        state["verification"] = verification
    if claim:
        state["claim"] = claim
    if evidence:
        state["evidence"] = evidence
    if promotion_rejected:
        state["promotion_rejected"] = promotion_rejected
    return state


def fact_from_mapping(row: Mapping) -> Fact:
    data = dict(row)
    state = public_commit_state(
        data.get("verification"),
        data.get("claim"),
        data.get("evidence"),
        data.get("promotion_rejected"),
    )
    return Fact(
        id=data["id"],
        description=data["description"],
        verification=state.get("verification"),
        claim=state.get("claim"),
        evidence=state.get("evidence"),
        promotion_rejected=state.get("promotion_rejected"),
    )


class Intent(BaseModel):
    id: str
    from_: list[str] = Field(alias="from")
    to: str | None = None
    description: str
    creator: str
    worker: str | None = None
    last_heartbeat_at: str | None = None
    created_at: str
    concluded_at: str | None = None
    superseded_at: str | None = None
    superseded_reason: str | None = None
    supersede_requested_at: str | None = None
    supersede_requested_reason: str | None = None
    supersede_requested_revision: int | None = None
    review_ledger_revision: int | None = None
    review_advice: str | None = None
    review_note: str | None = None
    # 显式方向来源：<hypothesisId>/next@N。空表示这条 Intent 不对应台账里的任何
    # Next（新假设或图级方向），这是合法状态，不是缺失数据。
    source_next: str | None = None

    model_config = {"populate_by_name": True}


def intent_is_open(intent: Intent) -> bool:
    """已 conclude 或已 supersede 的工作单都不是开放 Intent。"""
    return intent.to is None and intent.superseded_at is None


class Hint(BaseModel):
    id: str
    content: str
    creator: str
    created_at: str


class ProjectReason(BaseModel):
    worker: str
    trigger: str
    started_at: str
    last_heartbeat_at: str


class ProjectMeta(BaseModel):
    id: str
    title: str
    status: Literal["active", "stopped", "completed"]
    bootstrap_enabled: bool
    created_at: str
    reason: ProjectReason | None = None


class ProjectSummary(ProjectMeta):
    fact_count: int
    intent_count: int
    working_intent_count: int
    unclaimed_intent_count: int
    hint_count: int


class ProjectDetail(BaseModel):
    project: ProjectMeta
    facts: list[Fact]
    intents: list[Intent]
    hints: list[Hint]


class CreateHintInline(BaseModel):
    content: str
    creator: str

    @field_validator("content", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateProjectRequest(BaseModel):
    title: str
    origin: str
    goal: str
    bootstrap_enabled: bool = True
    hints: list[CreateHintInline] | None = None

    @field_validator("title", "origin", "goal")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateHintRequest(BaseModel):
    content: str
    creator: str

    @field_validator("content", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CreateIntentRequest(BaseModel):
    from_: list[str] = Field(alias="from", min_length=1)
    description: str
    creator: str
    worker: str | None = None
    source_next: str | None = None

    model_config = {"populate_by_name": True}

    @field_validator("description", "creator", "worker")
    @classmethod
    def validate_non_empty_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("source_next")
    @classmethod
    def validate_source_next(cls, value: str | None) -> str | None:
        """可选的方向引用；给了就必须是 hypothesisId/next@N。"""
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        if not SOURCE_NEXT_RE.match(text):
            raise ValueError("source_next must look like <hypothesisId>/next@<N>")
        return text

    @field_validator("from_")
    @classmethod
    def validate_fact_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("fact ids must not be empty")
            cleaned.append(text)
        return cleaned


class HeartbeatRequest(BaseModel):
    worker: str
    phase_epoch: int | None = None

    @field_validator("worker")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReasonClaimRequest(BaseModel):
    worker: str
    trigger: str

    @field_validator("worker", "trigger")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class FactCommitRequest(BaseModel):
    description: str
    creator: str
    verification: Literal["unverified", "verified"] | None = None
    claim: Literal["unverified", "verified"] | None = None
    evidence: str | None = None
    promotion_rejected: str | None = None

    @field_validator("description", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("evidence", "promotion_rejected")
    @classmethod
    def empty_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None

    @field_validator("evidence")
    @classmethod
    def limit_evidence(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 2000:
            raise ValueError("evidence is too long")
        return value

    @field_validator("promotion_rejected")
    @classmethod
    def limit_promotion_reason(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 80:
            raise ValueError("promotion_rejected is too long")
        return value


class SupersedeRequest(BaseModel):
    reason: str
    ledger_revision: int = Field(ge=0)

    @field_validator("reason")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReviewLedgerRequest(BaseModel):
    ledger_revision: int = Field(ge=0)
    drop_advice_ids: list[str] = Field(default_factory=list)


class AdviseRequest(BaseModel):
    advice: Literal["continue", "reuse", "revalidate", "adjust"]
    note: str | None = None
    ledger_revision: int = Field(ge=0)

    @field_validator("note")
    @classmethod
    def validate_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        return text or None


class ConcludeRequest(BaseModel):
    worker: str
    description: str

    @field_validator("worker", "description")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class CompleteRequest(BaseModel):
    from_: list[str] = Field(alias="from", min_length=1)
    description: str
    worker: str

    model_config = {"populate_by_name": True}

    @field_validator("description", "worker")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("from_")
    @classmethod
    def validate_fact_ids(cls, value: list[str]) -> list[str]:
        cleaned = []
        for item in value:
            text = item.strip()
            if not text:
                raise ValueError("fact ids must not be empty")
            cleaned.append(text)
        return cleaned


class ConcludeResponse(BaseModel):
    fact: Fact
    intent: Intent


class UpdateProjectStatusRequest(BaseModel):
    status: Literal["active", "stopped"]


class UpdateProjectTitleRequest(BaseModel):
    title: str

    @field_validator("title")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReopenRequest(BaseModel):
    description: str
    creator: str

    @field_validator("description", "creator")
    @classmethod
    def validate_non_empty_text(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text


class ReopenResponse(BaseModel):
    project: ProjectMeta
    fact: Fact
    intent: Intent
