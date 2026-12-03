import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'

import { api, toQuery } from '@/lib/api-client'
import type { LiveEmployeeList, LivePolicy, LiveSession, Page } from '@/types/api'

/** One page of the session log: its 1-based number and rows per page. */
export interface SessionLogPage {
  page: number
  pageSize: number
}

export const liveKeys = {
  all: ['live'] as const,
  policy: () => ['live', 'policy'] as const,
  employees: () => ['live', 'employees'] as const,
  session: (id: string) => ['live', 'session', id] as const,
  log: (params: SessionLogPage) => ['live', 'log', params] as const,
}

export function useLivePolicy() {
  return useQuery({
    queryKey: liveKeys.policy(),
    queryFn: () => api.get<LivePolicy>('/companies/current/live-policy'),
  })
}

export function useUpdateLivePolicy() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (input: Partial<LivePolicy>) => api.patch<LivePolicy>('/companies/current/live-policy', input),
    onSuccess: (policy) => {
      client.setQueryData(liveKeys.policy(), policy)
      void client.invalidateQueries({ queryKey: liveKeys.employees() })
    },
  })
}

/** Online status changes as agents connect: refresh often, keep showing the last list while refetching. */
export function useLiveEmployees() {
  return useQuery({
    queryKey: liveKeys.employees(),
    queryFn: () => api.get<LiveEmployeeList>('/live/employees'),
    refetchInterval: 5_000,
  })
}

export function useStartLive() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (employeeId: string) => api.post<LiveSession>('/live/sessions', { employee_id: employeeId }),
    onSuccess: (session) => {
      client.setQueryData(liveKeys.session(session.id), session)
      void client.invalidateQueries({ queryKey: liveKeys.employees() })
    },
  })
}

/**
 * The session log: who watched whom, on which device, when, and how it ended. One page at a time, newest first.
 * The current page stays on screen while the next one loads, and refreshes every 15 seconds on the same page.
 */
export function useLiveSessionLog({ page, pageSize }: SessionLogPage) {
  return useQuery({
    queryKey: liveKeys.log({ page, pageSize }),
    queryFn: () => api.get<Page<LiveSession>>(`/live/sessions${toQuery({ page, page_size: pageSize })}`),
    placeholderData: keepPreviousData,
    refetchInterval: 15_000,
  })
}

export function useLiveSession(id: string | undefined) {
  return useQuery({
    queryKey: liveKeys.session(id ?? ''),
    queryFn: () => api.get<LiveSession>(`/live/sessions/${id}`),
    enabled: Boolean(id),
  })
}

export function useStopLive() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (id: string) => api.post<LiveSession>(`/live/sessions/${id}/stop`),
    onSuccess: (session) => {
      client.setQueryData(liveKeys.session(session.id), session)
      void client.invalidateQueries({ queryKey: liveKeys.employees() })
    },
  })
}
