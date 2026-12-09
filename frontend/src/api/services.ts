/**
 * One service module per API resource (TASK-12.02): the only place components get data from
 * (ARCHITECTURE: no fetch in components). Request and response types come from the generated
 * OpenAPI types (`schema.d.ts`, `npm run api:types`), so a changed API breaks the build here
 * instead of at runtime.
 */

import type { ApiClient, QueryValue, UploadProgress } from './client'
import type { components } from './schema'

export type Schemas = components['schemas']

/** Keyset pagination parameters (API_SPECIFICATION §1). */
export interface PageQuery {
  limit?: number
  cursor?: string | null
}

const API = '/api/v1'
const seg = encodeURIComponent

function page(query: PageQuery = {}): Record<string, QueryValue> {
  return { limit: query.limit, cursor: query.cursor }
}

export function authApi(client: ApiClient) {
  return {
    register: (body: Schemas['RegisterRequest']) =>
      client.request<Schemas['RegisterResponse']>('POST', `${API}/auth/register`, {
        body,
        auth: false,
      }),
    login: (body: Schemas['LoginRequest']) =>
      client.request<Schemas['TokenResponse']>('POST', `${API}/auth/login`, {
        body,
        auth: false,
      }),
    logout: () => client.request<void>('POST', `${API}/auth/logout`, { auth: false }),
    /** Restores a session from the refresh cookie (after a page reload). */
    refresh: () => client.refresh(),
    me: () => client.request<Schemas['MeResponse']>('GET', `${API}/auth/me`),
    updateMe: (body: Schemas['UpdateMeRequest']) =>
      client.request<Schemas['MeResponse']>('PATCH', `${API}/auth/me`, { body }),
    changePassword: (body: Schemas['ChangePasswordRequest']) =>
      client.request<void>('POST', `${API}/auth/me/password`, { body }),
  }
}

export function organizationsApi(client: ApiClient) {
  const org = (orgId: string) => `${API}/orgs/${seg(orgId)}`
  return {
    list: (query?: PageQuery) =>
      client.request<Schemas['Page_OrganizationOut_']>('GET', `${API}/orgs`, {
        query: page(query),
      }),
    create: (body: Schemas['OrganizationCreate']) =>
      client.request<Schemas['app__schemas__organizations__OrganizationOut']>(
        'POST',
        `${API}/orgs`,
        { body },
      ),
    get: (orgId: string) =>
      client.request<Schemas['app__schemas__organizations__OrganizationOut']>('GET', org(orgId)),
    rename: (orgId: string, body: Schemas['OrganizationUpdate']) =>
      client.request<Schemas['app__schemas__organizations__OrganizationOut']>('PATCH', org(orgId), {
        body,
      }),
    members: (orgId: string, query?: PageQuery) =>
      client.request<Schemas['Page_MemberOut_']>('GET', `${org(orgId)}/members`, {
        query: page(query),
      }),
    addMember: (orgId: string, body: Schemas['AddMemberRequest']) =>
      client.request<Schemas['MemberOut']>('POST', `${org(orgId)}/members`, { body }),
    changeRole: (orgId: string, userId: string, body: Schemas['ChangeRoleRequest']) =>
      client.request<Schemas['MemberOut']>('PATCH', `${org(orgId)}/members/${seg(userId)}`, {
        body,
      }),
    removeMember: (orgId: string, userId: string) =>
      client.request<void>('DELETE', `${org(orgId)}/members/${seg(userId)}`),
  }
}

export function knowledgeBasesApi(client: ApiClient) {
  const base = (orgId: string) => `${API}/orgs/${seg(orgId)}/knowledge-bases`
  return {
    list: (orgId: string, query?: PageQuery) =>
      client.request<Schemas['Page_KnowledgeBaseOut_']>('GET', base(orgId), {
        query: page(query),
      }),
    create: (orgId: string, body: Schemas['KnowledgeBaseCreate']) =>
      client.request<Schemas['KnowledgeBaseOut']>('POST', base(orgId), { body }),
    get: (orgId: string, kbId: string) =>
      client.request<Schemas['KnowledgeBaseOut']>('GET', `${base(orgId)}/${seg(kbId)}`),
    update: (orgId: string, kbId: string, body: Schemas['KnowledgeBaseUpdate']) =>
      client.request<Schemas['KnowledgeBaseUpdated']>('PATCH', `${base(orgId)}/${seg(kbId)}`, {
        body,
      }),
    delete: (orgId: string, kbId: string) =>
      client.request<Schemas['KnowledgeBaseDeleted']>('DELETE', `${base(orgId)}/${seg(kbId)}`),
  }
}

export interface DocumentQuery extends PageQuery {
  status?: Schemas['VisibleStatus']
  q?: string
}

