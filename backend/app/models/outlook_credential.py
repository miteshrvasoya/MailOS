import uuid
from datetime import datetime
from typing import Optional
from sqlmodel import Field, SQLModel


class OutlookCredential(SQLModel, table=True):
    """OAuth tokens for a Microsoft account (Microsoft Graph, delegated)."""
    __tablename__ = "outlook_credential"

    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True, index=True)
    user_id: uuid.UUID = Field(foreign_key="user.id", index=True, unique=True)

    access_token: str
    refresh_token: Optional[str] = None
    scopes: str = ""  # space-separated
    expiry: Optional[datetime] = None  # naive UTC, like the other credential tables
    account_email: Optional[str] = None

    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
