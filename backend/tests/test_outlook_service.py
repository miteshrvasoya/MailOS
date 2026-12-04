import json
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401  (register tables)
from app.api.v1.endpoints.outlook import make_state, verify_state
from app.models.mail_label import MailLabel
from app.models.outlook_credential import OutlookCredential
from app.models.user import User
from app.services.mail_provider import HistoryExpiredError, MailProvider, get_provider
from app.services.outlook_service import GRAPH_BASE, OutlookAuthError, OutlookService


@pytest.fixture()
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture()
def user(db):
    u = User(email="o@example.com", provider="outlook", enable_label_colors=False)
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _cred(db, user, *, expired=False, refresh="r1"):
    expiry = datetime.utcnow() + (timedelta(minutes=-5) if expired else timedelta(hours=1))
    c = OutlookCredential(
        user_id=user.id, access_token="tok", refresh_token=refresh,
        scopes="Mail.ReadWrite offline_access", expiry=expiry,
    )
    db.add(c)
    db.commit()
    return c


def make_service(db, user, handler, **cred_kw):
    _cred(db, user, **cred_kw)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    sleeps = []
    svc = OutlookService(user, db, http_client=client, sleep=sleeps.append)
    svc.sleeps = sleeps
    return svc


def msg(i, **kw):
    base = {
        "id": f"id{i}", "conversationId": f"c{i}", "subject": f"Subj {i}",
        "from": {"emailAddress": {"name": "Ann", "address": "ann@x.com"}},
        "receivedDateTime": "2026-12-04T03:00:00.1234567Z",
        "bodyPreview": "preview", "body": {"contentType": "text", "content": "full body"},
    }
    base.update(kw)
    return base


# ── contract / registry ──────────────────────────────────────

def test_implements_contract_and_registry(db, user):
    assert not OutlookService.__abstractmethods__
    _cred(db, user)
    assert isinstance(get_provider(user, db), OutlookService)
    assert issubclass(OutlookService, MailProvider)


def test_missing_credential_raises(db, user):
    with pytest.raises(OutlookAuthError):
        OutlookService(user, db)


# ── reading ──────────────────────────────────────────────────

def test_preview_parses_messages(db, user):
    seen = {}

    def handler(req):
        seen["prefer"] = req.headers["Prefer"]
        seen["auth"] = req.headers["Authorization"]
        seen["filter"] = req.url.params["$filter"]
        return httpx.Response(200, json={"value": [msg(1), msg(2, **{"from": None, "subject": None})]})

    out = make_service(db, user, handler).fetch_preview_emails(limit=50)
    assert [m["provider_message_id"] for m in out] == ["id1", "id2"]
    assert out[0]["sender"] == "Ann <ann@x.com>"
    assert out[0]["thread_id"] == "c1"
    assert out[0]["body"] == "full body" and out[0]["snippet"] == "preview"
    assert out[0]["sent_at"] == datetime(2026, 12, 4, 3, 0, 0, 123456, tzinfo=timezone.utc)
    assert out[1]["sender"] == "(Unknown Sender)" and out[1]["subject"] == "(No Subject)"
    assert 'IdType="ImmutableId"' in seen["prefer"]
    assert seen["auth"] == "Bearer tok"
    assert seen["filter"].startswith("receivedDateTime ge ")


def test_delta_follows_pages_skips_removed_and_returns_cursor(db, user):
    cursor = f"{GRAPH_BASE}/me/mailFolders/inbox/messages/delta?$deltatoken=abc"
    page2 = f"{GRAPH_BASE}/page2"
    new_cursor = f"{GRAPH_BASE}/me/mailFolders/inbox/messages/delta?$deltatoken=def"

    def handler(req):
        if str(req.url) == cursor:
            return httpx.Response(200, json={"value": [msg(1), {"id": "gone", "@removed": {"reason": "deleted"}}], "@odata.nextLink": page2})
        assert str(req.url) == page2
        return httpx.Response(200, json={"value": [msg(2)], "@odata.deltaLink": new_cursor})

    emails, cur = make_service(db, user, handler).fetch_new_emails(cursor)
    assert [e["provider_message_id"] for e in emails] == ["id1", "id2"]
    assert cur == new_cursor


def test_delta_410_means_history_expired(db, user):
    svc = make_service(db, user, lambda r: httpx.Response(410, json={"error": {"code": "syncStateNotFound"}}))
    with pytest.raises(HistoryExpiredError):
        svc.fetch_new_emails(f"{GRAPH_BASE}/delta?$deltatoken=old")


def test_foreign_cursor_forces_full_sync(db, user):
    svc = make_service(db, user, lambda r: pytest.fail("no request expected"))
    with pytest.raises(HistoryExpiredError):
        svc.fetch_new_emails("1234567")  # a Gmail historyId


