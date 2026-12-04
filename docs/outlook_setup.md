# Outlook (Microsoft Graph) setup

MailOS reads Outlook.com / Microsoft 365 mail through Microsoft Graph with delegated OAuth.

## 1. Register an Azure app
1. Azure portal → Microsoft Entra ID → App registrations → New registration.
2. Supported account types: **Accounts in any organizational directory and personal Microsoft accounts**
   (matches `MS_TENANT=common`). Use a tenant id instead to restrict to one organization.
3. Redirect URI (platform **Web**): `<frontend origin>/outlook/callback` for every origin you serve, e.g.
   `http://localhost:3000/outlook/callback` and `https://www.mailos.in/outlook/callback`. The frontend sends
   `window.location.origin + /outlook/callback`, so it must match a registered URI exactly.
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
User-facing: Dashboard → Settings → *Outlook / Microsoft 365* → **Connect Outlook**
(`frontend/components/outlook-connection.tsx`, `frontend/app/outlook/callback/page.tsx`, `frontend/lib/outlook.ts`).

1. Frontend: `GET /api/v1/outlook/auth-url?redirect_uri=…[&write_access=true]` → browser goes to Microsoft.
2. Microsoft redirects to `/outlook/callback?code=…&state=…`.
3. Callback page: `POST /api/v1/outlook/callback {code, state, redirect_uri, replace_gmail}` → stores tokens,
   sets `user.provider = "outlook"`. The code is removed from the address bar immediately.
4. `GET /api/v1/outlook/status`, `DELETE /api/v1/outlook/disconnect` (switches the account back to Gmail).

One mailbox per user for now. Every account signs in with Google, so every account has a Gmail credential:
the first callback returns `409 {detail: {code: "gmail_connected"}}` **before** the code is used, the callback page
asks the user to confirm, then re-sends the same code with `replace_gmail: true`. Emails analyzed from Gmail stay
in the dashboard but can't be labelled or cleaned through Outlook.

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
