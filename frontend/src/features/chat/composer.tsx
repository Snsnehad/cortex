/**
 * Where a question is typed (TASK-12.09). Enter sends, Shift+Enter starts a new line; the
 * question is checked against the API's limit first, and the count of characters left shows
 * near it. The text is the parent's, so a refused question stays to be edited.
 */

import { SendHorizontal } from 'lucide-react'
import { type FormEvent, type KeyboardEvent, type ReactNode, useId, useState } from 'react'

import { FormAlert } from '@/components/form'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { characters } from '@/lib/form-errors'
import { cn } from '@/lib/utils'

import { COUNTER_FROM, MAX_QUESTION_CHARACTERS, questionProblem } from './answer'

export function Composer({
  value,
  onChange,
  onSend,
  busy,
  disabled = false,
  error,
  placeholder = 'Ask a question about your documents…',
  before,
}: {
  value: string
  onChange: (value: string) => void
  /** Called with the trimmed question once it passes the checks. */
  onSend: (question: string) => void
  busy: boolean
  disabled?: boolean
  /** A refusal from the server, shown above the box. */
  error: ReactNode
  placeholder?: string
  /** Fields shown before the box (choosing a knowledge base). */
  before?: ReactNode
}) {
  const [problem, setProblem] = useState<string | null>(null)
  const counterId = useId()
  const length = characters(value)
  const left = MAX_QUESTION_CHARACTERS - length

  function send(event?: FormEvent) {
    event?.preventDefault()
    if (busy || disabled) return
    const found = questionProblem(value)
    setProblem(found)
    if (!found) onSend(value.trim())
  }

  function keyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== 'Enter' || event.shiftKey || event.nativeEvent.isComposing) return
    event.preventDefault()
    send()
  }

  return (
    <form noValidate onSubmit={send} className="space-y-2">
      {typeof error === 'string' ? <FormAlert message={error} /> : error}
      {before}
      <div className="flex items-end gap-2">
        <Textarea
          aria-label="Question"
          aria-describedby={length >= COUNTER_FROM ? counterId : undefined}
          aria-invalid={problem ? true : undefined}
          placeholder={placeholder}
          rows={2}
          value={value}
          disabled={disabled}
          onChange={(event) => {
            onChange(event.target.value)
            if (problem) setProblem(null)
          }}
          onKeyDown={keyDown}
          className="max-h-48 min-h-12 resize-none"
        />
        <Button type="submit" size="icon" aria-label="Send question" disabled={busy || disabled}>
          <SendHorizontal aria-hidden />
        </Button>
      </div>
      <div className="flex justify-between gap-2 text-xs">
        <span className={cn(problem ? 'text-destructive' : 'text-muted-foreground')}>
          {problem ?? 'Enter to send, Shift+Enter for a new line.'}
        </span>
        {length >= COUNTER_FROM && (
          <span
            id={counterId}
            className={cn('tabular-nums', left < 0 ? 'text-destructive' : 'text-muted-foreground')}
          >
            {left >= 0 ? `${count(left)} left` : `${count(-left)} too many`}
          </span>
        )}
      </div>
    </form>
  )
}

function count(n: number): string {
  return `${n.toLocaleString('en')} character${n === 1 ? '' : 's'}`
}
