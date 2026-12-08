import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { useUiStore } from '@/stores/ui'

import {
  askErrorMessage,
  type Citation,
  type Message,
  pagesLabel,
  questionBefore,
  questionProblem,
  seconds,
  splitAnswer,
  titleProblem,
} from './answer'
import { loadMessages, MAX_MESSAGE_PAGES, upsertConversation } from './load'

const listKbs = vi.fn()
const getKb = vi.fn()
const listDocs = vi.fn()
const listConversations = vi.fn()
const createConversation = vi.fn()
const getConversation = vi.fn()
const renameConversation = vi.fn()
const deleteConversation = vi.fn()
const listMessages = vi.fn()
const ask = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    knowledgeBases: {
      list: (...args: unknown[]) => listKbs(...args),
      get: (...args: unknown[]) => getKb(...args),
    },
    documents: {
      list: (...args: unknown[]) => listDocs(...args),
      status: vi.fn(),
    },
    conversations: {
      list: (...args: unknown[]) => listConversations(...args),
      create: (...args: unknown[]) => createConversation(...args),
      get: (...args: unknown[]) => getConversation(...args),
      rename: (...args: unknown[]) => renameConversation(...args),
      delete: (...args: unknown[]) => deleteConversation(...args),
      messages: (...args: unknown[]) => listMessages(...args),
      ask: (...args: unknown[]) => ask(...args),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn() },
}))

type Conversation = Schemas['ConversationOut']

function kb(id: string, name: string, ready = 2): Schemas['KnowledgeBaseOut'] {
  return {
    id,
    name,
    description: null,
    chunk_size_tokens: 512,
    chunk_overlap_tokens: 64,
    embedding_profile: 'bge-small',
    created_by_user_id: 'u1',
    created_at: '2026-12-01T00:00:00Z',
    updated_at: '2026-12-01T00:00:00Z',
    stats: {
      document_count: ready,
      documents_by_status: ready ? { READY: ready } : {},
      chunk_count: 10,
      total_bytes: 100,
    },
  }
}

function conv(id: string, title: string, knowledgeBaseId = 'kb-1'): Conversation {
  const now = new Date().toISOString()
  return { id, title, knowledge_base_id: knowledgeBaseId, created_at: now, updated_at: now }
}

function cite(marker: number, overrides: Partial<Citation> = {}): Citation {
  return {
    marker,
    document_filename: `doc${marker}.pdf`,
    document_id: `d${marker}`,
    page_start: 3,
    page_end: 3,
    section_path: 'Leave > Annual',
    snippet: `Passage ${marker} text.`,
    relevance_score: 0.9,
    ...overrides,
  }
}

function question(id: string, content: string): Message {
  return { id, role: 'USER', content, status: 'COMPLETE', created_at: '2026-12-08T10:00:00Z' }
}

function answer(id: string, content: string, overrides: Partial<Message> = {}): Message {
  return {
    id,
    role: 'ASSISTANT',
    content,
    status: 'COMPLETE',
    answer_status: 'ANSWERED',
    citations: [],
    no_valid_citations: false,
    latency: { total_ms: 1234, retrieval_ms: 100, rerank_ms: null, generation_ms: 1000 },
    created_at: '2026-12-08T10:00:01Z',
    ...overrides,
  }
}

const page = <T,>(items: T[], next: string | null = null) => ({
  items,
  has_more: next !== null,
  next_cursor: next,
})

function apiError(code: string, status = 400, extra: Record<string, unknown> = {}) {
  return new ApiError({ status, code, message: `${code} message`, ...extra })
}

function signIn(role: Schemas['OrgRole'] = 'MEMBER') {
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
    memberships: [{ organization: { id: 'org-1', name: 'Acme', slug: 'acme' }, role }],
  })
  useOrgStore.setState({ currentOrgId: 'org-1' })
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
  return router
}

/** A request that waits for the test, and rejects as aborted when its signal fires. */
function held() {
  let resolve: (value: unknown) => void = () => {}
  let reject: (error: unknown) => void = () => {}
  let signal: AbortSignal | undefined
  const run = (...args: unknown[]) => {
    signal = args.find((arg) => arg instanceof AbortSignal) as AbortSignal | undefined
    return new Promise((ok, fail) => {
      resolve = ok
      reject = fail
      signal?.addEventListener('abort', () =>
        fail(new ApiError({ status: 0, code: 'ABORTED', message: 'Cancelled' })),
      )
    })
  }
  return {
    run,
    resolve: (value: unknown) => resolve(value),
    reject: (error: unknown) => reject(error),
    signal: () => signal,
  }
}

