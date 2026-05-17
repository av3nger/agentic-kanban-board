"""Request/response schemas; mirror what the frontend api.ts expects.

Response payloads are typed dicts produced by ``app.db.reads``; this file
holds only the request models.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from app.db.enums import CommentAuthorType, WorkItemStatus


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    description: str | None = None
    repo_path: str | None = None
    base_branch: str | None = None
    agent_write_access_enabled: bool = False


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = None
    repo_path: str | None = None
    base_branch: str | None = None
    agent_write_access_enabled: bool | None = None


class WorkItemCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str | None = None
    status: WorkItemStatus = WorkItemStatus.BACKLOG


class WorkItemUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    status: WorkItemStatus | None = None
    execution_brief: str | None = None
    current_agent_status: str | None = None
    latest_event_summary: str | None = None
    max_review_rounds: int | None = Field(default=None, ge=0, le=2)


class WorkItemMove(BaseModel):
    status: WorkItemStatus


class CommentCreate(BaseModel):
    author_type: CommentAuthorType = CommentAuthorType.HUMAN
    body: str = Field(min_length=1)


class ApprovalRequest(BaseModel):
    comment: str | None = None


class AnswerQuestionsRequest(BaseModel):
    answer: str = Field(min_length=1)


class RejectRequest(BaseModel):
    comment: str = Field(min_length=1)
