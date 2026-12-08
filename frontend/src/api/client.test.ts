import { describe, expect, it, vi } from 'vitest'

import { ApiClient, ApiError, memoryTokenStore, REFRESH_PATH } from './client'

type Handler = (url: string, init: RequestInit) => Response | Promise<Response>

function json(status: number, body: unknown, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  })
}

function apiError(status: number, code: string, message = code): Response {
  return json(status, { error: { code, message, details: null, request_id: 'req-1' } })
}

/** A fake fetch that records every call and answers through ``handler``. */
function fakeFetch(handler: Handler) {
  const calls: { url: string; init: RequestInit }[] = []
  const fetch = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input)
    calls.push({ url, init })
    return handler(url, init)
  })
  return { fetch: fetch as unknown as typeof globalThis.fetch, calls }
}

function header(init: RequestInit, name: string): string | undefined {
  return (init.headers as Record<string, string>)[name]
}

/** An API whose protected routes accept only ``valid`` and whose refresh hands out ``next``. */
function server(options: { valid: string; next?: string | null; refreshDelayMs?: number }) {
  let current = options.valid
  return (url: string, init: RequestInit): Response | Promise<Response> => {
    if (url.endsWith(REFRESH_PATH)) {
      const answer = () => {
        if (!options.next) return apiError(401, 'INVALID_REFRESH_TOKEN')
        current = options.next
        return json(200, { access_token: options.next, token_type: 'bearer', expires_in: 900 })
      }
      return options.refreshDelayMs
        ? new Promise((resolve) => setTimeout(() => resolve(answer()), options.refreshDelayMs))
        : answer()
    }
    return header(init, 'Authorization') === `Bearer ${current}`
      ? json(200, { ok: true, url })
      : apiError(401, 'TOKEN_EXPIRED')
  }
}

describe('requests', () => {
  it('sends the token, JSON, the query and same-origin credentials', async () => {
    const { fetch, calls } = fakeFetch(() => json(201, { id: 'x' }))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })

    const result = await client.request<{ id: string }>('POST', '/api/v1/things', {
      body: { name: 'Leave' },
      query: { limit: 20, cursor: null, q: '', status: 'READY', flag: false },
    })

    expect(result).toEqual({ id: 'x' })
    const [{ url, init }] = calls
    expect(url).toBe('/api/v1/things?limit=20&status=READY&flag=false') // empty ones dropped
    expect(init.method).toBe('POST')
    expect(header(init, 'Authorization')).toBe('Bearer tok')
    expect(header(init, 'Content-Type')).toBe('application/json')
    expect(init.body).toBe('{"name":"Leave"}')
    expect(init.credentials).toBe('same-origin')
  })

  it('prefixes the base URL without doubling slashes', async () => {
    const { fetch, calls } = fakeFetch(() => json(200, {}))
    const client = new ApiClient({
      baseUrl: 'https://api.example.com/',
      tokens: memoryTokenStore(),
      fetch,
    })
    await client.request('GET', '/api/v1/auth/me')
    expect(calls[0].url).toBe('https://api.example.com/api/v1/auth/me')
  })

  it('sends FormData as multipart, letting the browser set the boundary', async () => {
    const { fetch, calls } = fakeFetch(() => json(202, {}))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })
    const form = new FormData()
    form.append('file', new File(['hello'], 'a.txt'))

    await client.request('POST', '/api/v1/upload', { body: form })

    expect(calls[0].init.body).toBe(form)
    expect(header(calls[0].init, 'Content-Type')).toBeUndefined()
  })

  it('sends no token on unauthenticated calls', async () => {
    const { fetch, calls } = fakeFetch(() => json(200, {}))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })
    await client.request('POST', '/api/v1/auth/login', { body: {}, auth: false })
    expect(header(calls[0].init, 'Authorization')).toBeUndefined()
  })

  it('returns nothing for 204 and empty bodies', async () => {
    const { fetch } = fakeFetch(() => new Response(null, { status: 204 }))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })
    expect(await client.request('DELETE', '/api/v1/things/1')).toBeUndefined()
  })
})

