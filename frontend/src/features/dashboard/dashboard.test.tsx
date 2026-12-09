import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { type Api, ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'

import {
  formatBytes,
  loadDashboard,
  loadUsageSnapshot,
  MAX_KNOWLEDGE_BASE_PAGES,
  RECENT_CONVERSATIONS,
  timeAgo,
  totals,
} from './summary'

const listKnowledgeBases = vi.fn()
const listConversations = vi.fn()
const usage = vi.fn()
const retrieval = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    knowledgeBases: { list: (...args: unknown[]) => listKnowledgeBases(...args) },
    conversations: { list: (...args: unknown[]) => listConversations(...args) },
    analytics: {
      usage: (...args: unknown[]) => usage(...args),
      retrieval: (...args: unknown[]) => retrieval(...args),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn() },
}))

type KnowledgeBase = Schemas['KnowledgeBaseOut']
type Conversation = Schemas['ConversationOut']

function kb(
  id: string,
  name: string,
  byStatus: Record<string, number> = {},
  extra: Partial<KnowledgeBase['stats']> = {},
): KnowledgeBase {
  return {
    id,
    name,
    description: null,
    chunk_size_tokens: 500,
    chunk_overlap_tokens: 50,
    embedding_profile: 'default',
    created_by_user_id: 'u1',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    stats: {
      document_count: Object.values(byStatus).reduce((a, b) => a + b, 0),
      documents_by_status: byStatus,
      chunk_count: 0,
      total_bytes: 0,
      ...extra,
    },
  }
}

function conversation(id: string, title: string, kbId: string, updatedAt: string): Conversation {
  return {
    id,
    title,
    knowledge_base_id: kbId,
    created_at: '2026-12-01T00:00:00Z',
    updated_at: updatedAt,
  }
}

