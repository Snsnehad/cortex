/**
 * Knowledge bases of the current organization, newest first (TASK-12.07). Everyone sees them;
 * owners and admins create them here and are taken to the new one.
 */

import { Plus } from 'lucide-react'
import { type ReactNode, useState } from 'react'
import { Link, useNavigate } from 'react-router'

import { ApiError, type Schemas } from '@/api'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { Button } from '@/components/ui/button'
import { Card, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { timeAgo } from '@/lib/format'
import { PageTitle } from '@/routes/pages'
import { useOrgStore } from '@/stores/org'
import { errorToast, useUiStore } from '@/stores/ui'

import { documentSummary, PAGE_SIZE } from './describe'
import { KnowledgeBaseDialog, type Saved } from './knowledge-base-dialog'

type KnowledgeBase = Schemas['KnowledgeBaseOut']
type KnowledgeBasePage = Schemas['Page_KnowledgeBaseOut_']

export function KnowledgeBasesPage() {
  const { orgId, canManage } = useMembership()
  const navigate = useNavigate()
  const push = useUiStore((state) => state.push)
  const { state, retry, update } = useRequest(orgId, () =>
    api.knowledgeBases.list(orgId as string, { limit: PAGE_SIZE }),
  )
  const [creating, setCreating] = useState(false)
  const [loadingMore, setLoadingMore] = useState(false)

  async function loadMore(cursor: string) {
    const requestedFor = orgId
    setLoadingMore(true)
    try {
      const next = await api.knowledgeBases.list(requestedFor as string, {
        limit: PAGE_SIZE,
        cursor,
      })
      // Switched organization meanwhile: this page belongs to the previous one.
      if (useOrgStore.getState().currentOrgId !== requestedFor) return
      update((page) => ({
        items: [...page.items, ...next.items],
        has_more: next.has_more,
        next_cursor: next.next_cursor,
      }))
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      push(errorToast(error, 'More knowledge bases could not be loaded'))
    } finally {
      setLoadingMore(false)
    }
  }

  function created({ knowledgeBase }: Saved) {
    setCreating(false)
    push({ kind: 'success', title: `“${knowledgeBase.name}” created` })
    navigate(`/knowledge-bases/${encodeURIComponent(knowledgeBase.id)}`)
  }

  if (!orgId) {
    return (
      <>
        <PageTitle title="Knowledge bases" />
        <EmptyState
          title="You are not in an organization"
          description="Ask an owner or admin to invite you."
        />
      </>
    )
  }

  const newButton = canManage && (
    <Button onClick={() => setCreating(true)}>
      <Plus aria-hidden /> New knowledge base
    </Button>
  )
  return (
    <>
      <PageTitle
        title="Knowledge bases"
        description="Collections of documents to ask questions about."
        action={state.status === 'ready' && state.data.items.length > 0 ? newButton : null}
      />
      {state.status === 'loading' && <LoadingState label="Loading knowledge bases…" />}
      {state.status === 'failed' && (
        <ErrorState
          error={state.error}
          title="Knowledge bases could not be loaded"
          onRetry={retry}
        />
      )}
      {state.status === 'ready' && (
        <KnowledgeBaseList
          page={state.data}
          canManage={canManage}
          newButton={newButton}
          loadingMore={loadingMore}
          onLoadMore={loadMore}
        />
      )}
      <KnowledgeBaseDialog
        open={creating}
        onOpenChange={setCreating}
        orgId={orgId}
        onSaved={created}
      />
    </>
  )
}

function KnowledgeBaseList({
  page,
  canManage,
  newButton,
  loadingMore,
  onLoadMore,
}: {
  page: KnowledgeBasePage
  canManage: boolean
  newButton: ReactNode
  loadingMore: boolean
  onLoadMore: (cursor: string) => void
}) {
  if (page.items.length === 0) {
    return (
      <EmptyState
        title="No knowledge bases yet"
        description={
          canManage
            ? 'Create one, then upload documents to it.'
            : 'An owner or admin of this organization creates knowledge bases; ask them to add one.'
        }
        action={newButton}
      />
    )
  }
  return (
    <div className="space-y-4">
      <ul className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        {page.items.map((kb) => (
          <li key={kb.id}>
            <KnowledgeBaseCard knowledgeBase={kb} />
          </li>
        ))}
      </ul>
      {page.has_more && page.next_cursor && (
        <div className="flex justify-center">
          <Button
            variant="outline"
            disabled={loadingMore}
            onClick={() => onLoadMore(page.next_cursor as string)}
          >
            {loadingMore ? 'Loading…' : 'Show more'}
          </Button>
        </div>
      )}
    </div>
  )
}

function KnowledgeBaseCard({ knowledgeBase: kb }: { knowledgeBase: KnowledgeBase }) {
  return (
    <Link
      to={`/knowledge-bases/${encodeURIComponent(kb.id)}`}
      className="block h-full rounded-xl focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      <Card className="h-full transition-colors hover:bg-muted/40">
        <CardHeader>
          <CardTitle>
            <h2 className="truncate">{kb.name}</h2>
          </CardTitle>
          <CardDescription className="line-clamp-2 min-h-10">
            {kb.description || 'No description.'}
          </CardDescription>
          <p className="pt-2 text-xs text-muted-foreground">
            {documentSummary(kb)} · created {timeAgo(kb.created_at)}
          </p>
        </CardHeader>
      </Card>
    </Link>
  )
}
