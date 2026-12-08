/**
 * The documents of one knowledge base (TASK-12.08): upload, a table whose statuses follow the
 * processing live, reprocessing and deleting. Any member uploads and reprocesses; the uploader
 * or an owner/admin deletes (ADR-010).
 */

import { Loader2, RotateCw, Trash2 } from 'lucide-react'
import { useCallback, useState } from 'react'

import { ApiError, type Schemas } from '@/api'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { STATUS_COLORS, STATUS_LABELS, type VisibleStatus } from '@/lib/document-status'
import { formatBytes, timeAgo } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useAuthStore } from '@/stores/auth'
import { errorToast, useUiStore } from '@/stores/ui'

import { Uploader } from './uploader'
import { useStatusPolling } from './use-status-polling'

type DocumentOut = Schemas['DocumentOut']
type Stage = Schemas['JobStage']

const DOCUMENTS_PAGE_SIZE = 50

const STAGE_LABELS: Record<Stage, string> = {
  EXTRACTING: 'Reading the text',
  CHUNKING: 'Splitting into passages',
  EMBEDDING: 'Embedding',
  INDEXING: 'Indexing',
}

interface Row extends DocumentOut {
  /** What processing is doing now (from the status endpoint). */
  stage?: Stage | null
}

interface Listing {
  rows: Row[]
  nextCursor: string | null
}

const inProgress = (row: Row) => row.status === 'PENDING' || row.status === 'PROCESSING'

export function DocumentsSection({
  orgId,
  kbId,
  canManage,
  onChanged,
}: {
  orgId: string
  kbId: string
  canManage: boolean
  /** Something changed the knowledge base's totals (a document finished, was added or deleted). */
  onChanged: () => void
}) {
  const userId = useAuthStore((state) => state.user?.id ?? null)
  const push = useUiStore((state) => state.push)
  const { state, retry, update } = useRequest<Listing>(`${orgId}/${kbId}`, async () => {
    const page = await api.documents.list(orgId, kbId, { limit: DOCUMENTS_PAGE_SIZE })
    return { rows: page.items, nextCursor: page.has_more ? (page.next_cursor ?? null) : null }
  })
  const [loadingMore, setLoadingMore] = useState(false)
  const [deleting, setDeleting] = useState<Row | null>(null)
  const [busy, setBusy] = useState<Set<string>>(new Set())

  const replace = useCallback(
    (id: string, change: (row: Row) => Row) =>
      update((listing) => ({
        ...listing,
        rows: listing.rows.map((row) => (row.id === id ? change(row) : row)),
      })),
    [update],
  )
  const removeRow = useCallback(
    (id: string) =>
      update((listing) => ({ ...listing, rows: listing.rows.filter((row) => row.id !== id) })),
    [update],
  )

  const rows = state.status === 'ready' ? state.data.rows : []
  useStatusPolling(
    orgId,
    rows.filter(inProgress).map((row) => row.id),
    {
      onStatus: (status) => {
        const settled = status.status === 'READY' || status.status === 'FAILED'
        replace(status.document_id, (row) => ({
          ...row,
          status: status.status,
          stage: settled ? null : status.stage,
        }))
        if (settled) {
          // The full row: pages, passages, error message.
          api.documents.get(orgId, status.document_id).then(
            (detail) => {
              replace(status.document_id, () => ({ ...detail, stage: null }))
              onChanged()
            },
            () => onChanged(),
          )
        }
      },
      onGone: (id) => {
        removeRow(id)
        onChanged()
      },
    },
  )

  const uploaded = useCallback(
    (document: DocumentOut) => {
      update((listing) =>
        listing.rows.some((row) => row.id === document.id)
          ? listing
          : { ...listing, rows: [document, ...listing.rows] },
      )
      onChanged()
    },
    [update, onChanged],
  )

  async function loadMore(cursor: string) {
    setLoadingMore(true)
    try {
      const page = await api.documents.list(orgId, kbId, { limit: DOCUMENTS_PAGE_SIZE, cursor })
      update((listing) => {
        const known = new Set(listing.rows.map((row) => row.id))
        return {
          rows: [...listing.rows, ...page.items.filter((item) => !known.has(item.id))],
          nextCursor: page.has_more ? (page.next_cursor ?? null) : null,
        }
      })
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      push(errorToast(error, 'More documents could not be loaded'))
    } finally {
      setLoadingMore(false)
    }
  }

  function markBusy(id: string, on: boolean) {
    setBusy((current) => {
      const next = new Set(current)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })
  }

  async function reprocess(row: Row) {
    markBusy(row.id, true)
    try {
      const accepted = await api.documents.reprocess(orgId, row.id)
      replace(row.id, () => ({ ...accepted.document, stage: null }))
      push({ kind: 'success', title: `Processing “${row.filename}” again` })
      onChanged()
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      if (error.code === 'JOB_ALREADY_ACTIVE') {
        push({ kind: 'info', title: `“${row.filename}” is already being processed` })
        replace(row.id, (current) => ({ ...current, status: 'PROCESSING' }))
      } else if (error.code === 'DOCUMENT_NOT_FOUND') {
        removeRow(row.id)
        onChanged()
      } else {
        push(errorToast(error, 'The document could not be processed again'))
      }
    } finally {
      markBusy(row.id, false)
    }
  }

  async function confirmDelete(row: Row) {
    markBusy(row.id, true)
    try {
      await api.documents.delete(orgId, row.id)
      push({ kind: 'success', title: `“${row.filename}” deleted` })
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      if (error.code !== 'DOCUMENT_NOT_FOUND') {
        push(errorToast(error, 'The document could not be deleted'))
        return
      }
    } finally {
      markBusy(row.id, false)
      setDeleting(null)
    }
    removeRow(row.id)
    onChanged()
  }

  return (
    <div className="space-y-4">
      <Uploader orgId={orgId} kbId={kbId} onUploaded={uploaded} />
      {state.status === 'loading' && <LoadingState label="Loading documents…" />}
      {state.status === 'failed' && (
        <ErrorState error={state.error} title="Documents could not be loaded" onRetry={retry} />
      )}
      {state.status === 'ready' && rows.length === 0 && (
        <EmptyState
          title="No documents yet"
          description="Upload files above; they can be searched once they are ready."
        />
      )}
      {state.status === 'ready' && rows.length > 0 && (
        <>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <caption className="sr-only">Documents</caption>
              <thead className="text-left text-xs text-muted-foreground">
                <tr className="border-b">
                  <th scope="col" className="py-2 pr-3 font-medium">
                    Name
                  </th>
                  <th scope="col" className="py-2 pr-3 font-medium">
                    Status
                  </th>
                  <th scope="col" className="hidden py-2 pr-3 font-medium md:table-cell">
                    Size
                  </th>
                  <th scope="col" className="hidden py-2 pr-3 font-medium lg:table-cell">
                    Passages
                  </th>
                  <th scope="col" className="hidden py-2 pr-3 font-medium sm:table-cell">
                    Uploaded
                  </th>
                  <th scope="col" className="py-2 text-right font-medium">
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <DocumentRow
                    key={row.id}
                    row={row}
                    busy={busy.has(row.id)}
                    canDelete={canManage || row.uploaded_by_user_id === userId}
                    onReprocess={() => reprocess(row)}
                    onDelete={() => setDeleting(row)}
                  />
                ))}
              </tbody>
            </table>
          </div>
          {state.data.nextCursor && (
            <div className="flex justify-center">
              <Button
                variant="outline"
                disabled={loadingMore}
                onClick={() => loadMore(state.data.nextCursor as string)}
              >
                {loadingMore ? 'Loading…' : 'Show more'}
              </Button>
            </div>
          )}
        </>
      )}
      <AlertDialog open={deleting !== null} onOpenChange={(open) => !open && setDeleting(null)}>
        <AlertDialogContent>
          {deleting && (
            <>
              <AlertDialogHeader>
                <AlertDialogTitle>Delete “{deleting.filename}”?</AlertDialogTitle>
                <AlertDialogDescription>
                  It is removed from search and from this knowledge base. This cannot be undone.
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel disabled={busy.has(deleting.id)}>Cancel</AlertDialogCancel>
                <AlertDialogAction
                  variant="destructive"
                  disabled={busy.has(deleting.id)}
                  onClick={() => confirmDelete(deleting)}
                >
                  {busy.has(deleting.id) ? 'Deleting…' : 'Delete document'}
                </AlertDialogAction>
              </AlertDialogFooter>
            </>
          )}
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

