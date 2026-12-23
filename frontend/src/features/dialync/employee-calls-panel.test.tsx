import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { shiftDay, todayIn } from '@/features/activity/format'
import { ApiError, api } from '@/lib/api-client'
import { useAuthStore } from '@/stores/auth-store'
import type { Company, DialyncCall, DialyncCallSummary, DialyncEmployeeStateValue, Page } from '@/types/api'

import { EmployeeCallsPanel } from './employee-calls-panel'

// Test fixtures only: "Demo" contacts and made-up masked numbers. Nothing here is real data.
const TZ = 'Asia/Kolkata'
const EMPLOYEE = 'demo-employee-1'

function demoCall(n: number, overrides: Partial<DialyncCall> = {}): DialyncCall {
  return {
    id: `call-${n}`,
    dialync_call_id: `dialync-${n}`,
    employee_id: EMPLOYEE,
    employee_name: 'Demo Employee',
    agent_name: 'Demo Agent',
    call_type: 'incoming',
    outcome: 'incoming',
    started_at: '2026-12-09T05:30:00Z',
    duration_seconds: 125,
    talk_seconds: 125,
    has_recording: false,
    channel: 'phone',
    contact_name: `Demo Contact ${n}`,
    is_group: null,
    remote_number_masked: `+********${String(1000 + n)}`,
    ...overrides,
  }
}

let state: DialyncEmployeeStateValue
let calls: DialyncCall[]
let summary: DialyncCallSummary
let failCalls: boolean
let getSpy: { mock: { calls: unknown[][] } }

function callPage(path: string): Page<DialyncCall> {
  const query = new URLSearchParams(path.split('?')[1])
  const page = Number(query.get('page'))
  const pageSize = Number(query.get('page_size'))
  return {
    items: calls.slice((page - 1) * pageSize, page * pageSize),
    total: calls.length,
    page,
    page_size: pageSize,
    pages: Math.ceil(calls.length / pageSize),
  }
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  return render(<EmployeeCallsPanel employeeId={EMPLOYEE} firstName="Demo" />, { wrapper: Wrapper })
}

function requested(prefix: string): string[] {
  return getSpy.mock.calls.map((call) => String(call[0])).filter((p) => p.startsWith(prefix))
}

beforeEach(() => {
  state = 'connected'
  failCalls = false
  calls = [
    demoCall(1),
    demoCall(2, { call_type: 'outgoing', outcome: 'outgoing', talk_seconds: 61, duration_seconds: 61, contact_name: null }),
    demoCall(3, { call_type: 'missed', outcome: 'missed', talk_seconds: 0, duration_seconds: 12, channel: 'whatsapp' }),
  ]
  summary = {
    date_from: '2026-12-03',
    date_to: '2026-12-09',
    timezone: TZ,
    rows: [
      { employee_id: EMPLOYEE, employee_name: 'Demo Employee', day: '2026-12-09', call_count: 3, talk_seconds: 186, inbound_count: 1, outbound_count: 1, missed_count: 1 },
      { employee_id: EMPLOYEE, employee_name: 'Demo Employee', day: '2026-12-08', call_count: 2, talk_seconds: 600, inbound_count: 2, outbound_count: 0, missed_count: 0 },
    ],
  }
  useAuthStore.setState({ company: { timezone: TZ } as Company })
  getSpy = vi.spyOn(api, 'get').mockImplementation((path: string) => {
    if (path.startsWith('/integrations/dialync/employees/'))
      return Promise.resolve({ employee_id: EMPLOYEE, state, last_sync_at: '2026-12-09T13:05:36Z' })
    if (path.startsWith('/integrations/dialync/calls/summary')) return Promise.resolve(summary)
    if (path.startsWith('/integrations/dialync/calls')) {
      return failCalls ? Promise.reject(new ApiError(500, 'internal_error', 'Something broke.')) : Promise.resolve(callPage(path))
    }
    return Promise.reject(new Error(`unexpected GET ${path}`))
  })
})

afterEach(() => {
  vi.restoreAllMocks()
  useAuthStore.setState({ company: null })
})