def test_get_profile_returns_delta_link(db, user):
    final = f"{GRAPH_BASE}/delta?$deltatoken=zzz"

    def handler(req):
        if req.url.path.endswith("/me"):
            return httpx.Response(200, json={"mail": "o@example.com"})
        return httpx.Response(200, json={"value": [], "@odata.deltaLink": final})

    prof = make_service(db, user, handler).get_profile()
    assert prof == {"emailAddress": "o@example.com", "historyId": final}


def test_full_sync_skips_stored_and_stops_when_caught_up(db, user):
    from app.models.email import EmailInsight

    for i in range(1, 10):
        db.add(EmailInsight(user_id=user.id, provider_message_id=f"id{i}", sender="s",
                            sent_at=datetime.now(timezone.utc)))
    db.commit()
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, json={
            "value": [msg(i) for i in range(1, 11)],  # id1-9 stored, id10 new
            "@odata.nextLink": f"{GRAPH_BASE}/next",
        })

    out = make_service(db, user, handler).fetch_all_missing_emails()
    assert [m["provider_message_id"] for m in out] == ["id10"]
    assert len(calls) == 1  # 9/10 overlap > 80% -> stop paging


# ── resilience ───────────────────────────────────────────────

def test_429_honours_retry_after(db, user):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        if n["c"] == 1:
            return httpx.Response(429, headers={"Retry-After": "7"})
        return httpx.Response(200, json={"value": []})

    svc = make_service(db, user, handler)
    assert svc.fetch_preview_emails() == []
    assert svc.sleeps == [7.0]


def test_expired_token_is_refreshed_and_rotated(db, user):
    def handler(req):
        if "oauth2/v2.0/token" in str(req.url):
            body = dict(httpx.QueryParams(req.content.decode()))
            assert body["grant_type"] == "refresh_token" and body["refresh_token"] == "r1"
            return httpx.Response(200, json={"access_token": "new", "refresh_token": "r2", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer new"
        return httpx.Response(200, json={"value": []})

    svc = make_service(db, user, handler, expired=True)
    svc.fetch_preview_emails()
    cred = db.exec(select(OutlookCredential)).one()
    assert cred.access_token == "new" and cred.refresh_token == "r2"


def test_401_triggers_one_refresh_then_retries(db, user):
    state = {"api": 0}

    def handler(req):
        if "oauth2/v2.0/token" in str(req.url):
            return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})
        state["api"] += 1
        if state["api"] == 1:
            return httpx.Response(401)
        assert req.headers["Authorization"] == "Bearer fresh"
        return httpx.Response(200, json={"value": []})

    make_service(db, user, handler).fetch_preview_emails()
    assert state["api"] == 2


def test_revoked_refresh_token_raises_auth_error(db, user):
    def handler(req):
        return httpx.Response(400, json={"error": "invalid_grant", "error_description": "revoked"})

    svc = make_service(db, user, handler, expired=True)
    with pytest.raises(OutlookAuthError):
        svc.fetch_preview_emails()


# ── labelling ────────────────────────────────────────────────

def test_ensure_label_reuses_existing_case_insensitively(db, user):
    def handler(req):
        assert req.method == "GET"
        return httpx.Response(200, json={"value": [{"displayName": "MailOS/Job"}]})

    svc = make_service(db, user, handler)
    assert svc.ensure_label("mailos/job") == "MailOS/Job"
    assert db.exec(select(MailLabel)).one().provider_label_id == "MailOS/Job"


def test_ensure_label_creates_when_missing(db, user):
    posted = {}

    def handler(req):
        if req.method == "POST":
            posted.update(json.loads(req.content))
            return httpx.Response(201, json={"displayName": posted["displayName"]})
        return httpx.Response(200, json={"value": []})

    assert make_service(db, user, handler).ensure_label("MailOS/Finance") == "MailOS/Finance"
    assert posted == {"displayName": "MailOS/Finance", "color": "none"}


def test_apply_label_is_additive_and_idempotent(db, user):
    patched = []

    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json={"categories": ["Red category"]})
        patched.append(json.loads(req.content))
        return httpx.Response(200, json={})

    svc = make_service(db, user, handler)
    svc.apply_label("a/b=", "MailOS/Job")
    assert patched == [{"categories": ["Red category", "MailOS/Job"]}]

    patched.clear()

    def handler2(req):
        return httpx.Response(200, json={"categories": ["MailOS/Job"]})

    svc._http = httpx.Client(transport=httpx.MockTransport(handler2))
    svc.apply_label("x", "MailOS/Job")
    assert patched == []  # already tagged -> no PATCH


def test_message_ids_are_url_encoded(db, user):
    paths = []

    def handler(req):
        paths.append(req.url.raw_path.decode())
        return httpx.Response(200, json={"categories": []}) if req.method == "GET" else httpx.Response(200, json={})

    make_service(db, user, handler).apply_label("AAMk/+=", "L")
    assert paths[0].startswith("/v1.0/me/messages/AAMk%2F%2B%3D")