export function documentsApi(client: ApiClient) {
  const org = (orgId: string) => `${API}/orgs/${seg(orgId)}`
  return {
    list: (orgId: string, kbId: string, query: DocumentQuery = {}) =>
      client.request<Schemas['Page_DocumentOut_']>(
        'GET',
        `${org(orgId)}/knowledge-bases/${seg(kbId)}/documents`,
        { query: { ...page(query), status: query.status, q: query.q } },
      ),
    /** One file per request, in the part named `file` (API_SPECIFICATION: uploads). */
    upload: (
      orgId: string,
      kbId: string,
      file: File,
      signal?: AbortSignal,
      onUploadProgress?: (progress: UploadProgress) => void,
    ) => {
      const form = new FormData()
      form.append('file', file, file.name)
      return client.request<Schemas['DocumentAccepted']>(
        'POST',
        `${org(orgId)}/knowledge-bases/${seg(kbId)}/documents`,
        { body: form, signal, onUploadProgress },
      )
    },
    get: (orgId: string, documentId: string) =>
      client.request<Schemas['DocumentDetail']>(
        'GET',
        `${org(orgId)}/documents/${seg(documentId)}`,
      ),
    status: (orgId: string, documentId: string) =>
      client.request<Schemas['DocumentStatusOut']>(
        'GET',
        `${org(orgId)}/documents/${seg(documentId)}/status`,
      ),
    reprocess: (orgId: string, documentId: string) =>
      client.request<Schemas['DocumentAccepted']>(
        'POST',
        `${org(orgId)}/documents/${seg(documentId)}/reprocess`,
      ),
    delete: (orgId: string, documentId: string) =>
      client.request<Schemas['DocumentDeleted']>(
        'DELETE',
        `${org(orgId)}/documents/${seg(documentId)}`,
      ),
  }
}

export function searchApi(client: ApiClient) {
  return {
    search: (orgId: string, body: Schemas['SearchRequest']) =>
      client.request<Schemas['SearchResponse']>('POST', `${API}/orgs/${seg(orgId)}/search`, {
        body,
      }),
  }
}

export interface ConversationQuery extends PageQuery {
  knowledge_base_id?: string
}

export function conversationsApi(client: ApiClient) {
  const base = (orgId: string) => `${API}/orgs/${seg(orgId)}/conversations`
  const one = (orgId: string, id: string) => `${base(orgId)}/${seg(id)}`
  return {
    list: (orgId: string, query: ConversationQuery = {}) =>
      client.request<Schemas['Page_ConversationOut_']>('GET', base(orgId), {
        query: { ...page(query), knowledge_base_id: query.knowledge_base_id },
      }),
    create: (orgId: string, body: Schemas['ConversationCreate']) =>
      client.request<Schemas['ConversationOut']>('POST', base(orgId), { body }),
    get: (orgId: string, id: string) =>
      client.request<Schemas['ConversationOut']>('GET', one(orgId, id)),
    rename: (orgId: string, id: string, body: Schemas['ConversationRename']) =>
      client.request<Schemas['ConversationOut']>('PATCH', one(orgId, id), { body }),
    delete: (orgId: string, id: string) => client.request<void>('DELETE', one(orgId, id)),
    messages: (orgId: string, id: string, query?: PageQuery) =>
      client.request<Schemas['Page_MessageOut_']>('GET', `${one(orgId, id)}/messages`, {
        query: page(query),
      }),
    ask: (orgId: string, id: string, body: Schemas['AskRequest'], signal?: AbortSignal) =>
      client.request<Schemas['AskResponse']>('POST', `${one(orgId, id)}/messages`, {
        body,
        signal,
      }),
  }
}

/** A range of whole UTC days, both inclusive (ADR-053); omitted ends take the API's defaults. */
export interface AnalyticsQuery {
  from?: string
  to?: string
}

export function analyticsApi(client: ApiClient) {
  const base = (orgId: string) => `${API}/orgs/${seg(orgId)}/analytics`
  const range = (query: AnalyticsQuery = {}) => ({ from: query.from, to: query.to })
  return {
    usage: (orgId: string, query?: AnalyticsQuery & { granularity?: 'day' | 'week' | 'month' }) =>
      client.request<Schemas['UsageReportOut']>('GET', `${base(orgId)}/usage`, {
        query: { ...range(query), granularity: query?.granularity },
      }),
    documents: (orgId: string, query?: AnalyticsQuery) =>
      client.request<Schemas['DocumentsReportOut']>('GET', `${base(orgId)}/documents`, {
        query: range(query),
      }),
    retrieval: (orgId: string, query?: AnalyticsQuery) =>
      client.request<Schemas['RetrievalReportOut']>('GET', `${base(orgId)}/retrieval`, {
        query: range(query),
      }),
  }
}

/** Every service, over one client. */
export function createApi(client: ApiClient) {
  return {
    auth: authApi(client),
    organizations: organizationsApi(client),
    knowledgeBases: knowledgeBasesApi(client),
    documents: documentsApi(client),
    search: searchApi(client),
    conversations: conversationsApi(client),
    analytics: analyticsApi(client),
  }
}

export type Api = ReturnType<typeof createApi>
