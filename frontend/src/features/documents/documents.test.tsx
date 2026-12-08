import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas, type UploadProgress } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { useUiStore } from '@/stores/ui'

import { fileProblem, MAX_UPLOAD_BYTES, percent, uploadErrorMessage } from './upload'
import { MAX_POLLED, POLL_MS } from './use-status-polling'

const getKb = vi.fn()
const list = vi.fn()
const upload = vi.fn()
const status = vi.fn()
const getDocument = vi.fn()
const reprocess = vi.fn()
const remove = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    knowledgeBases: {
      get: (...args: unknown[]) => getKb(...args),
      // The dashboard, after leaving the page.
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
    conversations: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
    documents: {
      list: (...args: unknown[]) => list(...args),
      upload: (...args: unknown[]) => upload(...args),
      status: (...args: unknown[]) => status(...args),
      get: (...args: unknown[]) => getDocument(...args),
      reprocess: (...args: unknown[]) => reprocess(...args),
      delete: (...args: unknown[]) => remove(...args),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn() },
}))

type DocumentOut = Schemas['DocumentOut']

const KB: Schemas['KnowledgeBaseOut'] = {
  id: 'kb-1',
  name: 'Handbook',
  description: null,
  chunk_size_tokens: 512,
  chunk_overlap_tokens: 64,
  embedding_profile: 'bge-small',
  created_by_user_id: 'u1',
  created_at: '2026-12-01T00:00:00Z',
  updated_at: '2026-12-01T00:00:00Z',
  stats: { document_count: 0, documents_by_status: {}, chunk_count: 0, total_bytes: 0 },
}

function doc(id: string, overrides: Partial<DocumentOut> = {}): DocumentOut {
  return {
    id,
    filename: `${id}.pdf`,
    knowledge_base_id: 'kb-1',
    mime_type: 'application/pdf',
    file_size_bytes: 2048,
    content_hash: 'h',
    status: 'READY',
    page_count: 3,
    chunk_count: 12,
    error_code: null,
    error_message: null,
    uploaded_by_user_id: 'u1',
    processed_at: '2026-12-01T00:00:00Z',
    created_at: new Date().toISOString(),
    updated_at: new Date().toISOString(),
    ...overrides,
  }
}

const page = (items: DocumentOut[], next: string | null = null) => ({
  items,
  has_more: next !== null,
  next_cursor: next,
})

function statusOf(
  id: string,
  value: Schemas['DocumentStatus'],
  stage: Schemas['JobStage'] | null = null,
): Schemas['DocumentStatusOut'] {
  return {
    document_id: id,
    status: value,
    stage,
    job_status: 'RUNNING',
    attempts: 1,
    max_attempts: 3,
    error_code: null,
    updated_at: new Date().toISOString(),
  }
}

function apiError(code: string, extra: Record<string, unknown> = {}) {
  return new ApiError({ status: 400, code, message: `${code} message`, ...extra })
}

