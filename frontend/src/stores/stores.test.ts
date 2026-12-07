import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Api, type Schemas } from '@/api'

import { authTokenStore, useAuthStore } from './auth'
import { currentMembership, LAST_ORG_KEY, useOrgStore } from './org'
import { createSession } from './session'
import { errorToast, MAX_TOASTS, useUiStore } from './ui'

const USER: Schemas['UserOut'] = {
  id: 'user-1',
  email: 'ada@example.com',
  full_name: 'Ada',
  is_active: true,
  created_at: '2026-12-01T00:00:00Z',
  last_login_at: null,
}

function membership(id: string, role: Schemas['OrgRole'] = 'MEMBER'): Schemas['MembershipOut'] {
  return { organization: { id, name: `Org ${id}`, slug: id }, role }
}

const ME: Schemas['MeResponse'] = {
  user: USER,
  memberships: [membership('org-a', 'OWNER'), membership('org-b')],
}

beforeEach(() => {
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
  window.localStorage.clear()
  window.sessionStorage.clear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

// --- auth -------------------------------------------------------------------------------

describe('auth store', () => {
  it('starts unknown, then holds the session', () => {
    expect(useAuthStore.getState().status).toBe('unknown')

    useAuthStore.getState().setToken('tok')
    useAuthStore.getState().setSession(ME)

    const state = useAuthStore.getState()
    expect([state.status, state.accessToken, state.user?.email]).toEqual([
      'signed-in',
      'tok',
      'ada@example.com',
    ])
    expect(state.memberships).toHaveLength(2)
  })

  it('forgets everything on sign-out', () => {
    useAuthStore.getState().setToken('tok')
    useAuthStore.getState().setSession(ME)

    useAuthStore.getState().signOut()

    const state = useAuthStore.getState()
    expect([state.status, state.accessToken, state.user, state.memberships]).toEqual([
      'signed-out',
      null,
      null,
      [],
    ])
  })

  it('is the API client token store', () => {
    authTokenStore.set('from-client')
    expect(useAuthStore.getState().accessToken).toBe('from-client')
    useAuthStore.getState().setToken('from-store')
    expect(authTokenStore.get()).toBe('from-store')
  })
})

// --- organization -----------------------------------------------------------------------

describe('organization store', () => {
  it('picks the first membership by default', () => {
    useOrgStore.getState().choose(USER.id, ME.memberships)
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
  })

  it('remembers the last choice per user, while they are still a member', () => {
    useOrgStore.getState().select(USER.id, ME.memberships, 'org-b')
    expect(window.localStorage.getItem(LAST_ORG_KEY + USER.id)).toBe('org-b')

    useOrgStore.getState().clear()
    useOrgStore.getState().choose(USER.id, ME.memberships)
    expect(useOrgStore.getState().currentOrgId).toBe('org-b')

    useOrgStore.getState().choose(USER.id, [membership('org-a')]) // removed from org-b
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
  })

  it("does not use another user's last choice", () => {
    window.localStorage.setItem(LAST_ORG_KEY + 'someone-else', 'org-b')
    useOrgStore.getState().choose(USER.id, ME.memberships)
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
  })

  it('refuses to switch to an organization the user is not a member of', () => {
    useOrgStore.getState().choose(USER.id, ME.memberships)
    useOrgStore.getState().select(USER.id, ME.memberships, 'org-x')
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
    expect(window.localStorage.getItem(LAST_ORG_KEY + USER.id)).toBeNull()
  })

  it('has no organization without memberships', () => {
    useOrgStore.getState().choose(USER.id, [])
    expect(useOrgStore.getState().currentOrgId).toBeNull()
  })

  it('keeps working when storage is blocked', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('blocked', 'SecurityError')
    })
    useOrgStore.getState().select(USER.id, ME.memberships, 'org-b')
    useOrgStore.getState().choose(USER.id, ME.memberships)
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
  })

  it('finds the current membership and role', () => {
    expect(currentMembership(ME.memberships, 'org-a')?.role).toBe('OWNER')
    expect(currentMembership(ME.memberships, 'nope')).toBeNull()
    expect(currentMembership(ME.memberships, null)).toBeNull()
  })
})

// --- toasts -----------------------------------------------------------------------------

describe('toasts', () => {
  it('are added with unique ids and dismissed one by one', () => {
    const first = useUiStore.getState().push({ kind: 'success', title: 'Saved' })
    const second = useUiStore.getState().push({ kind: 'info', title: 'Uploading' })
    expect(first).not.toBe(second)

    useUiStore.getState().dismiss(first)

    expect(useUiStore.getState().toasts.map((t) => t.title)).toEqual(['Uploading'])
  })

  it('keep only the newest few', () => {
    for (let i = 1; i <= MAX_TOASTS + 2; i++) {
      useUiStore.getState().push({ kind: 'info', title: `t${i}` })
    }
    const titles = useUiStore.getState().toasts.map((t) => t.title)
    expect(titles).toHaveLength(MAX_TOASTS)
    expect(titles.at(-1)).toBe(`t${MAX_TOASTS + 2}`)
    expect(titles[0]).toBe('t3')
  })

  it('turn an API error into a message with a support reference', () => {
    const error = new ApiError({
      status: 409,
      code: 'DOCUMENT_DUPLICATE',
      message: 'This file already exists in the knowledge base.',
      requestId: 'req-42',
    })
    expect(errorToast(error, 'Upload failed')).toEqual({
      kind: 'error',
      title: 'Upload failed',
      description: 'This file already exists in the knowledge base. (reference req-42)',
    })
    const noReference = new ApiError({ status: 0, code: 'NETWORK_ERROR', message: 'Offline.' })
    expect(errorToast(noReference).description).toBe('Offline.')
  })
})