const toasts = () => useUiStore.getState().toasts.map((t) => [t.kind, t.title])
const history = () => screen.getByRole('navigation', { name: 'Conversation history' })
const composer = () => screen.getByRole('textbox', { name: 'Question' })

beforeEach(() => {
  for (const mock of [
    listKbs,
    getKb,
    listDocs,
    listConversations,
    createConversation,
    getConversation,
    renameConversation,
    deleteConversation,
    listMessages,
    ask,
  ]) {
    mock.mockReset()
  }
  listKbs.mockResolvedValue(page([kb('kb-1', 'Handbook'), kb('kb-2', 'Contracts')]))
  listConversations.mockResolvedValue(
    page([conv('c1', 'Leave policy'), conv('c2', 'Holidays', 'kb-2')]),
  )
  getConversation.mockImplementation((_org: string, id: string) =>
    Promise.resolve(conv(id, id === 'c1' ? 'Leave policy' : `Title of ${id}`)),
  )
  listMessages.mockResolvedValue(page([]))
  listDocs.mockResolvedValue(page([]))
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
  signIn()
})

describe('reading answers', () => {
  const citations = [cite(1), cite(3)]

  it.each([
    ['no markers', 'Plain answer.', ['Plain answer.']],
    ['one marker', 'Leave is 20 days [S1].', ['Leave is 20 days ', 1, '.']],
    ['adjacent markers', 'A[S1][S3] b', ['A', 1, 3, ' b']],
    ['marker first and last', '[S3] middle [S1]', [3, ' middle ', 1]],
    ['marker without a citation stays text', 'See [S2] and [S1]', ['See [S2] and ', 1]],
    ['only markers', '[S1]', [1]],
    ['empty', '', []],
  ])('%s', (_name, content, expected) => {
    const segments = splitAnswer(content, citations).map((segment) =>
      segment.kind === 'text' ? segment.text : segment.citation.marker,
    )
    expect(segments).toEqual(expected)
  })

  it.each([
    [{ page_start: null, page_end: null }, null],
    [{ page_start: 3, page_end: null }, 'p. 3'],
    [{ page_start: 3, page_end: 3 }, 'p. 3'],
    [{ page_start: 3, page_end: 5 }, 'pp. 3–5'],
  ])('pages %o → %s', (pages, expected) => {
    expect(pagesLabel(pages)).toBe(expected)
  })

  it.each([
    ['', 'Type a question.'],
    ['   \n ', 'Type a question.'],
    ['What is the leave policy?', null],
    ['😀'.repeat(2000), null],
    ['a'.repeat(2000) + '  ', null],
    ['a'.repeat(2001), 'Questions can be up to 2,000 characters; this one has 2,001.'],
  ])('question %#', (text, expected) => {
    expect(questionProblem(text)).toBe(expected)
  })

  it.each([
    ['', 'Enter a title.'],
    ['  ', 'Enter a title.'],
    ['😀'.repeat(200), null],
    ['a'.repeat(201), 'Titles can be up to 200 characters; this one has 201.'],
  ])('title %#', (text, expected) => {
    expect(titleProblem(text)).toBe(expected)
  })

  it.each([
    [apiError('RATE_LIMITED', 429, { retryAfterSeconds: 1 }), 'Try again in 1 second.'],
    [apiError('RATE_LIMITED', 429, { retryAfterSeconds: 59 }), 'Try again in 59 seconds.'],
    [apiError('RATE_LIMITED', 429, { retryAfterSeconds: 60 }), 'Try again in 1 minute.'],
    [apiError('RATE_LIMITED', 429, { retryAfterSeconds: 61 }), 'Try again in 2 minutes.'],
    [apiError('RATE_LIMITED', 429), 'Try again later.'],
    [apiError('CONVERSATION_FULL', 409), 'Start a new conversation to keep asking.'],
    [apiError('LLM_UNAVAILABLE', 503), 'could not be generated right now'],
    [apiError('CONVERSATION_NOT_FOUND', 404), 'This conversation no longer exists.'],
    [apiError('KNOWLEDGE_BASE_NOT_FOUND', 404), 'This knowledge base no longer exists.'],
    [apiError('SOMETHING_ELSE', 500), 'SOMETHING_ELSE message'],
  ])('ask error %#', (error, expected) => {
    expect(askErrorMessage(error)).toContain(expected)
  })

  it.each([
    [null, null],
    [undefined, null],
    [0, '0.0 s'],
    [1234, '1.2 s'],
    [9949, '9.9 s'],
    [9950, '10 s'],
    [12_400, '12 s'],
  ])('seconds(%s) → %s', (ms, expected) => {
    expect(seconds(ms)).toBe(expected)
  })

  it('finds the question an answer replied to', () => {
    const messages = [question('q1', 'Q'), answer('a1', 'A'), answer('a2', 'B')]
    expect(questionBefore(messages, 1)?.id).toBe('q1')
    expect(questionBefore(messages, 2)).toBeNull()
    expect(questionBefore(messages, 0)).toBeNull()
  })
})

