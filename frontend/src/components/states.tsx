/**
 * The three states every data view has besides its content (TASK-12.04): loading, empty and
 * failed. Pages use these instead of improvising their own.
 */

import { AlertTriangle, Inbox, Loader2 } from 'lucide-react'
import type { ReactNode } from 'react'

import type { ApiError } from '@/api'
import { Button } from '@/components/ui/button'

export function LoadingState({ label = 'Loading…' }: { label?: string }) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex min-h-40 flex-col items-center justify-center gap-2 text-sm text-muted-foreground"
    >
      <Loader2 className="size-5 animate-spin" aria-hidden />
      <span>{label}</span>
    </div>
  )
}

export function EmptyState({
  title,
  description,
  action,
}: {
  title: string
  description?: string
  action?: ReactNode
}) {
  return (
    <div className="flex min-h-40 flex-col items-center justify-center gap-2 rounded-lg border border-dashed p-6 text-center">
      <Inbox className="size-6 text-muted-foreground" aria-hidden />
      <h2 className="font-medium">{title}</h2>
      {description && <p className="max-w-md text-sm text-muted-foreground">{description}</p>}
      {action}
    </div>
  )
}

export function ErrorState({
  error,
  title = 'This could not be loaded',
  onRetry,
}: {
  error: ApiError | Error
  title?: string
  onRetry?: () => void
}) {
  const requestId = 'requestId' in error ? error.requestId : null
  return (
    <div
      role="alert"
      className="flex min-h-40 flex-col items-center justify-center gap-2 rounded-lg border border-destructive/30 p-6 text-center"
    >
      <AlertTriangle className="size-6 text-destructive" aria-hidden />
      <h2 className="font-medium">{title}</h2>
      <p className="max-w-md text-sm text-muted-foreground">{error.message}</p>
      {requestId && <p className="text-xs text-muted-foreground">Reference: {requestId}</p>}
      {onRetry && (
        <Button variant="outline" size="sm" onClick={onRetry}>
          Try again
        </Button>
      )}
    </div>
  )
}
