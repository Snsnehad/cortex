/**
 * The HTTP client every service module uses (TASK-12.02).
 *
 * - Adds `Authorization: Bearer <access token>`; the token lives in memory only (a TokenStore,
 *   the auth store from TASK-12.03), never in localStorage.
 * - The refresh token is an httpOnly cookie (`SameSite=Strict`, `Path=/api/v1/auth`), so the
 *   API must be on the page's own origin: the Vite dev server proxies `/api`, a reverse proxy
 *   does in production.
 * - A 401 for a missing, expired or invalid access token triggers **one** refresh
 *   (`POST /api/v1/auth/refresh` with `X-Requested-With: cortex`), however many requests failed
 *   at once (single flight), and each failed request is then retried once with the new token.
 *   If the refresh is refused, the token is cleared, `onAuthLost` is called once, and the
 *   requests fail with their original error. A request is never retried twice.
 * - Every failure becomes an ApiError (errors.ts).
 * - A request with `onUploadProgress` goes through XMLHttpRequest instead of fetch (TASK-12.08):
 *   fetch cannot report how much of a body was sent. Everything above applies unchanged.
 */

import { ApiError, errorFromFailure, errorFromResponse } from './errors'

export interface TokenStore {
  get(): string | null
  set(token: string | null): void
}

/** A token held in a variable (tests, and until the auth store exists). */
export function memoryTokenStore(initial: string | null = null): TokenStore {
  let token = initial
  return {
    get: () => token,
    set: (next) => {
      token = next
    },
  }
}

export type QueryValue = string | number | boolean | null | undefined
export type HttpMethod = 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE'

export interface RequestOptions {
  query?: Record<string, QueryValue>
  /** JSON-encoded, unless it is FormData (sent as multipart, browser sets the boundary). */
  body?: unknown
  signal?: AbortSignal
  /** false: no token and no refresh on 401 (login, register, refresh, logout). */
  auth?: boolean
  /** Called as the body is sent (uploads). A retry after a refresh starts again from 0. */
  onUploadProgress?: (progress: UploadProgress) => void
}

export interface UploadProgress {
  loaded: number
  total: number
}

export interface ApiClientOptions {
  /** The API's origin; empty (the default) means the page's own origin. */
  baseUrl?: string
  tokens: TokenStore
  fetch?: typeof fetch
  /** Makes the XMLHttpRequest for uploads with progress (tests replace it). */
  xhr?: () => XMLHttpRequest
  /** Called once when a refresh is refused: the user must sign in again. */
  onAuthLost?: () => void
}

export const REFRESH_PATH = '/api/v1/auth/refresh'
/** Access-token problems a refresh can solve. */
const REFRESHABLE = new Set(['UNAUTHENTICATED', 'TOKEN_EXPIRED', 'INVALID_TOKEN'])

interface TokenResponse {
  access_token: string
}

export class ApiClient {
  private readonly baseUrl: string
  private readonly tokens: TokenStore
  private readonly fetcher: typeof fetch
  private readonly makeXhr: () => XMLHttpRequest
  private readonly onAuthLost: () => void
  private refreshing: Promise<boolean> | null = null

  constructor(options: ApiClientOptions) {
    this.baseUrl = (options.baseUrl ?? '').replace(/\/+$/, '')
    this.tokens = options.tokens
    // Bound: calling an unbound window.fetch throws "Illegal invocation".
    this.fetcher = options.fetch ?? globalThis.fetch.bind(globalThis)
    this.makeXhr = options.xhr ?? (() => new XMLHttpRequest())
    this.onAuthLost = options.onAuthLost ?? (() => {})
  }

  async request<T>(method: HttpMethod, path: string, options: RequestOptions = {}): Promise<T> {
    const auth = options.auth ?? true
    let response = await this.send(method, path, options, auth)
    if (response.status === 401 && auth) {
      const error = await errorFromResponse(response)
      if (!REFRESHABLE.has(error.code)) throw error
      if (!(await this.refresh())) throw error
      response = await this.send(method, path, options, auth) // once, with the new token
    }
    if (!response.ok) throw await errorFromResponse(response)
    if (response.status === 204) return undefined as T
    const text = await response.text()
    if (!text) return undefined as T
    try {
      return JSON.parse(text) as T
    } catch {
      throw new ApiError({
        status: response.status,
        code: 'UNEXPECTED_RESPONSE',
        message: 'The server sent a response the app cannot read.',
        requestId: response.headers.get('X-Request-ID'),
      })
    }
  }

