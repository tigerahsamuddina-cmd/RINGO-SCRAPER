from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class InvitationCreate(BaseModel):
    email: EmailStr
    role: Literal["cofounder", "member"] = "member"


class InvitationAccept(BaseModel):
    token: str = Field(min_length=30, max_length=128)
    display_name: str = Field(min_length=2, max_length=100)
    password: str = Field(min_length=12, max_length=128)


class UserRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    display_name: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None


class InvitationCreated(BaseModel):
    email: str
    role: str
    token: str
    expires_at: datetime


class InvitationRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: str
    expires_at: datetime
    created_at: datetime
