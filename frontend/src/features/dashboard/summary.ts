/**
 * What the dashboard shows, from the API's existing resources (TASK-12.06): the knowledge
 * bases (each carries its own stats), and the user's most recent conversations. There is no
 * usage endpoint until TASK-13.01, so the dashboard does not guess one.
 */

import type { Api, Schemas } from '@/api'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

/** Statuses a user can see; DELETING documents are on their way out and not counted. */
export const VISIBLE_STATUSES = ['READY', 'PROCESSING', 'PENDING', 'FAILED'] as const
export type VisibleStatus = (typeof VISIBLE_STATUSES)[number]

/** Knowledge bases read at most (100 per page): enough for a dashboard, and bounded. */
export const MAX_KNOWLEDGE_BASE_PAGES = 10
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
  const readKnowledgeBases = async () => {
    const items: KnowledgeBase[] = []
    let cursor: string | null = null
    for (let page = 0; page < MAX_KNOWLEDGE_BASE_PAGES; page++) {
      const result = await api.knowledgeBases.list(orgId, { limit: 100, cursor })
      items.push(...result.items)
      if (!result.has_more || !result.next_cursor) return { items, partial: false }
      cursor = result.next_cursor
    }
    return { items, partial: true }
  }
  const [kbs, conversations] = await Promise.all([
    readKnowledgeBases(),
    api.conversations.list(orgId, { limit: RECENT_CONVERSATIONS }),
  ])
  return { knowledgeBases: kbs.items, partial: kbs.partial, conversations: conversations.items }
}

const UNITS = ['bytes', 'KB', 'MB', 'GB', 'TB'] as const

/** Binary multiples, one decimal below 10 (e.g. "1.5 MB", "12 MB", "0 bytes"). */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} ${bytes === 1 ? 'byte' : 'bytes'}`
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024
    unit++
  }
  const shown = value < 10 ? value.toFixed(1).replace(/\.0$/, '') : Math.round(value).toString()
  return `${shown} ${UNITS[unit]}`
}

const relative = new Intl.RelativeTimeFormat('en', { numeric: 'auto' })
const STEPS: [Intl.RelativeTimeFormatUnit, number][] = [
  ['second', 60],
  ['minute', 60],
  ['hour', 24],
  ['day', 7],
  ['week', 4.35],
  ['month', 12],
  ['year', Infinity],
]

/** "just now", "5 minutes ago", "yesterday", … relative to `now`. */
export function timeAgo(iso: string, now: number = Date.now()): string {
  let value = (new Date(iso).getTime() - now) / 1000
  if (Math.abs(value) < 45) return 'just now'
  for (const [unit, size] of STEPS) {
    // Compared after rounding, so 59.6 seconds is "1 minute", not "60 seconds".
    if (Math.abs(Math.round(value)) < size) return relative.format(Math.round(value), unit)
    value /= size
  }
  return relative.format(Math.round(value), 'year')
}
