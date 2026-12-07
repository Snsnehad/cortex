import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { useUiStore } from '@/stores/ui'

import { documentSummary, formatDateTime } from './describe'
import {
  createBody,
  EMPTY_VALUES,
  NAME_TAKEN_MESSAGE,
  saveErrors,
  updateBody,
  validate,
  valuesOf,
} from './form'

const list = vi.fn()
const get = vi.fn()
const create = vi.fn()
const update = vi.fn()
const remove = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    knowledgeBases: {
      list: (...args: unknown[]) => list(...args),
      get: (...args: unknown[]) => get(...args),
      create: (...args: unknown[]) => create(...args),
      update: (...args: unknown[]) => update(...args),
      delete: (...args: unknown[]) => remove(...args),
    },
    conversations: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn() },
}))

type KnowledgeBase = Schemas['KnowledgeBaseOut']

function kb(overrides: Partial<KnowledgeBase> = {}): KnowledgeBase {
  return {
    id: 'kb-1',
    name: 'Handbook',
    description: 'Policies for staff',
    chunk_size_tokens: 512,
    chunk_overlap_tokens: 64,
    embedding_profile: 'bge-small-en-v1.5',
    created_by_user_id: 'u1',
    created_at: '2026-12-01T09:30:00Z',
    updated_at: '2026-12-02T10:00:00Z',
    stats: {
      document_count: 0,
      documents_by_status: {},
      chunk_count: 0,
      total_bytes: 0,
    },
    ...overrides,
  }
}

const page = (items: KnowledgeBase[], next: string | null = null) => ({
  items,
  has_more: next !== null,
  next_cursor: next,
})

function apiError(status: number, code: string, extra: Record<string, unknown> = {}) {
  return new ApiError({ status, code, message: `${code} message`, ...extra })
}

