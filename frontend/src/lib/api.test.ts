import { afterEach, describe, expect, it, vi } from 'vitest'

/** The app's wiring (src/lib/api.ts): the real client reads the token from the auth store and
 * signs the user out through the session when a refresh is refused. */
describe('app API wiring', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.resetModules()
  })

  it('uses the stored token, and a refused refresh ends the session with one notice', async () => {
    const seen: { url: string; authorization: string | null }[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
        const url = String(input)
        seen.push({ url, authorization: new Headers(init.headers).get('Authorization') })
        const code = url.endsWith('/auth/refresh') ? 'INVALID_REFRESH_TOKEN' : 'TOKEN_EXPIRED'
        return new Response(JSON.stringify({ error: { code, message: code } }), { status: 401 })
      }),
    )
    vi.resetModules()
    const { api } = await import('./api')
    const { useAuthStore } = await import('@/stores/auth')
    const { useUiStore } = await import('@/stores/ui')
    useAuthStore.getState().setToken('stale')
    useAuthStore.setState({ status: 'signed-in' })

    await expect(api.auth.me()).rejects.toMatchObject({ code: 'TOKEN_EXPIRED' })

    expect(seen.map((s) => [s.url, s.authorization])).toEqual([
      ['/api/v1/auth/me', 'Bearer stale'],
      ['/api/v1/auth/refresh', null],
    ])
    expect(useAuthStore.getState().status).toBe('signed-out')
    expect(useAuthStore.getState().accessToken).toBeNull()
    expect(useUiStore.getState().toasts.map((t) => t.title)).toEqual(['Your session has ended'])
  })
})
