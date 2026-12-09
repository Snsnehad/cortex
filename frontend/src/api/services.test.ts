import { describe, expect, it, vi } from 'vitest'

import { ApiClient, memoryTokenStore } from './client'
import { createApi } from './services'

function recorder() {
  const calls: { method: string; url: string; body: unknown }[] = []
  const fetch = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    calls.push({ method: String(init.method), url: String(input), body: init.body })
    return new Response(JSON.stringify({}), { status: 200 })
  })
  const api = createApi(
    new ApiClient({
      tokens: memoryTokenStore('tok'),
      fetch: fetch as unknown as typeof globalThis.fetch,
    }),
  )
  return { api, calls }
}

describe('service modules', () => {
  it('call the documented method and path for each resource', async () => {
    const { api, calls } = recorder()

    await api.auth.login({ email: 'a@b.c', password: 'pw' })
    await api.auth.me()
    await api.organizations.members('org 1', { limit: 5 })
    await api.knowledgeBases.update('o', 'kb', { name: 'Policies' })
    await api.documents.list('o', 'kb', { status: 'READY', q: 'leave', cursor: 'c1' })
    await api.documents.reprocess('o', 'd')
    await api.search.search('o', { query: 'payday' })
    await api.conversations.list('o', { knowledge_base_id: 'kb' })
    await api.conversations.ask('o', 'c', { content: 'When is payday?' })
    await api.conversations.messages('o', 'c', { limit: 50 })
    await api.conversations.delete('o', 'c')

    expect(calls.map((c) => `${c.method} ${c.url}`)).toEqual([
      'POST /api/v1/auth/login',
      'GET /api/v1/auth/me',
      'GET /api/v1/orgs/org%201/members?limit=5', // ids are URL-encoded
      'PATCH /api/v1/orgs/o/knowledge-bases/kb',
      'GET /api/v1/orgs/o/knowledge-bases/kb/documents?cursor=c1&status=READY&q=leave',
      'POST /api/v1/orgs/o/documents/d/reprocess',
      'POST /api/v1/orgs/o/search',
      'GET /api/v1/orgs/o/conversations?knowledge_base_id=kb',
      'POST /api/v1/orgs/o/conversations/c/messages',
      'GET /api/v1/orgs/o/conversations/c/messages?limit=50',
      'DELETE /api/v1/orgs/o/conversations/c',
    ])
    expect(calls[8].body).toBe('{"content":"When is payday?"}')
  })

  it('uploads one file in the part named "file"', async () => {
    const { api, calls } = recorder()
    const file = new File(['leave policy'], 'handbook.md', { type: 'text/markdown' })

    await api.documents.upload('o', 'kb', file)

    const body = calls[0].body as FormData
    expect(calls[0].url).toBe('/api/v1/orgs/o/knowledge-bases/kb/documents')
    expect([...body.keys()]).toEqual(['file'])
    expect((body.get('file') as File).name).toBe('handbook.md')
  })

  it('login and logout never send the access token or try to refresh', async () => {
    const calls: Headers[] = []
    const fetch = vi.fn(async (_input: RequestInfo | URL, init: RequestInit = {}) => {
      calls.push(new Headers(init.headers))
      return new Response(
        JSON.stringify({ error: { code: 'INVALID_CREDENTIALS', message: 'No.' } }),
        {
          status: 401,
        },
      )
    })
    const api = createApi(
      new ApiClient({
        tokens: memoryTokenStore('tok'),
        fetch: fetch as unknown as typeof globalThis.fetch,
      }),
    )

    await expect(api.auth.login({ email: 'a@b.c', password: 'x' })).rejects.toMatchObject({
      code: 'INVALID_CREDENTIALS',
    })
    await expect(api.auth.logout()).rejects.toMatchObject({ status: 401 })
    expect(calls).toHaveLength(2)
    expect(calls.every((h) => !h.has('Authorization'))).toBe(true)
  })
})

/** Every call of every service: method, address, body and whether the access token is sent. A
 * changed path or a dropped parameter shows up here rather than as a 404 in the browser. */