function DocumentRow({
  row,
  busy,
  canDelete,
  onReprocess,
  onDelete,
}: {
  row: Row
  busy: boolean
  canDelete: boolean
  onReprocess: () => void
  onDelete: () => void
}) {
  const status = row.status as VisibleStatus
  const settled = row.status === 'READY' || row.status === 'FAILED'
  return (
    <tr className="border-b align-top last:border-0">
      <td className="max-w-0 py-2 pr-3">
        <p className="truncate font-medium" title={row.filename}>
          {row.filename}
        </p>
        {row.page_count !== null && (
          <p className="text-xs text-muted-foreground">
            {row.page_count.toLocaleString('en')} page{row.page_count === 1 ? '' : 's'}
          </p>
        )}
      </td>
      <td className="py-2 pr-3">
        <StatusBadge status={status} stage={row.stage ?? null} />
        {row.status === 'FAILED' && row.error_message && (
          <p className="mt-1 max-w-xs text-xs text-destructive">{row.error_message}</p>
        )}
      </td>
      <td className="hidden py-2 pr-3 whitespace-nowrap tabular-nums md:table-cell">
        {formatBytes(row.file_size_bytes)}
      </td>
      <td className="hidden py-2 pr-3 tabular-nums lg:table-cell">
        {row.status === 'READY' ? row.chunk_count.toLocaleString('en') : '—'}
      </td>
      <td className="hidden py-2 pr-3 whitespace-nowrap text-muted-foreground sm:table-cell">
        <time dateTime={row.created_at}>{timeAgo(row.created_at)}</time>
      </td>
      <td className="py-1 text-right whitespace-nowrap">
        {settled && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Process ${row.filename} again`}
            title="Process again"
            disabled={busy}
            onClick={onReprocess}
          >
            <RotateCw aria-hidden />
          </Button>
        )}
        {canDelete && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Delete ${row.filename}`}
            title="Delete"
            disabled={busy}
            onClick={onDelete}
          >
            <Trash2 aria-hidden />
          </Button>
        )}
      </td>
    </tr>
  )
}

function StatusBadge({ status, stage }: { status: VisibleStatus; stage: Stage | null }) {
  const working = status === 'PENDING' || status === 'PROCESSING'
  return (
    <span className="inline-flex items-center gap-1.5 whitespace-nowrap">
      {working ? (
        <Loader2 className="size-3.5 animate-spin text-muted-foreground" aria-hidden />
      ) : (
        <span className={cn('size-2 rounded-full', STATUS_COLORS[status])} aria-hidden />
      )}
      <span>{STATUS_LABELS[status]}</span>
      {status === 'PROCESSING' && stage && (
        <span className="text-xs text-muted-foreground">· {STAGE_LABELS[stage]}</span>
      )}
    </span>
  )
}
