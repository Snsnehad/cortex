import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, data, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas } from '@/api'
import { ErrorBoundary, RouteError } from '@/components/error-boundary'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { Toaster } from '@/components/toaster'
import { TooltipProvider } from '@/components/ui/tooltip'
import { isActive, navItemsFor, safeNext } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { TOAST_MS, useUiStore } from '@/stores/ui'

import { routes } from './routes'

const logout = vi.fn(async () => undefined)
vi.mock('@/lib/api', () => ({
  // The dashboard at / loads these; an empty organization is enough here.
  api: {
    knowledgeBases: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
      // A knowledge base page stays loading: these tests are about the shell around it.
      get: () => new Promise(() => {}),
    },
    conversations: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
  },
  session: { logout: () => logout(), restore: vi.fn() },
}))

const USER: Schemas['UserOut'] = {
  id: 'user-1',
  email: 'ada@example.com',
  full_name: 'Ada Lovelace',
  is_active: true,
  created_at: '2026-12-01T00:00:00Z',
  last_login_at: null,
}

function member(id: string, name: string, role: Schemas['OrgRole']): Schemas['MembershipOut'] {
  return { organization: { id, name, slug: id }, role }
}

function signIn(
  memberships = [member('org-a', 'Acme', 'MEMBER'), member('org-b', 'Beta', 'OWNER')],
) {
  useAuthStore.setState({ status: 'signed-in', accessToken: 'tok', user: USER, memberships })
  useOrgStore.setState({ currentOrgId: memberships[0]?.organization.id ?? null })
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

beforeEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
  logout.mockClear()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

// --- guards -----------------------------------------------------------------------------

describe('route guards', () => {
  it('shows a loading screen while the session is being restored', () => {
    renderAt('/knowledge-bases')
    expect(screen.getByRole('status')).toHaveTextContent('Signing you in')
  })

  it('sends a signed-out visitor to sign in, remembering where they were going', async () => {
    useAuthStore.setState({ status: 'signed-out' })
    const router = renderAt('/knowledge-bases/kb-1?tab=documents')

    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/login')
    expect(router.state.location.search).toBe(
      `?next=${encodeURIComponent('/knowledge-bases/kb-1?tab=documents')}`,
    )
  })

  it('sends a signed-out visitor of the home page to sign in without a next', async () => {
    useAuthStore.setState({ status: 'signed-out' })
    const router = renderAt('/')
    await screen.findByRole('heading', { name: 'Sign in' })
    expect(router.state.location.search).toBe('')
  })

  it('sends a signed-in user from the sign-in page to where they were going', async () => {
    signIn()
    const router = renderAt('/login?next=%2Fchat')
    expect(await screen.findByRole('heading', { level: 1, name: 'Chat' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/chat')
  })

  it.each(['https://evil.example/', '//evil.example', 'javascript:alert(1)'])(
    'never follows an off-site next (%s)',
    async (next) => {
      signIn()
      const router = renderAt(`/login?next=${encodeURIComponent(next)}`)
      await screen.findByRole('heading', { level: 1, name: 'Dashboard' })
      expect(router.state.location.pathname).toBe('/')
    },
  )

  it('lets signed-out visitors move between sign-in and sign-up', async () => {
    useAuthStore.setState({ status: 'signed-out' })
    renderAt('/login')
    await userEvent.click(await screen.findByRole('link', { name: 'Create an account' }))
    expect(await screen.findByRole('heading', { name: 'Create an account' })).toBeInTheDocument()
  })
})

// --- the shell --------------------------------------------------------------------------

describe('app shell', () => {
  it('shows the navigation, with the current page marked', async () => {
    signIn()
    renderAt('/knowledge-bases/kb-1')

    const nav = await screen.findByRole('link', { name: 'Knowledge bases' })
    expect(nav).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: 'Dashboard' })).not.toHaveAttribute('aria-current')
    for (const label of ['Dashboard', 'Knowledge bases', 'Chat', 'Settings']) {
      expect(screen.getByRole('link', { name: label })).toBeInTheDocument()
    }
  })

  it.each([
    ['MEMBER', false],
    ['ADMIN', true],
    ['OWNER', true],
  ] as const)('shows Analytics to a %s: %s', async (role, shown) => {
    signIn([member('org-a', 'Acme', role)])
    renderAt('/')
    await screen.findByRole('link', { name: 'Dashboard' })
    expect(screen.queryByRole('link', { name: 'Analytics' }) !== null).toBe(shown)
  })

  it('shows the current organization and role, and switches organization', async () => {
    signIn()
    renderAt('/')

    const switcher = await screen.findByRole('button', { name: 'Switch organization' })
    expect(switcher).toHaveTextContent('Acme')
    expect(switcher).toHaveTextContent('Member')
    await userEvent.click(switcher)
    await userEvent.click(await screen.findByRole('menuitem', { name: /Beta/ }))

    expect(useOrgStore.getState().currentOrgId).toBe('org-b')
    await waitFor(() => expect(switcher).toHaveTextContent('Owner'))
    expect(screen.getByRole('link', { name: 'Analytics' })).toBeInTheDocument() // owner now
  })

  it('signs out from the account menu', async () => {
    signIn()
    renderAt('/')
    const account = await screen.findByRole('button', { name: 'Account' })
    expect(account).toHaveTextContent('Ada Lovelace')
    await userEvent.click(account)
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Sign out' }))
    expect(logout).toHaveBeenCalledOnce()
  })

  it('shows unknown addresses as not found, inside the app', async () => {
    signIn()
    renderAt('/no/such/page')
    expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Dashboard' })).toBeInTheDocument()
  })

  it('tells a member who opens Analytics by its address that it is for owners and admins', async () => {
    signIn()
    renderAt('/analytics')
    expect(await screen.findByText('Analytics are for owners and admins')).toBeInTheDocument()
  })

  it('on a phone, hides the navigation behind the menu button', async () => {
    window.innerWidth = 390
    signIn()
    renderAt('/')

    await screen.findByRole('heading', { level: 1, name: 'Dashboard' })
    expect(screen.queryByRole('link', { name: 'Knowledge bases' })).not.toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Toggle navigation' }))
    const sheet = await screen.findByRole('dialog')
    await userEvent.click(within(sheet).getByRole('link', { name: 'Knowledge bases' }))

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Knowledge bases' }),
    ).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument()) // closed
  })
})

