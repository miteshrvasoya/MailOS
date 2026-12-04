'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { AlertTriangle, CheckCircle2, Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { useAuth } from '@/hooks/useAuth'
import api from '@/lib/api'
import {
  completeOutlookConnect,
  isGmailConfirmationRequired,
  outlookErrorMessage,
} from '@/lib/outlook'

type Phase = 'working' | 'confirm' | 'success' | 'error'

/**
 * Landing page for the Microsoft OAuth redirect (`/outlook/callback?code=…&state=…`).
 * Sends the one-time code to the backend, which verifies the signed state and
 * stores the tokens. If the account currently syncs Gmail, the backend answers 409
 * *before* spending the code, so we can ask the user to confirm and re-send it.
 */
export default function OutlookCallbackPage() {
  const router = useRouter()
  const { userId, isAuthenticated, isLoading } = useAuth()
  const [phase, setPhase] = useState<Phase>('working')
  const [message, setMessage] = useState('')
  const [email, setEmail] = useState<string | null>(null)

  // The authorization code is single-use and effects run twice in dev strict mode.
  const params = useRef<{ code: string; state: string } | null>(null)
  const started = useRef(false)

  const submit = useCallback(
    async (replaceGmail: boolean) => {
      if (!params.current) return
      setPhase('working')
      try {
        const res = await completeOutlookConnect({ ...params.current, replaceGmail })
        setEmail(res.email)
        setPhase('success')
        // Best effort: kick off the first sync so the dashboard has data.
        if (userId) {
          api.post('/gmail/sync', { user_id: userId, mode: 'full', limit: 50 }).catch(() => {})
        }
        setTimeout(() => router.replace('/dashboard/settings'), 1800)
      } catch (err) {
        if (isGmailConfirmationRequired(err)) {
          setPhase('confirm')
          return
        }
        setMessage(outlookErrorMessage(err))
        setPhase('error')
      }
    },
    [router, userId],
  )

  useEffect(() => {
    if (started.current || isLoading) return

    if (!isAuthenticated) {
      started.current = true
      setMessage('You need to be signed in to MailOS to connect Outlook.')
      setPhase('error')
      return
    }

    const search = new URLSearchParams(window.location.search)
    const oauthError = search.get('error')
    const code = search.get('code')
    const state = search.get('state')

    // Keep the one-time code out of the address bar and browser history.
    window.history.replaceState(null, '', window.location.pathname)
    started.current = true

    if (oauthError) {
      setMessage(
        oauthError === 'access_denied'
          ? 'Microsoft sign-in was cancelled. Nothing was changed.'
          : search.get('error_description') || `Microsoft returned an error: ${oauthError}`,
      )
      setPhase('error')
      return
    }
    if (!code || !state) {
      setMessage('The sign-in response was incomplete. Please try connecting again.')
      setPhase('error')
      return
    }

    params.current = { code, state }
    submit(false)
  }, [isAuthenticated, isLoading, submit])

  return (
    <main className="min-h-screen bg-background flex items-center justify-center px-6">
      <Card className="w-full max-w-md p-8 text-center space-y-4">
        {phase === 'working' && (
          <>
            <Loader2 className="h-8 w-8 animate-spin text-primary mx-auto" />
            <h1 className="text-lg font-semibold">Connecting your Outlook mailbox…</h1>
            <p className="text-sm text-muted-foreground">This only takes a moment.</p>
          </>
        )}

        {phase === 'confirm' && (
          <>
            <AlertTriangle className="h-8 w-8 text-amber-500 mx-auto" />
            <h1 className="text-lg font-semibold">Switch from Gmail to Outlook?</h1>
            <p className="text-sm text-muted-foreground">
              MailOS syncs one mailbox at a time. Continuing will start analyzing your Outlook
              inbox instead of Gmail. Emails already analyzed stay in your dashboard, and you can
              switch back by disconnecting Outlook in Settings.
            </p>
            <div className="flex gap-3 justify-center pt-2">
              <Button variant="outline" onClick={() => router.replace('/dashboard/settings')}>
                Cancel
              </Button>
              <Button onClick={() => submit(true)}>Switch to Outlook</Button>
            </div>
          </>
        )}

        {phase === 'success' && (
          <>
            <CheckCircle2 className="h-8 w-8 text-green-500 mx-auto" />
            <h1 className="text-lg font-semibold">Outlook connected</h1>
            <p className="text-sm text-muted-foreground">
              {email ? `${email} is now linked.` : 'Your mailbox is now linked.'} Taking you back to
              Settings…
            </p>
          </>
        )}

        {phase === 'error' && (
          <>
            <AlertTriangle className="h-8 w-8 text-destructive mx-auto" />
            <h1 className="text-lg font-semibold">Couldn&apos;t connect Outlook</h1>
            <p className="text-sm text-muted-foreground">{message}</p>
            <div className="flex gap-3 justify-center pt-2">
              <Button asChild variant="outline">
                <Link href={isAuthenticated ? '/dashboard/settings' : '/login'}>
                  {isAuthenticated ? 'Back to Settings' : 'Sign in'}
                </Link>
              </Button>
            </div>
          </>
        )}
      </Card>
    </main>
  )
}
