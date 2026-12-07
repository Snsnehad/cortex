/**
 * Shows the UI store's toasts (TASK-12.04): announced to screen readers, dismissed by hand or
 * after a while (errors stay longer, so they can be read).
 */

import { CheckCircle2, Info, X, XCircle } from 'lucide-react'
import { useEffect } from 'react'

import { cn } from '@/lib/utils'
import { type Toast, TOAST_MS, useUiStore } from '@/stores/ui'

const ICONS = { success: CheckCircle2, info: Info, error: XCircle } as const

function ToastItem({ toast }: { toast: Toast }) {
  const dismiss = useUiStore((state) => state.dismiss)
  useEffect(() => {
    const timer = window.setTimeout(() => dismiss(toast.id), TOAST_MS[toast.kind])
    return () => window.clearTimeout(timer)
  }, [dismiss, toast.id, toast.kind])
  const Icon = ICONS[toast.kind]
  return (
    <li
      role={toast.kind === 'error' ? 'alert' : 'status'}
      className={cn(
        'pointer-events-auto flex w-full items-start gap-3 rounded-lg border bg-background p-3 shadow-lg',
        toast.kind === 'error' && 'border-destructive/40',
      )}
    >
      <Icon
        aria-hidden
        className={cn(
          'mt-0.5 size-4 shrink-0',
          toast.kind === 'error' ? 'text-destructive' : 'text-muted-foreground',
        )}
      />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">{toast.title}</p>
        {toast.description && (
          <p className="text-sm break-words text-muted-foreground">{toast.description}</p>
        )}
      </div>
      <button
        type="button"
        onClick={() => dismiss(toast.id)}
        className="rounded p-0.5 text-muted-foreground hover:text-foreground"
        aria-label="Dismiss notification"
      >
        <X className="size-4" aria-hidden />
      </button>
    </li>
  )
}

export function Toaster() {
  const toasts = useUiStore((state) => state.toasts)
  return (
    <ol
      aria-label="Notifications"
      className="pointer-events-none fixed inset-x-4 bottom-4 z-50 flex flex-col gap-2 sm:left-auto sm:w-96"
    >
      {toasts.map((toast) => (
        <ToastItem key={toast.id} toast={toast} />
      ))}
    </ol>
  )
}
