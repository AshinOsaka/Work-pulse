import { useState } from 'react'
import { CalendarDays, History, PhoneCall, PhoneIncoming, PhoneMissed, PhoneOutgoing, Timer, TriangleAlert } from 'lucide-react'

import { EmptyState } from '@/components/common/empty-state'
import { FormAlert } from '@/components/common/form-field'
import { Pagination } from '@/components/common/pagination'
import { StatTile } from '@/components/common/stat-tile'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/misc'
import { SegmentedControl } from '@/components/ui/segmented-control'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { formatDay, shiftDay, todayIn } from '@/features/activity/format'
import { DateRangeChip } from '@/features/dashboard/components/date-range-chip'
import { useDialyncCallSummary, useDialyncCalls, useDialyncEmployeeState } from '@/features/dialync/api'
import { callOutcome, formatCallSeconds, formatCallTime } from '@/features/dialync/meta'
import { DialyncStateBadge } from '@/features/dialync/state-badge'
import { useNow } from '@/hooks/use-now'
import { errorMessage } from '@/lib/api-client'
import { formatNumber, formatRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useAuthStore } from '@/stores/auth-store'
import type { DialyncCall } from '@/types/api'

type Preset = '7' | '30' | '90'
const PRESETS: { value: Preset; label: string }[] = [
  { value: '7', label: '7 days' },
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
]
/** The summary API covers at most 92 days. */
const MAX_DAYS = 92

function daysBetween(start: string, end: string): number {
  return Math.round((Date.parse(`${end}T00:00:00Z`) - Date.parse(`${start}T00:00:00Z`)) / 86_400_000)
}

function LoadError({ error, onRetry, what }: { error: unknown; onRetry: () => void; what: string }) {
  return (
    <EmptyState
      size="sm"
      icon={TriangleAlert}
      title={`Couldn’t load ${what}`}
      description={errorMessage(error)}
      action={
        <Button size="sm" variant="outline" onClick={onRetry}>
          Try again
        </Button>
      }
    />
  )
}

function TableSkeleton() {
  return (
    <div className="space-y-2 p-5">
      {Array.from({ length: 4 }, (_, i) => (
        <Skeleton key={i} className="h-9" />
      ))}
    </div>
  )
}

/** Talk time, or for a call nobody talked on (missed, rejected, blocked) how long it rang. */
function TalkTime({ call }: { call: DialyncCall }) {
  if (call.talk_seconds > 0) return <>{formatCallSeconds(call.talk_seconds)}</>
  if (call.duration_seconds > 0) return <span className="text-muted-foreground">Rang {formatCallSeconds(call.duration_seconds)}</span>
  return <span className="text-muted-foreground">—</span>
}

