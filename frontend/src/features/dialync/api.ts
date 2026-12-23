import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query'

import { api, toQuery } from '@/lib/api-client'
import type { DialyncCall, DialyncCallSummary, DialyncConnection, DialyncEmployeeState, Page } from '@/types/api'

export const dialyncKeys = {
  all: ['dialync'] as const,
  connection: () => ['dialync', 'connection'] as const,
  states: () => ['dialync', 'state'] as const,
  state: (employeeId: string) => ['dialync', 'state', employeeId] as const,
  calls: (params: DialyncCallParams) => ['dialync', 'calls', params] as const,
  summary: (params: DialyncSummaryParams) => ['dialync', 'summary', params] as const,
}

/**
 * The workspace's Dialync status (POLICY_MANAGE), read-only: the integration is configured on the server, and the key
 * never reaches the browser. Refreshes while configured: every 30 s until the first sync, then every minute.
 */
export function useDialyncConnection(enabled = true) {
  return useQuery({
    queryKey: dialyncKeys.connection(),
    queryFn: () => api.get<DialyncConnection>('/integrations/dialync'),
    enabled,
    refetchInterval: (query) => {
      const status = query.state.data
      if (!status?.configured) return false
      return status.last_sync_at ? 60_000 : 30_000
    },
  })
}

/** An employee's Dialync state (no_code, connected, not_connected). Needs only scope over the employee. */
export function useDialyncEmployeeState(employeeId: string | undefined, enabled = true) {
  return useQuery({
    queryKey: dialyncKeys.state(employeeId ?? ''),
    queryFn: () => api.get<DialyncEmployeeState>(`/integrations/dialync/employees/${employeeId}`),
    enabled: enabled && Boolean(employeeId),
    staleTime: 60_000,
  })
}

/** The Dialync state of several employees, one request each (the API has no batch form). */
export function useDialyncEmployeeStates(employeeIds: string[]) {
  return useQueries({
    queries: employeeIds.map((id) => ({
      queryKey: dialyncKeys.state(id),
      queryFn: () => api.get<DialyncEmployeeState>(`/integrations/dialync/employees/${id}`),
      staleTime: 60_000,
    })),
  })
}

export interface DialyncCallParams {
  employee_id?: string
  /** Inclusive, YYYY-MM-DD in the workspace timezone. */
  date_from?: string
  date_to?: string
  page: number
  page_size: number
}

/** Synced calls of employees in the viewer's scope, newest first. Only calls matched to an employee are returned. */
export function useDialyncCalls(params: DialyncCallParams, enabled = true) {
  return useQuery({
    queryKey: dialyncKeys.calls(params),
    queryFn: () => api.get<Page<DialyncCall>>(`/integrations/dialync/calls${toQuery({ ...params })}`),
    enabled,
    placeholderData: keepPreviousData,
  })
}

export interface DialyncSummaryParams {
  employee_id?: string
  /** Inclusive, YYYY-MM-DD in the workspace timezone; at most 92 days. */
  date_from: string
  date_to: string
}

/** Calls per employee and day: count, talk time, incoming, outgoing and missed. */
export function useDialyncCallSummary(params: DialyncSummaryParams, enabled = true) {
  return useQuery({
    queryKey: dialyncKeys.summary(params),
    queryFn: () => api.get<DialyncCallSummary>(`/integrations/dialync/calls/summary${toQuery({ ...params })}`),
    enabled,
    placeholderData: keepPreviousData,
  })
}
