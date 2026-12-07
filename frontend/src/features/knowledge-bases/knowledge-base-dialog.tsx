/**
 * Create or edit a knowledge base (TASK-12.07). Chunk settings are optional on create (the
 * server's defaults) and always present on edit, where changing them only affects documents
 * uploaded or reprocessed afterwards (the API says so in `notices`).
 */

import { type FormEvent, useState } from 'react'

import { ApiError, type Schemas } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { api } from '@/lib/api'
import type { FieldErrors } from '@/lib/form-errors'

import {
  createBody,
  DESCRIPTION_MAX,
  EMPTY_VALUES,
  type Field as FieldName,
  type KnowledgeBaseValues,
  saveErrors,
  updateBody,
  validate,
  valuesOf,
} from './form'

type KnowledgeBase = Schemas['KnowledgeBaseOut']

export interface Saved {
  knowledgeBase: KnowledgeBase
  notices: string[]
}

export function KnowledgeBaseDialog({
  open,
  onOpenChange,
  orgId,
  knowledgeBase,
  onSaved,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  orgId: string
  /** Absent: create a new one. */
  knowledgeBase?: KnowledgeBase
  onSaved: (saved: Saved) => void
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        {/* Mounted only while open, so every opening starts from the saved values. */}
        {open && (
          <KnowledgeBaseForm
            orgId={orgId}
            knowledgeBase={knowledgeBase}
            onCancel={() => onOpenChange(false)}
            onSaved={onSaved}
          />
        )}
      </DialogContent>
    </Dialog>
  )
}

function KnowledgeBaseForm({
  orgId,
  knowledgeBase,
  onCancel,
  onSaved,
}: {
  orgId: string
  knowledgeBase?: KnowledgeBase
  onCancel: () => void
  onSaved: (saved: Saved) => void
}) {
  const editing = knowledgeBase !== undefined
  const [values, setValues] = useState<KnowledgeBaseValues>(
    knowledgeBase ? valuesOf(knowledgeBase) : EMPTY_VALUES,
  )
  const [errors, setErrors] = useState<FieldErrors<FieldName>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const change = (field: FieldName) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [field]: event.target.value }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    const problems = validate(values, { required: editing })
    setErrors(problems)
    setFormError(null)
    if (Object.keys(problems).length > 0) return
    if (knowledgeBase) {
      const body = updateBody(knowledgeBase, values)
      if (Object.keys(body).length === 0) {
        onSaved({ knowledgeBase, notices: [] })
        return
      }
    }
    setSaving(true)
    try {
      if (knowledgeBase) {
        const updated = await api.knowledgeBases.update(
          orgId,
          knowledgeBase.id,
          updateBody(knowledgeBase, values),
        )
        const { notices, ...saved } = updated
        onSaved({ knowledgeBase: saved, notices })
      } else {
        const created = await api.knowledgeBases.create(orgId, createBody(values))
        onSaved({ knowledgeBase: created, notices: [] })
      }
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      const mapped = saveErrors(error)
      setErrors(mapped.fields)
      setFormError(mapped.form)
      setSaving(false)
    }
  }

  return (
    <form noValidate onSubmit={submit} className="space-y-4">
      <DialogHeader>
        <DialogTitle>{editing ? 'Edit knowledge base' : 'New knowledge base'}</DialogTitle>
        <DialogDescription>
          {editing
            ? 'Changes to chunking apply to documents uploaded or reprocessed from now on.'
            : 'A collection of documents your organization can ask questions about.'}
        </DialogDescription>
      </DialogHeader>
      <FormAlert message={formError} />
      <Field
        label="Name"
        name="name"
        value={values.name}
        onChange={change('name')}
        error={errors.name}
        autoComplete="off"
        required
      />
      <DescriptionField
        value={values.description}
        onChange={change('description')}
        error={errors.description}
      />
      <fieldset className="space-y-3">
        <legend className="text-sm font-medium">Chunking</legend>
        <p className="text-xs text-muted-foreground">
          How documents are split into passages for search.{' '}
          {editing ? '' : 'Leave empty for the defaults.'}
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="Chunk size (tokens)"
            name="chunk_size_tokens"
            inputMode="numeric"
            placeholder={editing ? undefined : 'Default'}
            value={values.chunk_size_tokens}
            onChange={change('chunk_size_tokens')}
            error={errors.chunk_size_tokens}
          />
          <Field
            label="Overlap (tokens)"
            name="chunk_overlap_tokens"
            inputMode="numeric"
            placeholder={editing ? undefined : 'Default'}
            value={values.chunk_overlap_tokens}
            onChange={change('chunk_overlap_tokens')}
            error={errors.chunk_overlap_tokens}
          />
        </div>
      </fieldset>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onCancel} disabled={saving}>
          Cancel
        </Button>
        <Button type="submit" disabled={saving}>
          {saving ? 'Saving…' : editing ? 'Save changes' : 'Create'}
        </Button>
      </DialogFooter>
    </form>
  )
}

function DescriptionField({
  value,
  onChange,
  error,
}: {
  value: string
  onChange: (event: { target: { value: string } }) => void
  error?: string
}) {
  const id = 'knowledge-base-description'
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>Description (optional)</Label>
      <Textarea
        id={id}
        name="description"
        rows={3}
        value={value}
        onChange={onChange}
        aria-invalid={error ? true : undefined}
        aria-describedby={error ? `${id}-error` : `${id}-hint`}
      />
      {error ? (
        <p id={`${id}-error`} className="text-xs text-destructive">
          {error}
        </p>
      ) : (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          Up to {DESCRIPTION_MAX} characters.
        </p>
      )}
    </div>
  )
}