/** Employee profile → Calls: Dialync calls synced for this employee, by day and one by one. */
export function EmployeeCallsPanel({ employeeId, firstName }: { employeeId: string; firstName: string }) {
  const timeZone = useAuthStore((s) => s.company?.timezone ?? 'UTC')
  const today = todayIn(timeZone)
  const now = useNow(60_000)
  const [preset, setPreset] = useState<Preset>('7')
  const [custom, setCustom] = useState<{ start: string; end: string } | null>(null)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)

  const start = custom?.start ?? shiftDay(today, -(Number(preset) - 1))
  const end = custom?.end ?? today
  const tooLong = daysBetween(start, end) >= MAX_DAYS
  const range = { employee_id: employeeId, date_from: start, date_to: end }

  const state = useDialyncEmployeeState(employeeId)
  const summary = useDialyncCallSummary(range, !tooLong)
  const calls = useDialyncCalls({ ...range, page, page_size: pageSize }, !tooLong)

  const rows = summary.data?.rows ?? []
  const totals = rows.reduce(
    (t, r) => ({
      calls: t.calls + r.call_count,
      talk: t.talk + r.talk_seconds,
      incoming: t.incoming + r.inbound_count,
      outgoing: t.outgoing + r.outbound_count,
      missed: t.missed + r.missed_count,
    }),
    { calls: 0, talk: 0, incoming: 0, outgoing: 0, missed: 0 },
  )
  const tile = (value: number) => (summary.data ? formatNumber(value) : '—')
  const calledNothing = summary.data && rows.length === 0
  const lastPage = calls.data && !calls.isPlaceholderData ? calls.data.pages : undefined
  if (lastPage !== undefined && lastPage > 0 && page > lastPage) setPage(lastPage)

  const changeRange = (next: { start: string; end: string } | null, nextPreset = preset) => {
    setCustom(next)
    setPreset(nextPreset)
    setPage(1)
  }

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px]">
          <span className="font-medium">Dialync</span>
          {state.data ? <DialyncStateBadge state={state.data.state} /> : state.isPending ? <Skeleton className="h-4 w-24" /> : null}
          {state.data?.last_sync_at && (
            <span className="text-muted-foreground">· synced {formatRelative(state.data.last_sync_at, now)}</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <SegmentedControl
            label="Period"
            size="sm"
            value={custom ? ('' as Preset) : preset}
            onChange={(value) => changeRange(null, value)}
            options={PRESETS}
          />
          <DateRangeChip
            start={start}
            end={end}
            max={today}
            isCustom={custom !== null}
            onChange={(s, e) => changeRange({ start: s, end: e })}
            onReset={() => changeRange(null)}
          />
        </div>
      </div>

      {state.data && state.data.state !== 'connected' && (
        <FormAlert tone="info">
          {state.data.state === 'no_code'
            ? `${firstName} has no employee code, so no Dialync calls can be matched to them. Add their code, and give their Dialync agent the same one.`
            : `No Dialync agent is matched to ${firstName} yet: their Dialync agent needs the same employee code as here. Calls appear after the next sync.`}
        </FormAlert>
      )}
      {tooLong && <FormAlert>Choose at most {MAX_DAYS} days.</FormAlert>}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
        <StatTile label="Calls" value={tile(totals.calls)} icon={PhoneCall} />
        <StatTile label="Talk time" value={summary.data ? formatCallSeconds(totals.talk) : '—'} icon={Timer} />
        <StatTile label="Incoming" value={tile(totals.incoming)} icon={PhoneIncoming} />
        <StatTile label="Outgoing" value={tile(totals.outgoing)} icon={PhoneOutgoing} />
        <StatTile label="Missed" value={tile(totals.missed)} icon={PhoneMissed} hint="Missed or rejected" />
      </div>

      <Card className="overflow-hidden">
        <div className="flex items-center gap-2 border-b px-5 py-3.5">
          <CalendarDays className="size-4 text-muted-foreground" aria-hidden />
          <h2 className="font-semibold">Daily summary</h2>
          <span className="text-[12px] text-muted-foreground">Days with calls, newest first ({timeZone.replaceAll('_', ' ')})</span>
        </div>
        {tooLong ? null : summary.isError ? (
          <LoadError error={summary.error} onRetry={() => void summary.refetch()} what="the daily summary" />
        ) : !summary.data ? (
          <TableSkeleton />
        ) : calledNothing ? (
          <EmptyState size="sm" icon={CalendarDays} title="No calls in this period" description={`No Dialync calls were synced for ${firstName} between these dates.`} />
        ) : (
          <div className={cn('transition-opacity', summary.isPlaceholderData && 'opacity-60')} aria-busy={summary.isPlaceholderData}>
            <Table>
              <caption className="sr-only">Calls per day</caption>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead className="pl-5">Day</TableHead>
                  <TableHead className="text-right">Calls</TableHead>
                  <TableHead className="text-right">Incoming</TableHead>
                  <TableHead className="text-right">Outgoing</TableHead>
                  <TableHead className="text-right">Missed</TableHead>
                  <TableHead className="pr-5 text-right">Talk time</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((r) => (
                  <TableRow key={`${r.employee_id}-${r.day}`}>
                    <TableCell className="pl-5 whitespace-nowrap">{formatDay(r.day, 'short')}</TableCell>
                    <TableCell className="text-right tabular">{formatNumber(r.call_count)}</TableCell>
                    <TableCell className="text-right tabular">{formatNumber(r.inbound_count)}</TableCell>
                    <TableCell className="text-right tabular">{formatNumber(r.outbound_count)}</TableCell>
                    <TableCell className={cn('text-right tabular', r.missed_count > 0 && 'text-destructive')}>{formatNumber(r.missed_count)}</TableCell>
                    <TableCell className="pr-5 text-right tabular">{formatCallSeconds(r.talk_seconds)}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </Card>

      <Card className="overflow-hidden">
        <div className="flex items-center gap-2 border-b px-5 py-3.5">
          <History className="size-4 text-muted-foreground" aria-hidden />
          <h2 className="font-semibold">Call history</h2>
          <span className="text-[12px] text-muted-foreground">Newest first. Customer numbers show only their last four digits.</span>
        </div>
        {tooLong ? null : calls.isError ? (
          <LoadError error={calls.error} onRetry={() => void calls.refetch()} what="calls" />
        ) : !calls.data ? (
          <TableSkeleton />
        ) : calls.data.total === 0 ? (
          <EmptyState size="sm" icon={History} title="No calls in this period" />
        ) : (
          <>
            <div className={cn('transition-opacity', calls.isPlaceholderData && 'opacity-60')} aria-busy={calls.isPlaceholderData}>
              <Table>
                <caption className="sr-only">Call history</caption>
                <TableHeader>
                  <TableRow className="hover:bg-transparent">
                    <TableHead className="pl-5">Time</TableHead>
                    <TableHead>Call</TableHead>
                    <TableHead>Contact</TableHead>
                    <TableHead className="pr-5 text-right">Talk time</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {calls.data.items.map((call) => {
                    const outcome = callOutcome(call.outcome)
                    const Icon = outcome.icon
                    return (
                      <TableRow key={call.id}>
                        <TableCell className="pl-5 tabular whitespace-nowrap">
                          {call.started_at ? formatCallTime(call.started_at, timeZone) : '—'}
                        </TableCell>
                        <TableCell>
                          <span className="flex flex-wrap items-center gap-1.5 whitespace-nowrap">
                            <Icon className={cn('size-3.5', outcome.className)} aria-hidden />
                            {outcome.label}
                            {call.channel === 'whatsapp' && <Badge variant="secondary">WhatsApp</Badge>}
                            {call.is_group && <Badge variant="outline">Group call</Badge>}
                          </span>
                        </TableCell>
                        <TableCell className="max-w-64">
                          <span className="block truncate">{call.contact_name || <span className="text-muted-foreground">Unknown contact</span>}</span>
                          {call.remote_number_masked && (
                            <span className="block font-mono text-[11px] text-muted-foreground">{call.remote_number_masked}</span>
                          )}
                        </TableCell>
                        <TableCell className="pr-5 text-right tabular whitespace-nowrap">
                          <TalkTime call={call} />
                        </TableCell>
                      </TableRow>
                    )
                  })}
                </TableBody>
              </Table>
            </div>
            <div className="border-t">
              <Pagination
                page={calls.data.page}
                pages={Math.max(1, calls.data.pages)}
                pageSize={calls.data.page_size}
                total={calls.data.total}
                onPageChange={setPage}
                onPageSizeChange={(size) => {
                  setPageSize(size)
                  setPage(1)
                }}
              />
            </div>
          </>
        )}
      </Card>
    </div>
  )
}
