/**
 * One conversation (TASK-12.09): its history, oldest first, and the composer. Asking shows
 * the question at once and a waiting answer; the reply arrives whole (no streaming, TASK-11.03
 * is a stretch). A question the server refused comes back to the composer with the reason;
 * an answer the model could not give is stored as failed and can be asked again.
 */

import { ArrowLeft, Pencil, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router'

import { ApiError } from '@/api'
import { FormAlert } from '@/components/form'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { Button, buttonVariants } from '@/components/ui/button'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { useUiStore } from '@/stores/ui'

import { askErrorMessage, type Citation, questionBefore } from './answer'
import { useChat } from './chat-context'
import { Composer } from './composer'
import { DeleteConversationDialog, RenameDialog } from './conversation-dialogs'
import { type ConversationData, loadConversation, loadMessages } from './load'
import { AssistantMessage, PendingAnswer, UserMessage } from './message'
import { SourcePanel } from './source-panel'
import type { StartState } from './start-page'

function isMissing(error: Error): boolean {
  return error instanceof ApiError && (error.status === 404 || error.status === 422)
}

const BACK = (
  <Link
    to="/chat"
    className="mb-2 inline-flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground md:hidden"
  >
    <ArrowLeft className="size-4" aria-hidden /> All conversations
  </Link>
)

export function ConversationPage() {
  const { conversationId = '' } = useParams()
  const { orgId } = useChat()
  const { state, retry, update } = useRequest(`${orgId}/${conversationId}`, () =>
    loadConversation(api, orgId, conversationId),
  )

  if (state.status === 'loading') return <LoadingState label="Loading the conversation…" />
  if (state.status === 'failed') {
    return (
      <>
        {BACK}
        {isMissing(state.error) ? (
          <EmptyState
            title="Conversation not found"
            description="It may have been deleted. Conversations are visible only to the person who started them."
            action={
              <Link to="/chat" className={buttonVariants({ variant: 'outline' })}>
                Start a conversation
              </Link>
            }
          />
        ) : (
          <ErrorState
            error={state.error}
            title="The conversation could not be loaded"
            onRetry={retry}
          />
        )}
      </>
    )
  }
  // A fresh component per conversation: its draft, errors and pending question are its own.
  return <Conversation key={conversationId} data={state.data} update={update} />
}

function Conversation({
  data,
  update,
}: {
  data: ConversationData
  update: (change: (data: ConversationData) => ConversationData) => void
}) {
  const { orgId, knowledgeBases, conversationChanged, conversationRemoved } = useChat()
  const location = useLocation()
  const navigate = useNavigate()
  const push = useUiStore((s) => s.push)
  const start = (location.state ?? {}) as StartState
  const [draft, setDraft] = useState(start.draft ?? '')
  const [error, setError] = useState<string | null>(start.error ?? null)
  const [pending, setPending] = useState<string | null>(null)
  const [full, setFull] = useState(false)
  const [source, setSource] = useState<Citation | null>(null)
  const [sourceOpen, setSourceOpen] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const end = useRef<HTMLDivElement>(null)
  const { conversation, messages } = data

  useEffect(() => () => controller.current?.abort(), [])
  // The hand-over from the start page is used once; a reload must not bring it back.
  useEffect(() => {
    if (location.state) navigate(location.pathname, { replace: true, state: null })
  }, [location.state, location.pathname, navigate])
  useEffect(() => {
    end.current?.scrollIntoView?.({ block: 'end' })
  }, [messages.length, pending])

  const kb =
    knowledgeBases.status === 'ready'
      ? knowledgeBases.data.find((item) => item.id === conversation.knowledge_base_id)
      : undefined

  function refreshConversation() {
    api.conversations.get(orgId, conversation.id).then(
      (fresh) => {
        update((current) => ({ ...current, conversation: fresh }))
        conversationChanged(fresh)
      },
      () => {},
    )
  }

  async function ask(question: string) {
    setPending(question)
    setError(null)
    setDraft('')
    controller.current = new AbortController()
    try {
      const answer = await api.conversations.ask(
        orgId,
        conversation.id,
        { content: question },
        controller.current.signal,
      )
      update((current) => ({
        ...current,
        messages: [...current.messages, answer.user_message, answer.assistant_message],
      }))
      setPending(null)
      refreshConversation() // the first question names it; every answer moves it to the top
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      if (caught.code === 'ABORTED') return // the user left
      if (caught.code === 'LLM_UNAVAILABLE') {
        // Stored as a failed answer: show it as the server keeps it.
        try {
          const history = await loadMessages(api, orgId, conversation.id)
          update((current) => ({ ...current, messages: history }))
        } catch {
          setError(askErrorMessage(caught))
        }
        setPending(null)
        refreshConversation()
        return
      }
      if (caught.code === 'CONVERSATION_FULL') setFull(true)
      setPending(null)
      setDraft(question)
      setError(askErrorMessage(caught))
    }
  }

  function openSource(citation: Citation) {
    setSource(citation)
    setSourceOpen(true)
  }

  const lastIndex = messages.length - 1
  const last = messages[lastIndex]
  const retryQuestion =
    last?.role === 'ASSISTANT' && last.status === 'FAILED' && pending === null && !full
      ? questionBefore(messages, lastIndex)
      : null

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {BACK}
      <header className="mb-3 flex flex-wrap items-start justify-between gap-2 border-b pb-3">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold tracking-tight break-words">{conversation.title}</h2>
          {kb && (
            <Link
              to={`/knowledge-bases/${encodeURIComponent(kb.id)}`}
              className="text-sm text-muted-foreground hover:text-foreground hover:underline"
            >
              {kb.name}
            </Link>
          )}
        </div>
        <div className="flex shrink-0 gap-1">
          <Button variant="ghost" size="sm" onClick={() => setRenaming(true)}>
            <Pencil aria-hidden /> Rename
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setDeleting(true)}>
            <Trash2 aria-hidden /> Delete
          </Button>
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-y-auto">
        {messages.length === 0 && pending === null ? (
          <p className="py-8 text-center text-sm text-muted-foreground">
            No messages yet. Ask the first question below.
          </p>
        ) : (
          <ol aria-label="Messages" className="mx-auto max-w-3xl space-y-4 pb-4">
            {messages.map((message, index) => (
              <li key={message.id}>
                {message.role === 'USER' ? (
                  <UserMessage message={message} />
                ) : (
                  <AssistantMessage
                    message={message}
                    onOpenSource={openSource}
                    onAskAgain={
                      index === lastIndex && retryQuestion
                        ? () => void ask(retryQuestion.content)
                        : undefined
                    }
                  />
                )}
              </li>
            ))}
            {pending !== null && (
              <li>
                <div className="space-y-4">
                  <UserMessage message={{ content: pending }} />
                  <PendingAnswer />
                </div>
              </li>
            )}
          </ol>
        )}
        <div ref={end} />
      </div>

      <div className="mx-auto w-full max-w-3xl border-t pt-3">
        <Composer
          value={draft}
          onChange={setDraft}
          onSend={(question) => void ask(question)}
          busy={pending !== null}
          disabled={full}
          placeholder={full ? 'This conversation is full.' : undefined}
          error={
            error && (
              <div className="space-y-1">
                <FormAlert message={error} />
                {full && (
                  <Link
                    to={`/chat?kb=${encodeURIComponent(conversation.knowledge_base_id)}`}
                    className={buttonVariants({ variant: 'outline', size: 'sm' })}
                  >
                    Start a new conversation
                  </Link>
                )}
              </div>
            )
          }
        />
      </div>

      <SourcePanel
        citation={source}
        open={sourceOpen}
        knowledgeBaseId={conversation.knowledge_base_id}
        onClose={() => setSourceOpen(false)}
      />
      <RenameDialog
        open={renaming}
        onOpenChange={setRenaming}
        orgId={orgId}
        conversation={conversation}
        onRenamed={(renamed) => {
          setRenaming(false)
          update((current) => ({ ...current, conversation: renamed }))
          conversationChanged(renamed)
          push({ kind: 'success', title: 'Conversation renamed' })
        }}
      />
      <DeleteConversationDialog
        open={deleting}
        onOpenChange={setDeleting}
        orgId={orgId}
        conversation={conversation}
        messageCount={messages.length}
        onDeleted={() => {
          setDeleting(false)
          conversationRemoved(conversation.id)
          push({ kind: 'success', title: `“${conversation.title}” deleted` })
          navigate('/chat', { replace: true })
        }}
      />
    </div>
  )
}