function page<T>(items: T[], next: string | null = null) {
  return { items, has_more: next !== null, next_cursor: next }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function signIn(memberships: Schemas['MembershipOut'][]) {
  useAuthStore.setState({
    status: 'signed-in',
    accessToken: 'tok',
    user: {
      id: 'u1',
      email: 'ada@example.com',
      full_name: 'Ada',
      is_active: true,
      created_at: '2026-12-01T00:00:00Z',
      last_login_at: null,
    },
    memberships,
  })
  useOrgStore.setState({ currentOrgId: memberships[0]?.organization.id ?? null })
}

const member = (id: string, name: string, role: Schemas['OrgRole']) => ({
  organization: { id, name, slug: id },
  role,
})

function renderDashboard() {
  const router = createMemoryRouter(routes, { initialEntries: ['/'] })
  render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
  return router
}

beforeEach(() => {
  listKnowledgeBases.mockReset()
  listConversations.mockReset()
  usage.mockReset()
  retrieval.mockReset()
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
})

describe('totals', () => {
  it('adds up every knowledge base and leaves out documents being deleted', () => {
    const result = totals([
      kb('a', 'A', { READY: 3, FAILED: 1, DELETING: 4 }, { chunk_count: 30, total_bytes: 1000 }),
      kb('b', 'B', { READY: 2, PROCESSING: 1, PENDING: 2 }, { chunk_count: 12, total_bytes: 24 }),
    ])
    expect(result).toEqual({
      knowledgeBases: 2,
      documents: 9,
      byStatus: { READY: 5, PROCESSING: 1, PENDING: 2, FAILED: 1 },
      chunks: 42,
      bytes: 1024,
    })
  })

  it('is all zeros without knowledge bases, and a missing status counts as none', () => {
    expect(totals([])).toEqual({
      knowledgeBases: 0,
      documents: 0,
      byStatus: { READY: 0, PROCESSING: 0, PENDING: 0, FAILED: 0 },
      chunks: 0,
      bytes: 0,
    })
    expect(totals([kb('a', 'A')]).documents).toBe(0)
  })
})

describe('formatBytes', () => {
  it.each([
    [0, '0 bytes'],
    [1, '1 byte'],
    [1023, '1023 bytes'],
    [1024, '1 KB'],
    [1536, '1.5 KB'],
    [10 * 1024 - 1, '10 KB'],
    [10 * 1024, '10 KB'],
    [1.5 * 1024 ** 2, '1.5 MB'],
    [250 * 1024 ** 3, '250 GB'],
    [2048 * 1024 ** 4, '2048 TB'],
  ])('%d → %s', (bytes, shown) => {
    expect(formatBytes(bytes)).toBe(shown)
  })
})

describe('timeAgo', () => {
  const now = Date.parse('2026-12-07T12:00:00Z')
  it.each([
    ['2026-12-07T11:59:30Z', 'just now'],
    ['2026-12-07T11:59:00Z', '1 minute ago'],
    ['2026-12-07T11:55:00Z', '5 minutes ago'],
    ['2026-12-07T09:00:00Z', '3 hours ago'],
    ['2026-12-06T12:00:00Z', 'yesterday'],
    ['2026-11-23T12:00:00Z', '2 weeks ago'],
    ['2026-09-07T12:00:00Z', '3 months ago'],
    ['2025-12-07T12:00:00Z', 'last year'],
  ])('%s → %s', (iso, shown) => {
    expect(timeAgo(iso, now)).toBe(shown)
  })
})

describe('loadDashboard', () => {
  function fakeApi() {
    return {
      knowledgeBases: { list: listKnowledgeBases },
      conversations: { list: listConversations },
    } as unknown as Api
  }

  it('reads every page of knowledge bases and the most recent conversations', async () => {
    listKnowledgeBases
      .mockResolvedValueOnce(page([kb('a', 'A')], 'c1'))
      .mockResolvedValueOnce(page([kb('b', 'B')]))
    listConversations.mockResolvedValue(page([conversation('c', 'Q', 'a', '2026-12-07T00:00:00Z')]))

    const data = await loadDashboard(fakeApi(), 'org-1')

    expect(data.knowledgeBases.map((k) => k.id)).toEqual(['a', 'b'])
    expect(data.partial).toBe(false)
    expect(data.conversations).toHaveLength(1)
    expect(listKnowledgeBases.mock.calls).toEqual([
      ['org-1', { limit: 100, cursor: null }],
      ['org-1', { limit: 100, cursor: 'c1' }],
    ])
    expect(listConversations).toHaveBeenCalledWith('org-1', { limit: RECENT_CONVERSATIONS })
  })

  it('stops after a bounded number of pages and says the totals are partial', async () => {
    let n = 0
    listKnowledgeBases.mockImplementation(() =>
      Promise.resolve(page([kb(`k${n}`, 'K')], `c${++n}`)),
    )
    listConversations.mockResolvedValue(page([]))

    const data = await loadDashboard(fakeApi(), 'org-1')

    expect(listKnowledgeBases).toHaveBeenCalledTimes(MAX_KNOWLEDGE_BASE_PAGES)
    expect(data.knowledgeBases).toHaveLength(MAX_KNOWLEDGE_BASE_PAGES)
    expect(data.partial).toBe(true)
  })

  it('treats has_more without a cursor as the last page', async () => {
    listKnowledgeBases.mockResolvedValue({
      items: [kb('a', 'A')],
      has_more: true,
      next_cursor: null,
    })
    listConversations.mockResolvedValue(page([]))

    const data = await loadDashboard(fakeApi(), 'org-1')

    expect(listKnowledgeBases).toHaveBeenCalledOnce()
    expect(data.partial).toBe(false)
  })
})

describe('DashboardPage', () => {
  it('shows the totals, documents by status and recent conversations', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER')])
    listKnowledgeBases.mockResolvedValue(
      page([
        kb(
          'kb-1',
          'Handbook',
          { READY: 4, FAILED: 1 },
          { chunk_count: 1200, total_bytes: 3 * 1024 ** 2 },
        ),
        kb('kb-2', 'Contracts', { PROCESSING: 2, PENDING: 1 }, { total_bytes: 512 * 1024 }),
      ]),
    )
    listConversations.mockResolvedValue(
      page([conversation('conv-1', 'Leave policy', 'kb-1', new Date().toISOString())]),
    )

    renderDashboard()

    expect(screen.getByRole('status')).toHaveTextContent('Loading the dashboard')
    const kbStat = await screen.findByRole('heading', { name: 'Knowledge bases', level: 2 })
    expect(
      screen.getByRole('heading', { level: 1, name: 'Dashboard' }).nextElementSibling,
    ).toHaveTextContent('Acme')
    expect(kbStat.closest('[data-slot=card]')).toHaveTextContent('2')
    const documents = screen
      .getByRole('heading', { name: 'Documents', level: 2 })
      .closest('[data-slot=card]')
    expect(documents).toHaveTextContent('8')
    expect(documents).toHaveTextContent('3.5 MB stored')
    const ready = screen
      .getByRole('heading', { name: 'Ready to search' })
      .closest('[data-slot=card]')
    expect(ready).toHaveTextContent('4')
    expect(ready).toHaveTextContent('1,200 passages indexed')
    const failed = screen
      .getByRole('heading', { name: 'Failed', level: 2 })
      .closest('[data-slot=card]')
    expect(failed).toHaveTextContent('Open the knowledge base to see why')

    const byStatus = screen
      .getByRole('heading', { name: 'Documents by status' })
      .closest('[data-slot=card]') as HTMLElement
    const rows = within(byStatus)
      .getAllByRole('term')
      .map((term) => [term.textContent, term.nextElementSibling?.textContent])
    expect(rows).toEqual([
      ['Ready', '4'],
      ['Processing', '2'],
      ['Waiting', '1'],
      ['Failed', '1'],
    ])

    const link = screen.getByRole('link', { name: /Leave policy/ })
    expect(link).toHaveAttribute('href', '/chat/conv-1')
    expect(link).toHaveTextContent('Handbook')
    expect(link).toHaveTextContent('just now')
    // Usage is for owners and admins (the analytics endpoints refuse members).
    expect(screen.queryByRole('heading', { name: /Usage/ })).not.toBeInTheDocument()
    expect(usage).not.toHaveBeenCalled()
    expect(retrieval).not.toHaveBeenCalled()
    expect(listKnowledgeBases).toHaveBeenCalledWith('org-1', { limit: 100, cursor: null })
  })

  it('says when nothing failed and when nothing was asked yet', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER')])
    listKnowledgeBases.mockResolvedValue(page([kb('kb-1', 'Handbook', {}, { chunk_count: 1 })]))
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    const failed = (await screen.findByRole('heading', { name: 'Failed', level: 2 })).closest(
      '[data-slot=card]',
    )
    expect(failed).toHaveTextContent('None')
    expect(screen.getByText('1 passage indexed')).toBeInTheDocument()
    expect(screen.getByText('No documents uploaded yet.')).toBeInTheDocument()
    expect(screen.getByText('You have not asked anything yet.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Start a conversation' })).toHaveAttribute(
      'href',
      '/chat',
    )
  })

  it('offers owners and admins to create the first knowledge base', async () => {
    signIn([member('org-1', 'Acme', 'ADMIN')])
    listKnowledgeBases.mockResolvedValue(page([]))
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    await screen.findByRole('heading', { name: 'No knowledge bases yet' })
    expect(screen.getByRole('link', { name: 'Create a knowledge base' })).toHaveAttribute(
      'href',
      '/knowledge-bases',
    )
  })

  it('tells members who can create a knowledge base instead of offering it', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER')])
    listKnowledgeBases.mockResolvedValue(page([]))
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    await screen.findByRole('heading', { name: 'No knowledge bases yet' })
    expect(screen.getByText(/An owner or admin of this organization creates/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Create a knowledge base' })).not.toBeInTheDocument()
  })

  it('says when the totals cover only part of the knowledge bases', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER')])
    listKnowledgeBases.mockImplementation((_org: string, query: { cursor: string | null }) =>
      Promise.resolve(page([kb(`k-${query.cursor}`, 'K')], `next-${query.cursor}`)),
    )
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    expect(
      await screen.findByText(
        /more knowledge bases than the dashboard reads; the totals cover the first 10/,
      ),
    ).toBeInTheDocument()
  })

  it('shows a failure with its reference and loads again on retry', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER')])
    listKnowledgeBases.mockRejectedValueOnce(
      new ApiError({
        status: 500,
        code: 'INTERNAL',
        message: 'Something went wrong.',
        requestId: 'req-9',
      }),
    )
    const second = deferred<ReturnType<typeof page<KnowledgeBase>>>()
    listKnowledgeBases.mockReturnValue(second.promise)
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The dashboard could not be loaded')
    expect(alert).toHaveTextContent('Something went wrong.')
    expect(alert).toHaveTextContent('req-9')

    await userEvent.click(within(alert).getByRole('button', { name: 'Try again' }))

    // The old failure goes at once: the retry is shown loading until it answers.
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Loading the dashboard')
    await act(async () => second.resolve(page([kb('kb-1', 'Handbook', { READY: 1 })])))

    expect(await screen.findByRole('heading', { name: 'Documents by status' })).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(listKnowledgeBases).toHaveBeenCalledTimes(2)
  })

  it('reloads for a newly chosen organization and never shows the previous one’s late answer', async () => {
    signIn([member('org-1', 'Acme', 'MEMBER'), member('org-2', 'Beta', 'MEMBER')])
    const slow = deferred<ReturnType<typeof page<KnowledgeBase>>>()
    listKnowledgeBases.mockImplementation((org: string) =>
      org === 'org-1'
        ? slow.promise
        : Promise.resolve(page([kb('kb-b', 'Beta docs', { READY: 7 })])),
    )
    listConversations.mockResolvedValue(page([]))

    renderDashboard()
    await screen.findByRole('status')
    act(() => useOrgStore.setState({ currentOrgId: 'org-2' }))

    const ready = (await screen.findByRole('heading', { name: 'Ready to search' })).closest(
      '[data-slot=card]',
    )
    expect(ready).toHaveTextContent('7')

    await act(async () => slow.resolve(page([kb('kb-a', 'Acme docs', { READY: 99 })])))

    expect(
      screen.getByRole('heading', { name: 'Ready to search' }).closest('[data-slot=card]'),
    ).toHaveTextContent('7')
    expect(screen.queryByText(/99/)).not.toBeInTheDocument()
    expect(listKnowledgeBases).toHaveBeenCalledWith('org-2', { limit: 100, cursor: null })
  })

  it('without an organization, says so and loads nothing', async () => {
    signIn([])

    renderDashboard()

    expect(
      await screen.findByRole('heading', { name: 'You are not in an organization' }),
    ).toBeInTheDocument()
    expect(listKnowledgeBases).not.toHaveBeenCalled()
  })
})

