/** Document statuses as users see them (TASK-12.06; shared since 12.07). */

/** Statuses a user can see; DELETING documents are on their way out and not counted. */
export const VISIBLE_STATUSES = ['READY', 'PROCESSING', 'PENDING', 'FAILED'] as const
export type VisibleStatus = (typeof VISIBLE_STATUSES)[number]

export const STATUS_LABELS: Record<VisibleStatus, string> = {
  READY: 'Ready',
  PROCESSING: 'Processing',
  PENDING: 'Waiting',
  FAILED: 'Failed',
}

export const STATUS_COLORS: Record<VisibleStatus, string> = {
  READY: 'bg-emerald-500',
  PROCESSING: 'bg-sky-500',
  PENDING: 'bg-amber-400',
  FAILED: 'bg-destructive',
}
