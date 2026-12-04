"""
Provider-neutral mail interface.

Everything outside a concrete provider module (sync, classification, auto-clean,
action approval) should depend on `MailProvider` and obtain an instance through
`get_provider(user, db)`, never import `GmailService` directly.

Adding a provider (Outlook / Microsoft Graph, IMAP, ...):
  1. Subclass `MailProvider` in `app/services/<name>_service.py`.
  2. Register it in `_PROVIDERS` below.

Conventions every provider must follow:
  * Fetched messages are dicts with the keys: provider_message_id, thread_id, subject, sender, sent_at, snippet, body.
  * A "label" is the provider's closest equivalent: Gmail label, Outlook
    category, or IMAP folder/keyword. `ensure_label` returns an opaque id that
    is passed back to `apply_label`.
  * "Sync cursor" is opaque: Gmail historyId, Graph deltaLink, IMAP UIDVALIDITY+UID.
"""
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Tuple

from sqlmodel import Session

from app.models.user import User

DEFAULT_PROVIDER = "gmail"


class HistoryExpiredError(Exception):
    """Raised when the incremental sync cursor is no longer valid (full sync needed)."""


class MailProvider(ABC):
    """Operations MailOS needs from any mailbox."""

    #: Short registry key, e.g. "gmail", "outlook", "imap".
    name: str = ""

    def __init__(self, user: User, db: Session):
        self.user = user
        self.db = db

    # ── Reading ───────────────────────────────────────────────
    @abstractmethod
    def fetch_preview_emails(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Recent emails (last ~7 days) for onboarding preview."""

    @abstractmethod
    def fetch_all_missing_emails(self) -> List[Dict[str, Any]]:
        """Inbox emails not yet stored locally (full sync)."""

    @abstractmethod
    def fetch_new_emails(self, cursor: str) -> Tuple[List[Dict[str, Any]], str]:
        """Incremental sync. Returns (emails, new_cursor).
        Raises HistoryExpiredError if the cursor is stale."""

    @abstractmethod
    def get_profile(self) -> Dict[str, Any]:
        """Mailbox profile. Must include 'historyId' (the current sync cursor;
        the key keeps its Gmail name for now, stored in User.sync_cursor)."""

    # ── Labelling (non-destructive) ───────────────────────────
    @abstractmethod
    def ensure_label(self, name: str) -> str:
        """Create the label if missing; return its provider id."""

    @abstractmethod
    def apply_label(self, message_id: str, label_id: str) -> None:
        """Add a label to a message. Must never remove labels or move the message."""

    @abstractmethod
    def rename_label_prefix(self, old_prefix: str, new_prefix: str) -> Dict[str, Any]:
        """Rename all `old_prefix/*` labels. Returns {renamed, failed, details}."""

    # ── Auto-clean actions (destructive; opt-in via rules) ────
    @abstractmethod
    def archive_message(self, message_id: str) -> bool: ...

    @abstractmethod
    def trash_message(self, message_id: str) -> bool: ...

    @abstractmethod
    def delete_message(self, message_id: str) -> bool: ...

    # ── Misc ──────────────────────────────────────────────────
    @classmethod
    @abstractmethod
    def message_url(cls, thread_id: str) -> str:
        """Deep link to a conversation in the provider's web UI."""


def _registry() -> Dict[str, type]:
    # Imported lazily to avoid circular imports and optional-dependency cost.
    from app.services.gmail_service import GmailService
    from app.services.outlook_service import OutlookService

    return {GmailService.name: GmailService, OutlookService.name: OutlookService}


def get_provider_class(user: User) -> type:
    """Provider class for this user, without needing live credentials."""
    key = (getattr(user, "provider", None) or DEFAULT_PROVIDER).lower()
    try:
        return _registry()[key]
    except KeyError:
        raise ValueError(f"Unsupported mail provider: {key!r}")


def get_provider(user: User, db: Session) -> MailProvider:
    """Return the provider implementation for this user (defaults to Gmail)."""
    return get_provider_class(user)(user, db)