// --- usage snapshot (owners and admins) ------------------------------------------------------

const RANGE = { from: '2026-12-02', to: '2026-12-08' }

function usageReport(
  totals: { events: number; input_tokens: number; output_tokens: number; cost_usd: string },
  range = RANGE,
): Schemas['UsageReportOut'] {
  return { range, granularity: 'day', totals, series: [] }
}

function retrievalReport(perDay: [string, number][], range = RANGE): Schemas['RetrievalReportOut'] {
  const none = { count: 0, p50: null, p95: null, p99: null }
  return {
    range,
    latency_ms: { retrieval: none, rerank: none, generation: none, total: none },
    questions_per_day: perDay.map(([day, questions]) => ({ day, questions, failed: 0 })),
    outcomes: { answered: 0, not_found: 0, withheld: 0, failed: 0 },
    not_found_rate: null,
  }
}

const SPENT = usageReport({
  events: 12_345,
  input_tokens: 1_200_000,
  output_tokens: 34_000,
  cost_usd: '18.504200',
})

function oneKnowledgeBase() {
  listKnowledgeBases.mockResolvedValue(page([kb('kb-1', 'Handbook', { READY: 1 })]))
  listConversations.mockResolvedValue(page([]))
}

const usageCard = () =>
  screen
    .getByRole('heading', { name: 'Usage, last 7 days' })
    .closest('[data-slot=card]') as HTMLElement

