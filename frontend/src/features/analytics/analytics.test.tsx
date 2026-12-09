import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { useUiStore } from '@/stores/ui'

import {
  daysBetween,
  formatCompact,
  formatCost,
  formatDuration,
  formatShare,
  niceTicks,
  parsePeriod,
  periodRange,
  questionsByDay,
  type RetrievalReport,
  shortDay,
  type UsageReport,
  usageByDay,
  usageByKind,
} from './report'

const usage = vi.fn()
const documents = vi.fn()
const retrieval = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    analytics: {
      usage: (...args: unknown[]) => usage(...args),
      documents: (...args: unknown[]) => documents(...args),
      retrieval: (...args: unknown[]) => retrieval(...args),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn(), reload: vi.fn() },
}))

type Role = Schemas['OrgRole']
const NOW = new Date('2026-12-08T12:00:00Z')
const RANGE = { from: '2026-12-06', to: '2026-12-08' }

function point(
  period: string,
  eventType: UsageReport['series'][number]['event_type'],
  model: string,
  tokens: [number, number],
  cost: string,
  events = 1,
): UsageReport['series'][number] {
  return {
    period,
    event_type: eventType,
    model,
    events,
    input_tokens: tokens[0],
    output_tokens: tokens[1],
    cost_usd: cost,
  }
}

function usageReport(series: UsageReport['series'], range = RANGE): UsageReport {
  const sum = (pick: (p: UsageReport['series'][number]) => number) =>
    series.reduce((total, p) => total + pick(p), 0)
  return {
    range,
    granularity: 'day',
    totals: {
      events: sum((p) => p.events),
      input_tokens: sum((p) => p.input_tokens),
      output_tokens: sum((p) => p.output_tokens),
      cost_usd: sum((p) => Number(p.cost_usd)).toFixed(6),
    },
    series,
  }
}

const latency = (count: number, p50: number | null, p95: number | null, p99: number | null) => ({
  count,
  p50,
  p95,
  p99,
})

function retrievalReport(overrides: Partial<RetrievalReport> = {}): RetrievalReport {
  return {
    range: RANGE,
    latency_ms: {
      retrieval: latency(4, 250, 385, 397),
      rerank: latency(0, null, null, null),
      generation: latency(4, 1500, 2850, 2970),
      total: latency(4, 1750, 3235, 3367),
    },
    questions_per_day: [
      { day: '2026-12-06', questions: 4, failed: 0 },
      { day: '2026-12-08', questions: 3, failed: 2 },
    ],
    outcomes: { answered: 3, not_found: 1, withheld: 1, failed: 2 },
    not_found_rate: 0.2,
    ...overrides,
  }
}

function documentsReport(
  overrides: Partial<Schemas['DocumentsReportOut']> = {},
): Schemas['DocumentsReportOut'] {
  return {
    range: RANGE,
    by_status: { PENDING: 1, PROCESSING: 0, READY: 3, FAILED: 1 },
    uploaded: 4,
    processed: { documents: 2, pages: 10, chunks: 45 },
    processing_ms: { count: 4, p50: 338, p95: 3850 },
    end_to_end_ms: { count: 4, p50: 4000, p95: 67_628_376 },
    failures: [
      { error_code: 'TEXT_TOO_LONG', count: 2 },
      { error_code: 'UNKNOWN', count: 1 },
    ],
    ...overrides,
  }
}

const PAID = usageReport([
  point('2026-12-06', 'LLM_COMPLETION', 'gpt-x', [300, 30], '0.002501', 2),
  point('2026-12-06', 'QUERY_REWRITE', 'gpt-x', [50, 5], '0.000100'),
  point('2026-12-08', 'DOC_EMBEDDING', 'bge-small', [900, 0], '0.000000'),
  point('2026-12-08', 'LLM_COMPLETION', 'gpt-y', [100, 10], '0.010000'),
])
const FREE = usageReport([
  point('2026-12-07', 'DOC_EMBEDDING', 'bge-small', [12_000, 0], '0.000000'),
])

