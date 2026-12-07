/**
 * Deleting a knowledge base (TASK-12.07). It takes every document and conversation in it with
 * it and cannot be undone, so the name must be typed to confirm. The API answers 202: the
 * knowledge base is gone at once and its files are removed in the background.
 */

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
import { api } from '@/lib/api'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

export function DeleteKnowledgeBaseDialog({
  open,
  onOpenChange,
  orgId,
  knowledgeBase,
  onDeleted,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  knowledgeBase: KnowledgeBase
  onDeleted: () => void
}) {
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent className="sm:max-w-md">
        {open && (
          <ConfirmDelete orgId={orgId} knowledgeBase={knowledgeBase} onDeleted={onDeleted} />
        )}
      </AlertDialogContent>
    </AlertDialog>
  )
}

function ConfirmDelete({
  orgId,
  knowledgeBase,
  onDeleted,
}: {
  orgId: string
  knowledgeBase: KnowledgeBase
  onDeleted: () => void
}) {
  const [typed, setTyped] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const confirmed = typed.trim() === knowledgeBase.name
  const documents = knowledgeBase.stats.document_count

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!confirmed || deleting) return
    setDeleting(true)
    setError(null)
    try {
      await api.knowledgeBases.delete(orgId, knowledgeBase.id)
      onDeleted()
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      // Already gone (deleted elsewhere): the outcome the user wanted.
      if (caught.code === 'KNOWLEDGE_BASE_NOT_FOUND') {
        onDeleted()
        return
      }
      setError(caught.message)
      setDeleting(false)
    }
  }

  return (
    <form noValidate onSubmit={submit} className="grid gap-4">
      <AlertDialogHeader>
        <AlertDialogTitle>Delete “{knowledgeBase.name}”?</AlertDialogTitle>
        <AlertDialogDescription>
          {documents === 0
            ? 'It has no documents. '
            : `Its ${documents.toLocaleString('en')} document${documents === 1 ? '' : 's'} and every conversation about it are deleted too. `}
          This cannot be undone.
        </AlertDialogDescription>
      </AlertDialogHeader>
      <FormAlert message={error} />
      <Field
        label="Type the name to confirm"
        name="confirm"
        autoComplete="off"
        value={typed}
        onChange={(event) => setTyped(event.target.value)}
      />
      <AlertDialogFooter>
        <AlertDialogCancel disabled={deleting}>Cancel</AlertDialogCancel>
        <AlertDialogAction type="submit" variant="destructive" disabled={!confirmed || deleting}>
          {deleting ? 'Deleting…' : 'Delete knowledge base'}
        </AlertDialogAction>
      </AlertDialogFooter>
    </form>
  )
}
