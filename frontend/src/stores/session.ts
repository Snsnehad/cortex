/**
 * Signing in and out (TASK-12.03): the API calls and the store updates that go together.
 * Built over an Api (TASK-12.02) so tests can pass a fake; the app uses `src/lib/api.ts`.
 */

import type { Api, Schemas } from '@/api'

import { useAuthStore } from './auth'
import { useOrgStore } from './org'
import { useUiStore } from './ui'

export interface Session {
  login: (credentials: Schemas['LoginRequest']) => Promise<void>
  register: (account: Schemas['RegisterRequest']) => Promise<void>
  logout: () => Promise<void>
  /** After a page load: the refresh cookie brings the session back, or the user is signed out. */
  restore: () => Promise<void>
  /** The API client's `onAuthLost`: the session ended on the server. */
  expired: () => void
  /**
   * Reads the user and their memberships again after something changed them (a rename, a
   * role change, leaving). The current organization stays chosen while the user is still in it.
   */
  reload: () => Promise<void>
}

function clearAll(): void {
  useAuthStore.getState().signOut()
  useOrgStore.getState().clear()
}

export function createSession(api: Api): Session {
  async function loadMe(): Promise<void> {
    const me = await api.auth.me()
    useAuthStore.getState().setSession(me)
    useOrgStore.getState().choose(me.user.id, me.memberships)
  }

  async function start(accessToken: string): Promise<void> {
    useAuthStore.getState().setToken(accessToken)
    try {
      await loadMe()
    } catch (error) {
      clearAll()
      throw error
    }
  }

  return {
    login: async (credentials) => {
      const tokens = await api.auth.login(credentials)
      await start(tokens.access_token)
    },
    register: async (account) => {
      const created = await api.auth.register(account)
      await start(created.access_token)
    },
    logout: async () => {
      try {
        await api.auth.logout()
      } catch {
        // Signed out here either way; the server forgets the session when it expires.
      } finally {
        clearAll()
        useUiStore.getState().clear()
      }
    },
    restore: async () => {
      try {
        if (await api.auth.refresh()) {
          await loadMe()
          return
        }
      } catch {
        // offline or the server is down: the user signs in again
      }
      clearAll()
    },
    reload: async () => {
      const me = await api.auth.me()
      useAuthStore.getState().setSession(me)
      const current = useOrgStore.getState().currentOrgId
      if (!me.memberships.some((m) => m.organization.id === current)) {
        useOrgStore.getState().choose(me.user.id, me.memberships)
      }
    },
    expired: () => {
      const wasSignedIn = useAuthStore.getState().status === 'signed-in'
      clearAll()
      if (wasSignedIn) {
        useUiStore.getState().push({
          kind: 'info',
          title: 'Your session has ended',
          description: 'Please sign in again.',
        })
      }
    },
  }
}