// --- errors -----------------------------------------------------------------------------

describe('error mapping', () => {
  async function failure(response: Response | (() => never)): Promise<ApiError> {
    const { fetch } = fakeFetch(() => (typeof response === 'function' ? response() : response))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })
    const error = await client.request('GET', '/api/v1/x').catch((e: unknown) => e)
    expect(error).toBeInstanceOf(ApiError)
    return error as ApiError
  }

  it('reads the API error envelope', async () => {
    const error = await failure(
      json(409, {
        error: {
          code: 'DOCUMENT_DUPLICATE',
          message: 'This file already exists in the knowledge base.',
          details: { existing_document_id: 'doc-1' },
          request_id: 'req-9',
        },
      }),
    )
    expect([error.status, error.code, error.message, error.requestId]).toEqual([
      409,
      'DOCUMENT_DUPLICATE',
      'This file already exists in the knowledge base.',
      'req-9',
    ])
    expect(error.details).toEqual({ existing_document_id: 'doc-1' })
  })

  it('exposes validation errors per field', async () => {
    const fields = [{ loc: ['body', 'email'], msg: 'Not a valid email.', type: 'value_error' }]
    const error = await failure(
      json(422, { error: { code: 'VALIDATION_ERROR', message: 'Invalid.', details: { fields } } }),
    )
    expect(error.fieldErrors).toEqual(fields)
  })

  it('reads Retry-After on rate limits', async () => {
    const error = await failure(
      json(
        429,
        { error: { code: 'RATE_LIMITED', message: 'Slow down.' } },
        { 'Retry-After': '17' },
      ),
    )
    expect([error.code, error.retryAfterSeconds]).toEqual(['RATE_LIMITED', 17])
  })

  it('never shows a proxy page: a body without the envelope gets a generic message', async () => {
    const error = await failure(
      new Response('<html><body>502 Bad Gateway nginx</body></html>', {
        status: 502,
        headers: { 'Content-Type': 'text/html', 'X-Request-ID': 'req-h' },
      }),
    )
    expect([error.status, error.code, error.requestId]).toEqual([502, 'HTTP_502', 'req-h'])
    expect(error.message).toBe('The service is temporarily unavailable. Please try again.')
    expect(error.fieldErrors).toEqual([])
  })

  it('maps an unreadable success body to an error', async () => {
    const error = await failure(new Response('not json', { status: 200 }))
    expect(error.code).toBe('UNEXPECTED_RESPONSE')
  })

  it('maps network failures and cancellations', async () => {
    const offline = await failure(() => {
      throw new TypeError('Failed to fetch')
    })
    expect([offline.status, offline.code, offline.isNetworkError]).toEqual([
      0,
      'NETWORK_ERROR',
      true,
    ])
    const aborted = await failure(() => {
      throw new DOMException('aborted', 'AbortError')
    })
    expect(aborted.code).toBe('ABORTED')
  })
})

// --- refresh ----------------------------------------------------------------------------

