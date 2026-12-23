import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '@/lib/api-client'
import { useAuthStore } from '@/stores/auth-store'
import type { DialyncConnection, Employee, Page } from '@/types/api'

import { dialyncKeys } from './api'
import { IntegrationsSettings } from './dialync-settings'

// Test fixtures only: a made-up workspace id and "Demo" employees on example.test addresses. Nothing here is real data.
const WORKSPACE_ID = '64b0000000000000000000a1'

const NOT_CONFIGURED: DialyncConnection = {
  configured: false,
  connected: false,
  last_sync_at: null,
  last_error: null,
  workspace_id: WORKSPACE_ID,
}
const WAITING: DialyncConnection = { ...NOT_CONFIGURED, configured: true }
const CONNECTED: DialyncConnection = { ...WAITING, connected: true, last_sync_at: '2026-12-09T13:05:36Z' }

function demoEmployee(id: string, code: string | null): Employee {
  return {
    id,
    full_name: `Demo ${id}`,
    email: `${id}@example.test`,
    employee_code: code,
    job_title: null,
    employment_type: 'full_time',
    status: 'active',
    timezone: 'Asia/Kolkata',
    location: null,
    hired_on: null,
    terminated_at: null,
    department: null,
    team: null,
    manager: null,
    account: null,
    access: 'none',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
  }
}

const EMPLOYEES: Page<Employee> = {
  items: [demoEmployee('e1', 'DEMO-001'), demoEmployee('e2', 'DEMO-002'), demoEmployee('e3', null)],
  total: 3,
  page: 1,
  page_size: 25,
  pages: 1,
}
let states: Record<string, string>
let connection: DialyncConnection
let getSpy: { mock: { calls: unknown[][] } }

function mockApi() {
  getSpy = vi.spyOn(api, 'get').mockImplementation((path: string) => {
    if (path === '/integrations/dialync') return Promise.resolve(connection)
    if (path.startsWith('/employees?')) return Promise.resolve(EMPLOYEES)
    const state = path.match(/^\/integrations\/dialync\/employees\/(\w+)$/)
    if (state) return Promise.resolve({ employee_id: state[1], state: states[state[1]], last_sync_at: connection.last_sync_at })
    return Promise.reject(new Error(`unexpected GET ${path}`))
  })
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>
        <MemoryRouter>{children}</MemoryRouter>
      </QueryClientProvider>
    )
  }
  return { client, ...render(<IntegrationsSettings />, { wrapper: Wrapper }) }
}

const badge = (label: string) => screen.findByText(label, { selector: '[data-slot="badge"]' })

beforeEach(() => {
  connection = NOT_CONFIGURED
  states = { e1: 'connected', e2: 'not_connected' }
  useAuthStore.setState({ permissions: ['POLICY_MANAGE', 'EMPLOYEE_VIEW'] })
  mockApi()
})

afterEach(() => {
  vi.restoreAllMocks()
  useAuthStore.setState({ permissions: [] })
})

