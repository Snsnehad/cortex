/**
 * One error type for every failed API call (TASK-12.02).
 *
 * The API answers every error as `{ error: { code, message, details, request_id } }`
 * (API_SPECIFICATION.md §1). Everything else a request can run into is mapped onto the same
 * shape, so the UI handles one kind of error:
 *
 * - the network failed or the request was cancelled → status 0, `NETWORK_ERROR` / `ABORTED`;
 * - a response without that envelope (a proxy's HTML 502, an empty 500) → `HTTP_<status>`
 *   with a generic message: never the raw body.
 */

export interface FieldError {
  loc: (string | number)[]
  msg: string
  type?: string
}

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: Record<string, unknown> | null
  readonly requestId: string | null
  /** Seconds to wait before retrying (429), from the `Retry-After` header. */
  readonly retryAfterSeconds: number | null

  constructor(init: {
    status: number
    code: string
    message: string
    details?: Record<string, unknown> | null
    requestId?: string | null
    retryAfterSeconds?: number | null
  }) {
    super(init.message)
    this.name = 'ApiError'
    this.status = init.status
    this.code = init.code
    this.details = init.details ?? null
    this.requestId = init.requestId ?? null
    this.retryAfterSeconds = init.retryAfterSeconds ?? null
  }

  /** Field errors of a 422 `VALIDATION_ERROR`, for showing next to form inputs. */
  get fieldErrors(): FieldError[] {
    const fields = this.details?.fields
    return Array.isArray(fields) ? (fields as FieldError[]) : []
  }

  get isNetworkError(): boolean {
    return this.status === 0
  }
}

const GENERIC_MESSAGES: Record<number, string> = {
  0: 'The server could not be reached. Check your connection and try again.',
  502: 'The service is temporarily unavailable. Please try again.',
  503: 'The service is temporarily unavailable. Please try again.',
  504: 'The service took too long to answer. Please try again.',
}

function genericMessage(status: number): string {
  return GENERIC_MESSAGES[status] ?? `The request failed (HTTP ${status}).`
}

function retryAfter(response: Response): number | null {
  const value = response.headers.get('Retry-After')
  if (value === null) return null
  const seconds = Number(value)
  return Number.isFinite(seconds) && seconds >= 0 ? seconds : null
}

interface ErrorEnvelope {
  error: { code: string; message: string; details?: unknown; request_id?: string }
}

function isEnvelope(body: unknown): body is ErrorEnvelope {
  if (typeof body !== 'object' || body === null || !('error' in body)) return false
  const error = (body as { error: unknown }).error
  return (
    typeof error === 'object' &&
    error !== null &&
    typeof (error as { code?: unknown }).code === 'string' &&
    typeof (error as { message?: unknown }).message === 'string'
  )
}

/** The ApiError for a non-2xx response (its body is read here). */
export async function errorFromResponse(response: Response): Promise<ApiError> {
  let body: unknown
  try {
    body = await response.json()
  } catch {
    body = null // not JSON: a proxy page, an empty body
  }
  const requestId = response.headers.get('X-Request-ID')
  if (isEnvelope(body)) {
    const details = body.error.details
    return new ApiError({
      status: response.status,
      code: body.error.code,
      message: body.error.message,
      details:
        typeof details === 'object' && details !== null
          ? (details as Record<string, unknown>)
          : null,
      requestId: body.error.request_id ?? requestId,
      retryAfterSeconds: retryAfter(response),
    })
  }
  return new ApiError({
    status: response.status,
    code: `HTTP_${response.status}`,
    message: genericMessage(response.status),
    requestId,
    retryAfterSeconds: retryAfter(response),
  })
}

/** The ApiError for a request that never got a response. */
export function errorFromFailure(failure: unknown): ApiError {
  const aborted = failure instanceof DOMException && failure.name === 'AbortError'
  return new ApiError({
    status: 0,
    code: aborted ? 'ABORTED' : 'NETWORK_ERROR',
    message: aborted ? 'The request was cancelled.' : genericMessage(0),
  })
}
