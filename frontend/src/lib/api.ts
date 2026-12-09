/**
 * The app's one API client and session (TASK-12.02/12.03): the in-memory token from the auth
 * store, and a signed-out session when a refresh is refused.
 */

import { ApiClient, createApi } from '@/api'
import { authTokenStore } from '@/stores/auth'
import { createSession } from '@/stores/session'

export const client = new ApiClient({
  baseUrl: import.meta.env.VITE_API_ORIGIN ?? '',
  tokens: authTokenStore,
  // Called only after a refresh, long after `session` below is defined.
  onAuthLost: () => session.expired(),
})

export const api = createApi(client)
export const session = createSession(api)
