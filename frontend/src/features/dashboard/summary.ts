/**
 * What the dashboard shows, from the API's existing resources (TASK-12.06): the knowledge
 * bases (each carries its own stats), the user's most recent conversations and, for owners and
 * admins, a usage snapshot of the last 7 UTC days from the analytics endpoints (TASK-13.01).
 */

import type { Api, Schemas } from '@/api'
import { periodRange } from '@/features/analytics/report'
import { loadAllKnowledgeBases, MAX_KNOWLEDGE_BASE_PAGES } from '@/lib/knowledge-bases'

export { formatBytes, timeAgo } from '@/lib/format'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

import { VISIBLE_STATUSES, type VisibleStatus } from '@/lib/document-status'

export { VISIBLE_STATUSES, type VisibleStatus }

export { MAX_KNOWLEDGE_BASE_PAGES }
export const RECENT_CONVERSATIONS = 5

export interface Totals {
  knowledgeBases: number
  documents: number
  byStatus: Record<VisibleStatus, number>
  chunks: number
  bytes: number
}

export function totals(knowledgeBases: KnowledgeBase[]): Totals {
  const byStatus: Record<VisibleStatus, number> = { READY: 0, PROCESSING: 0, PENDING: 0, FAILED: 0 }
  let chunks = 0
  let bytes = 0
  for (const kb of knowledgeBases) {
    for (const status of VISIBLE_STATUSES)
      byStatus[status] += kb.stats.documents_by_status[status] ?? 0
    chunks += kb.stats.chunk_count
    bytes += kb.stats.total_bytes
  }
  const documents = VISIBLE_STATUSES.reduce((sum, status) => sum + byStatus[status], 0)
  return { knowledgeBases: knowledgeBases.length, documents, byStatus, chunks, bytes }
}

export interface DashboardData {
  knowledgeBases: KnowledgeBase[]
  /** More knowledge bases exist than were read: the totals are a lower bound. */
  partial: boolean
  conversations: Schemas['ConversationOut'][]
}

export async function loadDashboard(api: Api, orgId: string): Promise<DashboardData> {
  const [kbs, conversations] = await Promise.all([
    loadAllKnowledgeBases(api, orgId),
    api.conversations.list(orgId, { limit: RECENT_CONVERSATIONS }),
  ])
  return { knowledgeBases: kbs.items, partial: kbs.partial, conversations: conversations.items }
}

/** The usage snapshot's period: the last 7 UTC days, today included (as the analytics page's). */
export const USAGE_DAYS = 7

export interface UsageSnapshot {
  range: { from: string; to: string }
  cost: number
  tokens: number
  calls: number
  questions: number
}

/** Owners and admins only (the analytics endpoints refuse members). */
export async function loadUsageSnapshot(
  api: Api,
  orgId: string,
  now: Date = new Date(),
): Promise<UsageSnapshot> {
  const range = periodRange(USAGE_DAYS, now)
  const [usage, retrieval] = await Promise.all([
    api.analytics.usage(orgId, range),
    api.analytics.retrieval(orgId, range),
  ])
  const { totals } = usage
  return {
    range: usage.range,
    cost: Number(totals.cost_usd),
    tokens: totals.input_tokens + totals.output_tokens,
    calls: totals.events,
    questions: retrieval.questions_per_day.reduce((sum, day) => sum + day.questions, 0),
  }
}