describe('Settings → Integrations → Dialync', () => {
  it('shows a read-only status, with no way to enter, change or remove a key', async () => {
    connection = CONNECTED
    const writes = [vi.spyOn(api, 'put'), vi.spyOn(api, 'post'), vi.spyOn(api, 'patch'), vi.spyOn(api, 'delete')]
    const { container } = renderPage()

    expect(await badge('Connected')).toBeTruthy()
    const status = container.querySelector('dl') as HTMLElement
    expect(within(status).getByText('Configured on the server')).toBeTruthy()
    expect(within(status).getByText('Connected')).toBeTruthy()
    expect(within(status).getByText('Last successful sync')).toBeTruthy()
    expect(within(status).getByText('None')).toBeTruthy() // no sync error

    expect(container.querySelector('input, textarea, form')).toBeNull()
    for (const name of [/connect/i, /replace/i, /disconnect/i, /save/i]) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
    expect(screen.getByText(/The Dialync key stays on the server/)).toBeTruthy()
    for (const write of writes) expect(write).not.toHaveBeenCalled()
  })

  it('explains how the server is configured, with this workspace’s ID to copy', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderPage()

    expect(await badge('Not configured')).toBeTruthy()
    const help = screen.getByText(/configured by whoever runs your WorkPulse server/).closest('[role="status"]') as HTMLElement
    for (const name of ['DIALYNC_API_URL', 'DIALYNC_API_KEY', 'WORKPULSE_INTEGRATION_API_KEY', 'DIALYNC_COMPANY_ID']) {
      expect(within(help).getByText(name)).toBeTruthy()
    }
    expect(within(help).getByText(WORKSPACE_ID)).toBeTruthy()
    fireEvent.click(within(help).getByRole('button', { name: 'Copy ID' }))
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(WORKSPACE_ID))
    expect(screen.getByText('Never')).toBeTruthy()
  })

  it('says the first sync is coming once configured', async () => {
    connection = WAITING
    renderPage()
    expect(await badge('Waiting for first sync')).toBeTruthy()
    expect(screen.getByText(/The first sync runs within about 5 minutes/)).toBeTruthy()
    expect(screen.queryByText(/configured by whoever runs your WorkPulse server/)).toBeNull()
  })

  it('shows a failing sync as disconnected, with why and the last good sync', async () => {
    connection = { ...CONNECTED, connected: false, last_error: 'unauthorized' }
    renderPage()
    expect(await badge('Disconnected')).toBeTruthy()
    expect(screen.getByText(/DIALYNC_API_KEY on WorkPulse doesn’t match WORKPULSE_INTEGRATION_API_KEY on Dialync/)).toBeTruthy()
    expect(screen.queryByText('Never')).toBeNull() // the last successful sync is still shown
  })

  it('lists each employee with their Dialync state, asking only about employees with a code', async () => {
    connection = CONNECTED
    renderPage()
    const table = await screen.findByRole('table', { name: 'Dialync state of each employee' })

    await waitFor(() => expect(within(table).getByText('Connected')).toBeTruthy())
    const row = (name: string) => within(table).getByText(name).closest('tr') as HTMLElement
    expect(within(row('Demo e1')).getByText('Connected')).toBeTruthy()
    expect(within(row('Demo e2')).getByText('Not connected')).toBeTruthy()
    expect(within(row('Demo e3')).getByText('No employee code')).toBeTruthy()
    expect(screen.getByText(/On this page: 1 connected · 1 not connected · 1 without an employee code/)).toBeTruthy()

    const stateRequests = getSpy.mock.calls.map((call) => String(call[0])).filter((p) => p.includes('/integrations/dialync/employees/'))
    expect(new Set(stateRequests)).toEqual(new Set(['/integrations/dialync/employees/e1', '/integrations/dialync/employees/e2']))
  })

  it('re-checks the employees’ states when a sync finishes', async () => {
    connection = WAITING
    states = { e1: 'not_connected', e2: 'not_connected' }
    const { client } = renderPage()
    const table = await screen.findByRole('table', { name: 'Dialync state of each employee' })
    const row = () => within(table).getByText('Demo e1').closest('tr') as HTMLElement
    await waitFor(() => expect(within(row()).getByText('Not connected')).toBeTruthy())

    // The first sync matches e1: the status refresh brings the new state without waiting for it to go stale.
    connection = CONNECTED
    states = { e1: 'connected', e2: 'not_connected' }
    await act(() => client.invalidateQueries({ queryKey: dialyncKeys.connection() }))
    await waitFor(() => expect(within(row()).getByText('Connected')).toBeTruthy())
  })

  it('is closed to people who can’t manage policies', async () => {
    useAuthStore.setState({ permissions: ['EMPLOYEE_VIEW'] })
    renderPage()
    expect(screen.queryByText('Dialync')).toBeNull()
    expect(getSpy).not.toHaveBeenCalled()
  })
})
