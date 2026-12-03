import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, api } from '@/lib/api-client'
import type { LiveSession, Page } from '@/types/api'

import { SessionLog } from './live-page'

// Test fixtures only: a fake log of "Demo" sessions on example.test addresses. Nothing here is real data.
let total = 25

function demoSession(n: number): LiveSession {
  return {
    id: `demo-session-${n}`,
    status: 'ended',
    employee: {
      id: `demo-employee-${n % 4}`,
      full_name: `Demo Employee ${n}`,
      email: `demo.employee.${n}@example.test`,
      job_title: null,
      status: 'active',
    },
    device: { id: 'demo-device', name: 'Demo laptop', os: 'windows' },
    viewer_name: 'Demo Viewer',
    created_at: '2026-12-01T09:00:00Z',
    connected_at: '2026-12-01T09:00:05Z',
    expires_at: '2026-12-01T09:30:00Z',
    ended_at: '2026-12-01T09:04:00Z',
    end_reason: 'viewer_stopped',
    duration_seconds: 235,
    reconnects: 0,
    media_route: 'p2p',
    connection_state: 'closed',
  }
}

/** The page the server would return for a request path, built from the fake log. Newest session first. */
function demoPage(path: string): Page<LiveSession> {
  const query = new URLSearchParams(path.split('?')[1])
  const page = Number(query.get('page') ?? 1)
  const pageSize = Number(query.get('page_size') ?? 10)
  const first = (page - 1) * pageSize
  const last = Math.min(total, first + pageSize)
  const items: LiveSession[] = []
  for (let offset = first; offset < last; offset += 1) items.push(demoSession(total - offset))
  return { items, total, page, page_size: pageSize, pages: Math.max(1, Math.ceil(total / pageSize)) }
}

function mockLogRequests() {
  return vi.spyOn(api, 'get').mockImplementation((path: string) => Promise.resolve(demoPage(path)))
}

function renderLog() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>
  }
  render(<SessionLog />, { wrapper: Wrapper })
  return client
}

const previousButton = () => screen.getByRole('button', { name: 'Previous page' }) as HTMLButtonElement
const nextButton = () => screen.getByRole('button', { name: 'Next page' }) as HTMLButtonElement
/** Body rows of the session table (the header row is left out). */
const bodyRows = () => screen.queryAllByRole('row').slice(1)

describe('SessionLog pagination', () => {
  beforeEach(() => {
    total = 25
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('shows the first ten sessions with the page and total, and disables Previous', async () => {
    const get = mockLogRequests()
    renderLog()

    expect(await screen.findByText('Showing 1–10 of 25')).toBeTruthy()
    expect(screen.getByText('Page 1 of 3')).toBeTruthy()
    expect(bodyRows()).toHaveLength(10)
    expect(previousButton().disabled).toBe(true)
    expect(nextButton().disabled).toBe(false)
    expect(get).toHaveBeenCalledTimes(1) // one request on mount, not one per control
    expect(get).toHaveBeenCalledWith('/live/sessions?page=1&page_size=10')
  })

  it('asks the server for the next page and shows its rows', async () => {
    const get = mockLogRequests()
    renderLog()
    await screen.findByText('Showing 1–10 of 25')

    fireEvent.click(nextButton())

    expect(await screen.findByText('Showing 11–20 of 25')).toBeTruthy()
    expect(get).toHaveBeenLastCalledWith('/live/sessions?page=2&page_size=10')
    expect(screen.getByText('Page 2 of 3')).toBeTruthy()
    expect(previousButton().disabled).toBe(false)
  })

  it('disables Next on the last page, which holds the remaining rows', async () => {
    mockLogRequests()
    renderLog()
    await screen.findByText('Showing 1–10 of 25')
    fireEvent.click(nextButton())
    await screen.findByText('Showing 11–20 of 25')
    fireEvent.click(nextButton())

    expect(await screen.findByText('Showing 21–25 of 25')).toBeTruthy()
    expect(bodyRows()).toHaveLength(5)
    expect(screen.getByText('Page 3 of 3')).toBeTruthy()
    expect(nextButton().disabled).toBe(true)
  })

  it('changing the rows per page starts again from page one', async () => {
    const get = mockLogRequests()
    renderLog()
    await screen.findByText('Showing 1–10 of 25')
    fireEvent.click(nextButton())
    await screen.findByText('Showing 11–20 of 25')

    fireEvent.keyDown(screen.getByRole('combobox', { name: 'Rows per page' }), { key: 'Enter' })
    fireEvent.click(await screen.findByRole('option', { name: '25' }))

    expect(await screen.findByText('Showing 1–25 of 25')).toBeTruthy()
    expect(get).toHaveBeenLastCalledWith('/live/sessions?page=1&page_size=25')
    expect(bodyRows()).toHaveLength(25)
  })

  it('shows a loading placeholder, not a table, until the first page arrives', () => {
    vi.spyOn(api, 'get').mockImplementation(() => new Promise(() => {}))
    renderLog()

    expect(screen.getByRole('heading', { name: 'Session log' })).toBeTruthy()
    expect(screen.queryByRole('table')).toBeNull()
    expect(screen.queryByText(/Showing /)).toBeNull()
  })

  it('shows the empty state, with no pager, when there are no sessions', async () => {
    total = 0
    const get = mockLogRequests()
    renderLog()

    expect(await screen.findByText('No live sessions yet')).toBeTruthy()
    expect(screen.queryByRole('table')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Next page' })).toBeNull()
    expect(get).toHaveBeenCalledWith('/live/sessions?page=1&page_size=10')
  })

  it('shows the error, and retrying asks again for the same page', async () => {
    const get = vi
      .spyOn(api, 'get')
      .mockRejectedValueOnce(new ApiError(500, 'http_500', 'The session log is unavailable right now.'))
      .mockImplementation((path: string) => Promise.resolve(demoPage(path)))
    renderLog()

    expect(await screen.findByText('The session log is unavailable right now.')).toBeTruthy()
    expect(screen.queryByRole('table')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findByText('Showing 1–10 of 25')).toBeTruthy()
    expect(get).toHaveBeenCalledTimes(2)
    expect(get).toHaveBeenLastCalledWith('/live/sessions?page=1&page_size=10')
  })

  it('moves to the last page that still exists when the log shrinks', async () => {
    const get = mockLogRequests()
    const client = renderLog()
    await screen.findByText('Showing 1–10 of 25')
    fireEvent.click(nextButton())
    await screen.findByText('Showing 11–20 of 25')

    total = 5 // an employee and their sessions were removed
    await act(async () => {
      await client.invalidateQueries({ queryKey: ['live', 'log'] })
    })

    expect(await screen.findByText('Showing 1–5 of 5')).toBeTruthy()
    expect(screen.getByText('Page 1 of 1')).toBeTruthy()
    expect(get).toHaveBeenLastCalledWith('/live/sessions?page=1&page_size=10')
  })

  it('keeps the current page when the 15-second refresh runs', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const get = mockLogRequests()
    renderLog()
    await screen.findByText('Showing 1–10 of 25')
    fireEvent.click(nextButton())
    await screen.findByText('Showing 11–20 of 25')
    get.mockClear()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(15_000)
    })

    expect(get).toHaveBeenCalled()
    for (const [path] of get.mock.calls) expect(path).toBe('/live/sessions?page=2&page_size=10')
    expect(screen.getByText('Showing 11–20 of 25')).toBeTruthy()
  })
})