function signIn(role: Schemas['OrgRole']) {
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

const toasts = () => useUiStore.getState().toasts.map((t) => [t.kind, t.title, t.description])

beforeEach(() => {
  for (const mock of [list, get, create, update, remove]) mock.mockReset()
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
})

describe('validate', () => {
  const values = (changes: Partial<typeof EMPTY_VALUES>) => ({ ...EMPTY_VALUES, ...changes })

  it('needs a name of at most 200 characters, counted as the API counts them', () => {
    expect(validate(values({ name: '   ' }), { required: false }).name).toBe('Enter a name.')
    expect(validate(values({ name: ` ${'a'.repeat(200)} ` }), { required: false }).name).toBe(
      undefined,
    )
    expect(validate(values({ name: 'a'.repeat(201) }), { required: false }).name).toBe(
      'Use at most 200 characters.',
    )
    // 200 emoji: 400 UTF-16 units, 200 characters for the API.
    expect(validate(values({ name: '📘'.repeat(200) }), { required: false }).name).toBe(undefined)
  })

  it('allows a description of up to 2000 characters', () => {
    expect(
      validate(values({ name: 'x', description: 'd'.repeat(2000) }), { required: false }),
    ).toEqual({})
    expect(
      validate(values({ name: 'x', description: 'd'.repeat(2001) }), { required: false })
        .description,
    ).toBe('Use at most 2000 characters.')
  })

  it('on create, empty chunk settings mean the defaults; on edit they are needed', () => {
    expect(validate(values({ name: 'x' }), { required: false })).toEqual({})
    expect(validate(values({ name: 'x' }), { required: true })).toEqual({
      chunk_size_tokens: 'Enter a chunk size.',
      chunk_overlap_tokens: 'Enter an overlap (0 for none).',
    })
  })

  it.each([
    ['63', 'Use 64 to 2048 tokens.'],
    ['64', undefined],
    [' 2048 ', undefined],
    ['2049', 'Use 64 to 2048 tokens.'],
    ['12.5', 'Use a whole number.'],
    ['-100', 'Use a whole number.'],
    ['big', 'Use a whole number.'],
  ])('chunk size %j → %s', (size, error) => {
    expect(
      validate(values({ name: 'x', chunk_size_tokens: size }), { required: false })
        .chunk_size_tokens,
    ).toBe(error)
  })

  it.each([
    ['512', '0', undefined],
    ['512', '511', undefined],
    ['512', '512', 'Must be smaller than the chunk size.'],
    ['', '2047', undefined],
    ['', '2048', 'Must be smaller than 2048.'],
    ['big', '3000', 'Must be smaller than 2048.'],
    ['big', '100', undefined],
    ['512', '1.5', 'Use a whole number.'],
  ])('size %j, overlap %j → %s', (size, overlap, error) => {
    const errors = validate(
      values({ name: 'x', chunk_size_tokens: size, chunk_overlap_tokens: overlap }),
      { required: false },
    )
    expect(errors.chunk_overlap_tokens).toBe(error)
  })
})

describe('what is sent', () => {
  it('creates with trimmed values and leaves out what was left empty', () => {
    expect(createBody({ ...EMPTY_VALUES, name: '  Handbook ' })).toEqual({ name: 'Handbook' })
    expect(
      createBody({
        name: 'Handbook',
        description: ' Staff policies ',
        chunk_size_tokens: ' 256 ',
        chunk_overlap_tokens: '0',
      }),
    ).toEqual({
      name: 'Handbook',
      description: 'Staff policies',
      chunk_size_tokens: 256,
      chunk_overlap_tokens: 0,
    })
  })

  it('edits only what changed, and an emptied description is cleared', () => {
    const original = kb()
    expect(updateBody(original, valuesOf(original))).toEqual({})
    expect(updateBody(original, { ...valuesOf(original), name: ' Handbook ' })).toEqual({})
    expect(updateBody(original, { ...valuesOf(original), name: 'Staff handbook' })).toEqual({
      name: 'Staff handbook',
    })
    expect(updateBody(original, { ...valuesOf(original), description: '  ' })).toEqual({
      description: null,
    })
    expect(
      updateBody(original, {
        ...valuesOf(original),
        chunk_size_tokens: '1024',
        chunk_overlap_tokens: '128',
      }),
    ).toEqual({ chunk_size_tokens: 1024, chunk_overlap_tokens: 128 })
    const undescribed = kb({ description: null })
    expect(valuesOf(undescribed).description).toBe('')
    expect(updateBody(undescribed, valuesOf(undescribed))).toEqual({})
    expect(updateBody(undescribed, { ...valuesOf(undescribed), description: 'New' })).toEqual({
      description: 'New',
    })
  })

  it('places a refusal next to its field, or above the form', () => {
    expect(saveErrors(apiError(409, 'KNOWLEDGE_BASE_NAME_TAKEN'))).toEqual({
      fields: { name: NAME_TAKEN_MESSAGE },
      form: null,
    })
    const invalid = apiError(422, 'VALIDATION_ERROR', {
      details: {
        fields: [
          {
            loc: ['body', 'chunk_overlap_tokens'],
            msg: 'Must be smaller than chunk_size_tokens.',
            type: 'x',
          },
          { loc: ['body', 'other'], msg: 'Ignored.', type: 'x' },
        ],
      },
    })
    expect(saveErrors(invalid)).toEqual({
      fields: { chunk_overlap_tokens: 'Must be smaller than chunk_size_tokens.' },
      form: null,
    })
    expect(saveErrors(apiError(403, 'FORBIDDEN'))).toEqual({
      fields: {},
      form: 'FORBIDDEN message',
    })
  })
})

describe('describing a knowledge base', () => {
  it('counts documents, failures and size', () => {
    expect(documentSummary(kb())).toBe('0 documents')
    expect(
      documentSummary(
        kb({
          stats: {
            document_count: 1,
            documents_by_status: { READY: 1 },
            chunk_count: 3,
            total_bytes: 2048,
          },
        }),
      ),
    ).toBe('1 document · 2 KB')
    expect(
      documentSummary(
        kb({
          stats: {
            document_count: 1200,
            documents_by_status: { READY: 1197, FAILED: 3 },
            chunk_count: 0,
            total_bytes: 5 * 1024 ** 2,
          },
        }),
      ),
    ).toBe('1,200 documents · 3 failed · 5 MB')
  })

  it('shows dates with day, month, year and time', () => {
    expect(formatDateTime('2026-12-01T09:30:00Z')).toMatch(/^\d{1,2} Dec 2026, \d{2}:\d{2}$/)
  })
})

describe('knowledge base list', () => {
  it('shows each knowledge base as a link, and members cannot create', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([kb(), kb({ id: 'kb-2', name: 'Contracts', description: null })]))

    renderAt('/knowledge-bases')

    const link = await screen.findByRole('link', { name: /Handbook/ })
    expect(link).toHaveAttribute('href', '/knowledge-bases/kb-1')
    expect(link).toHaveTextContent('Policies for staff')
    expect(link).toHaveTextContent('0 documents')
    expect(screen.getByRole('link', { name: /Contracts/ })).toHaveTextContent('No description.')
    expect(screen.queryByRole('button', { name: /New knowledge base/ })).not.toBeInTheDocument()
    expect(list).toHaveBeenCalledWith('org-1', { limit: 24 })
  })

  it('tells members who creates knowledge bases when there are none', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))

    renderAt('/knowledge-bases')

    expect(
      await screen.findByText(/An owner or admin of this organization creates/),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /New knowledge base/ })).not.toBeInTheDocument()
  })

  it('lets an admin create the first one, checking the form before sending', async () => {
    signIn('ADMIN')
    list.mockResolvedValue(page([]))
    create.mockResolvedValue(kb({ id: 'kb-new', name: 'Handbook' }))
    get.mockResolvedValue(kb({ id: 'kb-new', name: 'Handbook' }))
    const user = userEvent.setup()

    const router = renderAt('/knowledge-bases')
    await user.click(await screen.findByRole('button', { name: /New knowledge base/ }))
    const dialog = await screen.findByRole('dialog', { name: 'New knowledge base' })
    await user.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(within(dialog).getByLabelText('Name')).toHaveAccessibleDescription('Enter a name.')
    expect(create).not.toHaveBeenCalled()

    await user.type(within(dialog).getByLabelText('Name'), ' Handbook ')
    await user.type(within(dialog).getByLabelText('Chunk size (tokens)'), '256')
    await user.click(within(dialog).getByRole('button', { name: 'Create' }))

    await waitFor(() => expect(router.state.location.pathname).toBe('/knowledge-bases/kb-new'))
    expect(create).toHaveBeenCalledWith('org-1', { name: 'Handbook', chunk_size_tokens: 256 })
    expect(toasts()).toContainEqual(['success', '“Handbook” created', undefined])
  })

  it('shows a taken name next to the field and keeps the dialog open', async () => {
    signIn('OWNER')
    list.mockResolvedValue(page([kb()]))
    create.mockRejectedValue(apiError(409, 'KNOWLEDGE_BASE_NAME_TAKEN'))
    const user = userEvent.setup()

    renderAt('/knowledge-bases')
    await user.click(await screen.findByRole('button', { name: /New knowledge base/ }))
    const dialog = await screen.findByRole('dialog')
    await user.type(within(dialog).getByLabelText('Name'), 'Handbook')
    await user.click(within(dialog).getByRole('button', { name: 'Create' }))

    expect(await within(dialog).findByText(NAME_TAKEN_MESSAGE)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Create' })).toBeEnabled()
  })

  it('a cancelled form starts empty again', async () => {
    signIn('OWNER')
    list.mockResolvedValue(page([kb()]))
    const user = userEvent.setup()

    renderAt('/knowledge-bases')
    await user.click(await screen.findByRole('button', { name: /New knowledge base/ }))
    await user.type(within(await screen.findByRole('dialog')).getByLabelText('Name'), 'Draft')
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: /New knowledge base/ }))

    expect(within(await screen.findByRole('dialog')).getByLabelText('Name')).toHaveValue('')
  })

  it('shows more on request, and says when that fails', async () => {
    signIn('MEMBER')
    list
      .mockResolvedValueOnce(page([kb()], 'cursor-1'))
      .mockRejectedValueOnce(apiError(503, 'SERVICE_UNAVAILABLE'))
      .mockResolvedValueOnce(page([kb({ id: 'kb-2', name: 'Contracts' })]))
    const user = userEvent.setup()

    renderAt('/knowledge-bases')
    await user.click(await screen.findByRole('button', { name: 'Show more' }))

    await waitFor(() =>
      expect(toasts()).toContainEqual([
        'error',
        'More knowledge bases could not be loaded',
        'SERVICE_UNAVAILABLE message',
      ]),
    )
    expect(screen.getAllByRole('listitem').filter((li) => li.closest('main'))).toHaveLength(1)

    await user.click(screen.getByRole('button', { name: 'Show more' }))

    expect(await screen.findByRole('link', { name: /Contracts/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Handbook/ })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
    expect(list).toHaveBeenLastCalledWith('org-1', { limit: 24, cursor: 'cursor-1' })
  })

  it('drops a page that arrives after switching organization', async () => {
    useAuthStore.setState({
      status: 'signed-in',
      accessToken: 'tok',
      user: null,
      memberships: [
        { organization: { id: 'org-1', name: 'Acme', slug: 'acme' }, role: 'MEMBER' },
        { organization: { id: 'org-2', name: 'Beta', slug: 'beta' }, role: 'MEMBER' },
      ],
    })
    useOrgStore.setState({ currentOrgId: 'org-1' })
    let answerMore: (value: ReturnType<typeof page>) => void = () => {}
    list.mockImplementation((org: string, query: { cursor?: string }) => {
      if (query.cursor) return new Promise((resolve) => (answerMore = resolve))
      return Promise.resolve(
        org === 'org-1' ? page([kb()], 'cursor-1') : page([kb({ id: 'kb-b', name: 'Beta docs' })]),
      )
    })
    const user = userEvent.setup()

    renderAt('/knowledge-bases')
    await user.click(await screen.findByRole('button', { name: 'Show more' }))
    act(() => useOrgStore.setState({ currentOrgId: 'org-2' }))
    await screen.findByRole('link', { name: /Beta docs/ })
    await act(async () => answerMore(page([kb({ id: 'kb-late', name: 'Late Acme' })])))

    expect(screen.queryByRole('link', { name: /Late Acme/ })).not.toBeInTheDocument()
  })

  it('offers to try again when the list cannot be loaded', async () => {
    signIn('MEMBER')
    list.mockRejectedValueOnce(apiError(500, 'INTERNAL')).mockResolvedValue(page([kb()]))
    const user = userEvent.setup()

    renderAt('/knowledge-bases')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Knowledge bases could not be loaded')
    await user.click(within(alert).getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('link', { name: /Handbook/ })).toBeInTheDocument()
  })
})

