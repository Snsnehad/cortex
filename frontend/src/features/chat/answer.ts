/**
 * Reading answers and questions (TASK-12.09).
 *
 * Stored answers carry their citations as markers the API has already checked and normalised
 * (backend/app/rag/generation/answer.py): each is exactly `[S<n>]` and matches a citation with
 * that marker number. A marker without a citation (never expected) stays plain text rather
 * than pointing nowhere. Answers are shown as text, never as HTML or Markdown (ADR-051).
 */

import { type ApiError, type Schemas } from '@/api'
import { characters } from '@/lib/form-errors'

export type Citation = Schemas['CitationOut']
export type Message = Schemas['MessageOut']

/** The API's limit on a question (MAX_QUERY_CHARACTERS), in characters (code points). */
export const MAX_QUESTION_CHARACTERS = 2000
/** From here on the composer shows how many characters are left. */
export const COUNTER_FROM = 1800

export type Segment = { kind: 'text'; text: string } | { kind: 'cite'; citation: Citation }

const MARKER = /\[S(\d+)\]/g

/** The answer as text runs and citation chips, in order. */
export function splitAnswer(content: string, citations: Citation[]): Segment[] {
  const byMarker = new Map(citations.map((citation) => [citation.marker, citation]))
  const segments: Segment[] = []
  let text = ''
  let last = 0
  for (const match of content.matchAll(MARKER)) {
    const citation = byMarker.get(Number(match[1]))
    text += content.slice(last, match.index)
    last = match.index + match[0].length
    if (!citation) {
      text += match[0]
      continue
    }
    if (text) segments.push({ kind: 'text', text })
    text = ''
    segments.push({ kind: 'cite', citation })
  }
  text += content.slice(last)
  if (text) segments.push({ kind: 'text', text })
  return segments
}

/** "p. 3", "pp. 3–5", or null when the source has no pages (text files). */
export function pagesLabel(citation: Pick<Citation, 'page_start' | 'page_end'>): string | null {
  const { page_start: start, page_end: end } = citation
  if (start === null) return null
  return end === null || end === start ? `p. ${start}` : `pp. ${start}–${end}`
}

/** Why this question cannot be sent, or null. */
export function questionProblem(text: string): string | null {
  const length = characters(text.trim())
  if (length === 0) return 'Type a question.'
  if (length > MAX_QUESTION_CHARACTERS) {
    return `Questions can be up to ${MAX_QUESTION_CHARACTERS.toLocaleString('en')} characters; this one has ${length.toLocaleString('en')}.`
  }
  return null
}

/** A refused question in a few words, above the composer. */
export function askErrorMessage(error: ApiError): string {
  switch (error.code) {
    case 'RATE_LIMITED': {
      const wait = error.retryAfterSeconds
      if (!wait) return 'You have asked a lot of questions. Try again later.'
      if (wait < 60)
        return `You have asked a lot of questions. Try again in ${wait} second${wait === 1 ? '' : 's'}.`
      const minutes = Math.ceil(wait / 60)
      return `You have asked a lot of questions. Try again in ${minutes} minute${minutes === 1 ? '' : 's'}.`
    }
    case 'CONVERSATION_FULL':
      return 'This conversation has reached its message limit. Start a new conversation to keep asking.'
    case 'LLM_UNAVAILABLE':
      return 'The answer could not be generated right now. Try again in a moment.'
    case 'CONVERSATION_NOT_FOUND':
      return 'This conversation no longer exists.'
    case 'KNOWLEDGE_BASE_NOT_FOUND':
      return 'This knowledge base no longer exists.'
    default:
      return error.message
  }
}

/** "0.8 s", "12 s"; null when unknown. */
export function seconds(ms: number | null | undefined): string | null {
  if (ms === null || ms === undefined) return null
  const tenths = Math.round(ms / 100) / 10
  return tenths < 10 ? `${tenths.toFixed(1)} s` : `${Math.round(ms / 1000)} s`
}

/** The question an answer replied to: the user message just before it. */
export function questionBefore(messages: Message[], index: number): Message | null {
  const previous = messages[index - 1]
  return previous?.role === 'USER' ? previous : null
}

/** The API's title rule: 1–200 characters once trimmed. */
export const MAX_TITLE_CHARACTERS = 200

export function titleProblem(title: string): string | null {
  const length = characters(title.trim())
  if (length === 0) return 'Enter a title.'
  if (length > MAX_TITLE_CHARACTERS) {
    return `Titles can be up to ${MAX_TITLE_CHARACTERS} characters; this one has ${length}.`
  }
  return null
}