describe('loading', () => {
  it('reads the whole history, page by page', async () => {
    listMessages
      .mockResolvedValueOnce(page([question('q1', 'Q')], 'next'))
      .mockResolvedValueOnce(page([answer('a1', 'A')]))
    const messages = await loadMessages(
      { conversations: { messages: listMessages } } as never,
      'org-1',
      'c1',
    )
    expect(messages.map((m) => m.id)).toEqual(['q1', 'a1'])
    expect(listMessages).toHaveBeenNthCalledWith(1, 'org-1', 'c1', { limit: 100, cursor: null })
    expect(listMessages).toHaveBeenNthCalledWith(2, 'org-1', 'c1', { limit: 100, cursor: 'next' })
  })

  it('stops after a bounded number of pages, and when a page has no cursor', async () => {
    listMessages.mockResolvedValue(page([question('q', 'Q')], 'again'))
    const api = { conversations: { messages: listMessages } } as never
    expect(await loadMessages(api, 'org-1', 'c1')).toHaveLength(MAX_MESSAGE_PAGES)
    listMessages.mockReset()
    listMessages.mockResolvedValue({
      items: [question('q', 'Q')],
      has_more: true,
      next_cursor: null,
    })
    expect(await loadMessages(api, 'org-1', 'c1')).toHaveLength(1)
  })

  it('moves a changed conversation to the top without duplicating it', () => {
    const list = [conv('a', 'A'), conv('b', 'B'), conv('c', 'C')]
    expect(upsertConversation(list, conv('c', 'C2')).map((c) => [c.id, c.title])).toEqual([
      ['c', 'C2'],
      ['a', 'A'],
      ['b', 'B'],
    ])
    expect(upsertConversation(list, conv('d', 'D')).map((c) => c.id)).toEqual(['d', 'a', 'b', 'c'])
  })
})

describe('history', () => {
  it('lists the conversations with their knowledge base, linking to each', async () => {
    renderAt('/chat')
    await screen.findByRole('navigation', { name: 'Conversation history' })
    const link = await within(history()).findByRole('link', { name: /Leave policy/ })
    expect(link).toHaveAttribute('href', '/chat/c1')
    expect(link).toHaveTextContent('Handbook · just now')
    expect(within(history()).getByRole('link', { name: /Holidays/ })).toHaveTextContent('Contracts')
    expect(listConversations).toHaveBeenCalledWith('org-1', { limit: 30 })
  })

  it('marks the open conversation', async () => {
    renderAt('/chat/c2')
    const link = await within(
      await screen.findByRole('navigation', { name: 'Conversation history' }),
    ).findByRole('link', { name: /Holidays/ })
    expect(link).toHaveAttribute('aria-current', 'page')
  })

  it('says when there are none', async () => {
    listConversations.mockResolvedValue(page([]))
    renderAt('/chat')
    expect(
      await screen.findByText('No conversations yet. Ask a question to start one.'),
    ).toBeInTheDocument()
  })

  it('offers to try again when the list fails', async () => {
    listConversations.mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
    renderAt('/chat')
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await within(history()).findByRole('link', { name: /Leave policy/ })).toBeInTheDocument()
  })

  it('shows more without repeating a conversation, and says when that fails', async () => {
    listConversations
      .mockResolvedValueOnce(page([conv('c1', 'Leave policy')], 'cur-2'))
      .mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
      .mockResolvedValueOnce(page([conv('c1', 'Leave policy'), conv('c9', 'Older')]))
    renderAt('/chat')
    const more = await screen.findByRole('button', { name: 'Show more' })
    await userEvent.click(more)
    expect(await screen.findByText('INTERNAL_ERROR message')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await within(history()).findByRole('link', { name: /Older/ })
    expect(within(history()).getAllByRole('link')).toHaveLength(2)
    expect(listConversations).toHaveBeenLastCalledWith('org-1', { limit: 30, cursor: 'cur-2' })
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
  })
})

