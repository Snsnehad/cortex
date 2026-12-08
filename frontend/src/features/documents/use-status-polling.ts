/**
 * Live status of documents still being processed (TASK-12.08). Every POLL_MS the light status
 * endpoint is asked for each (at most MAX_POLLED at a time, oldest first in the list given);
 * nothing is asked while the browser tab is hidden or when no document is in progress. One
 * round finishes before the next is scheduled, so slow answers never pile up.
 */

import { useEffect, useRef } from 'react'

import { ApiError, type Schemas } from '@/api'
import { api } from '@/lib/api'

export const POLL_MS = 2000
export const MAX_POLLED = 10

export function useStatusPolling(
  orgId: string,
  documentIds: string[],
  handlers: {
    onStatus: (status: Schemas['DocumentStatusOut']) => void
    /** The document is gone (deleted meanwhile, or its knowledge base). */
    onGone: (documentId: string) => void
  },
) {
  const latest = useRef(handlers)
  useEffect(() => {
    latest.current = handlers
  })
  const key = documentIds.slice(0, MAX_POLLED).join(',')

  useEffect(() => {
    if (!key) return
    const ids = key.split(',')
    let stopped = false
    let timer: ReturnType<typeof setTimeout>
    const round = async () => {
      if (document.visibilityState !== 'hidden') {
        const results = await Promise.allSettled(ids.map((id) => api.documents.status(orgId, id)))
        if (stopped) return
        results.forEach((result, index) => {
          if (result.status === 'fulfilled') latest.current.onStatus(result.value)
          else if (result.reason instanceof ApiError && result.reason.status === 404) {
            latest.current.onGone(ids[index])
          }
          // Other failures (offline, a 503): the next round asks again.
        })
      }
      if (!stopped) timer = setTimeout(round, POLL_MS)
    }
    timer = setTimeout(round, POLL_MS)
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [orgId, key])
}
