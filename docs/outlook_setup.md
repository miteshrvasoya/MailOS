# Outlook (Microsoft Graph) setup

MailOS reads Outlook.com / Microsoft 365 mail through Microsoft Graph with delegated OAuth.

## 1. Register an Azure app
1. Azure portal → Microsoft Entra ID → App registrations → New registration.
2. Supported account types: **Accounts in any organizational directory and personal Microsoft accounts**
   (matches `MS_TENANT=common`). Use a tenant id instead to restrict to one organization.
3. Redirect URI (platform **Web**): the frontend callback page, e.g. `http://localhost:3000/outlook/callback`
   and your production URL.
4. Certificates & secrets → New client secret. Copy the **value** (shown once).
5. API permissions → Microsoft Graph → *Delegated*: `offline_access`, `User.Read`, `Mail.Read`,
   `Mail.ReadWrite`, `MailboxSettings.ReadWrite`.
   Read-only sign-in requests only `Mail.Read`; the write scopes are requested only when the user
   opts in to labelling / auto-clean (`GET /api/v1/outlook/auth-url?write_access=true`).

## 2. Backend environment
| Variable | Value |
|---|---|
| `MS_CLIENT_ID` | Application (client) id |
| `MS_CLIENT_SECRET` | Client secret value |
| `MS_TENANT` | `common` (default), `organizations`, `consumers`, or a tenant id |
| `MS_REDIRECT_URI` | Must exactly match a redirect URI registered above |

## 3. Flow
1. Frontend: `GET /api/v1/outlook/auth-url[?write_access=true]` → redirect the browser to `url`.
2. Microsoft redirects to the callback page with `code` and `state`.
3. Frontend: `POST /api/v1/outlook/callback {code, state}` → stores tokens, sets `user.provider = "outlook"`.
4. `GET /api/v1/outlook/status`, `DELETE /api/v1/outlook/disconnect`.

One mailbox per user for now: connecting Outlook while a Gmail account is connected returns 409.

## Behaviour differences from Gmail
- Labels are Outlook **categories**, applied additively by name.
- Categories can't be renamed through Graph, so changing the label prefix creates new categories
  and leaves existing messages on the old ones.
- Incremental sync uses Graph delta links on the Inbox; the first `get_profile()` walks the inbox once.
- No push notifications yet (Gmail uses Pub/Sub); Outlook syncs via the background poller.

## Tests
```bash
cd backend && python -m pytest tests -q
```