function signIn(role: Schemas['OrgRole'], userId = 'u1') {
  useAuthStore.setState({
    status: 'signed-in',
    accessToken: 'tok',
    user: {
      id: userId,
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

function renderPage() {
  const router = createMemoryRouter(routes, { initialEntries: ['/knowledge-bases/kb-1'] })
  render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
  return router
}

const file = (name: string, size = 100) =>
  new File([new Uint8Array(size)], name, { type: 'application/octet-stream' })
const toasts = () => useUiStore.getState().toasts.map((t) => [t.kind, t.title])
const table = () => screen.getByRole('table', { name: 'Documents' })
const rowOf = (name: string) => within(table()).getByText(name).closest('tr') as HTMLElement
const uploads = () => screen.getByRole('list', { name: 'Uploads' })

/** An upload that waits until the test answers it, and rejects when its signal aborts. */
function pendingUploads() {
  const started: {
    name: string
    progress: (p: UploadProgress) => void
    accept: (d: DocumentOut) => void
    reject: (e: unknown) => void
  }[] = []
  upload.mockImplementation(
    (
      _org: string,
      _kb: string,
      sent: File,
      signal: AbortSignal,
      onProgress: (p: UploadProgress) => void,
    ) =>
      new Promise((resolve, reject) => {
        signal.addEventListener('abort', () =>
          reject(new ApiError({ status: 0, code: 'ABORTED', message: 'Cancelled' })),
        )
        started.push({
          name: sent.name,
          progress: onProgress,
          accept: (document) => resolve({ document, job: {} }),
          reject,
        })
      }),
  )
  return started
}

beforeEach(() => {
  for (const mock of [getKb, list, upload, status, getDocument, reprocess, remove]) mock.mockReset()
  getKb.mockResolvedValue(KB)
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('what may be uploaded', () => {
  it.each([
    ['report.pdf', 10, null],
    ['REPORT.PDF', 10, null],
    ['notes.docx', 10, null],
    ['notes.txt', 10, null],
    ['README.md', 10, null],
    ['guide.markdown', 10, null],
    ['old.doc', 10, 'Only PDF, Word (.docx), text and Markdown files can be uploaded.'],
    ['setup.exe', 10, 'Only PDF, Word (.docx), text and Markdown files can be uploaded.'],
    ['pdf', 10, 'Only PDF, Word (.docx), text and Markdown files can be uploaded.'],
    ['.md', 10, 'Only PDF, Word (.docx), text and Markdown files can be uploaded.'],
    ['empty.pdf', 0, 'The file is empty.'],
    ['max.pdf', MAX_UPLOAD_BYTES, null],
    ['big.pdf', MAX_UPLOAD_BYTES + 1, 'The file is 25 MB; the limit is 25 MB.'],
    ['huge.pdf', 40 * 1024 * 1024, 'The file is 40 MB; the limit is 25 MB.'],
  ])('%s (%d bytes) → %s', (name, size, problem) => {
    expect(fileProblem({ name, size })).toBe(problem)
  })

  it.each([
    ['DOCUMENT_DUPLICATE', {}, 'This file is already in the knowledge base.'],
    ['FILE_TOO_LARGE', {}, 'The file is larger than the server accepts.'],
    ['UNSUPPORTED_FILE_TYPE', {}, 'This is not a PDF, Word document, or text or Markdown file.'],
    ['FILE_EMPTY', {}, 'The file is empty.'],
    ['RATE_LIMITED', { retryAfterSeconds: 60 }, 'Upload limit reached. Try again in 1 minute.'],
    ['RATE_LIMITED', { retryAfterSeconds: 61 }, 'Upload limit reached. Try again in 2 minutes.'],
    ['RATE_LIMITED', { retryAfterSeconds: 5 }, 'Upload limit reached. Try again in 1 minute.'],
    ['RATE_LIMITED', {}, 'Upload limit reached. Try again later.'],
    ['ABORTED', {}, 'Cancelled.'],
    ['INTERNAL', {}, 'INTERNAL message'],
  ])('%s %j reads "%s"', (code, extra, message) => {
    expect(uploadErrorMessage(apiError(code, extra))).toBe(message)
  })

  it('shows progress in whole percent, never 100 before the server answers', () => {
    expect(percent(0, 0)).toBe(0)
    expect(percent(1, 3)).toBe(33)
    expect(percent(50, 100)).toBe(50)
    expect(percent(100, 100)).toBe(99)
  })
})

describe('document table', () => {
  it('lists the documents with their status; actions follow the role and the uploader', async () => {
    signIn('MEMBER', 'u1')
    list.mockResolvedValue(
      page([
        doc('mine', { status: 'READY', chunk_count: 1200 }),
        doc('theirs', {
          uploaded_by_user_id: 'u2',
          status: 'FAILED',
          error_message: 'No text found.',
        }),
        doc('waiting', { status: 'PENDING', page_count: null }),
      ]),
    )

    renderPage()

    await screen.findByRole('table', { name: 'Documents' })
    expect(list).toHaveBeenCalledWith('org-1', 'kb-1', { limit: 50 })
    expect(rowOf('mine.pdf')).toHaveTextContent('Ready')
    expect(rowOf('mine.pdf')).toHaveTextContent('1,200')
    expect(rowOf('mine.pdf')).toHaveTextContent('3 pages')
    expect(rowOf('mine.pdf')).toHaveTextContent('2 KB')
    expect(rowOf('theirs.pdf')).toHaveTextContent('Failed')
    expect(rowOf('theirs.pdf')).toHaveTextContent('No text found.')
    expect(rowOf('waiting.pdf')).toHaveTextContent('Waiting')
    expect(rowOf('waiting.pdf')).toHaveTextContent('—')
    // Members delete their own uploads only; anyone reprocesses a finished document.
    expect(
      within(rowOf('mine.pdf')).getByRole('button', { name: 'Delete mine.pdf' }),
    ).toBeInTheDocument()
    expect(
      within(rowOf('theirs.pdf')).queryByRole('button', { name: /Delete/ }),
    ).not.toBeInTheDocument()
    expect(
      within(rowOf('theirs.pdf')).getByRole('button', { name: 'Process theirs.pdf again' }),
    ).toBeInTheDocument()
    expect(
      within(rowOf('waiting.pdf')).queryByRole('button', { name: /Process/ }),
    ).not.toBeInTheDocument()
  })

  it('owners and admins may delete anyone’s document', async () => {
    signIn('ADMIN', 'u1')
    list.mockResolvedValue(page([doc('theirs', { uploaded_by_user_id: 'u2' })]))

    renderPage()

    await screen.findByRole('table', { name: 'Documents' })
    expect(
      within(rowOf('theirs.pdf')).getByRole('button', { name: 'Delete theirs.pdf' }),
    ).toBeInTheDocument()
  })

  it('says when there are no documents, and offers a retry when the list fails', async () => {
    signIn('MEMBER')
    list.mockRejectedValueOnce(apiError('INTERNAL')).mockResolvedValue(page([]))
    const user = userEvent.setup()

    renderPage()
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Documents could not be loaded')
    await user.click(within(alert).getByRole('button', { name: 'Try again' }))

    expect(await screen.findByRole('heading', { name: 'No documents yet' })).toBeInTheDocument()
  })

  it('shows more documents on request, without repeating any', async () => {
    signIn('MEMBER')
    list
      .mockResolvedValueOnce(page([doc('a'), doc('b')], 'c1'))
      .mockResolvedValueOnce(page([doc('b'), doc('c')]))
    const user = userEvent.setup()

    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Show more' }))

    await within(table()).findByText('c.pdf')
    expect(
      within(table())
        .getAllByText(/\.pdf$/)
        .map((cell) => cell.textContent),
    ).toEqual(['a.pdf', 'b.pdf', 'c.pdf'])
    expect(list).toHaveBeenLastCalledWith('org-1', 'kb-1', { limit: 50, cursor: 'c1' })
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
  })

  it('a failure to show more is a notice, and the list stays', async () => {
    signIn('MEMBER')
    list.mockResolvedValueOnce(page([doc('a')], 'c1')).mockRejectedValueOnce(apiError('INTERNAL'))
    const user = userEvent.setup()

    renderPage()
    await user.click(await screen.findByRole('button', { name: 'Show more' }))

    await waitFor(() =>
      expect(toasts()).toContainEqual(['error', 'More documents could not be loaded']),
    )
    expect(within(table()).getByText('a.pdf')).toBeInTheDocument()
  })
})

describe('live status', () => {
  it('follows a document through processing to ready, then refreshes the totals', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('d1', { status: 'PENDING', chunk_count: 0 }), doc('done')]))
    status
      .mockResolvedValueOnce(statusOf('d1', 'PROCESSING', 'EMBEDDING'))
      .mockResolvedValueOnce(statusOf('d1', 'READY'))
    getDocument.mockResolvedValue({ ...doc('d1', { chunk_count: 42 }), latest_job: null })

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    expect(status).not.toHaveBeenCalled()

    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))
    expect(status).toHaveBeenCalledWith('org-1', 'd1')
    expect(status).toHaveBeenCalledTimes(1) // only documents in progress
    expect(rowOf('d1.pdf')).toHaveTextContent('Processing· Embedding')

    getKb.mockClear()
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))
    await waitFor(() => expect(rowOf('d1.pdf')).toHaveTextContent('42'))
    expect(rowOf('d1.pdf')).toHaveTextContent('Ready')
    expect(getDocument).toHaveBeenCalledWith('org-1', 'd1')
    expect(getKb).toHaveBeenCalledWith('org-1', 'kb-1')

    // Nothing in progress any more: no more polling.
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS * 3))
    expect(status).toHaveBeenCalledTimes(2)
  })

  it('a failed document shows why', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('d1', { status: 'PROCESSING' })]))
    status.mockResolvedValue(statusOf('d1', 'FAILED'))
    getDocument.mockResolvedValue({
      ...doc('d1', { status: 'FAILED', error_message: 'The PDF has no text layer.' }),
      latest_job: null,
    })

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))

    await waitFor(() => expect(rowOf('d1.pdf')).toHaveTextContent('The PDF has no text layer.'))
    expect(rowOf('d1.pdf')).toHaveTextContent('Failed')
  })

  it('a document deleted elsewhere disappears; other failures are asked again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    signIn('MEMBER')
    list.mockResolvedValue(
      page([doc('gone', { status: 'PENDING' }), doc('flaky', { status: 'PENDING' })]),
    )
    status.mockImplementation((_org: string, id: string) =>
      Promise.reject(
        id === 'gone'
          ? new ApiError({ status: 404, code: 'DOCUMENT_NOT_FOUND', message: 'x' })
          : new ApiError({ status: 503, code: 'HTTP_503', message: 'x' }),
      ),
    )

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))

    await waitFor(() => expect(within(table()).queryByText('gone.pdf')).not.toBeInTheDocument())
    expect(within(table()).getByText('flaky.pdf')).toBeInTheDocument()
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))
    expect(status.mock.calls.filter(([, id]) => id === 'flaky')).toHaveLength(2)
  })

  it('asks about at most ten documents at a time, and nothing while the tab is hidden', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    signIn('MEMBER')
    list.mockResolvedValue(
      page(Array.from({ length: 12 }, (_, i) => doc(`d${i}`, { status: 'PENDING' }))),
    )
    status.mockImplementation((_org: string, id: string) =>
      Promise.resolve(statusOf(id, 'PENDING')),
    )

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden')
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS * 2))
    expect(status).not.toHaveBeenCalled()

    visibility.mockReturnValue('visible')
    await act(() => vi.advanceTimersByTimeAsync(POLL_MS))
    expect(status).toHaveBeenCalledTimes(MAX_POLLED)
    expect(status.mock.calls.map(([, id]) => id)).toEqual(
      Array.from({ length: MAX_POLLED }, (_, i) => `d${i}`),
    )
    visibility.mockRestore()
  })
})

