import { useEffect, useRef, useState, type ReactNode } from 'react'
import { Copy, PhoneCall, TriangleAlert, UsersRound } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'

import { EmptyState } from '@/components/common/empty-state'
import { FormAlert } from '@/components/common/form-field'
import { Pagination } from '@/components/common/pagination'
import { Person } from '@/components/common/person'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/misc'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { RequirePermission } from '@/features/auth/guards'
import { dialyncKeys, useDialyncConnection, useDialyncEmployeeStates } from '@/features/dialync/api'
import { EMPLOYEE_STATE, syncErrorMessage } from '@/features/dialync/meta'
import { DialyncStateBadge } from '@/features/dialync/state-badge'
import { useEmployees } from '@/features/people/api'
import { useNow } from '@/hooks/use-now'
import { errorMessage } from '@/lib/api-client'
import { formatDateTime, formatRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import { usePermissions } from '@/stores/auth-store'
import type { DialyncConnection, DialyncEmployeeStateValue } from '@/types/api'

/** Settings → Integrations: Dialync's status (read-only: it is configured on the server) and the employee mapping. */
export function IntegrationsSettings() {
  const { can } = usePermissions()
  return (
    <RequirePermission permission="POLICY_MANAGE">
      <div className="space-y-6">
        <DialyncConnectionCard />
        {can('EMPLOYEE_VIEW') && <EmployeeMappingCard />}
      </div>
    </RequirePermission>
  )
}

type Tone = 'success' | 'warning' | 'info' | 'outline'

function connectionState(c: DialyncConnection): { label: string; variant: Tone } {
  if (!c.configured) return { label: 'Not configured', variant: 'outline' }
  if (c.connected) return { label: 'Connected', variant: 'success' }
  if (c.last_error) return { label: 'Disconnected', variant: 'warning' }
  return { label: 'Waiting for first sync', variant: 'info' }
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[150px_minmax(0,1fr)] gap-3 py-2.5 text-[13px]">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

export function DialyncConnectionCard() {
  const query = useDialyncConnection()
  const now = useNow(30_000)

  if (query.isPending) {
    return (
      <Card className="space-y-3 p-6">
        <Skeleton className="h-5 w-40" />
        <Skeleton className="h-4 w-80" />
        <Skeleton className="h-24" />
      </Card>
    )
  }
  if (query.isError) {
    return (
      <Card>
        <EmptyState
          size="sm"
          icon={TriangleAlert}
          title="Couldn’t load the Dialync status"
          description={errorMessage(query.error)}
          action={
            <Button size="sm" variant="outline" onClick={() => void query.refetch()}>
              Try again
            </Button>
          }
        />
      </Card>
    )
  }

  const status = query.data
  const state = connectionState(status)
  const copyId = () =>
    void navigator.clipboard
      .writeText(status.workspace_id)
      .then(() => toast.success('Workspace ID copied'))
      .catch(() => toast.error('Copy failed'))

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <PhoneCall className="size-4 text-muted-foreground" aria-hidden /> Dialync
          <Badge variant={state.variant}>{state.label}</Badge>
        </CardTitle>
        <CardDescription>
          Copies employees’ phone and WhatsApp calls from Dialync every few minutes, matched by employee code. Customer
          numbers are masked to their last four digits.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="divide-y">
          <Row label="Configuration">
            {status.configured ? 'Configured on the server' : <span className="text-muted-foreground">Not configured</span>}
          </Row>
          <Row label="Connection">
            {status.connected ? (
              'Connected'
            ) : status.configured && !status.last_error ? (
              <span className="text-muted-foreground">Waiting for first sync</span>
            ) : (
              <span className="text-muted-foreground">Disconnected</span>
            )}
          </Row>
          <Row label="Last successful sync">
            {status.last_sync_at ? (
              <span>
                {formatDateTime(status.last_sync_at)}{' '}
                <span className="text-muted-foreground">({formatRelative(status.last_sync_at, now)})</span>
              </span>
            ) : (
              <span className="text-muted-foreground">Never</span>
            )}
          </Row>
          <Row label="Last sync error">
            {status.last_error ? (
              <span className="text-destructive">{syncErrorMessage(status.last_error)}</span>
            ) : (
              <span className="text-muted-foreground">None</span>
            )}
          </Row>
        </dl>

        {status.configured && !status.last_sync_at && !status.last_error && (
          <FormAlert tone="info">The first sync runs within about 5 minutes. This page updates on its own.</FormAlert>
        )}

        {!status.configured && (
          <FormAlert tone="info">
            <div className="space-y-2">
              <p>
                Dialync is configured by whoever runs your WorkPulse server, not on this page. On the WorkPulse server
                they set <code className="font-mono text-[12px]">DIALYNC_API_URL</code>,{' '}
                <code className="font-mono text-[12px]">DIALYNC_API_KEY</code> (the same value as{' '}
                <code className="font-mono text-[12px]">WORKPULSE_INTEGRATION_API_KEY</code> on the Dialync server) and{' '}
                <code className="font-mono text-[12px]">DIALYNC_COMPANY_ID</code> set to this workspace’s ID:
              </p>
              <div className="flex flex-wrap items-center gap-2">
                <code className="rounded bg-muted px-2 py-1 font-mono text-[12px] select-all">{status.workspace_id}</code>
                <Button size="sm" variant="outline" onClick={copyId}>
                  <Copy /> Copy ID
                </Button>
              </div>
            </div>
          </FormAlert>
        )}

        <p className="text-[12px] text-muted-foreground">
          The Dialync key stays on the server: WorkPulse never shows it, and it can’t be entered or changed here.
        </p>
      </CardContent>
    </Card>
  )
}

/** Re-checks the employees' states whenever a sync finishes, so new matches show without waiting for them to go stale. */
function useRefreshStatesAfterSync() {
  const client = useQueryClient()
  const lastSync = useDialyncConnection().data?.last_sync_at
  const seen = useRef(lastSync)
  useEffect(() => {
    if (lastSync === undefined) return
    if (seen.current !== undefined && seen.current !== lastSync) {
      void client.invalidateQueries({ queryKey: dialyncKeys.states() })
    }
    seen.current = lastSync
  }, [client, lastSync])
}

export function EmployeeMappingCard() {
  useRefreshStatesAfterSync()
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(25)
  const employees = useEmployees({ page, page_size: pageSize, sort: 'full_name', order: 'asc' })
  const data = employees.data
  const items = data?.items ?? []
  // Without a code there's nothing to match (the API says no_code too); only employees with one are asked about.
  const withCode = items.filter((e) => e.employee_code?.trim())
  const results = useDialyncEmployeeStates(withCode.map((e) => e.id))
  const stateById = new Map(withCode.map((e, i) => [e.id, results[i]]))

  const counts: Record<DialyncEmployeeStateValue, number> = { connected: 0, not_connected: 0, no_code: 0 }
  for (const employee of items) {
    const state = employee.employee_code?.trim() ? stateById.get(employee.id)?.data?.state : 'no_code'
    if (state) counts[state] += 1
  }

  return (
    <Card className="overflow-hidden">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <UsersRound className="size-4 text-muted-foreground" aria-hidden /> Employee mapping
        </CardTitle>
        <CardDescription>
          Each employee is matched to the Dialync agent with the same employee code at every sync. Dialync agents that
          match no employee aren’t listed here.
        </CardDescription>
      </CardHeader>
      {employees.isError ? (
        <EmptyState
          size="sm"
          icon={TriangleAlert}
          title="Couldn’t load employees"
          description={errorMessage(employees.error)}
          action={
            <Button size="sm" variant="outline" onClick={() => void employees.refetch()}>
              Try again
            </Button>
          }
        />
      ) : !data ? (
        <div className="space-y-2 p-5">
          {Array.from({ length: 4 }, (_, i) => (
            <Skeleton key={i} className="h-10" />
          ))}
        </div>
      ) : data.total === 0 ? (
        <EmptyState size="sm" icon={UsersRound} title="No employees yet" />
      ) : (
        <>
          <p className="px-6 pb-3 text-[12px] text-muted-foreground" aria-live="polite">
            On this page: {counts.connected} {EMPLOYEE_STATE.connected.label.toLowerCase()} ·{' '}
            {counts.not_connected} {EMPLOYEE_STATE.not_connected.label.toLowerCase()} · {counts.no_code} without an
            employee code
          </p>
          <div className={cn('transition-opacity', employees.isPlaceholderData && 'opacity-60')} aria-busy={employees.isPlaceholderData}>
            <Table>
              <caption className="sr-only">Dialync state of each employee</caption>
              <TableHeader>
                <TableRow className="hover:bg-transparent">
                  <TableHead className="pl-6">Employee</TableHead>
                  <TableHead>Employee code</TableHead>
                  <TableHead className="pr-6">Dialync</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((employee) => {
                  const code = employee.employee_code?.trim()
                  const result = code ? stateById.get(employee.id) : undefined
                  return (
                    <TableRow key={employee.id}>
                      <TableCell className="pl-6">
                        <Person id={employee.id} name={employee.full_name} subtitle={employee.job_title} size="sm" />
                      </TableCell>
                      <TableCell className="font-mono text-[12px]">{code || <span className="text-muted-foreground">—</span>}</TableCell>
                      <TableCell className="pr-6">
                        {!code ? (
                          <DialyncStateBadge state="no_code" />
                        ) : result?.data ? (
                          <DialyncStateBadge state={result.data.state} />
                        ) : result?.isError ? (
                          <span className="text-[13px] text-muted-foreground" title={errorMessage(result.error)}>
                            Couldn’t check
                          </span>
                        ) : (
                          <Skeleton className="h-4 w-24" aria-label="Checking" />
                        )}
                      </TableCell>
                    </TableRow>
                  )
                })}
              </TableBody>
            </Table>
          </div>
          <div className="border-t">
            <Pagination
              page={data.page}
              pages={data.pages}
              pageSize={data.page_size}
              total={data.total}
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
  )
}