describe('every service call', () => {
  function recordAll() {
    const calls: string[] = []
    const fetch = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
      const url = String(input)
      const token = new Headers(init.headers).get('Authorization') ? 'token' : 'no token'
      const body = typeof init.body === 'string' ? ` ${init.body}` : ''
      calls.push(`${init.method} ${url} (${token})${body}`)
      const answer = url.endsWith('/auth/refresh') ? { access_token: 'tok' } : {}
      return new Response(JSON.stringify(answer), { status: 200 })
    })
    const api = createApi(
      new ApiClient({
        tokens: memoryTokenStore('tok'),
        fetch: fetch as unknown as typeof globalThis.fetch,
      }),
    )
    return { api, calls }
  }

  it.each<[string, (api: ReturnType<typeof createApi>) => Promise<unknown>, string]>([
    // Accounts
    [
      'register',
      (api) => api.auth.register({ email: 'a@b.c', password: 'pw', full_name: 'Ada' }),
      'POST /api/v1/auth/register (no token) {"email":"a@b.c","password":"pw","full_name":"Ada"}',
    ],
    ['logout', (api) => api.auth.logout(), 'POST /api/v1/auth/logout (no token)'],
    ['refresh', (api) => api.auth.refresh(), 'POST /api/v1/auth/refresh (no token)'],
    [
      'update me',
      (api) => api.auth.updateMe({ full_name: 'Ada L.' }),
      'PATCH /api/v1/auth/me (token) {"full_name":"Ada L."}',
    ],
    [
      'change password',
      (api) => api.auth.changePassword({ current_password: 'a', new_password: 'b' }),
      'POST /api/v1/auth/me/password (token) {"current_password":"a","new_password":"b"}',
    ],
    // Organizations and members
    ['list organizations', (api) => api.organizations.list(), 'GET /api/v1/orgs (token)'],
    [
      'list organizations, a page',
      (api) => api.organizations.list({ limit: 20, cursor: 'c2' }),
      'GET /api/v1/orgs?limit=20&cursor=c2 (token)',
    ],
    [
      'create an organization',
      (api) => api.organizations.create({ name: 'Acme' }),
      'POST /api/v1/orgs (token) {"name":"Acme"}',
    ],
    [
      'get an organization',
      (api) => api.organizations.get('o/1'),
      'GET /api/v1/orgs/o%2F1 (token)',
    ],
    [
      'rename an organization',
      (api) => api.organizations.rename('o', { name: 'Beta' }),
      'PATCH /api/v1/orgs/o (token) {"name":"Beta"}',
    ],
    [
      'add a member',
      (api) => api.organizations.addMember('o', { email: 'b@c.d', role: 'ADMIN' }),
      'POST /api/v1/orgs/o/members (token) {"email":"b@c.d","role":"ADMIN"}',
    ],
    [
      'change a role',
      (api) => api.organizations.changeRole('o', 'u 1', { role: 'MEMBER' }),
      'PATCH /api/v1/orgs/o/members/u%201 (token) {"role":"MEMBER"}',
    ],
    [
      'remove a member',
      (api) => api.organizations.removeMember('o', 'u/1'),
      'DELETE /api/v1/orgs/o/members/u%2F1 (token)',
    ],
    // Knowledge bases
    [
      'list knowledge bases',
      (api) => api.knowledgeBases.list('o', { limit: 100, cursor: null }),
      'GET /api/v1/orgs/o/knowledge-bases?limit=100 (token)',
    ],
    [
      'create a knowledge base',
      (api) => api.knowledgeBases.create('o', { name: 'Handbook' }),
      'POST /api/v1/orgs/o/knowledge-bases (token) {"name":"Handbook"}',
    ],
    [
      'get a knowledge base',
      (api) => api.knowledgeBases.get('o', 'kb'),
      'GET /api/v1/orgs/o/knowledge-bases/kb (token)',
    ],
    [
      'delete a knowledge base',
      (api) => api.knowledgeBases.delete('o', 'kb'),
      'DELETE /api/v1/orgs/o/knowledge-bases/kb (token)',
    ],
    // Documents
    [
      'list documents with defaults',
      (api) => api.documents.list('o', 'kb'),
      'GET /api/v1/orgs/o/knowledge-bases/kb/documents (token)',
    ],
    [
      'get a document',
      (api) => api.documents.get('o', 'd'),
      'GET /api/v1/orgs/o/documents/d (token)',
    ],
    [
      'a document’s status',
      (api) => api.documents.status('o', 'd'),
      'GET /api/v1/orgs/o/documents/d/status (token)',
    ],
    [
      'delete a document',
      (api) => api.documents.delete('o', 'd'),
      'DELETE /api/v1/orgs/o/documents/d (token)',
    ],
    // Conversations
    [
      'list conversations with defaults',
      (api) => api.conversations.list('o'),
      'GET /api/v1/orgs/o/conversations (token)',
    ],
    [
      'create a conversation',
      (api) => api.conversations.create('o', { knowledge_base_id: 'kb' }),
      'POST /api/v1/orgs/o/conversations (token) {"knowledge_base_id":"kb"}',
    ],
    [
      'get a conversation',
      (api) => api.conversations.get('o', 'c'),
      'GET /api/v1/orgs/o/conversations/c (token)',
    ],
    [
      'rename a conversation',
      (api) => api.conversations.rename('o', 'c', { title: 'Leave' }),
      'PATCH /api/v1/orgs/o/conversations/c (token) {"title":"Leave"}',
    ],
    [
      'all of a conversation’s messages',
      (api) => api.conversations.messages('o', 'c'),
      'GET /api/v1/orgs/o/conversations/c/messages (token)',
    ],
    // Analytics
    [
      'usage with the API’s default range',
      (api) => api.analytics.usage('o'),
      'GET /api/v1/orgs/o/analytics/usage (token)',
    ],
    [
      'usage per week over a range',
      (api) =>
        api.analytics.usage('o', { from: '2026-11-01', to: '2026-11-30', granularity: 'week' }),
      'GET /api/v1/orgs/o/analytics/usage?from=2026-11-01&to=2026-11-30&granularity=week (token)',
    ],
    [
      'documents report',
      (api) => api.analytics.documents('o', { from: '2026-12-01' }),
      'GET /api/v1/orgs/o/analytics/documents?from=2026-12-01 (token)',
    ],
    [
      'retrieval report',
      (api) => api.analytics.retrieval('o', { from: '2026-12-01', to: '2026-12-07' }),
      'GET /api/v1/orgs/o/analytics/retrieval?from=2026-12-01&to=2026-12-07 (token)',
    ],
    [
      'retrieval report with the API’s default range',
      (api) => api.analytics.retrieval('o'),
      'GET /api/v1/orgs/o/analytics/retrieval (token)',
    ],
    [
      'documents report with the API’s default range',
      (api) => api.analytics.documents('o'),
      'GET /api/v1/orgs/o/analytics/documents (token)',
    ],
  ])('%s', async (_name, call, expected) => {
    const { api, calls } = recordAll()
    await call(api)
    expect(calls).toEqual([expected])
  })
})
