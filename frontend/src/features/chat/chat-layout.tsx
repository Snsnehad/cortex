/**
 * Chat (TASK-12.09): the user's conversations beside the open one. On wide screens both show;
 * on phones the list is the /chat page and a conversation takes the whole width, with a link
 * back. The list and the knowledge bases are read once here and kept current by the pages
 * below (a new answer moves its conversation to the top; renames and deletes show at once).
 */

import { MessageSquarePlus } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { NavLink, Outlet, useMatch } from 'react-router'

import type { Schemas } from '@/api'
import { ErrorState, LoadingState } from '@/components/states'
import { Button, buttonVariants } from '@/components/ui/button'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { timeAgo } from '@/lib/format'
import { loadAllKnowledgeBases } from '@/lib/knowledge-bases'
import { cn } from '@/lib/utils'

import type { ChatContext } from './chat-context'
import { CONVERSATIONS_PER_PAGE, upsertConversation } from './load'

type Conversation = Schemas['ConversationOut']
type KnowledgeBase = Schemas['KnowledgeBaseOut']

interface ConversationList {
  items: Conversation[]
  nextCursor: string | null
}

export function ChatLayout() {
  const { orgId } = useMembership()
  const open = useMatch('/chat/:conversationId')
  const conversations = useRequest<ConversationList>(orgId, () =>
    api.conversations
      .list(orgId as string, { limit: CONVERSATIONS_PER_PAGE })
      .then((page) => ({ items: page.items, nextCursor: page.next_cursor ?? null })),
  )
  const knowledgeBases = useRequest(orgId && `${orgId}/knowledge-bases`, () =>
    loadAllKnowledgeBases(api, orgId as string).then((result) => result.items),
  )
  const { update } = conversations

  const conversationChanged = useCallback(
    (conversation: Conversation) =>
      update((list) => ({ ...list, items: upsertConversation(list.items, conversation) })),
    [update],
  )
  const conversationRemoved = useCallback(
    (id: string) =>
      update((list) => ({ ...list, items: list.items.filter((item) => item.id !== id) })),
    [update],
  )
  const kbState = knowledgeBases.state
  const kbList = kbState.status === 'ready' ? kbState.data : null
  const context = useMemo<ChatContext | null>(
    () =>
      orgId
        ? {
            orgId,
            knowledgeBases: kbState,
            retryKnowledgeBases: knowledgeBases.retry,
            conversationChanged,
            conversationRemoved,
          }
        : null,
    [orgId, kbState, knowledgeBases.retry, conversationChanged, conversationRemoved],
  )

  if (!context) return <LoadingState />

  return (
    <div className="flex flex-col gap-4 md:flex-row h-[calc(100svh-3.5rem-2rem)] min-h-96 md:h-[calc(100svh-3.5rem-3rem)]">
      <aside
        aria-label="Conversations"
        className={cn(
          'flex w-full shrink-0 flex-col md:max-h-none md:w-72 md:border-r md:pr-4',
          open ? 'hidden md:flex' : 'max-h-[40%] border-b pb-3 md:border-b-0 md:pb-0',
        )}
      >
        <div className="mb-3 flex items-center justify-between gap-2">
          <h1 className="text-lg font-semibold tracking-tight">Chat</h1>
          <NavLink to="/chat" end className={buttonVariants({ variant: 'outline', size: 'sm' })}>
            <MessageSquarePlus aria-hidden /> New
          </NavLink>
        </div>
        <History
          state={conversations.state}
          retry={conversations.retry}
          knowledgeBases={kbList}
          more={(more) =>
            update((list) => ({
              items: [
                ...list.items,
                ...more.items.filter((item) => !list.items.some((known) => known.id === item.id)),
              ],
              nextCursor: more.nextCursor,
            }))
          }
          orgId={orgId as string}
        />
      </aside>
      <section className="flex min-h-0 min-w-0 flex-1 flex-col">
        <Outlet context={context} />
      </section>
    </div>
  )
}

function History({
  state,
  retry,
  knowledgeBases,
  more,
  orgId,
}: {
  state: ReturnType<typeof useRequest<ConversationList>>['state']
  retry: () => void
  knowledgeBases: KnowledgeBase[] | null
  more: (page: ConversationList) => void
  orgId: string
}) {
  const names = useMemo(
    () => new Map((knowledgeBases ?? []).map((kb) => [kb.id, kb.name])),
    [knowledgeBases],
  )
  if (state.status === 'loading') return <LoadingState label="Loading conversations…" />
  if (state.status === 'failed') {
    return (
      <ErrorState error={state.error} title="Conversations could not be loaded" onRetry={retry} />
    )
  }
  const { items, nextCursor } = state.data
  if (items.length === 0) {
    return (
      <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
        No conversations yet. Ask a question to start one.
      </p>
    )
  }
  return (
    <nav aria-label="Conversation history" className="-mr-2 min-h-0 flex-1 overflow-y-auto pr-2">
      <ul className="space-y-1">
        {items.map((conversation) => (
          <li key={conversation.id}>
            <NavLink
              to={`/chat/${encodeURIComponent(conversation.id)}`}
              className={({ isActive }) =>
                cn(
                  'block rounded-md px-3 py-2 text-sm hover:bg-muted',
                  isActive && 'bg-muted font-medium',
                )
              }
            >
              <span className="block truncate">{conversation.title}</span>
              <span className="block truncate text-xs font-normal text-muted-foreground">
                {[names.get(conversation.knowledge_base_id), timeAgo(conversation.updated_at)]
                  .filter(Boolean)
                  .join(' · ')}
              </span>
            </NavLink>
          </li>
        ))}
      </ul>
      {nextCursor && <ShowMore orgId={orgId} cursor={nextCursor} onLoaded={more} />}
    </nav>
  )
}

function ShowMore({
  orgId,
  cursor,
  onLoaded,
}: {
  orgId: string
  cursor: string
  onLoaded: (page: ConversationList) => void
}) {
  const more = useRequestOnDemand()
  return (
    <div className="mt-2 flex flex-col items-center gap-1">
      <Button
        variant="ghost"
        size="sm"
        disabled={more.busy}
        onClick={() =>
          more.run(() =>
            api.conversations
              .list(orgId, { limit: CONVERSATIONS_PER_PAGE, cursor })
              .then((page) =>
                onLoaded({ items: page.items, nextCursor: page.next_cursor ?? null }),
              ),
          )
        }
      >
        {more.busy ? 'Loading…' : 'Show more'}
      </Button>
      {more.error && <p className="text-xs text-destructive">{more.error}</p>}
    </div>
  )
}

function useRequestOnDemand() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  return {
    busy,
    error,
    run(work: () => Promise<void>) {
      setBusy(true)
      setError(null)
      work().then(
        () => setBusy(false),
        (caught: unknown) => {
          setBusy(false)
          setError(caught instanceof Error ? caught.message : 'Could not load more.')
        },
      )
    },
  }
}