function membership(id: string, name: string, role: Role): Schemas['MembershipOut'] {
  return { organization: { id, name, slug: name.toLowerCase() }, role }
}

function signIn(role: Role = 'ADMIN') {
  useAuthStore.setState({
    status: 'signed-in',
    accessToken: 'tok',
    user: {
      id: 'u1',
      email: 'ada@example.com',
      full_name: 'Ada Lovelace',
      is_active: true,
      created_at: '2026-12-01T00:00:00Z',
      last_login_at: null,
    },
    memberships: [membership('org-1', 'Acme', role), membership('org-2', 'Beta', 'OWNER')],
  })
  useOrgStore.setState({ currentOrgId: 'org-1' })
}

function answerWith(report: {
  usage?: UsageReport
  documents?: Schemas['DocumentsReportOut']
  retrieval?: RetrievalReport
}) {
  usage.mockResolvedValue(report.usage ?? PAID)
  documents.mockResolvedValue(report.documents ?? documentsReport())
  retrieval.mockResolvedValue(report.retrieval ?? retrievalReport())
}

function renderAt(path = '/analytics') {
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
  return router
}

function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

const card = (title: string) =>
  screen
    .getByRole('heading', { level: 2, name: title })
    .closest('[data-slot="card"]') as HTMLElement
const rows = (table: HTMLElement) =>
  within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => [...row.querySelectorAll('th, td')].map((cell) => cell.textContent))

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  for (const mock of [usage, documents, retrieval]) mock.mockReset()
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllEnvs()
})

describe('periods and days', () => {
  it.each([
    ['7', 7],
    ['30', 30],
    ['90', 90],
    [null, 30],
    ['14', 30],
    ['abc', 30],
  ])('?days=%s → %s', (value, expected) => {
    expect(parsePeriod(value)).toBe(expected)
  })

  it('counts whole UTC days back from today, today included, whatever the user’s time zone', () => {
    vi.stubEnv('TZ', 'America/New_York')
    // 23:30 in New York on 8 December is already 9 December in UTC.
    const late = new Date('2026-12-08T23:30:00-05:00')
    expect(late.getDate()).toBe(8) // the time zone took effect
    expect(periodRange(7, late)).toEqual({ from: '2026-12-03', to: '2026-12-09' })
    expect(periodRange(30, NOW)).toEqual({ from: '2026-11-09', to: '2026-12-08' })
    expect(periodRange(90, NOW)).toEqual({ from: '2026-09-10', to: '2026-12-08' })
  })

  it('lists the days of a range across months, and a single day', () => {
    expect(daysBetween('2026-11-29', '2026-12-02')).toEqual([
      '2026-11-29',
      '2026-11-30',
      '2026-12-01',
      '2026-12-02',
    ])
    expect(daysBetween('2026-12-05', '2026-12-05')).toEqual(['2026-12-05'])
    // In New York, midnight UTC on 1 December is still 30 November.
    vi.stubEnv('TZ', 'America/New_York')
    expect(shortDay('2026-12-01')).toBe('1 Dec')
  })

  it('fills days without usage and adds up each day', () => {
    expect(usageByDay(PAID)).toEqual([
      { day: '2026-12-06', cost: 0.002601, tokens: 385, events: 3 },
      { day: '2026-12-07', cost: 0, tokens: 0, events: 0 },
      { day: '2026-12-08', cost: 0.01, tokens: 1010, events: 2 },
    ])
    // A period outside the range is ignored rather than added as a day.
    const stray = usageReport([point('2026-12-01', 'RERANK', 'x', [1, 1], '1')])
    expect(usageByDay(stray).map((day) => day.events)).toEqual([0, 0, 0])
  })

  it('adds up usage per kind of call and model, the most expensive first', () => {
    const report = usageReport([
      ...PAID.series,
      point('2026-12-07', 'LLM_COMPLETION', 'gpt-x', [100, 10], '0.001000'),
      point('2026-12-07', 'QUERY_EMBEDDING', 'bge-small', [900, 0], '0.000000'),
      point('2026-12-07', 'QUERY_EMBEDDING', 'a-model', [900, 0], '0.000000'),
      point('2026-12-07', 'RERANK', 'reranker', [2000, 0], '0.000000'),
    ])
    expect(
      usageByKind(report).map((line) => [
        line.eventType,
        line.model,
        line.events,
        line.inputTokens,
        line.outputTokens,
        Number(line.cost.toFixed(6)),
      ]),
    ).toEqual([
      ['LLM_COMPLETION', 'gpt-y', 1, 100, 10, 0.01],
      ['LLM_COMPLETION', 'gpt-x', 3, 400, 40, 0.003501],
      ['QUERY_REWRITE', 'gpt-x', 1, 50, 5, 0.0001],
      // Free: the most tokens first, then by kind, then by model.
      ['RERANK', 'reranker', 1, 2000, 0, 0],
      ['DOC_EMBEDDING', 'bge-small', 1, 900, 0, 0],
      ['QUERY_EMBEDDING', 'a-model', 1, 900, 0, 0],
      ['QUERY_EMBEDDING', 'bge-small', 1, 900, 0, 0],
    ])
  })

  it('fills days without questions', () => {
    expect(questionsByDay(retrievalReport())).toEqual([
      { day: '2026-12-06', questions: 4, failed: 0 },
      { day: '2026-12-07', questions: 0, failed: 0 },
      { day: '2026-12-08', questions: 3, failed: 2 },
    ])
  })
})

