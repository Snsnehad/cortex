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