describe('Employee profile → Calls', () => {
  it('asks for this employee’s last 7 days in the workspace timezone', async () => {
    renderPanel()
    await screen.findByText('Demo Contact 1')
    const today = todayIn(TZ)
    const expected = `employee_id=${EMPLOYEE}&date_from=${shiftDay(today, -6)}&date_to=${today}`
    expect(requested('/integrations/dialync/calls/summary')).toContain(`/integrations/dialync/calls/summary?${expected}`)
    expect(requested('/integrations/dialync/calls?')).toContain(`/integrations/dialync/calls?${expected}&page=1&page_size=25`)
  })

  it('shows totals, the daily summary and each call with its contact and masked number', async () => {
    renderPanel()
    const history = await screen.findByRole('table', { name: 'Call history' })

    // Totals over both days: 5 calls, 13m 06s talk, 3 incoming, 1 outgoing, 1 missed.
    const tile = (label: string) => screen.getByText(label, { selector: 'p' }).closest('[data-slot="card"]') as HTMLElement
    expect(within(tile('Calls')).getByText('5')).toBeTruthy()
    expect(within(tile('Talk time')).getByText('13m 06s')).toBeTruthy()
    expect(within(tile('Incoming')).getByText('3')).toBeTruthy()
    expect(within(tile('Missed')).getByText('1')).toBeTruthy()

    const daily = screen.getByRole('table', { name: 'Calls per day' })
    expect(within(daily).getAllByRole('row')).toHaveLength(3)

    const row = (text: string) => within(history).getByText(text).closest('tr') as HTMLElement
    expect(within(row('Demo Contact 1')).getByText('+********1001')).toBeTruthy()
    expect(within(row('Demo Contact 1')).getByText('Incoming')).toBeTruthy()
    expect(within(row('Demo Contact 1')).getByText('2m 05s')).toBeTruthy()
    expect(within(row('Unknown contact')).getByText('Outgoing')).toBeTruthy()
    const missed = row('Demo Contact 3')
    expect(within(missed).getByText('Missed')).toBeTruthy()
    expect(within(missed).getByText('WhatsApp')).toBeTruthy()
    expect(within(missed).getByText('Rang 12s')).toBeTruthy()
  })

  it('pages through the history', async () => {
    calls = Array.from({ length: 30 }, (_, i) => demoCall(i + 1))
    renderPanel()
    await screen.findByText('Demo Contact 1')
    expect(screen.getByText('Showing 1–25 of 30')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Next page' }))
    expect(await screen.findByText('Demo Contact 26')).toBeTruthy()
    expect(requested('/integrations/dialync/calls?').some((p) => p.endsWith('&page=2&page_size=25'))).toBe(true)
  })

  it('switches the period and goes back to the first page', async () => {
    renderPanel()
    await screen.findByText('Demo Contact 1')
    fireEvent.click(screen.getByRole('radio', { name: '30 days' }))
    const today = todayIn(TZ)
    await waitFor(() =>
      expect(requested('/integrations/dialync/calls?')).toContain(
        `/integrations/dialync/calls?employee_id=${EMPLOYEE}&date_from=${shiftDay(today, -29)}&date_to=${today}&page=1&page_size=25`,
      ),
    )
  })

  it('shows empty states when there were no calls', async () => {
    calls = []
    summary = { ...summary, rows: [] }
    renderPanel()
    expect(await screen.findAllByText('No calls in this period')).toHaveLength(2)
  })

  it('explains an employee without a code, and one not matched yet', async () => {
    state = 'no_code'
    const { unmount } = renderPanel()
    expect(await screen.findByText(/Demo has no employee code/)).toBeTruthy()
    unmount()

    state = 'not_connected'
    renderPanel()
    expect(await screen.findByText(/No Dialync agent is matched to Demo yet/)).toBeTruthy()
  })

  it('shows a load error with a retry', async () => {
    failCalls = true
    renderPanel()
    expect(await screen.findByText('Couldn’t load calls')).toBeTruthy()
    failCalls = false
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Demo Contact 1')).toBeTruthy()
  })
})