describe('numbers', () => {
  it.each([
    [0, '$0.00'],
    [0.00005, '<$0.0001'],
    [0.0001, '$0.0001'],
    [0.0025, '$0.0025'],
    [0.00999, '$0.01'],
    [0.01, '$0.01'],
    [1234.5, '$1,234.50'],
  ])('cost %s → %s', (value, expected) => {
    expect(formatCost(value)).toBe(expected)
  })

  it.each([
    [null, '–'],
    [0, '0 ms'],
    [999, '999 ms'],
    [1000, '1.0 s'],
    [9949, '9.9 s'],
    [9950, '10 s'],
    [59_499, '59 s'],
    [59_500, '1.0 min'],
    [3_596_999, '59.9 min'],
    [3_597_000, '1.0 h'],
    [67_628_376, '18.8 h'],
  ])('duration %s → %s', (value, expected) => {
    expect(formatDuration(value)).toBe(expected)
  })

  it.each([
    [null, '–'],
    [0, '0%'],
    [0.2, '20%'],
    [0.123, '12.3%'],
    [1 / 3, '33.3%'],
    [1, '100%'],
  ])('share %s → %s', (value, expected) => {
    expect(formatShare(value)).toBe(expected)
  })

  it.each([
    [950, '950'],
    [9999, '9,999'],
    [10_000, '10K'],
    [12_900, '12.9K'],
    [4_200_000, '4.2M'],
  ])('count %s → %s', (value, expected) => {
    expect(formatCompact(value)).toBe(expected)
  })

  it.each([
    [0, [0]],
    [1, [0, 0.5, 1]],
    [3, [0, 1, 2, 3]],
    [4, [0, 1, 2, 3, 4]],
    [7, [0, 2, 4, 6, 8]],
    [100, [0, 50, 100]],
    [101, [0, 50, 100, 150]],
    [0.0025, [0, 0.001, 0.002, 0.003]],
  ])('axis up to %s → %o', (max, expected) => {
    expect(niceTicks(max)).toEqual(expected)
  })
})