def test_rename_prefix_reports_unsupported(db, user):
    def handler(req):
        if req.method == "POST":
            return httpx.Response(201, json={"displayName": json.loads(req.content)["displayName"]})
        return httpx.Response(200, json={"value": [{"displayName": "Old/Work"}, {"displayName": "Other"}]})

    res = make_service(db, user, handler).rename_label_prefix("Old", "New")
    assert res["renamed"] == 0 and res["failed"] == 1
    assert "New/Work" in res["details"][0]


# ── auto-clean actions ───────────────────────────────────────

@pytest.mark.parametrize("method,expected_path,expected_body", [
    ("archive_message", "/move", {"destinationId": "archive"}),
    ("trash_message", "/move", {"destinationId": "deleteditems"}),
    ("delete_message", "/permanentDelete", None),
])
def test_cleanup_actions(db, user, method, expected_path, expected_body):
    seen = {}

    def handler(req):
        seen["path"] = req.url.path
        seen["body"] = json.loads(req.content) if req.content else None
        return httpx.Response(200, json={})

    assert getattr(make_service(db, user, handler), method)("m1") is True
    assert seen["path"].endswith(f"/me/messages/m1{expected_path}")
    assert seen["body"] == expected_body


def test_cleanup_failure_returns_false(db, user):
    assert make_service(db, user, lambda r: httpx.Response(404, json={})).archive_message("m1") is False


# ── OAuth state (CSRF) ───────────────────────────────────────

def test_state_roundtrip_and_tamper():
    uid = uuid.uuid4()
    s = make_state(uid, now=1000)
    assert verify_state(s, uid, now=1100)
    assert not verify_state(s, uuid.uuid4(), now=1100)       # wrong user
    assert not verify_state(s, uid, now=1000 + 601)          # expired
    assert not verify_state(s[:-1] + ("0" if s[-1] != "0" else "1"), uid, now=1100)  # bad signature
    assert not verify_state("garbage", uid)


# ── endpoints (callback / status) ────────────────────────────

@pytest.fixture()
def client(db, user):
    from unittest import mock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import deps
    from app.api.v1.endpoints import outlook as outlook_ep

    app = FastAPI()
    app.include_router(outlook_ep.router, prefix="/outlook")
    app.dependency_overrides[deps.get_db] = lambda: db
    app.dependency_overrides[deps.get_current_user] = lambda: user
    tokens = {"access_token": "AT", "refresh_token": "RT", "expires_in": 3600, "scope": "Mail.Read offline_access"}
    with mock.patch("app.services.outlook_service._token_request", return_value=tokens) as tr, \
         mock.patch("app.api.v1.endpoints.outlook.httpx.get", return_value=mock.Mock(json=lambda: {"mail": "o@outlook.com"})):
        c = TestClient(app)
        c.token_request = tr
        yield c


def test_callback_rejects_bad_state(client):
    r = client.post("/outlook/callback", json={"code": "c", "state": "nope"})
    assert r.status_code == 400
    client.token_request.assert_not_called()


def test_callback_connects_and_switches_provider(client, db, user):
    user.provider = "gmail"
    db.add(user)
    db.commit()
    r = client.post("/outlook/callback", json={"code": "c", "state": make_state(user.id)})
    assert r.status_code == 200 and r.json() == {"connected": True, "email": "o@outlook.com"}
    db.refresh(user)
    assert user.provider == "outlook" and user.sync_cursor is None
    st = client.get("/outlook/status").json()
    assert st["connected"] and st["active"] and st["email"] == "o@outlook.com"
    assert st["write_access"] is False  # only Mail.Read granted


def test_gmail_connected_requires_confirmation_and_keeps_code_unspent(client, db, user):
    from app.models.google_credential import GoogleCredential

    user.provider = "gmail"
    sync = "H123"
    user.sync_cursor = sync
    db.add(user)
    db.add(GoogleCredential(user_id=user.id, access_token="x", scopes="s"))
    db.commit()

    body = {"code": "c", "state": make_state(user.id)}
    r = client.post("/outlook/callback", json=body)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "gmail_connected"
    client.token_request.assert_not_called()   # code not consumed
    db.refresh(user)
    assert user.provider == "gmail" and user.sync_cursor == sync  # nothing changed

    r = client.post("/outlook/callback", json={**body, "replace_gmail": True})
    assert r.status_code == 200
    db.refresh(user)
    assert user.provider == "outlook" and user.sync_cursor is None


def test_disconnect_restores_gmail(client, db, user):
    client.post("/outlook/callback", json={"code": "c", "state": make_state(user.id), "replace_gmail": True})
    assert client.delete("/outlook/disconnect").json() == {"connected": False}
    db.refresh(user)
    assert user.provider == "gmail"
    assert client.get("/outlook/status").json()["connected"] is False