  /**
   * Get a new access token with the refresh cookie. Concurrent callers share one request.
   * Resolves false when the server refuses (signed out); a network failure rejects instead,
   * and does not sign anyone out.
   */
  refresh(): Promise<boolean> {
    if (this.refreshing === null) {
      this.refreshing = this.doRefresh().finally(() => {
        this.refreshing = null
      })
    }
    return this.refreshing
  }

  private async doRefresh(): Promise<boolean> {
    const response = await this.send('POST', REFRESH_PATH, {}, false, {
      'X-Requested-With': 'cortex',
    })
    if (response.ok) {
      const body = (await response.json()) as TokenResponse
      this.tokens.set(body.access_token)
      return true
    }
    this.tokens.set(null)
    this.onAuthLost()
    return false
  }

  private async send(
    method: HttpMethod,
    path: string,
    options: RequestOptions,
    auth: boolean,
    extraHeaders: Record<string, string> = {},
  ): Promise<Response> {
    const headers: Record<string, string> = { Accept: 'application/json', ...extraHeaders }
    const token = auth ? this.tokens.get() : null
    if (token) headers.Authorization = `Bearer ${token}`
    let body: BodyInit | undefined
    if (options.body instanceof FormData) {
      body = options.body
    } else if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json'
      body = JSON.stringify(options.body)
    }
    try {
      const url = this.url(path, options.query)
      if (options.onUploadProgress) {
        return await this.sendWithProgress(method, url, headers, body, options)
      }
      return await this.fetcher(url, {
        method,
        headers,
        body,
        signal: options.signal,
        credentials: 'same-origin',
      })
    } catch (failure) {
      throw errorFromFailure(failure)
    }
  }

  /** The same request through XMLHttpRequest, answered as a fetch Response. */
  private sendWithProgress(
    method: HttpMethod,
    url: string,
    headers: Record<string, string>,
    body: BodyInit | undefined,
    options: RequestOptions,
  ): Promise<Response> {
    return new Promise((resolve, reject) => {
      const signal = options.signal
      if (signal?.aborted) {
        reject(new DOMException('The request was cancelled.', 'AbortError'))
        return
      }
      const xhr = this.makeXhr()
      const abort = () => xhr.abort()
      const done = () => signal?.removeEventListener('abort', abort)
      xhr.open(method, url)
      xhr.withCredentials = false // same-origin requests send cookies anyway
      for (const [name, value] of Object.entries(headers)) xhr.setRequestHeader(name, value)
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) {
          options.onUploadProgress?.({ loaded: event.loaded, total: event.total })
        }
      }
      xhr.onload = () => {
        done()
        // A null-body status cannot carry a body in a Response.
        const nullBody = [101, 204, 205, 304].includes(xhr.status)
        resolve(
          new Response(nullBody ? null : xhr.responseText, {
            status: xhr.status,
            headers: parseHeaders(xhr.getAllResponseHeaders()),
          }),
        )
      }
      xhr.onerror = () => {
        done()
        reject(new TypeError('Network request failed'))
      }
      xhr.onabort = () => {
        done()
        reject(new DOMException('The request was cancelled.', 'AbortError'))
      }
      signal?.addEventListener('abort', abort)
      // send() only ever gets FormData or a JSON string here, never a stream.
      xhr.send((body ?? null) as XMLHttpRequestBodyInit | null)
    })
  }

  private url(path: string, query?: Record<string, QueryValue>): string {
    const params = new URLSearchParams()
    for (const [key, value] of Object.entries(query ?? {})) {
      if (value !== undefined && value !== null && value !== '') params.set(key, String(value))
    }
    const search = params.toString()
    return `${this.baseUrl}${path}${search ? `?${search}` : ''}`
  }
}

function parseHeaders(raw: string): Headers {
  const headers = new Headers()
  for (const line of raw.trim().split(/[\r\n]+/)) {
    const colon = line.indexOf(':')
    if (colon > 0) headers.append(line.slice(0, colon).trim(), line.slice(colon + 1).trim())
  }
  return headers
}

export { ApiError }