describe('the analytics page', () => {
  it('is for owners and admins: a member is told so and nothing is requested', async () => {
    signIn('MEMBER')
    renderAt()
    expect(await screen.findByText('Analytics are for owners and admins')).toBeInTheDocument()
    expect(screen.getByText(/Ask an owner or admin of “Acme”/)).toBeInTheDocument()
    expect(usage).not.toHaveBeenCalled()
  })

  it('says when the user is in no organization', async () => {
    signIn()
    useAuthStore.setState({ memberships: [] })
    useOrgStore.setState({ currentOrgId: null })
    renderAt()
    expect(await screen.findByText('You are not in an organization')).toBeInTheDocument()
    expect(usage).not.toHaveBeenCalled()
  })

  it.each(['OWNER', 'ADMIN'] as const)(
    'loads the last 30 UTC days for an %s, with the headline figures',
    async (role) => {
      signIn(role)
      answerWith({})
      renderAt()
      await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })
      const range = { from: '2026-11-09', to: '2026-12-08' }
      expect(usage).toHaveBeenCalledWith('org-1', range)
      expect(documents).toHaveBeenCalledWith('org-1', range)
      expect(retrieval).toHaveBeenCalledWith('org-1', range)
      // The period the API answered for, with its days in UTC.
      expect(screen.getByText('6 Dec – 8 Dec 2026 · days in UTC')).toBeInTheDocument()
      expect(screen.getByRole('combobox', { name: 'Period' })).toHaveValue('30')

      const tile = (name: string) => card(name).textContent
      expect(tile('Estimated cost')).toBe('Estimated cost$0.011,395 tokens · 5 AI calls')
      expect(tile('Questions')).toBe('Questions72 failed')
      expect(tile('Not found in the documents')).toBe(
        'Not found in the documents20%of 5 completed answers',
      )
      expect(tile('Documents processed')).toBe('Documents processed210 pages · 45 passages')
    },
  )

  it('words the headlines in the singular, and when nothing happened', async () => {
    signIn()
    answerWith({
      usage: usageReport([point('2026-12-07', 'RERANK', 'm', [1, 0], '0')]),
      retrieval: retrievalReport({
        outcomes: { answered: 0, not_found: 0, withheld: 0, failed: 0 },
        not_found_rate: null,
        questions_per_day: [],
        latency_ms: {
          retrieval: latency(0, null, null, null),
          rerank: latency(0, null, null, null),
          generation: latency(0, null, null, null),
          total: latency(0, null, null, null),
        },
      }),
      documents: documentsReport({ processed: { documents: 1, pages: 1, chunks: 1 } }),
    })
    renderAt()
    await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })
    expect(card('Estimated cost').textContent).toBe('Estimated cost$0.001 token · 1 AI call')
    expect(card('Questions').textContent).toBe('Questions0None failed')
    expect(card('Not found in the documents').textContent).toBe(
      'Not found in the documents–No completed answers',
    )
    expect(card('Documents processed').textContent).toBe('Documents processed11 page · 1 passage')
    expect(
      within(card('Questions per day')).getByText('No questions in this period.'),
    ).toBeVisible()
    expect(
      within(card('How questions ended')).getByText('No questions in this period.'),
    ).toBeVisible()
    expect(
      within(card('Answer time')).getByText('No completed answers in this period.'),
    ).toBeVisible()
  })

  it('charts cost per day when anything cost money, with a table by kind and model', async () => {
    signIn()
    answerWith({})
    renderAt()
    const usageCard = await waitFor(() => card('Usage and cost'))
    expect(within(usageCard).getByRole('button', { name: 'Cost' })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
    const chart = within(usageCard).getByRole('list', { name: 'Estimated cost per day' })
    expect(
      within(chart)
        .getAllByRole('listitem')
        .map((day) => day.getAttribute('aria-label')),
    ).toEqual(['6 Dec: $0.0026', '7 Dec: $0.00', '8 Dec: $0.01'])
    expect(
      rows(within(usageCard).getByRole('table', { name: 'Usage by kind of call and model' })),
    ).toEqual([
      ['Answers', 'gpt-y', '1', '100', '10', '$0.01'],
      ['Answers', 'gpt-x', '2', '300', '30', '$0.0025'],
      ['Follow-up rewriting', 'gpt-x', '1', '50', '5', '$0.0001'],
      ['Document embedding', 'bge-small', '1', '900', '0', '$0.00'],
    ])
  })

  it('charts tokens per day when nothing cost money, and switches between the two', async () => {
    signIn()
    answerWith({ usage: FREE })
    renderAt()
    const usageCard = await waitFor(() => card('Usage and cost'))
    const tokens = within(usageCard).getByRole('list', { name: 'Tokens per day' })
    expect(
      within(tokens)
        .getAllByRole('listitem')
        .map((day) => day.getAttribute('aria-label')),
    ).toEqual([
      '6 Dec: 0 tokens, 0 calls',
      '7 Dec: 12,000 tokens, 1 call',
      '8 Dec: 0 tokens, 0 calls',
    ])
    await userEvent.click(within(usageCard).getByRole('button', { name: 'Cost' }))
    expect(within(usageCard).getByRole('list', { name: 'Estimated cost per day' })).toBeVisible()
    expect(within(usageCard).getByRole('button', { name: 'Tokens' })).toHaveAttribute(
      'aria-pressed',
      'false',
    )
  })

  it('says when there were no AI calls', async () => {
    signIn()
    answerWith({ usage: usageReport([]) })
    renderAt()
    const usageCard = await waitFor(() => card('Usage and cost'))
    expect(within(usageCard).getByText('No AI calls in this period.')).toBeVisible()
    expect(within(usageCard).queryByRole('button', { name: 'Cost' })).not.toBeInTheDocument()
  })

  it('shows a day’s value on hover and on keyboard focus, and the chart as a table', async () => {
    signIn()
    answerWith({})
    renderAt()
    const questions = await waitFor(() => card('Questions per day'))
    const [first, , last] = within(questions).getAllByRole('listitem')
    expect(last).toHaveAccessibleName('8 Dec: 3 questions, 2 failed')

    await userEvent.hover(last)
    expect(within(questions).getByRole('status')).toHaveTextContent('3 questions8 Dec · 2 failed')
    await userEvent.unhover(within(questions).getByRole('list'))
    expect(within(questions).queryByRole('status')).not.toBeInTheDocument()

    act(() => first.focus())
    expect(within(questions).getByRole('status')).toHaveTextContent('4 questions6 Dec')
    act(() => first.blur())
    expect(within(questions).queryByRole('status')).not.toBeInTheDocument()

    await userEvent.click(within(questions).getByRole('button', { name: 'Show table' }))
    expect(rows(within(questions).getByRole('table', { name: 'Questions per day' }))).toEqual([
      ['6 Dec', '4 questions'],
      ['7 Dec', '0 questions'],
      ['8 Dec', '3 questions2 failed'],
    ])
    await userEvent.click(within(questions).getByRole('button', { name: 'Show chart' }))
    expect(within(questions).getByRole('list', { name: 'Questions per day' })).toBeVisible()
  })

  it('shows how questions ended, with shares', async () => {
    signIn()
    answerWith({})
    renderAt()
    const outcomes = await waitFor(() => card('How questions ended'))
    expect(
      within(outcomes)
        .getAllByRole('listitem')
        .map((item) => item.textContent),
    ).toEqual([
      'Answered342.9%',
      'Not found in the documents114.3%',
      'Withheld114.3%',
      'Failed228.6%',
    ])
  })

  it('shows answer time per stage, marking a stage that was not used', async () => {
    signIn()
    answerWith({})
    renderAt()
    const timing = await waitFor(() => card('Answer time'))
    expect(rows(within(timing).getByRole('table', { name: 'Answer time by stage' }))).toEqual([
      ['Searching the documents', '250 ms', '385 ms', '397 ms', '4'],
      ['Rerankingnot used', '–', '–', '–', '0'],
      ['Writing the answer', '1.5 s', '2.9 s', '3.0 s', '4'],
      ['Total', '1.8 s', '3.2 s', '3.4 s', '4'],
    ])
  })

  it('shows documents now and in the period, processing time and failures', async () => {
    signIn()
    answerWith({})
    renderAt()
    const docs = await waitFor(() => card('Documents'))
    expect(docs).toHaveTextContent(
      'Status nowReady3Processing0Waiting1Failed1' +
        'In the periodUploaded4Became ready2Pages10Passages45',
    )
    expect(rows(within(docs).getByRole('table', { name: 'Processing time' }))).toEqual([
      ['Processing', '338 ms', '3.9 s'],
      ['Including the wait', '4.0 s', '18.8 h'],
    ])
    expect(rows(within(docs).getByRole('table', { name: 'Processing failures by error' }))).toEqual(
      [
        ['TEXT_TOO_LONG', '2'],
        ['UNKNOWN', '1'],
      ],
    )
  })

  it('says when no document was processed or failed', async () => {
    signIn()
    answerWith({
      documents: documentsReport({
        processing_ms: { count: 0, p50: null, p95: null },
        end_to_end_ms: { count: 0, p50: null, p95: null },
        failures: [],
      }),
    })
    renderAt()
    const docs = await waitFor(() => card('Documents'))
    expect(within(docs).getByText('Nothing processed in this period.')).toBeVisible()
    expect(within(docs).getByText('No processing failures in this period.')).toBeVisible()
  })

  it('changes the period, keeping the figures on screen, dimmed, until the new ones arrive', async () => {
    signIn()
    answerWith({})
    const router = renderAt()
    await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })

    const later = deferred<UsageReport>()
    usage.mockReturnValueOnce(later.promise)
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Period' }), '7')
    expect(router.state.location.search).toBe('?days=7')
    const range = { from: '2026-12-02', to: '2026-12-08' }
    expect(usage).toHaveBeenLastCalledWith('org-1', range)
    expect(retrieval).toHaveBeenLastCalledWith('org-1', range)
    const figures = card('Estimated cost').closest('[aria-busy]') as HTMLElement
    expect(figures).toHaveAttribute('aria-busy', 'true')
    expect(figures).toHaveClass('opacity-60')
    expect(screen.queryByText('Loading…')).not.toBeInTheDocument()

    await act(async () => later.resolve(FREE))
    await waitFor(() => expect(figures).toHaveAttribute('aria-busy', 'false'))
    expect(figures).not.toHaveClass('opacity-60')
    expect(card('Estimated cost')).toHaveTextContent('$0.00')
  })

  it('opens on the period in the address', async () => {
    signIn()
    answerWith({})
    renderAt('/analytics?days=90')
    await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })
    expect(screen.getByRole('combobox', { name: 'Period' })).toHaveValue('90')
    expect(usage).toHaveBeenCalledWith('org-1', { from: '2026-09-10', to: '2026-12-08' })
  })

  it('never shows another organization’s figures while the new ones load', async () => {
    signIn()
    answerWith({})
    renderAt()
    await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })
    const later = deferred<UsageReport>()
    usage.mockReturnValueOnce(later.promise)
    act(() => useOrgStore.setState({ currentOrgId: 'org-2' }))
    expect(await screen.findByText('Loading…')).toBeInTheDocument()
    expect(
      screen.queryByRole('heading', { level: 2, name: 'Estimated cost' }),
    ).not.toBeInTheDocument()
    expect(usage).toHaveBeenLastCalledWith('org-2', { from: '2026-11-09', to: '2026-12-08' })
    await act(async () => later.resolve(FREE))
    expect(await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })).toBeVisible()
  })

  it('offers to try again when the figures cannot be loaded', async () => {
    signIn()
    answerWith({})
    retrieval.mockRejectedValueOnce(
      new ApiError({ status: 500, code: 'INTERNAL_ERROR', message: 'Something broke.' }),
    )
    renderAt()
    expect(await screen.findByText('Analytics could not be loaded')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('heading', { level: 2, name: 'Estimated cost' })).toBeVisible()
  })
})
