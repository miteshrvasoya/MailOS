import uuid
from datetime import datetime
from typing import Optional, List, TYPE_CHECKING
from sqlmodel import Field, SQLModel, Relationship

if TYPE_CHECKING:
    from .email import EmailInsight
    from .rule import Rule
    from .preference import UserIntentPreference
    from .action import EmailAction
    from .mail_label import MailLabel
    from .google_credential import GoogleCredential
    from .category import Category
    from .snoozed_email import SnoozedEmail
    from .digest import Digest
    from .task import Task
    from .auto_clean_rule import AutoCleanRule



class User(SQLModel, table=True):
    id: uuid.UUID = Field(default_factory=uuid.uuid4, primary_key=True, index=True)
    email: str = Field(unique=True, index=True)
    full_name: Optional[str] = None
    is_active: bool = Field(default=True)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    
    # Action Mode Settings
    action_mode: str = Field(default="review_first") # "auto_apply" or "review_first"
    confidence_threshold: float = Field(default=0.85) # 0.0 to 1.0
    auto_create_events: bool = Field(default=False) # Whether AI extracted dates auto-create Calendar Events
    
    # Label Settings
    label_prefix: str = Field(default="MailOS")  # Prefix for Gmail labels, e.g. "MailOS/Work"
    apply_prefix_to_existing: bool = Field(default=False)  # When changing prefix, also rename existing labels
    enable_label_colors: bool = Field(default=True)  # Assign random colors to new Gmail labels
    
    # Gmail Integration
    # gmail_scopes removed in favor of GoogleCredential table
    
    # Onboarding State
    onboarding_step: str = Field(default="welcome") # welcome, mode_selection, category_selection, preview, confirm, completed
    onboarding_completed: bool = Field(default=False)
    selected_categories: Optional[str] = None # JSON string of selected categories
    
    # Sync State
    provider: str = Field(default="gmail")  # Mail provider key (see services/mail_provider.py)
    sync_cursor: Optional[str] = Field(default=None) # Opaque incremental-sync cursor (Gmail historyId, Graph deltaLink, ...)
    last_sync_at: Optional[datetime] = Field(default=None) # Timestamp of last successful sync
    auto_fetch_enabled: bool = Field(default=True) # Whether background cron should fetch emails
    sync_interval_minutes: int = Field(default=60) # How often to fetch emails (in minutes)

    # Digest Settings
    digest_enabled: bool = Field(default=True)
    digest_frequency: str = Field(default="daily")  # "daily" or "weekly"
    # Stored as "HH:MM" (24h) in user's local preference; scheduling can interpret as needed
    digest_time_local: Optional[str] = Field(default="09:00")

    # Relationships
    email_insights: List["EmailInsight"] = Relationship(back_populates="user")
    rules: List["Rule"] = Relationship(back_populates="user")
    intent_preferences: List["UserIntentPreference"] = Relationship(back_populates="user")
    actions: List["EmailAction"] = Relationship(back_populates="user")
    mail_labels: List["MailLabel"] = Relationship(back_populates="user")
    google_credential: Optional["GoogleCredential"] = Relationship(back_populates="user")
    categories: List["Category"] = Relationship(back_populates="user")
    snoozed_emails: List["SnoozedEmail"] = Relationship(back_populates="user")
    digests: List["Digest"] = Relationship(back_populates="user")
    tasks: List["Task"] = Relationship(back_populates="user")
    auto_clean_rules: List["AutoCleanRule"] = Relationship(back_populates="user")


