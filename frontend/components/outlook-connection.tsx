'use client'

import { useCallback, useEffect, useState } from 'react'
import { Button } from '@/components/ui/button'
import { useAuth } from '@/hooks/useAuth'
import { trackEvent } from '@/lib/analytics'
import {
  disconnectOutlook,
  getOutlookStatus,
  outlookErrorMessage,
  startOutlookConnect,
  type OutlookStatus,
} from '@/lib/outlook'

/**
 * Settings row for the Outlook / Microsoft 365 connection. Rendered inside the
 * "Account & Synchronization" card, next to the Gmail row.
 */
export function OutlookConnection() {
  const { userId } = useAuth()
  const [status, setStatus] = useState<OutlookStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmDisconnect, setConfirmDisconnect] = useState(false)

  const refresh = useCallback(async () => {
    try {
      setStatus(await getOutlookStatus())
    } catch (err) {
      console.error('Failed to load Outlook status', err)
    }
  }, [])

  useEffect(() => {
    if (userId) refresh()
  }, [userId, refresh])

  const connect = async (writeAccess: boolean) => {
    setBusy(true)
    setError(null)
    trackEvent({
      action: writeAccess ? 'outlook_grant_write' : 'outlook_connect',
      category: 'Settings',
      label: 'Outlook',
    })
    try {
      await startOutlookConnect(writeAccess) // navigates away on success
    } catch (err) {
      setError(outlookErrorMessage(err))
      setBusy(false)
    }
  }

  const disconnect = async () => {
    setBusy(true)
    setError(null)
    try {
      await disconnectOutlook()
      setConfirmDisconnect(false)
      await refresh()
    } catch (err) {
      setError(outlookErrorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const connected = !!status?.connected

  return (
    <div className="p-6 flex items-start justify-between">
      <div className="space-y-1">
        <h3 className="font-medium text-base">Outlook / Microsoft 365</h3>
        <p className="text-sm text-muted-foreground">
          {connected
            ? status?.email || 'Connected Microsoft account'
            : 'Analyze an Outlook.com or Microsoft 365 mailbox instead of Gmail.'}
        </p>

        <div className="pt-3 flex items-center gap-3 flex-wrap">
          <div className="flex items-center gap-2 bg-secondary/50 px-2 py-1 rounded-md">
            <div
              className={`w-2 h-2 rounded-full ${
                connected ? 'bg-green-500 shadow-[0_0_8px_rgba(34,197,94,0.5)]' : 'bg-muted-foreground/40'
              }`}
            />
            <span className="text-xs font-medium text-foreground">
              {connected ? 'Connected' : 'Not connected'}
            </span>
          </div>

          {connected && (
            <span
              className={`text-xs px-2 py-1 rounded-md font-medium border ${
                status?.write_access
                  ? 'bg-primary/10 border-primary/20 text-primary'
                  : 'bg-secondary border-border text-muted-foreground'
              }`}
            >
              {status?.write_access ? 'Full Access (Read + Write)' : 'Read-Only Access'}
            </span>
          )}
          {connected && status?.active && (
            <span className="text-xs px-2 py-1 rounded-md font-medium border bg-secondary border-border text-muted-foreground">
              Currently syncing
            </span>
          )}
        </div>

        {connected && !status?.write_access && (
          <p className="text-xs text-muted-foreground pt-1">
            Read-only: MailOS can analyze mail but can&apos;t apply categories or clean up. Grant
            write access to enable that.
          </p>
        )}
        {error && <p className="text-xs text-destructive pt-1">{error}</p>}
      </div>

      <div className="flex flex-col items-end gap-2">
        {!connected && (
          <Button size="sm" onClick={() => connect(false)} disabled={busy}>
            {busy ? 'Redirecting…' : 'Connect Outlook'}
          </Button>
        )}

        {connected && !status?.write_access && (
          <Button
            size="sm"
            className="bg-primary/90 hover:bg-primary text-xs"
            onClick={() => connect(true)}
            disabled={busy}
          >
            {busy ? 'Redirecting…' : 'Grant Write Access'}
          </Button>
        )}

        {connected &&
          (confirmDisconnect ? (
            <div className="flex items-center gap-2">
              <Button size="sm" variant="outline" onClick={() => setConfirmDisconnect(false)} disabled={busy}>
                Keep
              </Button>
              <Button size="sm" variant="destructive" onClick={disconnect} disabled={busy}>
                {busy ? 'Disconnecting…' : 'Confirm'}
              </Button>
            </div>
          ) : (
            <Button size="sm" variant="outline" onClick={() => setConfirmDisconnect(true)} disabled={busy}>
              Disconnect
            </Button>
          ))}
      </div>
    </div>
  )
}
