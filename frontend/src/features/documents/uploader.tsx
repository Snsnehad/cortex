/** Drop files here or pick them; each shows its progress or why it was refused (TASK-12.08). */

import { CheckCircle2, FileUp, Loader2, X, XCircle } from 'lucide-react'
import { type DragEvent, useId, useRef, useState } from 'react'

import type { Schemas } from '@/api'
import { Button } from '@/components/ui/button'
import { formatBytes } from '@/lib/format'
import { cn } from '@/lib/utils'

import { ACCEPT, MAX_UPLOAD_BYTES } from './upload'
import { type UploadItem, useUploadQueue } from './use-upload-queue'

export function Uploader({
  orgId,
  kbId,
  onUploaded,
}: {
  orgId: string
  kbId: string
  onUploaded: (document: Schemas['DocumentOut']) => void
}) {
  const { items, add, cancel, clearFinished, busy, finished } = useUploadQueue({
    orgId,
    kbId,
    onUploaded,
  })
  const input = useRef<HTMLInputElement>(null)
  const [dragging, setDragging] = useState(false)
  const hintId = useId()

  function drop(event: DragEvent) {
    event.preventDefault()
    setDragging(false)
    if (event.dataTransfer.files.length > 0) add(event.dataTransfer.files)
  }

  return (
    <div className="space-y-3">
      <div
        data-testid="dropzone"
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={drop}
        className={cn(
          'flex flex-col items-center gap-2 rounded-lg border border-dashed p-6 text-center transition-colors',
          dragging && 'border-primary bg-primary/5',
        )}
      >
        <FileUp className="size-6 text-muted-foreground" aria-hidden />
        <p className="text-sm">
          Drop files here, or{' '}
          <Button
            variant="link"
            className="h-auto p-0"
            aria-describedby={hintId}
            onClick={() => input.current?.click()}
          >
            choose files
          </Button>
        </p>
        <p id={hintId} className="text-xs text-muted-foreground">
          PDF, Word (.docx), text or Markdown, up to {formatBytes(MAX_UPLOAD_BYTES)} each.
        </p>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          className="sr-only"
          tabIndex={-1}
          aria-label="Files to upload"
          onChange={(event) => {
            if (event.target.files) add(event.target.files)
            event.target.value = '' // the same file can be picked again
          }}
        />
      </div>
      {items.length > 0 && (
        <div className="space-y-2">
          <ul className="space-y-2" aria-label="Uploads">
            {items.map((item) => (
              <UploadRow key={item.id} item={item} onCancel={() => cancel(item.id)} />
            ))}
          </ul>
          <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
            <span>{busy ? 'Leaving this page cancels uploads still in progress.' : ''}</span>
            {finished && (
              <Button variant="ghost" size="sm" onClick={clearFinished}>
                Clear finished
              </Button>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

function UploadRow({ item, onCancel }: { item: UploadItem; onCancel: () => void }) {
  const active = item.status === 'waiting' || item.status === 'uploading'
  const bad = item.status === 'invalid' || item.status === 'failed'
  return (
    <li className="rounded-md border p-2 text-sm">
      <div className="flex items-center gap-2">
        {item.status === 'done' && (
          <CheckCircle2 className="size-4 shrink-0 text-emerald-600" aria-hidden />
        )}
        {bad && <XCircle className="size-4 shrink-0 text-destructive" aria-hidden />}
        {active && (
          <Loader2 className="size-4 shrink-0 animate-spin text-muted-foreground" aria-hidden />
        )}
        <span className="min-w-0 flex-1 truncate font-medium">{item.name}</span>
        <span className="shrink-0 text-xs text-muted-foreground">{formatBytes(item.size)}</span>
        {active && (
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={`Cancel ${item.name}`}
            onClick={onCancel}
          >
            <X aria-hidden />
          </Button>
        )}
      </div>
      {item.status === 'uploading' && (
        <div
          role="progressbar"
          aria-label={`Uploading ${item.name}`}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={item.progress}
          className="mt-2 h-1.5 overflow-hidden rounded-full bg-muted"
        >
          <div
            className="h-full bg-primary transition-[width]"
            style={{ width: `${item.progress}%` }}
          />
        </div>
      )}
      <p
        className={cn('mt-1 text-xs', bad ? 'text-destructive' : 'text-muted-foreground')}
        aria-live="polite"
      >
        {statusText(item)}
      </p>
    </li>
  )
}

function statusText(item: UploadItem): string {
  switch (item.status) {
    case 'waiting':
      return 'Waiting to upload…'
    case 'uploading':
      return `Uploading… ${item.progress}%`
    case 'done':
      return 'Uploaded; processing starts shortly.'
    default:
      return item.error ?? ''
  }
}