describe('token refresh', () => {
  it('refreshes once on an expired token and retries with the new one', async () => {
    const tokens = memoryTokenStore('old')
    const { fetch, calls } = fakeFetch(server({ valid: 'new', next: 'new' }))
    const client = new ApiClient({ tokens, fetch })

    const result = await client.request<{ ok: boolean }>('GET', '/api/v1/auth/me')

    expect(result.ok).toBe(true)
    expect(tokens.get()).toBe('new')
    expect(calls.map((c) => c.url)).toEqual(['/api/v1/auth/me', REFRESH_PATH, '/api/v1/auth/me'])
    const refresh = calls[1].init
    expect(refresh.method).toBe('POST')
    expect(header(refresh, 'X-Requested-With')).toBe('cortex')
    expect(header(refresh, 'Authorization')).toBeUndefined()
    expect(refresh.credentials).toBe('same-origin')
    expect(header(calls[2].init, 'Authorization')).toBe('Bearer new')
  })

  it('restores a session after a reload: no token yet, the cookie refreshes it', async () => {
    const tokens = memoryTokenStore(null)
    const { fetch } = fakeFetch((url, init) =>
      url.endsWith(REFRESH_PATH)
        ? json(200, { access_token: 'fresh' })
        : header(init, 'Authorization') === 'Bearer fresh'
          ? json(200, { me: true })
          : apiError(401, 'UNAUTHENTICATED'),
    )
    const client = new ApiClient({ tokens, fetch })
    expect(await client.request('GET', '/api/v1/auth/me')).toEqual({ me: true })
    expect(tokens.get()).toBe('fresh')
  })

  it('shares one refresh between requests that fail at the same time', async () => {
    const tokens = memoryTokenStore('old')
    const { fetch, calls } = fakeFetch(server({ valid: 'new', next: 'new', refreshDelayMs: 20 }))
    const client = new ApiClient({ tokens, fetch })

    const results = await Promise.all(
      ['/a', '/b', '/c', '/d'].map((path) => client.request<{ ok: boolean }>('GET', path)),
    )

    expect(results.every((r) => r.ok)).toBe(true)
    expect(calls.filter((c) => c.url.endsWith(REFRESH_PATH))).toHaveLength(1)
    expect(calls.filter((c) => !c.url.endsWith(REFRESH_PATH))).toHaveLength(8) // 4 + 4 retries
  })

  it('starts a new refresh for a later expiry once the previous one has finished', async () => {
    let refreshes = 0
    let valid = 'first'
    const { fetch } = fakeFetch((url, init) => {
      if (url.endsWith(REFRESH_PATH)) {
        refreshes += 1
        valid = `token-${refreshes}`
        return json(200, { access_token: valid })
      }
      return header(init, 'Authorization') === `Bearer ${valid}`
        ? json(200, {})
        : apiError(401, 'TOKEN_EXPIRED')
    })
    const client = new ApiClient({ tokens: memoryTokenStore('stale'), fetch })

    await client.request('GET', '/a')
    valid = 'expired-again' // the server expires it
    await client.request('GET', '/b')

    expect(refreshes).toBe(2)
  })

  it('signs out once when the refresh is refused, and every request fails with its own error', async () => {
    const tokens = memoryTokenStore('old')
    const onAuthLost = vi.fn()
    const { fetch, calls } = fakeFetch(server({ valid: 'never', next: null, refreshDelayMs: 10 }))
    const client = new ApiClient({ tokens, fetch, onAuthLost })

    const outcomes = await Promise.allSettled([
      client.request('GET', '/a'),
      client.request('GET', '/b'),
    ])

    expect(onAuthLost).toHaveBeenCalledOnce()
    expect(tokens.get()).toBeNull()
    for (const outcome of outcomes) {
      expect(outcome.status).toBe('rejected')
      const reason = (outcome as PromiseRejectedResult).reason as ApiError
      expect([reason.status, reason.code]).toEqual([401, 'TOKEN_EXPIRED'])
    }
    expect(calls.filter((c) => c.url.endsWith(REFRESH_PATH))).toHaveLength(1)
    expect(calls).toHaveLength(3) // no retries after a refused refresh
  })

  it('retries a request only once, even if the new token is refused too', async () => {
    const { fetch, calls } = fakeFetch((url) =>
      url.endsWith(REFRESH_PATH)
        ? json(200, { access_token: 'useless' })
        : apiError(401, 'INVALID_TOKEN'),
    )
    const client = new ApiClient({ tokens: memoryTokenStore('old'), fetch })

    const error = (await client.request('GET', '/a').catch((e: unknown) => e)) as ApiError

    expect(error.code).toBe('INVALID_TOKEN')
    expect(calls.map((c) => c.url)).toEqual(['/a', REFRESH_PATH, '/a'])
  })

  it.each([
    ['a login with wrong credentials', 'INVALID_CREDENTIALS', false],
    ['an unauthenticated call', 'TOKEN_EXPIRED', false],
    ['a 401 that a refresh cannot fix', 'INVALID_REFRESH_TOKEN', true],
  ])('does not refresh for %s', async (_case, code, auth) => {
    const { fetch, calls } = fakeFetch(() => apiError(401, code))
    const client = new ApiClient({ tokens: memoryTokenStore('tok'), fetch })
    const error = (await client
      .request('POST', '/x', { auth })
      .catch((e: unknown) => e)) as ApiError
    expect(error.code).toBe(code)
    expect(calls).toHaveLength(1)
  })

  it('a network failure during the refresh does not sign anyone out', async () => {
    const tokens = memoryTokenStore('old')
    const onAuthLost = vi.fn()
    const { fetch } = fakeFetch((url) => {
      if (url.endsWith(REFRESH_PATH)) throw new TypeError('Failed to fetch')
      return apiError(401, 'TOKEN_EXPIRED')
    })
    const client = new ApiClient({ tokens, fetch, onAuthLost })

    const error = (await client.request('GET', '/a').catch((e: unknown) => e)) as ApiError

    expect(error.code).toBe('NETWORK_ERROR')
    expect(onAuthLost).not.toHaveBeenCalled()
    expect(tokens.get()).toBe('old')
  })
})

