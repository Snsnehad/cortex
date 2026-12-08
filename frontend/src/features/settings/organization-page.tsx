/**
 * The organization tab (TASK-12.11): its details for everyone, renaming for owners, and
 * leaving for anyone (an organization keeps at least one owner).
 */

import { type FormEvent, useState } from 'react'
import { useNavigate } from 'react-router'

import { ApiError, type Schemas } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { EmptyState, ErrorState, LoadingState } from '@/components/states'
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
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api, session } from '@/lib/api'
import { formatDate } from '@/lib/format'
import { apiFieldErrors } from '@/lib/form-errors'
import { ROLE_LABELS } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'

import { canRename, memberErrorMessage, orgNameProblem } from './rules'

type Organization = Schemas['app__schemas__organizations__OrganizationOut']

export function NoOrganization() {
  return (
    <EmptyState
      title="You are not in an organization"
      description="Ask an owner or admin to add you. Your account settings are on the Account tab."
    />
  )
}

export function OrganizationSettingsPage() {
  const { orgId } = useMembership()
  const { state, retry, update } = useRequest(orgId, () => api.organizations.get(orgId as string))

  if (!orgId) return <NoOrganization />
  if (state.status === 'loading') return <LoadingState />
  if (state.status === 'failed') {
    return (
      <ErrorState
        error={state.error}
        title="The organization could not be loaded"
        onRetry={retry}
      />
    )
  }
  const organization = state.data
  return (
    <div className="space-y-6">
      <Details organization={organization} />
      {canRename(organization.role) ? (
        <RenameForm
          key={`${organization.id}:${organization.name}`}
          organization={organization}
          onRenamed={(renamed) => update(() => renamed)}
        />
      ) : null}
      <Leave organization={organization} />
    </div>
  )
}

function Details({ organization }: { organization: Organization }) {
  const rows: [string, string][] = [
    ['Name', organization.name],
    ['Address', organization.slug],
    ['Your role', ROLE_LABELS[organization.role]],
    ['Created', formatDate(organization.created_at)],
  ]
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Organization</h2>
        </CardTitle>
        {!canRename(organization.role) && (
          <CardDescription>Only owners can rename the organization.</CardDescription>
        )}
      </CardHeader>
      <CardContent>
        <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-muted-foreground">{label}</dt>
              <dd className="min-w-0 break-words">{value}</dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}

function RenameForm({
  organization,
  onRenamed,
}: {
  organization: Organization
  onRenamed: (organization: Organization) => void
}) {
  const push = useUiStore((s) => s.push)
  const [name, setName] = useState(organization.name)
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const unchanged = name.trim() === organization.name

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (saving || unchanged) return
    const problem = orgNameProblem(name)
    setFieldError(problem ?? undefined)
    setError(null)
    if (problem) return
    setSaving(true)
    try {
      const renamed = await api.organizations.rename(organization.id, { name: name.trim() })
      onRenamed(renamed)
      push({ kind: 'success', title: 'Organization renamed' })
      void session.reload().catch(() => {}) // the switcher shows the new name
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      setSaving(false)
      const fields = apiFieldErrors(caught, ['name'] as const)
      if (fields.name) setFieldError(fields.name)
      else setError(memberErrorMessage(caught))
      if (caught.code === 'PERMISSION_DENIED') void session.reload().catch(() => {})
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Rename</h2>
        </CardTitle>
        <CardDescription>The address ({organization.slug}) stays the same.</CardDescription>
      </CardHeader>
      <CardContent>
        <form noValidate onSubmit={submit} className="grid gap-4">
          <FormAlert message={error} />
          <Field
            label="Organization name"
            name="name"
            autoComplete="organization"
            value={name}
            error={fieldError}
            onChange={(event) => {
              setName(event.target.value)
              setFieldError(undefined)
            }}
          />
          <div>
            <Button type="submit" disabled={saving || unchanged}>
              {saving ? 'Saving…' : 'Save name'}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  )
}

function Leave({ organization }: { organization: Organization }) {
  const user = useAuthStore((s) => s.user)
  const memberships = useAuthStore((s) => s.memberships)
  const push = useUiStore((s) => s.push)
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const [leaving, setLeaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const only = memberships.length === 1

  async function leave(event: FormEvent) {
    event.preventDefault()
    if (!user || leaving) return
    setLeaving(true)
    setError(null)
    try {
      await api.organizations.removeMember(organization.id, user.id)
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      if (caught.code !== 'MEMBER_NOT_FOUND') {
        setLeaving(false)
        setError(memberErrorMessage(caught))
        return
      }
      // Already removed: the outcome the user wanted.
    }
    setOpen(false)
    push({ kind: 'success', title: `You left “${organization.name}”` })
    await session.reload().catch(() => {})
    navigate('/', { replace: true })
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Leave the organization</h2>
        </CardTitle>
        <CardDescription>
          You lose access to its knowledge bases, and your conversations in it are deleted.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <Button variant="destructive" onClick={() => setOpen(true)}>
          Leave “{organization.name}”
        </Button>
      </CardContent>
      <AlertDialog
        open={open}
        onOpenChange={(next) => {
          if (!next) setError(null)
          setOpen(next)
        }}
      >
        <AlertDialogContent className="sm:max-w-md">
          <form noValidate onSubmit={leave} className="grid gap-4">
            <AlertDialogHeader>
              <AlertDialogTitle>Leave “{organization.name}”?</AlertDialogTitle>
              <AlertDialogDescription>
                Your conversations in it are deleted, and only an owner or admin can add you back.
                {only &&
                  ' It is your only organization: you will have none until someone adds you.'}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <FormAlert message={error} />
            <AlertDialogFooter>
              <AlertDialogCancel disabled={leaving}>Stay</AlertDialogCancel>
              <AlertDialogAction type="submit" variant="destructive" disabled={leaving}>
                {leaving ? 'Leaving…' : 'Leave organization'}
              </AlertDialogAction>
            </AlertDialogFooter>
          </form>
        </AlertDialogContent>
      </AlertDialog>
    </Card>
  )
}
