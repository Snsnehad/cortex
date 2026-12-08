/**
 * One message of a conversation (TASK-12.09). Answers show their citations as chips in the
 * text and as a list of sources below; either opens the source panel. An answer that found
 * nothing, was withheld, failed, or cites nothing says so in its own style.
 */

import { AlertTriangle, FileText, Info, RotateCw, ShieldAlert } from 'lucide-react'
import { Fragment } from 'react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

import { type Citation, type Message, pagesLabel, seconds, splitAnswer } from './answer'

export function UserMessage({ message }: { message: Pick<Message, 'content'> }) {
  return (
    <div className="flex justify-end">
      <div className="relative max-w-[85%] rounded-2xl rounded-br-sm bg-primary px-4 py-2 text-sm whitespace-pre-wrap break-words text-primary-foreground">
        <span className="sr-only">You asked: </span>
        {message.content}
      </div>
    </div>
  )
}

export function AssistantMessage({
  message,
  onOpenSource,
  onAskAgain,
}: {
  message: Message
  onOpenSource: (citation: Citation) => void
  /** Only for a failed answer that can be asked again (the last one). */
  onAskAgain?: () => void
}) {
  const failed = message.status === 'FAILED'
  const outcome = failed ? 'FAILED' : (message.answer_status ?? 'ANSWERED')
  const citations = [...(message.citations ?? [])].sort((a, b) => a.marker - b.marker)
  const uncited = outcome === 'ANSWERED' && (message.no_valid_citations || citations.length === 0)
  const took = failed ? null : seconds(message.latency?.total_ms)

  return (
    <div className="flex justify-start">
      <article
        aria-label="Answer"
        data-outcome={outcome}
        className={cn(
          'max-w-[85%] space-y-2 rounded-2xl rounded-bl-sm border px-4 py-3 text-sm',
          outcome === 'ANSWERED' && 'bg-card',
          outcome === 'NOT_FOUND' && 'border-dashed bg-muted/40 text-muted-foreground',
          outcome === 'WITHHELD' && 'border-amber-500/40 bg-amber-500/5',
          outcome === 'FAILED' && 'border-destructive/40 bg-destructive/5',
        )}
      >
        {outcome === 'NOT_FOUND' && (
          <p className="flex items-center gap-1.5 text-xs font-medium">
            <Info className="size-3.5" aria-hidden /> Not found in the documents
          </p>
        )}
        {outcome === 'WITHHELD' && (
          <p className="flex items-center gap-1.5 text-xs font-medium text-amber-700 dark:text-amber-400">
            <ShieldAlert className="size-3.5" aria-hidden /> Answer withheld
          </p>
        )}
        {outcome === 'FAILED' && (
          <p className="flex items-center gap-1.5 text-xs font-medium text-destructive">
            <AlertTriangle className="size-3.5" aria-hidden /> No answer
          </p>
        )}
        <p className="whitespace-pre-wrap break-words">
          {splitAnswer(message.content, citations).map((segment, index) =>
            segment.kind === 'text' ? (
              <Fragment key={index}>{segment.text}</Fragment>
            ) : (
              <CitationChip key={index} citation={segment.citation} onOpen={onOpenSource} />
            ),
          )}
        </p>
        {uncited && (
          <p className="text-xs text-muted-foreground">
            This answer cites no sources. Check it against your documents.
          </p>
        )}
        {citations.length > 0 && (
          <div className="border-t pt-2">
            <h3 className="mb-1 text-xs font-medium text-muted-foreground">Sources</h3>
            <ol className="space-y-1">
              {citations.map((citation) => (
                <li key={citation.marker}>
                  <button
                    type="button"
                    onClick={() => onOpenSource(citation)}
                    className="flex w-full items-start gap-2 rounded-md px-1 py-0.5 text-left text-xs hover:bg-muted"
                  >
                    <span className="shrink-0 font-medium tabular-nums">{citation.marker}.</span>
                    <FileText className="mt-px size-3.5 shrink-0" aria-hidden />
                    <span className="min-w-0 break-words">
                      {citation.document_filename}
                      {pagesLabel(citation) && (
                        <span className="text-muted-foreground"> · {pagesLabel(citation)}</span>
                      )}
                    </span>
                  </button>
                </li>
              ))}
            </ol>
          </div>
        )}
        {(onAskAgain || took) && (
          <div className="flex items-center justify-between gap-2">
            {took ? (
              <span className="text-xs text-muted-foreground">Answered in {took}</span>
            ) : (
              <span />
            )}
            {onAskAgain && (
              <Button variant="outline" size="sm" onClick={onAskAgain}>
                <RotateCw aria-hidden /> Ask again
              </Button>
            )}
          </div>
        )}
      </article>
    </div>
  )
}

function CitationChip({
  citation,
  onOpen,
}: {
  citation: Citation
  onOpen: (citation: Citation) => void
}) {
  const pages = pagesLabel(citation)
  return (
    <button
      type="button"
      onClick={() => onOpen(citation)}
      aria-label={`Source ${citation.marker}: ${citation.document_filename}${pages ? `, ${pages}` : ''}`}
      className="mx-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-primary/10 px-1.5 align-text-top text-[11px] font-semibold text-primary tabular-nums hover:bg-primary/20 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
    >
      {citation.marker}
    </button>
  )
}

/** While the answer is being written. */
export function PendingAnswer() {
  return (
    <div className="flex justify-start">
      <div
        role="status"
        className="flex items-center gap-2 rounded-2xl rounded-bl-sm border bg-card px-4 py-3 text-sm text-muted-foreground"
      >
        <span className="flex gap-1" aria-hidden>
          <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:-0.3s]" />
          <span className="size-1.5 animate-bounce rounded-full bg-current [animation-delay:-0.15s]" />
          <span className="size-1.5 animate-bounce rounded-full bg-current" />
        </span>
        Searching your documents and writing an answer…
      </div>
    </div>
  )
}
