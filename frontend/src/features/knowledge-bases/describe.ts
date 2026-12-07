/** How knowledge bases are described in lists and headers (TASK-12.07). */

import type { Schemas } from '@/api'
import { formatBytes } from '@/lib/format'

/** Knowledge bases per page of the list. */
export const PAGE_SIZE = 24

/** "3 documents · 1 failed · 2.4 MB": failures and size only when there are any. */
export function documentSummary(kb: Schemas['KnowledgeBaseOut']): string {
  const count = kb.stats.document_count
  const parts = [`${count.toLocaleString('en')} document${count === 1 ? '' : 's'}`]
  const failed = kb.stats.documents_by_status.FAILED ?? 0
  if (failed > 0) parts.push(`${failed.toLocaleString('en')} failed`)
  if (count > 0) parts.push(formatBytes(kb.stats.total_bytes))
  return parts.join(' · ')
}

/** "7 Dec 2026, 14:05" in the user's time zone. */
export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString('en-GB', {
    day: 'numeric',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  })
}
