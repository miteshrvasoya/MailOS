import api from '@/lib/api'

export interface OutlookStatus {
  connected: boolean
  /** True when MailOS is currently syncing this Outlook mailbox. */
  active: boolean
  write_access: boolean
  scopes: string[]
  email: string | null
}

/** Must match a redirect URI registered in the Azure app exactly. */
export function outlookRedirectUri(): string {
  return `${window.location.origin}/outlook/callback`
}

export async function getOutlookStatus(): Promise<OutlookStatus> {
  const res = await api.get<OutlookStatus>('/outlook/status')
  return res.data
}

/** Asks the backend for a signed Microsoft sign-in URL and navigates to it. */
export async function startOutlookConnect(writeAccess = false): Promise<void> {
  const res = await api.get<{ url: string }>('/outlook/auth-url', {
    params: { write_access: writeAccess, redirect_uri: outlookRedirectUri() },
  })
  window.location.assign(res.data.url)
}

export async function completeOutlookConnect(params: {
  code: string
  state: string
  replaceGmail?: boolean
}): Promise<{ connected: boolean; email: string | null }> {
  const res = await api.post('/outlook/callback', {
    code: params.code,
    state: params.state,
    redirect_uri: outlookRedirectUri(),
    replace_gmail: params.replaceGmail ?? false,
  })
  return res.data
}

export async function disconnectOutlook(): Promise<void> {
  await api.delete('/outlook/disconnect')
}

/** Pulls a human-readable message out of an axios/FastAPI error. */
export function outlookErrorMessage(err: any): string {
  const detail = err?.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (detail?.message) return detail.message
  if (err?.response?.status === 503) return 'Outlook integration is not configured on the server yet.'
  return err?.message || 'Something went wrong connecting Outlook.'
}

export function isGmailConfirmationRequired(err: any): boolean {
  return err?.response?.status === 409 && err?.response?.data?.detail?.code === 'gmail_connected'
}
