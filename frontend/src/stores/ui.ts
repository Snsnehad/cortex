/**
 * Notifications shown to the user (TASK-12.03); the toast component arrives with the app
 * shell (TASK-12.04). At most MAX_TOASTS are kept: the oldest goes first.
 */

import { create } from 'zustand'

import type { ApiError } from '@/api'

export type ToastKind = 'success' | 'error' | 'info'

export interface Toast {
  id: number
  kind: ToastKind
  title: string
  description?: string
}

export const MAX_TOASTS = 4
/** How long each kind stays on screen: errors longest, so they can be read. */
export const TOAST_MS = { success: 5000, info: 6000, error: 10000 } as const

interface UiState {
  toasts: Toast[]
  push: (toast: Omit<Toast, 'id'>) => number
  dismiss: (id: number) => void
  clear: () => void
}

let nextId = 1

export const useUiStore = create<UiState>()((set) => ({
  toasts: [],
  push: (toast) => {
    const id = nextId++
    set((state) => ({ toasts: [...state.toasts, { ...toast, id }].slice(-MAX_TOASTS) }))
    return id
  },
  dismiss: (id) => set((state) => ({ toasts: state.toasts.filter((t) => t.id !== id) })),
  clear: () => set({ toasts: [] }),
}))

/** An error toast for a failed request: the API's own message, and the request id for support. */
export function errorToast(error: ApiError, title = 'Something went wrong'): Omit<Toast, 'id'> {
  const reference = error.requestId ? ` (reference ${error.requestId})` : ''
  return { kind: 'error', title, description: `${error.message}${reference}` }
}
