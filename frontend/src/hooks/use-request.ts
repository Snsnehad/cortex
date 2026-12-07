/**
 * Loading one thing for a page (TASK-12.07, from the dashboard's 12.06 pattern).
 *
 * The result belongs to the request that produced it (key + attempt): when the key changes,
 * e.g. on switching organization, the page shows loading at once, and a late answer to an
 * older request is never shown. `retry` loads again; `update` changes the loaded data in place
 * (an edit, another page appended).
 */

import { useCallback, useEffect, useRef, useState } from 'react'

export type RequestState<T> =
  { status: 'loading' } | { status: 'failed'; error: Error } | { status: 'ready'; data: T }

type Result<T> = { request: string } & Exclude<RequestState<T>, { status: 'loading' }>

const LOADING = { status: 'loading' } as const

/** `key` null: nothing to load yet (the state stays loading). */
export function useRequest<T>(key: string | null, load: () => Promise<T>) {
  const [attempt, setAttempt] = useState(0)
  const [result, setResult] = useState<Result<T> | null>(null)
  const request = key === null ? null : `${key}#${attempt}`
  const loadRef = useRef(load)
  useEffect(() => {
    loadRef.current = load
  })

  useEffect(() => {
    if (request === null) return
    let current = true
    loadRef.current().then(
      (data) => current && setResult({ request, status: 'ready', data }),
      (error: unknown) =>
        current &&
        setResult({
          request,
          status: 'failed',
          error: error instanceof Error ? error : new Error(String(error)),
        }),
    )
    return () => {
      current = false
    }
  }, [request])

  const retry = useCallback(() => setAttempt((n) => n + 1), [])
  const update = useCallback(
    (change: (data: T) => T) =>
      setResult((current) =>
        current?.status === 'ready' ? { ...current, data: change(current.data) } : current,
      ),
    [],
  )
  const state: RequestState<T> = result !== null && result.request === request ? result : LOADING
  return { state, retry, update }
}