describe('uploading', () => {
  it('checks files first, uploads the rest with progress, and adds them to the table', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    const started = pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    getKb.mockClear()
    await user.upload(screen.getByLabelText('Files to upload'), [
      file('setup.exe'),
      file('handbook.pdf'),
    ])

    expect(within(uploads()).getByText('setup.exe').closest('li')).toHaveTextContent(
      'Only PDF, Word (.docx), text and Markdown files can be uploaded.',
    )
    expect(upload).toHaveBeenCalledOnce()
    expect(upload.mock.calls[0].slice(0, 3)).toEqual(['org-1', 'kb-1', expect.any(File)])
    act(() => started[0].progress({ loaded: 40, total: 100 }))
    expect(screen.getByRole('progressbar', { name: 'Uploading handbook.pdf' })).toHaveAttribute(
      'aria-valuenow',
      '40',
    )
    expect(within(uploads()).getByText('handbook.pdf').closest('li')).toHaveTextContent(
      'Uploading… 40%',
    )
    expect(
      screen.getByText('Leaving this page cancels uploads still in progress.'),
    ).toBeInTheDocument()

    await act(async () =>
      started[0].accept(doc('new', { filename: 'handbook.pdf', status: 'PENDING' })),
    )

    expect(within(uploads()).getByText('handbook.pdf').closest('li')).toHaveTextContent(
      'Uploaded; processing starts shortly.',
    )
    expect(rowOf('handbook.pdf')).toHaveTextContent('Waiting')
    expect(getKb).toHaveBeenCalledWith('org-1', 'kb-1')

    await user.click(screen.getByRole('button', { name: 'Clear finished' }))
    expect(screen.queryByRole('list', { name: 'Uploads' })).not.toBeInTheDocument()
  })

  it('sends three at a time; the next starts when one finishes', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    const started = pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    await user.upload(screen.getByLabelText('Files to upload'), [
      file('a.pdf'),
      file('b.pdf'),
      file('c.pdf'),
      file('d.pdf'),
    ])

    expect(started.map((s) => s.name)).toEqual(['a.pdf', 'b.pdf', 'c.pdf'])
    expect(within(uploads()).getByText('d.pdf').closest('li')).toHaveTextContent(
      'Waiting to upload…',
    )

    await act(async () => started[1].reject(apiError('DOCUMENT_DUPLICATE')))

    expect(within(uploads()).getByText('b.pdf').closest('li')).toHaveTextContent(
      'This file is already in the knowledge base.',
    )
    expect(started.map((s) => s.name)).toEqual(['a.pdf', 'b.pdf', 'c.pdf', 'd.pdf'])
  })

  it('cancels a waiting file before it is sent, and one being sent', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    const started = pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    await user.upload(screen.getByLabelText('Files to upload'), [
      file('a.pdf'),
      file('b.pdf'),
      file('c.pdf'),
      file('d.pdf'),
    ])
    await user.click(screen.getByRole('button', { name: 'Cancel d.pdf' }))
    expect(within(uploads()).getByText('d.pdf').closest('li')).toHaveTextContent('Cancelled.')

    await user.click(screen.getByRole('button', { name: 'Cancel a.pdf' }))

    await waitFor(() =>
      expect(within(uploads()).getByText('a.pdf').closest('li')).toHaveTextContent('Cancelled.'),
    )
    expect(started.map((s) => s.name)).toEqual(['a.pdf', 'b.pdf', 'c.pdf']) // d never sent
    expect(screen.queryByRole('button', { name: 'Cancel a.pdf' })).not.toBeInTheDocument()
  })

  it('a cancelled upload is not shown as a failure', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    await user.upload(screen.getByLabelText('Files to upload'), [file('a.pdf'), file('bad.exe')])
    await user.click(screen.getByRole('button', { name: 'Cancel a.pdf' }))

    const cancelled = await within(uploads()).findByText('Cancelled.')
    expect(cancelled).not.toHaveClass('text-destructive')
    expect(within(uploads()).getByText(/Only PDF/)).toHaveClass('text-destructive')
  })

  it('the same file can be picked again', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    const input = screen.getByLabelText('Files to upload') as HTMLInputElement
    await user.upload(input, [file('a.pdf')])

    expect(input.value).toBe('')
  })

  it('an upload already in the table is not listed twice', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('same', { status: 'PENDING' })]))
    const started = pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await user.upload(screen.getByLabelText('Files to upload'), [file('same.pdf')])
    await act(async () => started[0].accept(doc('same', { status: 'PENDING' })))

    expect(within(table()).getAllByText('same.pdf')).toHaveLength(1)
  })

  it('accepts files dropped on the drop zone', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    pendingUploads()

    renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    const zone = screen.getByTestId('dropzone')
    fireEvent.dragOver(zone)
    expect(zone.className).toContain('border-primary')
    fireEvent.drop(zone, { dataTransfer: { files: [file('dropped.md')] } })

    expect(zone.className).not.toContain('border-primary')
    expect(within(uploads()).getByText('dropped.md')).toBeInTheDocument()
    expect(upload).toHaveBeenCalledOnce()
  })

  it('leaving the page cancels uploads in progress', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([]))
    pendingUploads()
    const user = userEvent.setup({ applyAccept: false })

    const router = renderPage()
    await screen.findByRole('heading', { name: 'No documents yet' })
    await user.upload(screen.getByLabelText('Files to upload'), [file('a.pdf')])
    const signal = upload.mock.calls[0][3] as AbortSignal
    expect(signal.aborted).toBe(false)

    await act(() => router.navigate('/'))

    expect(signal.aborted).toBe(true)
  })
})