describe('starting a conversation', () => {
  const select = () => screen.findByRole('combobox', { name: 'Knowledge base' })

  it('tells owners and admins to create a knowledge base, and members whom to ask', async () => {
    listKbs.mockResolvedValue(page([]))
    signIn('ADMIN')
    const { unmount } = render(
      <TooltipProvider>
        <RouterProvider router={createMemoryRouter(routes, { initialEntries: ['/chat'] })} />
      </TooltipProvider>,
    )
    expect(await screen.findByRole('link', { name: 'Go to knowledge bases' })).toHaveAttribute(
      'href',
      '/knowledge-bases',
    )
    unmount()
    signIn('MEMBER')
    renderAt('/chat')
    expect(await screen.findByText(/Ask an owner or admin/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Go to knowledge bases' })).not.toBeInTheDocument()
  })

  it('offers to try again when the knowledge bases fail', async () => {
    listKbs.mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
    renderAt('/chat')
    expect(await screen.findByText('Knowledge bases could not be loaded')).toBeInTheDocument()
    await userEvent.click(screen.getAllByRole('button', { name: 'Try again' })[0])
    expect(await select()).toHaveValue('kb-1')
  })

  it.each([
    ['/chat', 'kb-1'],
    ['/chat?kb=kb-2', 'kb-2'],
    ['/chat?kb=unknown', 'kb-1'],
  ])('%s preselects %s', async (path, expected) => {
    renderAt(path)
    expect(await select()).toHaveValue(expected)
  })

  it('warns when the chosen knowledge base has nothing processed', async () => {
    listKbs.mockResolvedValue(page([kb('kb-1', 'Handbook'), kb('kb-2', 'Empty', 0)]))
    renderAt('/chat')
    await userEvent.selectOptions(await select(), 'kb-2')
    expect(screen.getByText(/“Empty” has no processed documents yet/)).toBeInTheDocument()
    await userEvent.selectOptions(await select(), 'kb-1')
    expect(screen.queryByText(/has no processed documents/)).not.toBeInTheDocument()
  })

  it('creates the conversation, asks while showing the question, then opens it', async () => {
    const asking = held()
    createConversation.mockResolvedValue(conv('new', 'New conversation', 'kb-2'))
    ask.mockImplementation(asking.run)
    getConversation.mockResolvedValue(conv('new', 'What is the leave policy?', 'kb-2'))
    const router = renderAt('/chat?kb=kb-2')
    await select()
    await userEvent.type(composer(), '  What is the leave policy?  {Enter}')

    expect(
      await screen.findByText('Searching your documents and writing an answer…'),
    ).toBeInTheDocument()
    expect(screen.getByText('What is the leave policy?')).toBeInTheDocument()
    expect(composer()).toHaveValue('')
    expect(createConversation).toHaveBeenCalledWith('org-1', { knowledge_base_id: 'kb-2' })
    expect(ask).toHaveBeenCalledWith(
      'org-1',
      'new',
      { content: 'What is the leave policy?' },
      expect.any(AbortSignal),
    )
    expect(screen.getByRole('button', { name: 'Send question' })).toBeDisabled()

    listMessages.mockResolvedValue(
      page([question('q1', 'What is the leave policy?'), answer('a1', 'Twenty days.')]),
    )
    asking.resolve({})
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/new'))
    expect(await screen.findByText('Twenty days.')).toBeInTheDocument()
    expect(
      await within(history()).findByRole('link', { name: /What is the leave policy\?/ }),
    ).toBeInTheDocument()
  })

  it('keeps the question when the conversation cannot be created', async () => {
    createConversation.mockRejectedValue(apiError('KNOWLEDGE_BASE_NOT_FOUND', 404))
    renderAt('/chat')
    await select()
    await userEvent.type(composer(), 'Hello?{Enter}')
    expect(await screen.findByText('KNOWLEDGE_BASE_NOT_FOUND message')).toBeInTheDocument()
    expect(composer()).toHaveValue('Hello?')
    expect(ask).not.toHaveBeenCalled()
  })

  it('hands a refused question to the new conversation with the reason', async () => {
    createConversation.mockResolvedValue(conv('new', 'New conversation'))
    ask.mockRejectedValue(apiError('RATE_LIMITED', 429, { retryAfterSeconds: 120 }))
    const router = renderAt('/chat')
    await select()
    await userEvent.type(composer(), 'Too many?{Enter}')
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/new'))
    expect(await screen.findByText(/Try again in 2 minutes/)).toBeInTheDocument()
    expect(composer()).toHaveValue('Too many?')
    // Used once: the hand-over is cleared so a reload does not bring it back.
    await waitFor(() => expect(router.state.location.state).toBeNull())
  })

  it('opens the conversation with its failed answer when the model is unavailable', async () => {
    createConversation.mockResolvedValue(conv('new', 'New conversation'))
    ask.mockRejectedValue(apiError('LLM_UNAVAILABLE', 503))
    listMessages.mockResolvedValue(
      page([
        question('q1', 'Anyone there?'),
        answer('a1', 'The answer could not be generated. Please try again.', {
          status: 'FAILED',
          answer_status: null,
        }),
      ]),
    )
    const router = renderAt('/chat')
    await select()
    await userEvent.type(composer(), 'Anyone there?{Enter}')
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat/new'))
    expect(await screen.findByText('No answer')).toBeInTheDocument()
    expect(composer()).toHaveValue('')
  })

  it('checks the question before creating anything', async () => {
    renderAt('/chat')
    await select()
    await userEvent.click(screen.getByRole('button', { name: 'Send question' }))
    expect(screen.getByText('Type a question.')).toBeInTheDocument()
    expect(composer()).toHaveAttribute('aria-invalid', 'true')
    expect(createConversation).not.toHaveBeenCalled()
    await userEvent.type(composer(), 'x')
    expect(screen.queryByText('Type a question.')).not.toBeInTheDocument()
  })
})

describe('the composer', () => {
  it('sends on Enter and starts a new line on Shift+Enter', async () => {
    ask.mockResolvedValue({
      user_message: question('q1', 'Line one\nLine two'),
      assistant_message: answer('a1', 'OK'),
    })
    renderAt('/chat/c1')
    await userEvent.type(
      await screen.findByRole('textbox', { name: 'Question' }),
      'Line one{Shift>}{Enter}{/Shift}Line two',
    )
    expect(ask).not.toHaveBeenCalled()
    expect(composer()).toHaveValue('Line one\nLine two')
    await userEvent.type(composer(), '{Enter}')
    expect(ask).toHaveBeenCalledWith(
      'org-1',
      'c1',
      { content: 'Line one\nLine two' },
      expect.any(AbortSignal),
    )
  })

  it('counts characters near the limit and refuses a question over it', async () => {
    renderAt('/chat/c1')
    const box = await screen.findByRole('textbox', { name: 'Question' })
    await userEvent.click(box)
    await userEvent.paste('a'.repeat(1799))
    expect(screen.queryByText(/characters? left/)).not.toBeInTheDocument()
    await userEvent.paste('a')
    expect(screen.getByText('200 characters left')).toBeInTheDocument()
    await userEvent.paste('a'.repeat(199))
    expect(screen.getByText('1 character left')).toBeInTheDocument()
    await userEvent.paste('aa')
    expect(screen.getByText('1 character too many')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Send question' }))
    expect(screen.getByText(/this one has 2,001/)).toBeInTheDocument()
    expect(ask).not.toHaveBeenCalled()
  })
})

describe('a conversation', () => {
  const cited = () =>
    answer('a1', 'Employees get 20 days [S1], more after five years [S2].', {
      citations: [
        cite(2, {
          document_filename: 'policy.md',
          page_start: null,
          page_end: null,
          section_path: null,
        }),
        cite(1),
      ],
    })

  it('shows the history with citation chips, sources and timing', async () => {
    listMessages.mockResolvedValue(page([question('q1', 'How much leave?'), cited()]))
    renderAt('/chat/c1')
    const article = await screen.findByRole('article', { name: 'Answer' })
    expect(screen.getByRole('heading', { level: 2, name: 'Leave policy' })).toBeInTheDocument()
    expect(screen.getByText('How much leave?')).toBeInTheDocument()
    expect(
      within(article).getByRole('button', { name: 'Source 1: doc1.pdf, p. 3' }),
    ).toHaveTextContent('1')
    expect(within(article).getByRole('button', { name: 'Source 2: policy.md' })).toBeInTheDocument()
    const sources = within(article)
      .getAllByRole('listitem')
      .map((item) => item.textContent)
    expect(sources).toEqual(['1.doc1.pdf · p. 3', '2.policy.md'])
    expect(within(article).getByText('Answered in 1.2 s')).toBeInTheDocument()
    expect(within(article).queryByText(/cites no sources/)).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Handbook' })).toHaveAttribute(
      'href',
      '/knowledge-bases/kb-1',
    )
  })

  it('opens a source from its chip or from the list', async () => {
    listMessages.mockResolvedValue(page([question('q1', 'How much leave?'), cited()]))
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Source 1: doc1.pdf, p. 3' }))
    const panel = await screen.findByRole('dialog')
    expect(within(panel).getByText('Source 1')).toBeInTheDocument()
    expect(within(panel).getByText('doc1.pdf')).toBeInTheDocument()
    expect(within(panel).getByText('p. 3')).toBeInTheDocument()
    expect(within(panel).getByText('Leave > Annual')).toBeInTheDocument()
    expect(within(panel).getByText('Passage 1 text.')).toBeInTheDocument()
    expect(within(panel).getByRole('link', { name: 'Open the knowledge base' })).toHaveAttribute(
      'href',
      '/knowledge-bases/kb-1',
    )
    await userEvent.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    await userEvent.click(screen.getByRole('button', { name: /^2\.policy\.md/ }))
    const second = await screen.findByRole('dialog')
    expect(within(second).getByText('Not paged')).toBeInTheDocument()
    expect(within(second).queryByText('Section')).not.toBeInTheDocument()
  })

  it('says when a cited document has been deleted since', async () => {
    listMessages.mockResolvedValue(
      page([
        question('q1', 'Q'),
        answer('a1', 'A [S1]', { citations: [cite(1, { document_id: null })] }),
      ]),
    )
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: /^Source 1/ }))
    expect(await screen.findByText(/has since been deleted/)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Open the knowledge base' })).not.toBeInTheDocument()
  })

  it.each([
    ['NOT_FOUND', 'Not found in the documents'],
    ['WITHHELD', 'Answer withheld'],
  ] as const)('marks an answer %s', async (outcome, label) => {
    listMessages.mockResolvedValue(
      page([question('q1', 'Q'), answer('a1', 'Text', { answer_status: outcome })]),
    )
    renderAt('/chat/c1')
    const article = await screen.findByRole('article', { name: 'Answer' })
    expect(article).toHaveAttribute('data-outcome', outcome)
    expect(within(article).getByText(label)).toBeInTheDocument()
    expect(within(article).queryByText(/cites no sources/)).not.toBeInTheDocument()
  })

  it.each([
    ['no citations', { citations: [] }],
    ['citations flagged invalid', { citations: [cite(1)], no_valid_citations: true }],
  ])('warns about an answer with %s', async (_name, overrides) => {
    listMessages.mockResolvedValue(
      page([question('q1', 'Q'), answer('a1', 'Unsupported claim.', overrides)]),
    )
    renderAt('/chat/c1')
    expect(
      await screen.findByText('This answer cites no sources. Check it against your documents.'),
    ).toBeInTheDocument()
  })

  it('offers to ask a failed last answer again, and only that one', async () => {
    const failed = (id: string) =>
      answer(id, 'The answer could not be generated. Please try again.', {
        status: 'FAILED',
        answer_status: null,
        latency: null,
      })
    listMessages.mockResolvedValue(
      page([question('q1', 'First?'), failed('a1'), question('q2', 'Second?'), failed('a2')]),
    )
    ask.mockResolvedValue({
      user_message: question('q3', 'Second?'),
      assistant_message: answer('a3', 'Now it works.'),
    })
    renderAt('/chat/c1')
    await screen.findAllByText('No answer')
    const again = screen.getAllByRole('button', { name: 'Ask again' })
    expect(again).toHaveLength(1)
    await userEvent.click(again[0])
    expect(ask).toHaveBeenCalledWith('org-1', 'c1', { content: 'Second?' }, expect.any(AbortSignal))
    expect(await screen.findByText('Now it works.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Ask again' })).not.toBeInTheDocument()
  })

  it('says when there are no messages yet', async () => {
    renderAt('/chat/c1')
    expect(
      await screen.findByText('No messages yet. Ask the first question below.'),
    ).toBeInTheDocument()
  })

  it.each([[apiError('CONVERSATION_NOT_FOUND', 404)], [apiError('VALIDATION_ERROR', 422)]])(
    'is not found for %s',
    async (error) => {
      getConversation.mockRejectedValue(error)
      renderAt('/chat/zzz')
      expect(await screen.findByText('Conversation not found')).toBeInTheDocument()
      expect(screen.getByRole('link', { name: 'Start a conversation' })).toHaveAttribute(
        'href',
        '/chat',
      )
    },
  )

  it('offers to try again on other failures', async () => {
    listMessages.mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
    renderAt('/chat/c1')
    expect(await screen.findByText('The conversation could not be loaded')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(
      await screen.findByText('No messages yet. Ask the first question below.'),
    ).toBeInTheDocument()
  })
})

