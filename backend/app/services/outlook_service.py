"""
Outlook / Microsoft 365 / Outlook.com provider, via Microsoft Graph (v1.0).

Mapping onto the MailProvider contract:
  * label            -> Outlook *category* (applied by display name, so the label id
                        returned by ensure_label() is the category name).
  * sync cursor      -> Graph delta `@odata.deltaLink` on the Inbox (a full URL).
  * thread_id        -> `conversationId`.
  * message ids      -> *immutable* ids (Prefer: IdType="ImmutableId"), so ids survive
                        a move to Archive / Deleted Items.

Known Graph limitations (see the individual methods):
  * Category display names cannot be changed, so rename_label_prefix() cannot rename.
  * The first delta pass walks the whole inbox, so get_profile() is O(inbox size).
"""
import logging
import re
import time
import urllib.parse
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from sqlmodel import Session, select

from app.core.config import settings
from app.models.email import EmailInsight
from app.models.mail_label import MailLabel
from app.models.outlook_credential import OutlookCredential
from app.models.user import User
from app.services.mail_provider import HistoryExpiredError, MailProvider

logger = logging.getLogger(__name__)

GRAPH_BASE = "https://graph.microsoft.com/v1.0"
LOGIN_BASE = "https://login.microsoftonline.com"

# Scopes. Read-only is the default; write is requested only when the user opts in
# to labelling / auto-clean (mirrors the Gmail readonly -> modify split).
SCOPES_READ = ["offline_access", "User.Read", "Mail.Read"]
SCOPES_WRITE = ["offline_access", "User.Read", "Mail.ReadWrite", "MailboxSettings.ReadWrite"]

MESSAGE_SELECT = "id,conversationId,subject,from,receivedDateTime,bodyPreview,body"
MAX_BODY_CHARS = 5000
MAX_RETRIES = 4
MAX_BACKOFF_SECONDS = 30
TOKEN_EXPIRY_SKEW = timedelta(seconds=60)


class OutlookAuthError(Exception):
    """The Microsoft account must be reconnected (token revoked / expired)."""


# ─── OAuth helpers (used by the API endpoints) ────────────────────

def _token_url() -> str:
    return f"{LOGIN_BASE}/{settings.MS_TENANT}/oauth2/v2.0/token"


def build_authorize_url(state: str, redirect_uri: str, write_access: bool = False) -> str:
    scopes = SCOPES_WRITE if write_access else SCOPES_READ
    params = {
        "client_id": settings.MS_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "response_mode": "query",
        "scope": " ".join(scopes),
        "state": state,
    }
    return f"{LOGIN_BASE}/{settings.MS_TENANT}/oauth2/v2.0/authorize?{urllib.parse.urlencode(params)}"


def _token_request(data: Dict[str, str], http: Optional[httpx.Client] = None) -> Dict[str, Any]:
    payload = {
        "client_id": settings.MS_CLIENT_ID,
        "client_secret": settings.MS_CLIENT_SECRET,
        **data,
    }
    client = http or httpx.Client(timeout=30)
    try:
        resp = client.post(_token_url(), data=payload)
    finally:
        if http is None:
            client.close()
    body = resp.json() if resp.content else {}
    if resp.status_code != 200:
        err = body.get("error", resp.status_code)
        desc = body.get("error_description", "")
        if err in ("invalid_grant", "interaction_required"):
            raise OutlookAuthError(f"Microsoft token request rejected ({err}); reconnect Outlook")
        raise RuntimeError(f"Microsoft token request failed ({err}): {desc[:200]}")
    return body


def exchange_code(code: str, redirect_uri: str, http: Optional[httpx.Client] = None) -> Dict[str, Any]:
    return _token_request(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}, http
    )


def _expiry_from(token_response: Dict[str, Any]) -> datetime:
    seconds = int(token_response.get("expires_in", 3600))
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(tzinfo=None)