// --- session ----------------------------------------------------------------------------

function fakeApi(overrides: Partial<Api['auth']> = {}) {
  const auth = {
    login: vi.fn(async () => ({
      access_token: 'tok-login',
      token_type: 'bearer',
      expires_in: 900,
    })),
    register: vi.fn(async () => ({ access_token: 'tok-register' })),
    logout: vi.fn(async () => undefined),
    refresh: vi.fn(async () => {
      useAuthStore.getState().setToken('tok-refresh') // what the real client does
      return true
    }),
    me: vi.fn(async () => ME),
    ...overrides,
  }
  return { api: { auth } as unknown as Api, auth }
}

describe('session', () => {
  it('signs in: token, user, memberships and an organization', async () => {
    const { api, auth } = fakeApi()

    await createSession(api).login({ email: 'ada@example.com', password: 'pw' })

    expect(auth.login).toHaveBeenCalledWith({ email: 'ada@example.com', password: 'pw' })
    const state = useAuthStore.getState()
    expect([state.status, state.accessToken, state.user?.id]).toEqual([
      'signed-in',
      'tok-login',
      'user-1',
    ])
    expect(useOrgStore.getState().currentOrgId).toBe('org-a')
  })

  it('registers and starts the session the same way', async () => {
    const { api } = fakeApi()
    await createSession(api).register({ email: 'a@b.c', password: 'long password', full_name: 'A' })
    expect(useAuthStore.getState().accessToken).toBe('tok-register')
    expect(useAuthStore.getState().status).toBe('signed-in')
  })

  it('a refused login leaves nothing behind and reports the error', async () => {
    const refused = new ApiError({ status: 401, code: 'INVALID_CREDENTIALS', message: 'No.' })
    const { api, auth } = fakeApi({
      login: vi.fn(async () => {
        throw refused
      }),
    })

    await expect(createSession(api).login({ email: 'a@b.c', password: 'x' })).rejects.toBe(refused)

    expect(auth.me).not.toHaveBeenCalled()
    expect(useAuthStore.getState().accessToken).toBeNull()
    expect(useAuthStore.getState().status).not.toBe('signed-in')
  })

  it('a session whose profile cannot be loaded is not kept half-open', async () => {
    const { api } = fakeApi({
      me: vi.fn(async () => {
        throw new ApiError({ status: 503, code: 'HTTP_503', message: 'Down.' })
      }),
    })

    await expect(createSession(api).login({ email: 'a@b.c', password: 'x' })).rejects.toMatchObject(
      {
        code: 'HTTP_503',
      },
    )

    expect([useAuthStore.getState().status, useAuthStore.getState().accessToken]).toEqual([
      'signed-out',
      null,
    ])
  })

  it('signs out everywhere, even if the server cannot be told', async () => {
    const { api, auth } = fakeApi({
      logout: vi.fn(async () => {
        throw new ApiError({ status: 0, code: 'NETWORK_ERROR', message: 'Offline.' })
      }),
    })
    const session = createSession(api)
    await session.login({ email: 'a@b.c', password: 'x' })
    useUiStore.getState().push({ kind: 'info', title: 'old toast' })

    await session.logout()

    expect(auth.logout).toHaveBeenCalledOnce()
    expect(useAuthStore.getState().status).toBe('signed-out')
    expect(useAuthStore.getState().accessToken).toBeNull()
    expect(useOrgStore.getState().currentOrgId).toBeNull()
    expect(useUiStore.getState().toasts).toEqual([])
  })

  it.each([
    ['the cookie is refused', async () => false],
    [
      'the server cannot be reached',
      async () => {
        throw new ApiError({ status: 0, code: 'NETWORK_ERROR', message: 'Offline.' })
      },
    ],
  ])('a reload restores the session, or signs out when %s', async (_case, refusal) => {
    const restored = fakeApi()
    await createSession(restored.api).restore()
    expect(useAuthStore.getState().status).toBe('signed-in')
    expect(useAuthStore.getState().accessToken).toBe('tok-refresh')

    useAuthStore.setState(useAuthStore.getInitialState(), true)
    const { api, auth } = fakeApi({ refresh: vi.fn(refusal) })
    await createSession(api).restore()
    expect(useAuthStore.getState().status).toBe('signed-out')
    expect(auth.me).not.toHaveBeenCalled()
  })

  it('tells a signed-in user when the server ended their session, once', async () => {
    const { api } = fakeApi()
    const session = createSession(api)
    await session.login({ email: 'a@b.c', password: 'x' })

    session.expired()
    session.expired() // a second failing request

    expect(useAuthStore.getState().status).toBe('signed-out')
    expect(useOrgStore.getState().currentOrgId).toBeNull()
    expect(useUiStore.getState().toasts.map((t) => t.title)).toEqual(['Your session has ended'])
  })

  it('never stores the access token in browser storage', async () => {
    const { api } = fakeApi()
    const session = createSession(api)
    await session.login({ email: 'a@b.c', password: 'x' })
    await session.restore()

    const stored = [
      ...Object.values({ ...window.localStorage }),
      ...Object.values({ ...window.sessionStorage }),
      document.cookie,
    ].join(' ')
    expect(stored).not.toContain('tok-')
  })
})