describe('asking in a conversation', () => {
  beforeEach(() => {
    listMessages.mockResolvedValue(
      page([question('q1', 'Earlier?'), answer('a1', 'Earlier answer.')]),
    )
  })

  it('shows the question at once, then the answer, and refreshes the title', async () => {
    const asking = held()
    ask.mockImplementation(asking.run)
    renderAt('/chat/c1')
    await userEvent.type(
      await screen.findByRole('textbox', { name: 'Question' }),
      'And sick leave?{Enter}',
    )
    expect(screen.getByText('And sick leave?')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Searching your documents')
    expect(composer()).toHaveValue('')

    getConversation.mockResolvedValue(conv('c1', 'Renamed by the server'))
    asking.resolve({
      user_message: question('q2', 'And sick leave?'),
      assistant_message: answer('a2', 'Ten days.'),
    })
    expect(await screen.findByText('Ten days.')).toBeInTheDocument()
    expect(
      screen.queryByText('Searching your documents and writing an answer…'),
    ).not.toBeInTheDocument()
    const items = within(screen.getByRole('list', { name: 'Messages' })).getAllByRole('listitem')
    expect(items.map((item) => item.textContent)).toEqual([
      'You asked: Earlier?',
      expect.stringContaining('Earlier answer.'),
      'You asked: And sick leave?',
      expect.stringContaining('Ten days.'),
    ])
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Renamed by the server' }),
    ).toBeInTheDocument()
    expect(within(history()).getAllByRole('link')[0]).toHaveTextContent('Renamed by the server')
  })

  it('gives a refused question back with the reason', async () => {
    ask.mockRejectedValue(apiError('RATE_LIMITED', 429, { retryAfterSeconds: 30 }))
    renderAt('/chat/c1')
    await userEvent.type(await screen.findByRole('textbox', { name: 'Question' }), 'Again?{Enter}')
    expect(await screen.findByText(/Try again in 30 seconds/)).toBeInTheDocument()
    expect(composer()).toHaveValue('Again?')
    expect(composer()).toBeEnabled()
    expect(screen.queryByText('You asked: Again?')).not.toBeInTheDocument()
  })

  it('stops asking in a full conversation and offers a new one', async () => {
    ask.mockRejectedValue(apiError('CONVERSATION_FULL', 409))
    renderAt('/chat/c1')
    await userEvent.type(
      await screen.findByRole('textbox', { name: 'Question' }),
      'One more?{Enter}',
    )
    expect(await screen.findByText(/reached its message limit/)).toBeInTheDocument()
    expect(composer()).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Send question' })).toBeDisabled()
    expect(screen.getByRole('link', { name: 'Start a new conversation' })).toHaveAttribute(
      'href',
      '/chat?kb=kb-1',
    )
  })

  it('shows the stored failed answer when the model is unavailable', async () => {
    ask.mockRejectedValue(apiError('LLM_UNAVAILABLE', 503))
    renderAt('/chat/c1')
    await screen.findByText('Earlier answer.')
    listMessages.mockResolvedValue(
      page([
        question('q1', 'Earlier?'),
        answer('a1', 'Earlier answer.'),
        question('q2', 'Now?'),
        answer('a2', 'The answer could not be generated. Please try again.', {
          status: 'FAILED',
          answer_status: null,
        }),
      ]),
    )
    await userEvent.type(composer(), 'Now?{Enter}')
    expect(await screen.findByText('No answer')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask again' })).toBeInTheDocument()
    // A failure took time too, but "Answered in" would say otherwise.
    const failed = screen
      .getAllByRole('article', { name: 'Answer' })
      .find((article) => article.dataset.outcome === 'FAILED') as HTMLElement
    expect(within(failed).queryByText(/Answered in/)).not.toBeInTheDocument()
    expect(composer()).toHaveValue('')
  })

  it('says so when even the history cannot be read after the model failed', async () => {
    ask.mockRejectedValue(apiError('LLM_UNAVAILABLE', 503))
    renderAt('/chat/c1')
    await screen.findByText('Earlier answer.')
    listMessages.mockRejectedValue(apiError('INTERNAL_ERROR', 500))
    await userEvent.type(composer(), 'Now?{Enter}')
    expect(await screen.findByText(/could not be generated right now/)).toBeInTheDocument()
  })

  it('cancels the question when the user leaves', async () => {
    const asking = held()
    ask.mockImplementation(asking.run)
    const router = renderAt('/chat/c1')
    await userEvent.type(await screen.findByRole('textbox', { name: 'Question' }), 'Slow?{Enter}')
    await router.navigate('/chat/c2')
    await waitFor(() => expect(asking.signal()?.aborted).toBe(true))
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Title of c2' }),
    ).toBeInTheDocument()
    expect(screen.queryByText('Slow?')).not.toBeInTheDocument()
  })
})

