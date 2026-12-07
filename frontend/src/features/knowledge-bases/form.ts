/**
 * The knowledge base form (TASK-12.07): the API's rules (backend/app/schemas/knowledge_bases.py)
 * checked before sending, and what to send. On create, empty chunk settings mean "the server's
 * defaults"; on edit only the fields that changed are sent, and an emptied description is
 * cleared.
 */

import type { ApiError, Schemas } from '@/api'
import { apiFieldErrors, characters, type FieldErrors } from '@/lib/form-errors'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

export const NAME_MAX = 200
export const DESCRIPTION_MAX = 2000
export const CHUNK_SIZE_MIN = 64
export const CHUNK_SIZE_MAX = 2048
export const NAME_TAKEN_MESSAGE = 'Another knowledge base in this organization has this name.'

export const FIELDS = ['name', 'description', 'chunk_size_tokens', 'chunk_overlap_tokens'] as const
export type Field = (typeof FIELDS)[number]

export interface KnowledgeBaseValues {
  name: string
  description: string
  /** Text, as typed; empty on create means the server's default. */
  chunk_size_tokens: string
  chunk_overlap_tokens: string
}

export const EMPTY_VALUES: KnowledgeBaseValues = {
  name: '',
  description: '',
  chunk_size_tokens: '',
  chunk_overlap_tokens: '',
}

export function valuesOf(kb: KnowledgeBase): KnowledgeBaseValues {
  return {
    name: kb.name,
    description: kb.description ?? '',
    chunk_size_tokens: String(kb.chunk_size_tokens),
    chunk_overlap_tokens: String(kb.chunk_overlap_tokens),
  }
}

const WHOLE_NUMBER = /^\d+$/

/** `required`: on edit the chunk settings cannot be emptied (the API keeps a value). */
export function validate(
  values: KnowledgeBaseValues,
  { required }: { required: boolean },
): FieldErrors<Field> {
  const errors: FieldErrors<Field> = {}
  const name = values.name.trim()
  if (!name) errors.name = 'Enter a name.'
  else if (characters(name) > NAME_MAX) errors.name = `Use at most ${NAME_MAX} characters.`
  if (characters(values.description.trim()) > DESCRIPTION_MAX) {
    errors.description = `Use at most ${DESCRIPTION_MAX} characters.`
  }

  const size = values.chunk_size_tokens.trim()
  const overlap = values.chunk_overlap_tokens.trim()
  if (!size) {
    if (required) errors.chunk_size_tokens = 'Enter a chunk size.'
  } else if (!WHOLE_NUMBER.test(size)) {
    errors.chunk_size_tokens = 'Use a whole number.'
  } else if (Number(size) < CHUNK_SIZE_MIN || Number(size) > CHUNK_SIZE_MAX) {
    errors.chunk_size_tokens = `Use ${CHUNK_SIZE_MIN} to ${CHUNK_SIZE_MAX} tokens.`
  }
  if (!overlap) {
    if (required) errors.chunk_overlap_tokens = 'Enter an overlap (0 for none).'
  } else if (!WHOLE_NUMBER.test(overlap)) {
    errors.chunk_overlap_tokens = 'Use a whole number.'
  } else if (size && !errors.chunk_size_tokens && Number(overlap) >= Number(size)) {
    errors.chunk_overlap_tokens = 'Must be smaller than the chunk size.'
  } else if (Number(overlap) >= CHUNK_SIZE_MAX) {
    errors.chunk_overlap_tokens = `Must be smaller than ${CHUNK_SIZE_MAX}.`
  }
  return errors
}

export function createBody(values: KnowledgeBaseValues): Schemas['KnowledgeBaseCreate'] {
  const description = values.description.trim()
  const size = values.chunk_size_tokens.trim()
  const overlap = values.chunk_overlap_tokens.trim()
  return {
    name: values.name.trim(),
    ...(description ? { description } : {}),
    ...(size ? { chunk_size_tokens: Number(size) } : {}),
    ...(overlap ? { chunk_overlap_tokens: Number(overlap) } : {}),
  }
}

/** Only what changed; an empty object means there is nothing to save. */
export function updateBody(
  original: KnowledgeBase,
  values: KnowledgeBaseValues,
): Schemas['KnowledgeBaseUpdate'] {
  const body: Schemas['KnowledgeBaseUpdate'] = {}
  const name = values.name.trim()
  if (name !== original.name) body.name = name
  const description = values.description.trim() || null
  if (description !== (original.description ?? null)) body.description = description
  const size = Number(values.chunk_size_tokens.trim())
  if (size !== original.chunk_size_tokens) body.chunk_size_tokens = size
  const overlap = Number(values.chunk_overlap_tokens.trim())
  if (overlap !== original.chunk_overlap_tokens) body.chunk_overlap_tokens = overlap
  return body
}

export interface SaveErrors {
  fields: FieldErrors<Field>
  form: string | null
}

export function saveErrors(error: ApiError): SaveErrors {
  if (error.code === 'KNOWLEDGE_BASE_NAME_TAKEN') {
    return { fields: { name: NAME_TAKEN_MESSAGE }, form: null }
  }
  const fields = apiFieldErrors(error, FIELDS)
  if (Object.keys(fields).length > 0) return { fields, form: null }
  return { fields: {}, form: error.message }
}
