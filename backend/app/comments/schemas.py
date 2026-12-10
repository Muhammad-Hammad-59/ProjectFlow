"""Request and response models for comments on tasks."""
import uuid
from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints

from app.projects.schemas import NO_NUL

# Mentions are written in the body as @[<user id>]; the service finds them there.
CommentBody = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=10000, pattern=NO_NUL),
]


class CommentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: CommentBody


class CommentUpdate(BaseModel):
    """Only the author can edit, so there is no `version`: the last save wins."""

    model_config = ConfigDict(extra="forbid")

    body: CommentBody


class CommentPersonOut(BaseModel):
    user_id: uuid.UUID
    full_name: str


class CommentOut(BaseModel):
    id: uuid.UUID
    author: CommentPersonOut | None  # None once the author's account is deleted
    body: str
    # People mentioned in the body who are still in the workspace. The UI shows any other
    # @[id] in the body as "@former member".
    mentions: list[CommentPersonOut]
    created_at: datetime
    edited_at: datetime | None
    # Only decide what the UI shows; the server checks every write.
    can_edit: bool
    can_delete: bool