describe('knowledge base page', () => {
  const filled = kb({
    stats: {
      document_count: 6,
      documents_by_status: { READY: 3, PROCESSING: 1, PENDING: 1, FAILED: 1, DELETING: 2 },
      chunk_count: 1500,
      total_bytes: 3 * 1024 ** 2,
    },
  })

  it('shows what is in it and its settings; members cannot change it', async () => {
    signIn('MEMBER')
    get.mockResolvedValue(filled)

    renderAt('/knowledge-bases/kb-1')

    expect(await screen.findByRole('heading', { level: 1, name: 'Handbook' })).toBeInTheDocument()
    expect(screen.getByText('Policies for staff')).toBeInTheDocument()
    expect(get).toHaveBeenCalledWith('org-1', 'kb-1')
    const documents = screen
      .getByRole('heading', { name: 'Documents' })
      .closest('[data-slot=card]') as HTMLElement
    expect(documents).toHaveTextContent('6 documents · 3 MB · 1,500 passages indexed')
    const counts = within(documents)
      .getAllByRole('term')
      .map((term) => [term.textContent, term.nextElementSibling?.textContent])
    expect(counts).toEqual([
      ['Ready', '3'],
      ['Processing', '1'],
      ['Waiting', '1'],
      ['Failed', '1'],
    ])
    const settings = screen
      .getByRole('heading', { name: 'Settings' })
      .closest('[data-slot=card]') as HTMLElement
    expect(settings).toHaveTextContent('Chunk size512 tokens')
    expect(settings).toHaveTextContent('Overlap64 tokens')
    expect(settings).toHaveTextContent('Embedding profilebge-small-en-v1.5')
    expect(screen.getByRole('link', { name: 'All knowledge bases' })).toHaveAttribute(
      'href',
      '/knowledge-bases',
    )
    expect(screen.queryByRole('button', { name: 'Edit' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete' })).not.toBeInTheDocument()
  })

  it.each([
    [404, 'KNOWLEDGE_BASE_NOT_FOUND'],
    [422, 'VALIDATION_ERROR'],
  ])('a %d says the knowledge base is not there', async (status, code) => {
    signIn('MEMBER')
    get.mockRejectedValue(apiError(status, code))

    renderAt('/knowledge-bases/nope')

    expect(
      await screen.findByRole('heading', { name: 'Knowledge base not found' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('other failures can be retried', async () => {
    signIn('MEMBER')
    get.mockRejectedValueOnce(apiError(500, 'INTERNAL')).mockResolvedValue(kb())
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('The knowledge base could not be loaded')
    await user.click(within(alert).getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('heading', { level: 1, name: 'Handbook' })).toBeInTheDocument()
  })

  it('an admin edits it: only the changes are sent, and the chunking notice is shown', async () => {
    signIn('ADMIN')
    get.mockResolvedValue(kb())
    update.mockResolvedValue({
      ...kb({ chunk_size_tokens: 1024, name: 'Staff handbook' }),
      notices: ['Chunking changes apply to documents uploaded or reprocessed from now on.'],
    })
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog', { name: 'Edit knowledge base' })
    expect(within(dialog).getByLabelText('Name')).toHaveValue('Handbook')
    expect(within(dialog).getByLabelText('Overlap (tokens)')).toHaveValue('64')
    await user.clear(within(dialog).getByLabelText('Name'))
    await user.type(within(dialog).getByLabelText('Name'), 'Staff handbook')
    await user.clear(within(dialog).getByLabelText('Chunk size (tokens)'))
    await user.type(within(dialog).getByLabelText('Chunk size (tokens)'), '1024')
    await user.click(within(dialog).getByRole('button', { name: 'Save changes' }))

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Staff handbook' }),
    ).toBeInTheDocument()
    expect(update).toHaveBeenCalledWith('org-1', 'kb-1', {
      name: 'Staff handbook',
      chunk_size_tokens: 1024,
    })
    expect(
      screen.getByRole('heading', { name: 'Settings' }).closest('[data-slot=card]'),
    ).toHaveTextContent('Chunk size1,024 tokens')
    expect(toasts()).toEqual([
      ['success', 'Changes saved', undefined],
      [
        'info',
        'Good to know',
        'Chunking changes apply to documents uploaded or reprocessed from now on.',
      ],
    ])
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('saving without changes sends nothing', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb())
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Save changes' }),
    )

    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(update).not.toHaveBeenCalled()
  })

  it('an emptied chunk size is refused before sending', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb())
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Edit' }))
    const dialog = await screen.findByRole('dialog')
    await user.clear(within(dialog).getByLabelText('Chunk size (tokens)'))
    await user.click(within(dialog).getByRole('button', { name: 'Save changes' }))

    expect(within(dialog).getByLabelText('Chunk size (tokens)')).toHaveAccessibleDescription(
      'Enter a chunk size.',
    )
    expect(update).not.toHaveBeenCalled()
  })

  it('deleting needs the name typed, then returns to the list', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb({ stats: { ...kb().stats, document_count: 2 } }))
    list.mockResolvedValue(page([]))
    remove.mockResolvedValue({ id: 'kb-1', deleted_at: '2026-12-07T12:00:00Z' })
    const user = userEvent.setup()

    const router = renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Delete “Handbook”?')
    expect(dialog).toHaveTextContent(
      'Its 2 documents and every conversation about it are deleted too.',
    )
    const confirm = within(dialog).getByRole('button', { name: 'Delete knowledge base' })
    expect(confirm).toBeDisabled()
    await user.type(within(dialog).getByLabelText('Type the name to confirm'), 'handbook')
    expect(confirm).toBeDisabled()
    await user.clear(within(dialog).getByLabelText('Type the name to confirm'))
    await user.type(within(dialog).getByLabelText('Type the name to confirm'), 'Handbook ')
    await user.click(confirm)

    await waitFor(() => expect(router.state.location.pathname).toBe('/knowledge-bases'))
    expect(remove).toHaveBeenCalledWith('org-1', 'kb-1')
    expect(toasts()).toContainEqual([
      'success',
      '“Handbook” deleted',
      'Its documents are being removed in the background.',
    ])
  })

  it('one document is counted in the singular before deleting', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb({ stats: { ...kb().stats, document_count: 1 } }))
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('alertdialog')).toHaveTextContent(
      'Its 1 document and every conversation about it are deleted too.',
    )
  })

  it('a knowledge base without documents says so before deleting', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb())
    const user = userEvent.setup()

    renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Delete' }))

    expect(await screen.findByRole('alertdialog')).toHaveTextContent(
      'It has no documents. This cannot be undone.',
    )
  })

  it('a refused delete is shown in the dialog; one already gone counts as deleted', async () => {
    signIn('OWNER')
    get.mockResolvedValue(kb())
    list.mockResolvedValue(page([]))
    remove
      .mockRejectedValueOnce(apiError(403, 'FORBIDDEN'))
      .mockRejectedValueOnce(apiError(404, 'KNOWLEDGE_BASE_NOT_FOUND'))
    const user = userEvent.setup()

    const router = renderAt('/knowledge-bases/kb-1')
    await user.click(await screen.findByRole('button', { name: 'Delete' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.type(within(dialog).getByLabelText('Type the name to confirm'), 'Handbook')
    await user.click(within(dialog).getByRole('button', { name: 'Delete knowledge base' }))

    expect(await within(dialog).findByRole('alert')).toHaveTextContent('FORBIDDEN message')
    expect(router.state.location.pathname).toBe('/knowledge-bases/kb-1')

    await user.click(within(dialog).getByRole('button', { name: 'Delete knowledge base' }))

    await waitFor(() => expect(router.state.location.pathname).toBe('/knowledge-bases'))
  })
})
