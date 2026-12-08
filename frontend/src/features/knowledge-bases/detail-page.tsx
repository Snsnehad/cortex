/**
 * One knowledge base (TASK-12.07): what is in it and how it splits documents; owners and admins
 * edit and delete it here. Its documents are uploaded and followed below (TASK-12.08).
 */

import { ArrowLeft, MessageSquare, Pencil, Trash2 } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { ApiError, type Schemas } from '@/api'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { Button, buttonVariants } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { STATUS_COLORS, STATUS_LABELS, VISIBLE_STATUSES } from '@/lib/document-status'
import { formatBytes } from '@/lib/format'
import { cn } from '@/lib/utils'
import { PageTitle } from '@/routes/pages'
import { useUiStore } from '@/stores/ui'

import { DocumentsSection } from '@/features/documents/documents-section'

import { DeleteKnowledgeBaseDialog } from './delete-dialog'
import { formatDateTime } from './describe'
import { KnowledgeBaseDialog, type Saved } from './knowledge-base-dialog'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

/** Not there for this user: deleted, in another organization, or a malformed address. */
function isMissing(error: Error): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 422)
}

const BACK = (
  <Link
    to="/knowledge-bases"
    className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
  >
    <ArrowLeft className="size-4" aria-hidden /> All knowledge bases
  </Link>
)

export function KnowledgeBaseDetailPage() {
  const { kbId = '' } = useParams()
  const { orgId, canManage } = useMembership()
  const navigate = useNavigate()
  const push = useUiStore((state) => state.push)
  const { state, retry, update } = useRequest(orgId && `${orgId}/${kbId}`, () =>
    api.knowledgeBases.get(orgId as string, kbId),
  )
  // Totals change as documents are added, finish or go: read them again.
  const refresh = useCallback(() => {
    if (!orgId) return
    api.knowledgeBases.get(orgId, kbId).then(
      (fresh) => update(() => fresh),
      () => {}, // the totals stay as they were; the table is still right
    )
  }, [orgId, kbId, update])
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)

  if (state.status === 'loading') {
    return (
      <>
        {BACK}
        <LoadingState label="Loading the knowledge base…" />
      </>
    )
  }
  if (state.status === 'failed') {
    return (
      <>
        {BACK}
        {isMissing(state.error) ? (
          <EmptyState
            title="Knowledge base not found"
            description="It may have been deleted, or it belongs to another organization."
            action={
              <Link to="/knowledge-bases" className={buttonVariants({ variant: 'outline' })}>
                All knowledge bases
              </Link>
            }
          />
        ) : (
          <ErrorState
            error={state.error}
            title="The knowledge base could not be loaded"
            onRetry={retry}
          />
        )}
      </>
    )
  }

  const kb = state.data
  function saved({ knowledgeBase, notices }: Saved) {
    setEditing(false)
    update(() => knowledgeBase)
    push({ kind: 'success', title: 'Changes saved' })
    for (const notice of notices) push({ kind: 'info', title: 'Good to know', description: notice })
  }
  function deleted() {
    setDeleting(false)
    push({
      kind: 'success',
      title: `“${kb.name}” deleted`,
      description: 'Its documents are being removed in the background.',
    })
    navigate('/knowledge-bases', { replace: true })
  }

  return (
    <>
      {BACK}
      <PageTitle
        title={kb.name}
        description={kb.description || 'No description.'}
        action={
          <>
            <Link
              to={`/chat?kb=${encodeURIComponent(kb.id)}`}
              className={buttonVariants({ variant: 'default' })}
            >
              <MessageSquare aria-hidden /> Ask a question
            </Link>
            {canManage && (
              <>
                <Button variant="outline" onClick={() => setEditing(true)}>
                  <Pencil aria-hidden /> Edit
                </Button>
                <Button variant="destructive" onClick={() => setDeleting(true)}>
                  <Trash2 aria-hidden /> Delete
                </Button>
              </>
            )}
          </>
        }
      />
      <div className="grid gap-4 lg:grid-cols-3">
        <Documents knowledgeBase={kb} />
        <Settings knowledgeBase={kb} />
        {orgId && (
          <Card className="lg:col-span-3">
            <CardHeader>
              <CardTitle>
                <h2>Files</h2>
              </CardTitle>
              <CardDescription>Statuses update while documents are processed.</CardDescription>
            </CardHeader>
            <CardContent>
              <DocumentsSection
                orgId={orgId}
                kbId={kb.id}
                canManage={canManage}
                onChanged={refresh}
              />
            </CardContent>
          </Card>
        )}
      </div>
      {orgId && canManage && (
        <>
          <KnowledgeBaseDialog
            open={editing}
            onOpenChange={setEditing}
            orgId={orgId}
            knowledgeBase={kb}
            onSaved={saved}
          />
          <DeleteKnowledgeBaseDialog
            open={deleting}
            onOpenChange={setDeleting}
            orgId={orgId}
            knowledgeBase={kb}
            onDeleted={deleted}
          />
        </>
      )}
    </>
  )
}

function Documents({ knowledgeBase: kb }: { knowledgeBase: KnowledgeBase }) {
  const count = kb.stats.document_count
  return (
    <Card className="lg:col-span-2">
      <CardHeader>
        <CardTitle>
          <h2>Documents</h2>
        </CardTitle>
        <CardDescription>
          {count.toLocaleString('en')} document{count === 1 ? '' : 's'} ·{' '}
          {formatBytes(kb.stats.total_bytes)} · {kb.stats.chunk_count.toLocaleString('en')} passages
          indexed
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <dl className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
          {VISIBLE_STATUSES.map((status) => (
            <div key={status} className="rounded-lg border p-3">
              <dt className="flex items-center gap-2 text-muted-foreground">
                <span className={cn('size-2 rounded-full', STATUS_COLORS[status])} aria-hidden />
                {STATUS_LABELS[status]}
              </dt>
              <dd className="mt-1 text-xl font-semibold tabular-nums">
                {(kb.stats.documents_by_status[status] ?? 0).toLocaleString('en')}
              </dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}

function Settings({ knowledgeBase: kb }: { knowledgeBase: KnowledgeBase }) {
  const rows: [string, string][] = [
    ['Chunk size', `${kb.chunk_size_tokens.toLocaleString('en')} tokens`],
    ['Overlap', `${kb.chunk_overlap_tokens.toLocaleString('en')} tokens`],
    ['Embedding profile', kb.embedding_profile],
    ['Created', formatDateTime(kb.created_at)],
    ['Last changed', formatDateTime(kb.updated_at)],
  ]
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Settings</h2>
        </CardTitle>
        <CardDescription>How documents are split for search</CardDescription>
      </CardHeader>
      <CardContent>
        <dl className="space-y-2 text-sm">
          {rows.map(([label, value]) => (
            <div key={label} className="flex justify-between gap-4">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="text-right font-medium break-all">{value}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}
