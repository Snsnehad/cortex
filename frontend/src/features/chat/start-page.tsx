/**
 * Starting a conversation (TASK-12.09): choose a knowledge base and ask. The conversation is
 * created without a title (the API names it after the first question), the question is asked
 * here while the user watches, and then the conversation opens. `?kb=<id>` preselects a
 * knowledge base (the knowledge base page links here).
 */

import { type FormEvent, useEffect, useId, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { ApiError } from '@/api'
import { FormAlert } from '@/components/form'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { buttonVariants } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { useMembership } from '@/hooks/use-membership'
import { api } from '@/lib/api'

import { askErrorMessage } from './answer'
import { useChat } from './chat-context'
import { Composer } from './composer'
import { PendingAnswer, UserMessage } from './message'

/** What the conversation page starts with when the first question was not answered. */
export interface StartState {
  draft?: string
  error?: string
}

export function StartPage() {
  const { orgId, knowledgeBases, retryKnowledgeBases, conversationChanged } = useChat()
  const { canManage } = useMembership()
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const selectId = useId()
  const [choice, setChoice] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [asking, setAsking] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const controller = useRef<AbortController | null>(null)
  useEffect(() => () => controller.current?.abort(), [])

  if (knowledgeBases.status === 'loading') return <LoadingState />
  if (knowledgeBases.status === 'failed') {
    return (
      <ErrorState
        error={knowledgeBases.error}
        title="Knowledge bases could not be loaded"
        onRetry={retryKnowledgeBases}
      />
    )
  }
  const list = knowledgeBases.data
  if (list.length === 0) {
    return (
      <EmptyState
        title="Nothing to ask yet"
        description={
          canManage
            ? 'Create a knowledge base and upload documents, then ask questions about them here.'
            : 'Questions are asked about a knowledge base. Ask an owner or admin of your organization to create one.'
        }
        action={
          canManage && (
            <Link to="/knowledge-bases" className={buttonVariants({ variant: 'outline' })}>
              Go to knowledge bases
            </Link>
          )
        }
      />
    )
  }
  const known = (id: string | null) => (id && list.some((kb) => kb.id === id) ? id : null)
  const kbId = known(choice) ?? known(params.get('kb')) ?? list[0].id
  const kb = list.find((item) => item.id === kbId) ?? list[0]
  const ready = kb.stats.documents_by_status.READY ?? 0

  async function start(question: string) {
    setAsking(question)
    setDraft('')
    setError(null)
    let conversationId: string
    try {
      const conversation = await api.conversations.create(orgId, { knowledge_base_id: kb.id })
      conversationId = conversation.id
      conversationChanged(conversation)
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      setAsking(null)
      setDraft(question)
      setError(caught.message)
      return
    }
    const open = (state?: StartState) =>
      navigate(`/chat/${encodeURIComponent(conversationId)}`, { state })
    controller.current = new AbortController()
    try {
      await api.conversations.ask(
        orgId,
        conversationId,
        { content: question },
        controller.current.signal,
      )
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      if (caught.code === 'ABORTED') return // the user left
      // A failed answer is stored with its question; anything else was refused and the
      // question is handed back to be sent again.
      open(
        caught.code === 'LLM_UNAVAILABLE'
          ? undefined
          : { draft: question, error: askErrorMessage(caught) },
      )
      return
    }
    void api.conversations.get(orgId, conversationId).then(conversationChanged, () => {})
    open()
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="min-h-0 flex-1 overflow-y-auto">
        {asking === null ? (
          <div className="mx-auto max-w-lg py-8 text-center md:py-16">
            <h2 className="text-xl font-semibold tracking-tight">Ask your documents</h2>
            <p className="mt-1 text-sm text-muted-foreground">
              Answers come only from the knowledge base you choose, with the passages they rely on.
            </p>
          </div>
        ) : (
          <div className="space-y-4 py-4">
            <UserMessage message={{ content: asking }} />
            <PendingAnswer />
          </div>
        )}
      </div>
      <div className="mx-auto w-full max-w-3xl border-t pt-3">
        <Composer
          value={draft}
          onChange={setDraft}
          onSend={(question) => void start(question)}
          busy={asking !== null}
          error={error && <FormAlert message={error} />}
          before={
            <div className="space-y-1">
              <Label htmlFor={selectId}>Knowledge base</Label>
              <select
                id={selectId}
                value={kb.id}
                disabled={asking !== null}
                onChange={(event: FormEvent<HTMLSelectElement>) =>
                  setChoice(event.currentTarget.value)
                }
                className="h-9 w-full rounded-md border bg-background px-3 text-sm shadow-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50"
              >
                {list.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
              {ready === 0 && (
                <p className="text-xs text-muted-foreground">
                  “{kb.name}” has no processed documents yet, so answers will find nothing.
                </p>
              )}
            </div>
          }
        />
      </div>
    </div>
  )
}