describe('reprocessing and deleting', () => {
  it('processes a document again, and says when it already is', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('a'), doc('b', { status: 'FAILED' })]))
    reprocess
      .mockResolvedValueOnce({ document: doc('a', { status: 'PENDING' }), job: {} })
      .mockRejectedValueOnce(apiError('JOB_ALREADY_ACTIVE'))
    const user = userEvent.setup()

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await user.click(screen.getByRole('button', { name: 'Process a.pdf again' }))

    await waitFor(() => expect(rowOf('a.pdf')).toHaveTextContent('Waiting'))
    expect(reprocess).toHaveBeenCalledWith('org-1', 'a')
    expect(toasts()).toContainEqual(['success', 'Processing “a.pdf” again'])

    await user.click(screen.getByRole('button', { name: 'Process b.pdf again' }))

    await waitFor(() =>
      expect(toasts()).toContainEqual(['info', '“b.pdf” is already being processed']),
    )
    expect(rowOf('b.pdf')).toHaveTextContent('Processing')
  })

  it('a refused reprocess is a notice; a document gone meanwhile leaves the table', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('a'), doc('b')]))
    reprocess
      .mockRejectedValueOnce(apiError('INTERNAL'))
      .mockRejectedValueOnce(
        new ApiError({ status: 404, code: 'DOCUMENT_NOT_FOUND', message: 'x' }),
      )
    const user = userEvent.setup()

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await user.click(screen.getByRole('button', { name: 'Process a.pdf again' }))
    await waitFor(() =>
      expect(toasts()).toContainEqual(['error', 'The document could not be processed again']),
    )
    expect(rowOf('a.pdf')).toHaveTextContent('Ready')

    await user.click(screen.getByRole('button', { name: 'Process b.pdf again' }))
    await waitFor(() => expect(within(table()).queryByText('b.pdf')).not.toBeInTheDocument())
  })

  it('deletes after confirming; the totals are read again', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('a'), doc('b')]))
    remove.mockResolvedValue({ id: 'a', status: 'DELETING', job: {} })
    const user = userEvent.setup()

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    getKb.mockClear()
    await user.click(screen.getByRole('button', { name: 'Delete a.pdf' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Delete “a.pdf”?')
    expect(remove).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Delete document' }))

    await waitFor(() => expect(within(table()).queryByText('a.pdf')).not.toBeInTheDocument())
    expect(remove).toHaveBeenCalledWith('org-1', 'a')
    expect(toasts()).toContainEqual(['success', '“a.pdf” deleted'])
    expect(getKb).toHaveBeenCalledWith('org-1', 'kb-1')
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
  })

  it('a refused delete keeps the row and says why', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('a')]))
    remove.mockRejectedValue(new ApiError({ status: 403, code: 'FORBIDDEN', message: 'No.' }))
    const user = userEvent.setup()

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await user.click(screen.getByRole('button', { name: 'Delete a.pdf' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Delete document',
      }),
    )

    await waitFor(() =>
      expect(toasts()).toContainEqual(['error', 'The document could not be deleted']),
    )
    expect(within(table()).getByText('a.pdf')).toBeInTheDocument()
  })

  it('a document already gone counts as deleted', async () => {
    signIn('MEMBER')
    list.mockResolvedValue(page([doc('a')]))
    remove.mockRejectedValue(
      new ApiError({ status: 404, code: 'DOCUMENT_NOT_FOUND', message: 'x' }),
    )
    const user = userEvent.setup()

    renderPage()
    await screen.findByRole('table', { name: 'Documents' })
    await user.click(screen.getByRole('button', { name: 'Delete a.pdf' }))
    await user.click(
      within(await screen.findByRole('alertdialog')).getByRole('button', {
        name: 'Delete document',
      }),
    )

    expect(await screen.findByRole('heading', { name: 'No documents yet' })).toBeInTheDocument()
  })
})