describe('renaming and deleting', () => {
  it('renames, checking the title first', async () => {
    renameConversation.mockResolvedValue(conv('c1', 'Annual leave'))
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Rename' }))
    const title = await screen.findByRole('textbox', { name: 'Title' })
    expect(title).toHaveValue('Leave policy')
    await userEvent.clear(title)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(screen.getByText('Enter a title.')).toBeInTheDocument()
    expect(renameConversation).not.toHaveBeenCalled()
    await userEvent.type(title, '  Annual leave ')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(renameConversation).toHaveBeenCalledWith('org-1', 'c1', { title: 'Annual leave' })
    expect(
      await screen.findByRole('heading', { level: 2, name: 'Annual leave' }),
    ).toBeInTheDocument()
    expect(within(history()).getAllByRole('link')[0]).toHaveTextContent('Annual leave')
    expect(toasts()).toContainEqual(['success', 'Conversation renamed'])
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('closes without a request when the title did not change', async () => {
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Rename' }))
    await userEvent.type(await screen.findByRole('textbox', { name: 'Title' }), ' ')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(renameConversation).not.toHaveBeenCalled()
  })

  it.each([
    ['VALIDATION_ERROR', 422],
    ['CONVERSATION_NOT_FOUND', 404],
  ])('shows a refused rename (%s)', async (code, status) => {
    renameConversation.mockRejectedValue(apiError(code, status))
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Rename' }))
    const title = await screen.findByRole('textbox', { name: 'Title' })
    await userEvent.type(title, '!')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(`${code} message`)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
    // A rule the API applied belongs to the field; anything else is about the whole form.
    if (code === 'VALIDATION_ERROR') {
      expect(title).toHaveAttribute('aria-invalid', 'true')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    } else {
      expect(screen.getByRole('alert')).toHaveTextContent(`${code} message`)
      expect(title).not.toHaveAttribute('aria-invalid')
    }
  })

  it.each([
    ['deleted', () => deleteConversation.mockResolvedValue(undefined)],
    [
      'already gone',
      () => deleteConversation.mockRejectedValue(apiError('CONVERSATION_NOT_FOUND', 404)),
    ],
  ])('deletes after confirming (%s)', async (_name, arrange) => {
    arrange()
    listMessages.mockResolvedValue(page([question('q1', 'Q'), answer('a1', 'A')]))
    const router = renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(
      'Its 2 messages and their sources are deleted. This cannot be undone.',
    )
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete conversation' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat'))
    expect(deleteConversation).toHaveBeenCalledWith('org-1', 'c1')
    expect(within(history()).queryByRole('link', { name: /Leave policy/ })).not.toBeInTheDocument()
    expect(toasts()).toContainEqual(['success', '“Leave policy” deleted'])
  })

  it('keeps the conversation when deleting fails, and words an empty one', async () => {
    deleteConversation.mockRejectedValue(apiError('INTERNAL_ERROR', 500))
    renderAt('/chat/c1')
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('It has no messages yet.')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete conversation' }))
    expect(await within(dialog).findByText('INTERNAL_ERROR message')).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Delete conversation' })).toBeEnabled()
  })
})

describe('the knowledge base page', () => {
  it('links to asking a question about it, for every member', async () => {
    getKb.mockResolvedValue(kb('kb-1', 'Handbook'))
    renderAt('/knowledge-bases/kb-1')
    expect(await screen.findByRole('link', { name: 'Ask a question' })).toHaveAttribute(
      'href',
      '/chat?kb=kb-1',
    )
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
  })
})
