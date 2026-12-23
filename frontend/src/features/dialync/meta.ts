import { Ban, Phone, PhoneIncoming, PhoneMissed, PhoneOff, PhoneOutgoing, Voicemail, type LucideIcon } from 'lucide-react'

import type { StatusTone } from '@/components/common/status'
import type { DialyncEmployeeStateValue } from '@/types/api'

export const EMPLOYEE_STATE: Record<DialyncEmployeeStateValue, { label: string; tone: StatusTone; description: string }> = {
  connected: {
    label: 'Connected',
    tone: 'success',
    description: 'The last sync matched a Dialync agent to this employee by their employee code.',
  },
  not_connected: {
    label: 'Not connected',
    tone: 'neutral',
    description:
      'No Dialync agent has this employee code yet (or Dialync isn’t configured for this workspace). Give their Dialync agent the same employee code.',
  },
  no_code: {
    label: 'No employee code',
    tone: 'warning',
    description: 'Calls are matched by employee code. Add one to this employee, and the same code to their Dialync agent.',
  },
}

/** Why the last sync failed (`last_error`), in words an admin can act on. */
export const SYNC_ERRORS: Record<string, string> = {
  unauthorized:
    'Dialync refused this server’s key: DIALYNC_API_KEY on WorkPulse doesn’t match WORKPULSE_INTEGRATION_API_KEY on Dialync. Whoever runs the servers must set the same value on both.',
  not_found: 'Dialync’s integration API wasn’t found at this server’s Dialync address (DIALYNC_API_URL).',
  invalid_response: 'This server’s Dialync address (DIALYNC_API_URL) doesn’t answer like Dialync’s API.',
  unavailable: 'Dialync couldn’t be reached or timed out. WorkPulse tries again every few minutes.',
  rate_limited: 'Dialync is limiting requests. WorkPulse tries again every few minutes.',
  rejected: 'Dialync refused the sync request.',
  incomplete: 'Dialync returned more calls than one sync reads. Contact support.',
  internal_error: 'The sync hit an unexpected error. WorkPulse tries again every few minutes.',
}

export function syncErrorMessage(code: string): string {
  return SYNC_ERRORS[code] ?? `The last sync failed (${code}).`
}

const OUTCOMES: Record<string, { label: string; icon: LucideIcon; className: string }> = {
  incoming: { label: 'Incoming', icon: PhoneIncoming, className: 'text-info' },
  outgoing: { label: 'Outgoing', icon: PhoneOutgoing, className: 'text-success' },
  unanswered: { label: 'Not answered', icon: PhoneOutgoing, className: 'text-warning' },
  missed: { label: 'Missed', icon: PhoneMissed, className: 'text-destructive' },
  rejected: { label: 'Rejected', icon: PhoneOff, className: 'text-destructive' },
  blocked: { label: 'Blocked', icon: Ban, className: 'text-muted-foreground' },
  voicemail: { label: 'Voicemail', icon: Voicemail, className: 'text-muted-foreground' },
}

/** How to show a call's outcome (an unknown value from the phone is shown as it came). */
export function callOutcome(outcome: string): { label: string; icon: LucideIcon; className: string } {
  const known = OUTCOMES[outcome]
  if (known) return known
  const label = outcome ? outcome.charAt(0).toUpperCase() + outcome.slice(1).replaceAll('_', ' ') : 'Unknown'
  return { label, icon: Phone, className: 'text-muted-foreground' }
}

/** A call's start as "9 Dec, 14:05" in the workspace timezone (the same days the date filter uses). */
export function formatCallTime(value: string, timeZone: string): string {
  const options: Intl.DateTimeFormatOptions = { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }
  try {
    return new Date(value).toLocaleString(undefined, { ...options, timeZone })
  } catch {
    return new Date(value).toLocaleString(undefined, options)
  }
}

/** A call's length as "4m 05s" or "1h 02m"; "0s" for none. */
export function formatCallSeconds(seconds: number): string {
  const total = Math.max(0, Math.round(seconds))
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const rest = total % 60
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, '0')}m`
  if (minutes > 0) return `${minutes}m ${String(rest).padStart(2, '0')}s`
  return `${rest}s`
}
