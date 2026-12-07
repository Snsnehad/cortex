/**
 * Who is signed in (TASK-12.03).
 *
 * The access token lives **only in memory**: never in localStorage, sessionStorage or a
 * cookie the page can read, so a script injected into the page cannot steal a lasting
 * session. After a reload it is gone, and the refresh cookie (httpOnly) restores it
 * (`session.restore`). `authTokenStore` hands it to the API client (TASK-12.02).
 */

import { create } from 'zustand'

import type { Schemas, TokenStore } from '@/api'

export type AuthStatus = 'unknown' | 'signed-in' | 'signed-out'

interface AuthState {
  status: AuthStatus
  accessToken: string | null
  user: Schemas['UserOut'] | null
  memberships: Schemas['MembershipOut'][]
  setToken: (token: string | null) => void
  setSession: (me: Schemas['MeResponse']) => void
  signOut: () => void
}

export const useAuthStore = create<AuthState>()((set) => ({
  status: 'unknown',
  accessToken: null,
  user: null,
  memberships: [],
  setToken: (accessToken) => set({ accessToken }),
  setSession: (me) => set({ status: 'signed-in', user: me.user, memberships: me.memberships }),
  signOut: () => set({ status: 'signed-out', accessToken: null, user: null, memberships: [] }),
}))

/** The API client's view of the token (TASK-12.02's TokenStore). */
export const authTokenStore: TokenStore = {
  get: () => useAuthStore.getState().accessToken,
  set: (token) => useAuthStore.getState().setToken(token),
}
