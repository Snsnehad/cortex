/**
 * Files being uploaded to one knowledge base (TASK-12.08): checked first, then sent a few at a
 * time with progress; each can be cancelled. Leaving the page cancels what is still being sent
 * (the files already accepted keep processing on the server).
 */

import { useCallback, useEffect, useRef, useState } from 'react'

import { ApiError, type Schemas } from '@/api'
import { api } from '@/lib/api'

import { fileProblem, PARALLEL_UPLOADS, percent, uploadErrorMessage } from './upload'

export type UploadStatus = 'invalid' | 'waiting' | 'uploading' | 'done' | 'failed' | 'cancelled'

export interface UploadItem {
  id: number
  name: string
  size: number
  status: UploadStatus
  /** 0–100 while uploading; 100 when done. */
  progress: number
  error: string | null
}

interface Job {
  id: number
  file: File
  controller: AbortController
}

const FINISHED: UploadStatus[] = ['invalid', 'done', 'failed', 'cancelled']
let nextId = 1

interface QueueContext {
  waiting: Job[]
  running: Map<number, Job>
  patch: (id: number, change: Partial<UploadItem>) => void
  target: {
    current: { orgId: string; kbId: string; onUploaded: (d: Schemas['DocumentOut']) => void }
  }
}

/** Start waiting uploads while fewer than PARALLEL_UPLOADS are running. */
function pumpQueue(queue: QueueContext): void {
  const { waiting, running, patch, target } = queue
  while (running.size < PARALLEL_UPLOADS && waiting.length > 0) {
    const job = waiting.shift() as Job
    running.set(job.id, job)
    patch(job.id, { status: 'uploading', progress: 0 })
    const { orgId, kbId } = target.current
    api.documents
      .upload(orgId, kbId, job.file, job.controller.signal, ({ loaded, total }) =>
        patch(job.id, { progress: percent(loaded, total) }),
      )
      .then(
        (accepted) => {
          patch(job.id, { status: 'done', progress: 100 })
          target.current.onUploaded(accepted.document)
        },
        (error: unknown) => {
          const apiError =
            error instanceof ApiError
              ? error
              : new ApiError({ status: 0, code: 'UNKNOWN', message: String(error) })
          patch(job.id, {
            status: apiError.code === 'ABORTED' ? 'cancelled' : 'failed',
            error: uploadErrorMessage(apiError),
          })
        },
      )
      .finally(() => {
        running.delete(job.id)
        pumpQueue(queue) // the next waiting file, if any
      })
  }
}

export function useUploadQueue({
  orgId,
  kbId,
  onUploaded,
}: {
  orgId: string
  kbId: string
  onUploaded: (document: Schemas['DocumentOut']) => void
}) {
  const [items, setItems] = useState<UploadItem[]>([])
  const waiting = useRef<Job[]>([])
  const running = useRef(new Map<number, Job>())
  const target = useRef({ orgId, kbId, onUploaded })
  useEffect(() => {
    target.current = { orgId, kbId, onUploaded }
  })

  const patch = useCallback((id: number, change: Partial<UploadItem>) => {
    setItems((current) => current.map((item) => (item.id === id ? { ...item, ...change } : item)))
  }, [])

  const pump = useCallback(
    () => pumpQueue({ waiting: waiting.current, running: running.current, patch, target }),
    [patch],
  )

  const add = useCallback(
    (files: Iterable<File>) => {
      const added: UploadItem[] = []
      for (const file of files) {
        const id = nextId++
        const problem = fileProblem(file)
        added.push({
          id,
          name: file.name,
          size: file.size,
          status: problem ? 'invalid' : 'waiting',
          progress: 0,
          error: problem,
        })
        if (!problem) waiting.current.push({ id, file, controller: new AbortController() })
      }
      setItems((current) => [...current, ...added])
      pump()
    },
    [pump],
  )

  const cancel = useCallback(
    (id: number) => {
      const queued = waiting.current.findIndex((job) => job.id === id)
      if (queued >= 0) {
        waiting.current.splice(queued, 1)
        patch(id, { status: 'cancelled', error: 'Cancelled.' })
        return
      }
      running.current.get(id)?.controller.abort()
    },
    [patch],
  )

  const clearFinished = useCallback(() => {
    setItems((current) => current.filter((item) => !FINISHED.includes(item.status)))
  }, [])

  // Leaving the page: stop sending; nothing is left waiting.
  useEffect(() => {
    const jobs = running.current
    const queue = waiting.current
    return () => {
      queue.length = 0
      for (const job of jobs.values()) job.controller.abort()
    }
  }, [])

  const busy = items.some((item) => item.status === 'waiting' || item.status === 'uploading')
  const finished = items.some((item) => FINISHED.includes(item.status))
  return { items, add, cancel, clearFinished, busy, finished }
}