def _parse_graph_datetime(value: Optional[str]) -> Optional[datetime]:
    """Graph returns e.g. 2026-12-04T03:00:00Z, sometimes with 7 fractional digits."""
    if not value:
        return None
    value = re.sub(r"(\.\d{6})\d+", r"\1", value).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        logger.warning("OutlookService: unparseable datetime %r", value)
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class OutlookService(MailProvider):
    name = "outlook"

    def __init__(
        self,
        user: User,
        db: Session,
        http_client: Optional[httpx.Client] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        super().__init__(user, db)
        self._http = http_client or httpx.Client(timeout=30)
        self._sleep = sleep
        self._cred = self._load_credential()

    # ── Auth ──────────────────────────────────────────────────

    def _load_credential(self) -> OutlookCredential:
        cred = self.db.exec(
            select(OutlookCredential).where(OutlookCredential.user_id == self.user.id)
        ).first()
        if not cred:
            raise OutlookAuthError("User not connected to Outlook")
        return cred

    def _access_token(self) -> str:
        cred = self._cred
        if cred.expiry and cred.expiry - TOKEN_EXPIRY_SKEW > datetime.now(timezone.utc).replace(tzinfo=None):
            return cred.access_token
        return self._refresh_token()

    def _refresh_token(self) -> str:
        cred = self._cred
        if not cred.refresh_token:
            raise OutlookAuthError("No refresh token stored; reconnect Outlook")
        tokens = _token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": cred.refresh_token,
                "scope": cred.scopes or " ".join(SCOPES_READ),
            },
            self._http,
        )
        cred.access_token = tokens["access_token"]
        # Microsoft rotates refresh tokens; keep the new one when provided.
        cred.refresh_token = tokens.get("refresh_token") or cred.refresh_token
        cred.expiry = _expiry_from(tokens)
        cred.updated_at = datetime.utcnow()
        self.db.add(cred)
        self.db.commit()
        logger.info("OutlookService: refreshed access token for user %s", self.user.id)
        return cred.access_token

    # ── HTTP ──────────────────────────────────────────────────

    def _headers(self, extra_prefer: Optional[str] = None) -> Dict[str, str]:
        prefer = ['IdType="ImmutableId"', 'outlook.body-content-type="text"']
        if extra_prefer:
            prefer.append(extra_prefer)
        return {
            "Authorization": f"Bearer {self._access_token()}",
            "Prefer": ", ".join(prefer),
        }

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Optional[Dict[str, Any]] = None,
        extra_prefer: Optional[str] = None,
    ) -> httpx.Response:
        """One Graph call with 429/5xx backoff and a single 401 token refresh."""
        if not url.startswith("http"):
            url = f"{GRAPH_BASE}{url}"
        refreshed = False
        for attempt in range(MAX_RETRIES + 1):
            resp = self._http.request(
                method, url, params=params, json=json, headers=self._headers(extra_prefer)
            )
            if resp.status_code == 401 and not refreshed:
                refreshed = True
                self._refresh_token()
                continue
            if resp.status_code in (429, 503, 504) and attempt < MAX_RETRIES:
                try:
                    wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                except ValueError:
                    wait = 2 ** attempt
                logger.warning("OutlookService: %s from Graph, retrying in %.0fs", resp.status_code, wait)
                self._sleep(min(wait, MAX_BACKOFF_SECONDS))
                continue
            return resp
        return resp  # pragma: no cover

    def _get_json(self, url: str, **kw) -> Dict[str, Any]:
        resp = self._request("GET", url, **kw)
        resp.raise_for_status()
        return resp.json()

    # ── Message parsing ───────────────────────────────────────

    @staticmethod
    def _format_sender(from_field: Optional[Dict[str, Any]]) -> str:
        addr = (from_field or {}).get("emailAddress") or {}
        email_addr, name = addr.get("address"), addr.get("name")
        if email_addr and name and name != email_addr:
            return f"{name} <{email_addr}>"
        return email_addr or name or "(Unknown Sender)"

    def _parse_message(self, msg: Dict[str, Any]) -> Dict[str, Any]:
        snippet = msg.get("bodyPreview") or ""
        content = ((msg.get("body") or {}).get("content") or "").strip()
        return {
            "provider_message_id": msg["id"],
            "thread_id": msg.get("conversationId"),
            "subject": msg.get("subject") or "(No Subject)",
            "sender": self._format_sender(msg.get("from")),
            "sent_at": _parse_graph_datetime(msg.get("receivedDateTime")),
            "snippet": snippet,
            "body": content[:MAX_BODY_CHARS] or snippet,
        }

    def _paged(self, url: str, params: Optional[Dict[str, Any]] = None, max_pages: int = 50):
        """Yield (page_json) following @odata.nextLink."""
        for _ in range(max_pages):
            page = self._get_json(url, params=params)
            yield page
            url = page.get("@odata.nextLink")
            params = None  # nextLink already carries the query
            if not url:
                return

    # ── Reading ───────────────────────────────────────────────

    def fetch_preview_emails(self, limit: int = 50) -> List[Dict[str, Any]]:
        since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {
            "$top": min(limit, 100),
            "$select": MESSAGE_SELECT,
            "$filter": f"receivedDateTime ge {since}",
            "$orderby": "receivedDateTime desc",
        }
        page = self._get_json("/me/mailFolders/inbox/messages", params=params)
        return [self._parse_message(m) for m in page.get("value", [])][:limit]

    def fetch_all_missing_emails(self) -> List[Dict[str, Any]]:
        """Page through the inbox newest-first until a page is mostly already stored."""
        params = {
            "$top": 100,
            "$select": MESSAGE_SELECT,
            "$orderby": "receivedDateTime desc",
        }
        missing: List[Dict[str, Any]] = []
        for page in self._paged("/me/mailFolders/inbox/messages", params, max_pages=20):
            batch = page.get("value", [])
            if not batch:
                break
            ids = [m["id"] for m in batch]
            existing = set(
                self.db.exec(
                    select(EmailInsight.provider_message_id).where(
                        EmailInsight.user_id == self.user.id,
                        EmailInsight.provider_message_id.in_(ids),
                    )
                ).all()
            )
            missing.extend(self._parse_message(m) for m in batch if m["id"] not in existing)
            if len(existing) > len(ids) * 0.8:
                logger.info("OutlookService: caught up (%d/%d already stored)", len(existing), len(ids))
                break
        return missing

    def _walk_delta(self, url: str, params: Optional[Dict[str, Any]] = None) -> Tuple[List[Dict[str, Any]], str]:
        """Follow a delta query to its end. Returns (messages, deltaLink)."""
        messages: List[Dict[str, Any]] = []
        delta_link: Optional[str] = None
        extra = "odata.maxpagesize=100"
        for _ in range(200):
            resp = self._request("GET", url, params=params, extra_prefer=extra)
            if resp.status_code == 410:
                raise HistoryExpiredError("Outlook delta token expired; full sync required")
            resp.raise_for_status()
            page = resp.json()
            messages.extend(m for m in page.get("value", []) if "@removed" not in m)
            delta_link = page.get("@odata.deltaLink")
            url = page.get("@odata.nextLink")
            params = None
            if not url:
                break
        if not delta_link:
            raise RuntimeError("Graph delta query ended without a deltaLink")
        return messages, delta_link

    def fetch_new_emails(self, cursor: str) -> Tuple[List[Dict[str, Any]], str]:
        # A cursor that isn't a Graph link (e.g. left over from Gmail) can't be used.
        if not cursor.startswith(GRAPH_BASE):
            raise HistoryExpiredError("Stored sync cursor is not an Outlook delta link")
        messages, new_cursor = self._walk_delta(cursor)
        return [self._parse_message(m) for m in messages], new_cursor

    def get_profile(self) -> Dict[str, Any]:
        """Return the mailbox address and a fresh sync cursor under 'historyId'.

        Graph has no cheap "current position" call for messages, so this walks the
        inbox delta once. The delta link encodes the $select used here, which is why
        it must match the fields fetch_new_emails() parses.
        """
        me = self._get_json("/me", params={"$select": "mail,userPrincipalName"})
        _, delta_link = self._walk_delta(
            "/me/mailFolders/inbox/messages/delta", params={"$select": MESSAGE_SELECT}
        )
        return {
            "emailAddress": me.get("mail") or me.get("userPrincipalName"),
            "historyId": delta_link,
        }

    # ── Labelling (categories; additive only) ─────────────────

    @staticmethod
    def _category_color(name: str) -> str:
        return f"preset{zlib.crc32(name.encode()) % 25}"

    def _cache_label_in_db(self, name: str, label_id: str) -> None:
        existing = self.db.exec(
            select(MailLabel).where(
                MailLabel.user_id == self.user.id, MailLabel.provider_label_id == label_id
            )
        ).first()
        if not existing:
            self.db.add(MailLabel(user_id=self.user.id, name=name, provider_label_id=label_id))
            self.db.commit()

    def ensure_label(self, name: str) -> str:
        cats = self._get_json("/me/outlook/masterCategories").get("value", [])
        for cat in cats:
            if cat.get("displayName", "").lower() == name.lower():
                self._cache_label_in_db(cat["displayName"], cat["displayName"])
                return cat["displayName"]
        color = self._category_color(name) if getattr(self.user, "enable_label_colors", False) else "none"
        resp = self._request(
            "POST", "/me/outlook/masterCategories", json={"displayName": name, "color": color}
        )
        resp.raise_for_status()
        created = resp.json()["displayName"]
        self._cache_label_in_db(created, created)
        logger.info("OutlookService: created category %r", created)
        return created

    def apply_label(self, message_id: str, label_id: str) -> None:
        """Add a category to a message, keeping its existing categories."""
        path = f"/me/messages/{urllib.parse.quote(message_id, safe='')}"
        current = self._get_json(path, params={"$select": "categories"}).get("categories", [])
        if label_id in current:
            return
        resp = self._request("PATCH", path, json={"categories": [*current, label_id]})
        resp.raise_for_status()
        logger.info("OutlookService: applied category %r to %s", label_id, message_id)

    def rename_label_prefix(self, old_prefix: str, new_prefix: str) -> Dict[str, Any]:
        """Graph does not allow changing a category's displayName, so this cannot rename.

        It creates the new-prefix categories so future labelling uses them, leaves the
        old ones (and the messages already tagged with them) untouched, and reports
        every old category as not renamed.
        """
        details: List[str] = []
        failed = 0
        cats = self._get_json("/me/outlook/masterCategories").get("value", [])
        for cat in cats:
            label = cat.get("displayName", "")
            if label.lower().startswith(f"{old_prefix.lower()}/"):
                new_name = f"{new_prefix}{label[len(old_prefix):]}"
                try:
                    self.ensure_label(new_name)
                    details.append(
                        f"Not renamed: {label} (Outlook can't rename categories); created {new_name}"
                    )
                except Exception as e:
                    details.append(f"Failed: {label} — {e}")
                failed += 1
        return {"renamed": 0, "failed": failed, "details": details}

    # ── Auto-clean actions ────────────────────────────────────

    def _message_action(self, message_id: str, action: str, body: Optional[Dict[str, Any]], verb: str) -> bool:
        path = f"/me/messages/{urllib.parse.quote(message_id, safe='')}/{action}"
        try:
            resp = self._request("POST", path, json=body)
            resp.raise_for_status()
            logger.info("OutlookService: %s message %s for user %s", verb, message_id, self.user.id)
            return True
        except Exception as e:
            logger.error("OutlookService: failed to %s message %s: %s", verb, message_id, e)
            return False

    def archive_message(self, message_id: str) -> bool:
        return self._message_action(message_id, "move", {"destinationId": "archive"}, "archived")

    def trash_message(self, message_id: str) -> bool:
        return self._message_action(message_id, "move", {"destinationId": "deleteditems"}, "trashed")

    def delete_message(self, message_id: str) -> bool:
        return self._message_action(message_id, "permanentDelete", None, "permanently deleted")

    # ── Misc ──────────────────────────────────────────────────

    @classmethod
    def message_url(cls, thread_id: str) -> str:
        # Graph's conversationId isn't a deep-linkable item id, so link to the inbox.
        return "https://outlook.office.com/mail/inbox"
