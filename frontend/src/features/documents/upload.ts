/**
 * What may be uploaded, and how a refused upload reads (TASK-12.08).
 *
 * The API is the judge (backend/app/uploads): it detects the type from the bytes and enforces
 * the size while receiving. These checks only spare the user an upload that is certain to be
 * refused: a name the API never accepts, an empty file, or one over the default 25 MB limit
 * (STORAGE_MAX_UPLOAD_BYTES; a server configured lower still refuses with FILE_TOO_LARGE).
 */

import type { ApiError } from '@/api'
import { formatBytes } from '@/lib/format'

export const MAX_UPLOAD_BYTES = 25 * 1024 * 1024
export const ACCEPTED_EXTENSIONS = ['.pdf', '.docx', '.txt', '.md', '.markdown'] as const
/** For the file picker: extensions and their usual types. */
export const ACCEPT = [
  ...ACCEPTED_EXTENSIONS,
  'application/pdf',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
  'text/plain',
  'text/markdown',
].join(',')
/** Uploads sent at the same time; the rest wait their turn. */
export const PARALLEL_UPLOADS = 3

export function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot > 0 ? name.slice(dot).toLowerCase() : ''
}

/** Why this file cannot be uploaded, or null. */
export function fileProblem(file: { name: string; size: number }): string | null {
  if (!(ACCEPTED_EXTENSIONS as readonly string[]).includes(extensionOf(file.name))) {
    return 'Only PDF, Word (.docx), text and Markdown files can be uploaded.'
  }
  if (file.size === 0) return 'The file is empty.'
  if (file.size > MAX_UPLOAD_BYTES) {
    return `The file is ${formatBytes(file.size)}; the limit is ${formatBytes(MAX_UPLOAD_BYTES)}.`
  }
  return null
}

/** A refused upload in a few words, next to its file. */
export function uploadErrorMessage(error: ApiError): string {
  switch (error.code) {
    case 'DOCUMENT_DUPLICATE':
      return 'This file is already in the knowledge base.'
    case 'FILE_TOO_LARGE':
      return 'The file is larger than the server accepts.'
    case 'UNSUPPORTED_FILE_TYPE':
      return 'This is not a PDF, Word document, or text or Markdown file.'
    case 'FILE_EMPTY':
      return 'The file is empty.'
    case 'RATE_LIMITED': {
      const wait = error.retryAfterSeconds
      const minutes = wait ? Math.ceil(wait / 60) : null
      return minutes
        ? `Upload limit reached. Try again in ${minutes} minute${minutes === 1 ? '' : 's'}.`
        : 'Upload limit reached. Try again later.'
    }
    case 'ABORTED':
      return 'Cancelled.'
    default:
      return error.message
  }
}

/** 0–100, whole numbers; 100 only once the server has answered. */
export function percent(loaded: number, total: number): number {
  if (total <= 0) return 0
  return Math.min(99, Math.floor((loaded / total) * 100))
}
