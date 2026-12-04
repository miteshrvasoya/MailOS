"""Outlook (Microsoft Graph) connection endpoints: authorize URL, OAuth callback, status, disconnect."""
import hashlib
import hmac
import logging
import time
import uuid
from datetime import datetime
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlmodel import Session, select

from app.api import deps
from app.core.config import settings
from app.models.google_credential import GoogleCredential
from app.models.outlook_credential import OutlookCredential
from app.models.user import User
from app.services import outlook_service
from app.services.outlook_service import OutlookAuthError

logger = logging.getLogger(__name__)
router = APIRouter()

STATE_TTL_SECONDS = 600


def _require_configured() -> None:
    if not (settings.MS_CLIENT_ID and settings.MS_CLIENT_SECRET):
        raise HTTPException(status_code=503, detail="Outlook integration is not configured")


def _sign(payload: str) -> str:
    return hmac.new(settings.MS_CLIENT_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def make_state(user_id: uuid.UUID, now: Optional[float] = None) -> str:
    payload = f"{user_id}.{int(now if now is not None else time.time())}"
    return f"{payload}.{_sign(payload)}"


def verify_state(state: str, user_id: uuid.UUID, now: Optional[float] = None) -> bool:
    """CSRF check: state must be signed by us, belong to this user and be fresh."""
    try:
        uid, ts, sig = state.rsplit(".", 2)
        ts_int = int(ts)
    except ValueError:
        return False
    if not hmac.compare_digest(sig, _sign(f"{uid}.{ts}")):
        return False
    if uid != str(user_id):
        return False
    return 0 <= (now if now is not None else time.time()) - ts_int <= STATE_TTL_SECONDS


@router.get("/auth-url")
def get_auth_url(
    write_access: bool = False,
    redirect_uri: Optional[str] = None,
    current_user: User = Depends(deps.get_current_user),
):
    _require_configured()
    url = outlook_service.build_authorize_url(
        state=make_state(current_user.id),
        redirect_uri=redirect_uri or settings.MS_REDIRECT_URI,
        write_access=write_access,
    )
    return {"url": url}


class CallbackRequest(BaseModel):
    code: str
    state: str
    redirect_uri: Optional[str] = None
    # Must be sent explicitly (after the user confirms) to switch an account that
    # currently syncs Gmail over to Outlook.
    replace_gmail: bool = False


@router.post("/callback")
def oauth_callback(
    req: CallbackRequest,
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    _require_configured()
    if not verify_state(req.state, current_user.id):
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state")

    # One mailbox per user for now: never silently switch away from Gmail. This check
    # runs before the code exchange, so the same code can be re-sent once confirmed.
    has_gmail = db.exec(
        select(GoogleCredential).where(GoogleCredential.user_id == current_user.id)
    ).first()
    if has_gmail and current_user.provider == "gmail" and not req.replace_gmail:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "gmail_connected",
                "message": "Gmail is currently connected. Confirm to sync Outlook instead.",
            },
        )

    redirect_uri = req.redirect_uri or settings.MS_REDIRECT_URI
    try:
        tokens = outlook_service.exchange_code(req.code, redirect_uri)
    except OutlookAuthError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error("[OUTLOOK] code exchange failed for %s: %s", current_user.id, e)
        raise HTTPException(status_code=502, detail="Could not complete Microsoft sign-in")

    account_email = None
    try:
        me = httpx.get(
            f"{outlook_service.GRAPH_BASE}/me?$select=mail,userPrincipalName",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
            timeout=30,
        ).json()
        account_email = me.get("mail") or me.get("userPrincipalName")
    except Exception as e:  # profile is nice-to-have
        logger.warning("[OUTLOOK] could not read profile: %s", e)

    cred = db.exec(
        select(OutlookCredential).where(OutlookCredential.user_id == current_user.id)
    ).first() or OutlookCredential(user_id=current_user.id, access_token="")
    cred.access_token = tokens["access_token"]
    cred.refresh_token = tokens.get("refresh_token") or cred.refresh_token
    cred.scopes = tokens.get("scope", "")
    cred.expiry = outlook_service._expiry_from(tokens)
    cred.account_email = account_email
    cred.updated_at = datetime.utcnow()
    db.add(cred)

    # Switch the user to Outlook and drop any cursor from another provider.
    current_user.provider = "outlook"
    current_user.sync_cursor = None
    db.add(current_user)
    db.commit()
    return {"connected": True, "email": account_email}


@router.get("/status")
def get_status(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    cred = db.exec(
        select(OutlookCredential).where(OutlookCredential.user_id == current_user.id)
    ).first()
    if not cred:
        return {"connected": False, "active": False, "write_access": False, "scopes": [], "email": None}
    scopes = cred.scopes.split() if cred.scopes else []
    return {
        "connected": True,
        "active": current_user.provider == "outlook",
        "write_access": any(s.lower() == "mail.readwrite" for s in scopes),
        "scopes": scopes,
        "email": cred.account_email,
    }


@router.delete("/disconnect")
def disconnect(
    db: Session = Depends(deps.get_db),
    current_user: User = Depends(deps.get_current_user),
):
    cred = db.exec(
        select(OutlookCredential).where(OutlookCredential.user_id == current_user.id)
    ).first()
    if cred:
        db.delete(cred)
    if current_user.provider == "outlook":
        current_user.provider = "gmail"
        current_user.sync_cursor = None
        db.add(current_user)
    db.commit()
    return {"connected": False}