const figures = (card: HTMLElement) =>
  within(card)
    .getAllByRole('term')
    .map((term) => [term.textContent, term.nextElementSibling?.textContent])

describe('loadUsageSnapshot', () => {
  it('reads the last 7 UTC days and adds up tokens and questions', async () => {
    usage.mockResolvedValue(SPENT)
    retrieval.mockResolvedValue(
      retrievalReport([
        ['2026-12-03', 4],
        ['2026-12-08', 9],
      ]),
    )
    const fake = { analytics: { usage, retrieval } } as unknown as Api

    // 23:30 in New York on 7 December is already 8 December in UTC.
    const snapshot = await loadUsageSnapshot(fake, 'org-1', new Date('2026-12-07T23:30:00-05:00'))

    expect(usage).toHaveBeenCalledWith('org-1', RANGE)
    expect(retrieval).toHaveBeenCalledWith('org-1', RANGE)
    expect(snapshot).toEqual({
      range: RANGE,
      cost: 18.5042,
      tokens: 1_234_000,
      calls: 12_345,
      questions: 13,
    })
  })
})

describe('the usage snapshot', () => {
  it.each(['OWNER', 'ADMIN'] as const)(
    'shows an %s the last 7 days’ cost, questions, tokens and calls',
    async (role) => {
      signIn([member('org-1', 'Acme', role)])
      oneKnowledgeBase()
      usage.mockResolvedValue(SPENT)
      retrieval.mockResolvedValue(retrievalReport([['2026-12-05', 3]]))

      renderDashboard()

      await screen.findByRole('heading', { name: 'Usage, last 7 days' })
      const card = usageCard()
      expect(await within(card).findByText('Estimated cost')).toBeInTheDocument()
      expect(figures(card)).toEqual([
        ['Estimated cost', '$18.50'],
        ['Questions', '3'],
        ['Tokens', '1.2M'],
        ['AI calls', '12.3K'],
      ])
      expect(card).toHaveTextContent('2 Dec – 8 Dec · days in UTC')
      expect(within(card).getByRole('link', { name: 'Open analytics' })).toHaveAttribute(
        'href',
        '/analytics?days=7',
      )
    },
  )

  it('shows small amounts and an empty week as they are', async () => {
    signIn([member('org-1', 'Acme', 'OWNER')])
    oneKnowledgeBase()
    usage.mockResolvedValue(
      usageReport({ events: 0, input_tokens: 0, output_tokens: 0, cost_usd: '0.000000' }),
    )
    retrieval.mockResolvedValue(retrievalReport([]))

    renderDashboard()

    await screen.findByRole('heading', { name: 'Usage, last 7 days' })
    expect(await within(usageCard()).findByText('Estimated cost')).toBeInTheDocument()
    expect(figures(usageCard())).toEqual([
      ['Estimated cost', '$0.00'],
      ['Questions', '0'],
      ['Tokens', '0'],
      ['AI calls', '0'],
    ])
  })

  it('loads on its own: the rest of the dashboard shows first, and a failure stays in the card', async () => {
    signIn([member('org-1', 'Acme', 'OWNER')])
    oneKnowledgeBase()
    const first = deferred<Schemas['UsageReportOut']>()
    usage.mockReturnValueOnce(first.promise).mockResolvedValue(SPENT)
    retrieval.mockResolvedValue(retrievalReport([]))

    renderDashboard()

    await screen.findByRole('heading', { name: 'Documents by status' })
    expect(within(usageCard()).getByRole('status')).toHaveTextContent('Loading usage')
    expect(usageCard()).toHaveTextContent('Days in UTC')

    await act(async () =>
      first.reject(
        new ApiError({ status: 500, code: 'INTERNAL', message: 'Something went wrong.' }),
      ),
    )
    const alert = await within(usageCard()).findByRole('alert')
    expect(alert).toHaveTextContent('Usage could not be loaded')
    expect(screen.getByRole('heading', { name: 'Documents by status' })).toBeInTheDocument()
    expect(screen.getAllByRole('alert')).toHaveLength(1)

    await userEvent.click(within(alert).getByRole('button', { name: 'Try again' }))
    expect(await within(usageCard()).findByText('$18.50')).toBeInTheDocument()
    expect(usage).toHaveBeenCalledTimes(2)
  })

  it('is not shown when the organization has no knowledge bases yet', async () => {
    signIn([member('org-1', 'Acme', 'OWNER')])
    listKnowledgeBases.mockResolvedValue(page([]))
    listConversations.mockResolvedValue(page([]))

    renderDashboard()

    await screen.findByRole('heading', { name: 'No knowledge bases yet' })
    expect(screen.queryByRole('heading', { name: /Usage/ })).not.toBeInTheDocument()
    expect(usage).not.toHaveBeenCalled()
  })

  it('follows the organization: another one’s usage is read, a member’s is not', async () => {
    signIn([
      member('org-1', 'Acme', 'OWNER'),
      member('org-2', 'Beta', 'ADMIN'),
      member('org-3', 'Gamma', 'MEMBER'),
    ])
    oneKnowledgeBase()
    usage.mockImplementation((org: string) =>
      Promise.resolve(
        org === 'org-1'
          ? SPENT
          : usageReport({ events: 2, input_tokens: 5, output_tokens: 0, cost_usd: '0.002500' }),
      ),
    )
    retrieval.mockResolvedValue(retrievalReport([]))

    renderDashboard()
    expect(await screen.findByText('$18.50')).toBeInTheDocument()

    act(() => useOrgStore.setState({ currentOrgId: 'org-2' }))
    expect(await screen.findByText('$0.0025')).toBeInTheDocument()
    expect(screen.queryByText('$18.50')).not.toBeInTheDocument()
    expect(usage).toHaveBeenLastCalledWith('org-2', expect.anything())

    act(() => useOrgStore.setState({ currentOrgId: 'org-3' }))
    await screen.findByRole('heading', { name: 'Documents by status' })
    expect(screen.queryByRole('heading', { name: /Usage/ })).not.toBeInTheDocument()
    expect(usage).toHaveBeenCalledTimes(2)
  })
})