/** A fake XMLHttpRequest answering through ``answer``; progress events are fired by hand. */
class FakeXhr {
  static made: FakeXhr[] = []
  method = ''
  url = ''
  headers: Record<string, string> = {}
  body: unknown = undefined
  withCredentials = true
  status = 0
  responseText = ''
  responseHeaders = ''
  aborted = false
  upload: { onprogress: ((event: ProgressEvent) => void) | null } = { onprogress: null }
  onload: (() => void) | null = null
  onerror: (() => void) | null = null
  onabort: (() => void) | null = null

  private readonly answer: (xhr: FakeXhr) => void

  constructor(answer: (xhr: FakeXhr) => void) {
    this.answer = answer
    FakeXhr.made.push(this)
  }

  open(method: string, url: string) {
    this.method = method
    this.url = url
  }

  setRequestHeader(name: string, value: string) {
    this.headers[name] = value
  }

  getAllResponseHeaders() {
    return this.responseHeaders
  }

  send(body: unknown) {
    this.body = body
    this.answer(this)
  }

  abort() {
    this.aborted = true
    this.onabort?.()
  }

  progress(loaded: number, total: number, lengthComputable = true) {
    this.upload.onprogress?.({ loaded, total, lengthComputable } as ProgressEvent)
  }

  respond(status: number, body: unknown, headers = 'Content-Type: application/json') {
    this.status = status
    this.responseText = body === undefined ? '' : JSON.stringify(body)
    this.responseHeaders = headers
    this.onload?.()
  }
}

function xhrClient(answer: (xhr: FakeXhr) => void, token = 'tok', fetchHandler?: Handler) {
  FakeXhr.made = []
  const tokens = memoryTokenStore(token)
  const { fetch, calls } = fakeFetch(fetchHandler ?? (() => json(500, {})))
  const client = new ApiClient({
    tokens,
    fetch,
    xhr: () => new FakeXhr(answer) as unknown as XMLHttpRequest,
  })
  return { client, tokens, fetchCalls: calls }
}

