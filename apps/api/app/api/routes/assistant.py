"""RINGO AI assistant endpoints (chat + approved actions)."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import User
from app.services.ai import AIUnavailableError, ai_available
from app.services.assistant import execute_actions, run_assistant
from app.services.auth import get_current_user

router = APIRouter(prefix="/ai/assistant", tags=["assistant"])


class AssistantMessage(BaseModel):
    role: Literal["user", "assistant", "tool"]
    content: str = Field(max_length=6000)


class AssistantChatRequest(BaseModel):
    messages: list[AssistantMessage] = Field(min_length=1, max_length=40)
    campaign_id: int | None = None
    view: str | None = Field(default=None, max_length=40)


class AssistantAction(BaseModel):
    id: str | None = Field(default=None, max_length=20)
    tool: str = Field(max_length=40)
    args: dict[str, Any] = Field(default_factory=dict)


class AssistantExecuteRequest(BaseModel):
    actions: list[AssistantAction] = Field(min_length=1, max_length=10)
    created_campaign_id: int | None = None


@router.post("/chat")
def assistant_chat(
    payload: AssistantChatRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """One chat turn. Lookups run automatically; changes come back as proposals."""

    if not ai_available():
        raise HTTPException(
            status_code=503,
            detail="AI is not configured. Add a free GROQ_API_KEY or GEMINI_API_KEY to the API environment variables.",
        )
    if payload.messages[-1].role != "user":
        raise HTTPException(status_code=422, detail="The last message must come from the user.")
    context = {
        "campaign_id": payload.campaign_id,
        "view": payload.view,
        "user_name": (getattr(user, "display_name", None) or "").split(" ")[0] or None,
    }
    try:
        return run_assistant(db, [message.model_dump() for message in payload.messages], context)
    except AIUnavailableError as exc:
        raise HTTPException(
            status_code=503,
            detail="RINGO AI is busy or rate limited right now. Wait a minute and try again.",
        ) from exc


@router.post("/execute")
def assistant_execute(
    payload: AssistantExecuteRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Run actions the user approved in the chat, in order."""

    return execute_actions(
        db,
        background,
        [action.model_dump() for action in payload.actions],
        created_campaign_id=payload.created_campaign_id,
        user=user,
    )