// --- toasts -----------------------------------------------------------------------------

describe('toaster', () => {
  it('shows toasts, errors as alerts, and dismisses them by hand', async () => {
    render(<Toaster />)
    act(() => {
      useUiStore.getState().push({ kind: 'success', title: 'Saved' })
      useUiStore.getState().push({ kind: 'error', title: 'Upload failed', description: 'Too big.' })
    })

    expect(screen.getByRole('alert')).toHaveTextContent('Upload failed')
    expect(screen.getByRole('alert')).toHaveTextContent('Too big.')
    await userEvent.click(screen.getAllByRole('button', { name: 'Dismiss notification' })[0])
    expect(screen.queryByText('Saved')).not.toBeInTheDocument()
  })

  it('dismisses each kind after its own time; errors stay longest', () => {
    vi.useFakeTimers()
    render(<Toaster />)
    act(() => {
      useUiStore.getState().push({ kind: 'success', title: 'Saved' })
      useUiStore.getState().push({ kind: 'error', title: 'Failed' })
    })

    act(() => vi.advanceTimersByTime(TOAST_MS.success))
    expect(screen.queryByText('Saved')).not.toBeInTheDocument()
    expect(screen.getByText('Failed')).toBeInTheDocument()

    act(() => vi.advanceTimersByTime(TOAST_MS.error - TOAST_MS.success))
    expect(screen.queryByText('Failed')).not.toBeInTheDocument()
  })
})

