/**
 * Every knowledge base of an organization, page by page (from the dashboard, TASK-12.06;
 * shared with chat since 12.09). Bounded: at most MAX_KNOWLEDGE_BASE_PAGES pages of 100, then
 * the result says it is partial.
 */

import type { Api, Schemas } from '@/api'

/** Knowledge bases read at most (100 per page): enough for a page, and bounded. */
export const MAX_KNOWLEDGE_BASE_PAGES = 10

export async function loadAllKnowledgeBases(
  api: Pick<Api, 'knowledgeBases'>,
  orgId: string,
): Promise<{ items: Schemas['KnowledgeBaseOut'][]; partial: boolean }> {
  const items: Schemas['KnowledgeBaseOut'][] = []
  let cursor: string | null = null
  for (let page = 0; page < MAX_KNOWLEDGE_BASE_PAGES; page++) {
    const result = await api.knowledgeBases.list(orgId, { limit: 100, cursor })
    items.push(...result.items)
    if (!result.has_more || !result.next_cursor) return { items, partial: false }
    cursor = result.next_cursor
  }
  return { items, partial: true }
}
