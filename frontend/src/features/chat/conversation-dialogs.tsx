/** Renaming and deleting a conversation (TASK-12.09). Conversations are the user's own. */

import { type FormEvent, useState } from 'react'

import { ApiError, type Schemas } from '@/api'
import { Field, FormAlert } from '@/components/form'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { api } from '@/lib/api'

import { titleProblem } from './answer'

type Conversation = Schemas['ConversationOut']

export function RenameDialog({
  open,
  onOpenChange,
  orgId,
  conversation,
  onRenamed,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  conversation: Conversation
  onRenamed: (conversation: Conversation) => void
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        {open && (
          <RenameForm
            orgId={orgId}
            conversation={conversation}
            onRenamed={onRenamed}
            onCancel={() => onOpenChange(false)}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}

function RenameForm({
  orgId,
  conversation,
  onRenamed,
  onCancel,
}: {
  orgId: string
  conversation: Conversation
  onRenamed: (conversation: Conversation) => void
  onCancel: () => void
}) {
  const [title, setTitle] = useState(conversation.title)
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (saving) return
    const problem = titleProblem(title)
    setFieldError(problem ?? undefined)
    setError(null)
    if (problem) return
    if (title.trim() === conversation.title) {
      onCancel()
      return
    }
    setSaving(true)
    try {
      onRenamed(await api.conversations.rename(orgId, conversation.id, { title: title.trim() }))
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      setSaving(false)
      if (caught.code === 'VALIDATION_ERROR') setFieldError(caught.message)
      else setError(caught.message)
    }
  }

  return (
    <form noValidate onSubmit={submit} className="grid gap-4">
      <DialogHeader>
        <DialogTitle>Rename conversation</DialogTitle>
      </DialogHeader>
      <FormAlert message={error} />
      <Field
        label="Title"
        name="title"
        autoComplete="off"
        value={title}
        error={fieldError}
        onChange={(event) => setTitle(event.target.value)}
      />
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button type="submit" disabled={saving}>
          {saving ? 'Saving…' : 'Save'}
        </Button>
      </DialogFooter>
    </form>
  )
}

export function DeleteConversationDialog({
  open,
  onOpenChange,
  orgId,
  conversation,
  messageCount,
  onDeleted,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  conversation: Conversation
  messageCount: number
  onDeleted: () => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  async function confirm(event: FormEvent) {
    event.preventDefault()
    if (deleting) return
    setDeleting(true)
    setError(null)
    try {
      await api.conversations.delete(orgId, conversation.id)
      onDeleted()
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      if (caught.code === 'CONVERSATION_NOT_FOUND') {
        onDeleted() // already gone: what the user wanted
        return
      }
      setError(caught.message)
      setDeleting(false)
    }
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) setError(null)
        onOpenChange(next)
      }}
    >
      <AlertDialogContent className="sm:max-w-md">
        <form noValidate onSubmit={confirm} className="grid gap-4">
          <AlertDialogHeader>
            <AlertDialogTitle>Delete “{conversation.title}”?</AlertDialogTitle>
            <AlertDialogDescription>
              {messageCount === 0
                ? 'It has no messages yet. '
                : `Its ${messageCount.toLocaleString('en')} message${messageCount === 1 ? '' : 's'} and their sources are deleted. `}
              This cannot be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <FormAlert message={error} />
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>Cancel</AlertDialogCancel>
            <AlertDialogAction type="submit" variant="destructive" disabled={deleting}>
              {deleting ? 'Deleting…' : 'Delete conversation'}
            </AlertDialogAction>
          </AlertDialogFooter>
        </form>
      </AlertDialogContent>
    </AlertDialog>
  )
}