// --- errors and states ------------------------------------------------------------------

function Broken(): never {
  throw new Error('render failed')
}

describe('error handling', () => {
  it('replaces a crashed page with a message and a reload button', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    render(
      <ErrorBoundary>
        <Broken />
      </ErrorBoundary>,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong')
    expect(screen.getByRole('button', { name: 'Reload the page' })).toBeInTheDocument()
    expect(screen.queryByText('render failed')).not.toBeInTheDocument() // no internals shown
  })

  it.each([
    [
      'a failing route',
      () => {
        throw new Error('boom')
      },
      'Something went wrong',
    ],
    [
      'a missing resource',
      () => {
        throw data(null, { status: 404 })
      },
      'Page not found',
    ],
    [
      'a server error response (not a missing page)',
      () => {
        throw data(null, { status: 500 })
      },
      'Something went wrong',
    ],
  ])('shows %s through the route error page', async (_case, loader, title) => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const router = createMemoryRouter(
      [{ path: '/', loader, element: <p>never</p>, errorElement: <RouteError /> }],
      { initialEntries: ['/'] },
    )
    render(<RouterProvider router={router} />)
    expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Go to the dashboard' })).toHaveAttribute('href', '/')
  })
})

describe('state components', () => {
  it('announce loading', () => {
    render(<LoadingState label="Loading documents…" />)
    expect(screen.getByRole('status')).toHaveTextContent('Loading documents…')
  })

  it('show an empty state with its action', () => {
    render(
      <EmptyState
        title="No documents"
        description="Upload one."
        action={<button>Upload</button>}
      />,
    )
    expect(screen.getByRole('heading', { name: 'No documents' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Upload' })).toBeInTheDocument()
  })

  it('show an API error with its reference, and retry', async () => {
    const retry = vi.fn()
    const error = new ApiError({
      status: 503,
      code: 'HTTP_503',
      message: 'Try later.',
      requestId: 'req-7',
    })
    render(<ErrorState error={error} onRetry={retry} />)

    expect(screen.getByRole('alert')).toHaveTextContent('Try later.')
    expect(screen.getByText('Reference: req-7')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(retry).toHaveBeenCalledOnce()
  })

  it('show a plain error without a reference or retry', () => {
    render(<ErrorState error={new Error('Broken.')} />)
    expect(screen.queryByText(/Reference/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
})

describe('navigation helpers', () => {
  it('mark a section active for its pages only', () => {
    expect(isActive('/', '/')).toBe(true)
    expect(isActive('/chat', '/')).toBe(false)
    expect(isActive('/knowledge-bases/kb-1', '/knowledge-bases')).toBe(true)
    expect(isActive('/knowledge-bases-archive', '/knowledge-bases')).toBe(false)
  })

  it('keep next on this site', () => {
    expect(safeNext('/chat?c=1')).toBe('/chat?c=1')
    expect(safeNext(null)).toBe('/')
    expect(safeNext('//evil.example')).toBe('/')
    expect(safeNext('https://evil.example')).toBe('/')
  })

  it('hide admin pages from members and unknown roles', () => {
    expect(navItemsFor('MEMBER').map((i) => i.label)).not.toContain('Analytics')
    expect(navItemsFor(undefined).map((i) => i.label)).not.toContain('Analytics')
    expect(navItemsFor('ADMIN').map((i) => i.label)).toContain('Analytics')
  })
})

describe('accessibility warnings', () => {
  it.each([
    ['the sign-in page', '/login', 'signed-out'],
    ['the not-found page', '/nowhere', 'signed-in'],
  ] as const)('%s renders without console errors', async (_name, path, status) => {
    const errors = vi.spyOn(console, 'error')
    if (status === 'signed-in') signIn()
    else useAuthStore.setState({ status })
    renderAt(path)
    await screen.findAllByRole('link')
    expect(errors).not.toHaveBeenCalled()
  })
})