describe('uploads with progress', () => {
  it('sends through XMLHttpRequest with the token and reports progress', async () => {
    const seen: [number, number][] = []
    const { client, fetchCalls } = xhrClient((xhr) => {
      xhr.progress(10, 100)
      xhr.progress(5, 0, false) // unknown total: not reported
      xhr.progress(100, 100)
      xhr.respond(
        202,
        { document: { id: 'd1' } },
        'Content-Type: application/json\r\nX-Request-ID: r1',
      )
    })
    const form = new FormData()

    const result = await client.request<{ document: { id: string } }>('POST', '/api/v1/up', {
      body: form,
      onUploadProgress: ({ loaded, total }) => seen.push([loaded, total]),
    })

    expect(result).toEqual({ document: { id: 'd1' } })
    expect(seen).toEqual([
      [10, 100],
      [100, 100],
    ])
    const [xhr] = FakeXhr.made
    expect([xhr.method, xhr.url, xhr.body]).toEqual(['POST', '/api/v1/up', form])
    expect(xhr.headers).toEqual({ Accept: 'application/json', Authorization: 'Bearer tok' })
    expect(fetchCalls).toHaveLength(0)
  })

  it('reads an error envelope and its headers like fetch does', async () => {
    const { client } = xhrClient((xhr) =>
      xhr.respond(
        429,
        { error: { code: 'RATE_LIMITED', message: 'Slow down.', details: null, request_id: 'r9' } },
        'content-type: application/json\r\nretry-after: 120\r\n',
      ),
    )

    const error = await client
      .request('POST', '/api/v1/up', { body: new FormData(), onUploadProgress: () => {} })
      .catch((e: unknown) => e)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 429,
      code: 'RATE_LIMITED',
      message: 'Slow down.',
      requestId: 'r9',
      retryAfterSeconds: 120,
    })
  })

  it('handles a response without a body', async () => {
    const { client } = xhrClient((xhr) => xhr.respond(204, undefined, ''))

    await expect(
      client.request('POST', '/api/v1/up', { body: new FormData(), onUploadProgress: () => {} }),
    ).resolves.toBeUndefined()
  })

  it('refreshes an expired token and sends the file again', async () => {
    const { client, tokens } = xhrClient(
      (xhr) =>
        xhr.headers.Authorization === 'Bearer new'
          ? xhr.respond(202, { ok: true })
          : xhr.respond(401, {
              error: { code: 'TOKEN_EXPIRED', message: 'Expired.', details: null },
            }),
      'old',
      (url) =>
        url.endsWith(REFRESH_PATH)
          ? json(200, { access_token: 'new', token_type: 'bearer', expires_in: 900 })
          : json(500, {}),
    )

    await expect(
      client.request('POST', '/api/v1/up', { body: new FormData(), onUploadProgress: () => {} }),
    ).resolves.toEqual({ ok: true })
    expect(FakeXhr.made).toHaveLength(2)
    expect(tokens.get()).toBe('new')
  })

  it('maps a network failure and a cancellation', async () => {
    const failing = xhrClient((xhr) => xhr.onerror?.())
    await expect(
      failing.client.request('POST', '/x', { body: new FormData(), onUploadProgress: () => {} }),
    ).rejects.toMatchObject({ status: 0, code: 'NETWORK_ERROR' })

    const controller = new AbortController()
    const pending = xhrClient(() => {}) // never answers until cancelled
    const request = pending.client.request('POST', '/x', {
      body: new FormData(),
      signal: controller.signal,
      onUploadProgress: () => {},
    })
    controller.abort()
    await expect(request).rejects.toMatchObject({ status: 0, code: 'ABORTED' })
    expect(FakeXhr.made[0].aborted).toBe(true)
  })

  it('never starts a request whose signal is already cancelled', async () => {
    const controller = new AbortController()
    controller.abort()
    const { client } = xhrClient(() => {})

    await expect(
      client.request('POST', '/x', {
        body: new FormData(),
        signal: controller.signal,
        onUploadProgress: () => {},
      }),
    ).rejects.toMatchObject({ code: 'ABORTED' })
    expect(FakeXhr.made).toHaveLength(0)
  })
})
