/**
 * The app's one API client and session (TASK-12.02/12.03): the in-memory token from the auth
 * store, and a signed-out session when a refresh is refused.
 */

import { ApiClient, createApi } from '@/api'
import { authTokenStore } from '@/stores/auth'
import { createSession } from '@/stores/session'

// Set right below: the client only calls it after a refresh, long after this module ran.
let onAuthLost: () => void = () => {}

export const client = new ApiClient({
  baseUrl: import.meta.env.VITE_API_ORIGIN ?? '',
  tokens: authTokenStore,
  onAuthLost: () => onAuthLost(),
})

export const api = createApi(client)
export const session = createSession(api)
onAuthLost = session.expired
