/**
 * The members tab (TASK-12.11). Everyone sees who is in the organization. Owners and admins
 * add people who already have an account, change roles and remove members; only owners deal
 * with the OWNER role (rules.ts). Lowering your own role asks first, and the session is read
 * again so the controls follow the new role.
 */

import { type FormEvent, useId, useState } from 'react'

import { ApiError, type Schemas } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { ErrorState, LoadingState } from '@/components/states'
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
import { Label } from '@/components/ui/label'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api, session } from '@/lib/api'
import { formatDate } from '@/lib/format'
import { apiFieldErrors } from '@/lib/form-errors'
import { ROLE_LABELS } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'
import { errorToast, useUiStore } from '@/stores/ui'

import { NoOrganization } from './organization-page'
import { canAddMembers, canManage, grantableRoles, memberErrorMessage, type Role } from './rules'

type Member = Schemas['MemberOut']

export const MEMBERS_PER_PAGE = 100

interface MemberList {
  items: Member[]
  nextCursor: string | null
}

const SELECT =
  'h-9 rounded-md border bg-background px-2 text-sm shadow-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50'

/** What a lower role takes away, for the confirmation. */
function lostAbilities(from: Role, to: Role): string {
  if (from === 'OWNER' && to === 'ADMIN') return 'rename the organization or manage owners'
  return 'add members, change roles or manage knowledge bases'
}

const RANK: Record<Role, number> = { OWNER: 3, ADMIN: 2, MEMBER: 1 }

export function MembersSettingsPage() {
  const { orgId, membership } = useMembership()
  const actor = membership?.role
  const me = useAuthStore((s) => s.user)
  const push = useUiStore((s) => s.push)
  const { state, retry, update } = useRequest<MemberList>(orgId, () =>
    api.organizations
      .members(orgId as string, { limit: MEMBERS_PER_PAGE })
      .then((page) => ({ items: page.items, nextCursor: page.next_cursor ?? null })),
  )
  const [busy, setBusy] = useState<string | null>(null)
  const [selfChange, setSelfChange] = useState<{ member: Member; role: Role } | null>(null)
  const [removing, setRemoving] = useState<Member | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)

  if (!orgId) return <NoOrganization />
  if (state.status === 'loading') return <LoadingState label="Loading members…" />
  if (state.status === 'failed') {
    return <ErrorState error={state.error} title="Members could not be loaded" onRetry={retry} />
  }
  const { items, nextCursor } = state.data
  const organization = membership?.organization.name ?? 'this organization'

  function replace(member: Member) {
    update((list) => ({
      ...list,
      items: list.items.map((item) => (item.user_id === member.user_id ? member : item)),
    }))
  }

  async function changeRole(member: Member, role: Role) {
    setBusy(member.user_id)
    try {
      const changed = await api.organizations.changeRole(orgId as string, member.user_id, { role })
      replace(changed)
      push({ kind: 'success', title: `${changed.full_name} is now ${ROLE_LABELS[changed.role]}` })
      if (changed.user_id === me?.id) await session.reload().catch(() => {})
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      push({
        kind: 'error',
        title: 'The role could not be changed',
        description: memberErrorMessage(caught),
      })
      if (caught.code === 'PERMISSION_DENIED') void session.reload().catch(() => {})
    } finally {
      setBusy(null)
    }
  }

  function requestRole(member: Member, role: Role) {
    if (role === member.role) return
    const lowering = member.user_id === me?.id && RANK[role] < RANK[member.role]
    if (lowering) setSelfChange({ member, role })
    else void changeRole(member, role)
  }

  async function showMore() {
    if (!nextCursor) return
    setLoadingMore(true)
    try {
      const page = await api.organizations.members(orgId as string, {
        limit: MEMBERS_PER_PAGE,
        cursor: nextCursor,
      })
      update((list) => ({
        items: [
          ...list.items,
          ...page.items.filter(
            (item) => !list.items.some((known) => known.user_id === item.user_id),
          ),
        ],
        nextCursor: page.next_cursor ?? null,
      }))
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      push(errorToast(caught, 'More members could not be loaded'))
    } finally {
      setLoadingMore(false)
    }
  }

  return (
    <div className="space-y-6">
      {canAddMembers(actor) ? (
        <AddMember
          orgId={orgId}
          actor={actor as Role}
          onAdded={(member) => {
            update((list) => ({ ...list, items: [...list.items, member] }))
            push({
              kind: 'success',
              title: `${member.full_name} added as ${ROLE_LABELS[member.role]}`,
            })
          }}
        />
      ) : (
        <p className="text-sm text-muted-foreground">
          Only owners and admins can add members or change roles.
        </p>
      )}

      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Members</h2>
          </CardTitle>
          <CardDescription>
            {items.length.toLocaleString('en')}
            {nextCursor ? '+' : ''} member{items.length === 1 && !nextCursor ? '' : 's'}
          </CardDescription>
        </CardHeader>
        <CardContent className="overflow-x-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">Members</caption>
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                <th scope="col" className="py-2 pr-4 font-medium">
                  Name
                </th>
                <th scope="col" className="py-2 pr-4 font-medium">
                  Role
                </th>
                <th scope="col" className="hidden py-2 pr-4 font-medium sm:table-cell">
                  Joined
                </th>
                <th scope="col" className="py-2 font-medium">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((member) => {
                const self = member.user_id === me?.id
                const manageable = canManage(actor, member.role)
                return (
                  <tr key={member.user_id} className="border-b last:border-0">
                    {/* Wraps rather than truncates: on phones the name and address are what tell members apart. */}
                    <td className="py-2 pr-4 [overflow-wrap:anywhere]">
                      <div className="font-medium">
                        {member.full_name}
                        {self && <span className="font-normal text-muted-foreground"> (you)</span>}
                      </div>
                      <div className="text-xs text-muted-foreground">{member.email}</div>
                    </td>
                    <td className="py-2 pr-4">
                      {manageable ? (
                        <select
                          aria-label={`Role of ${member.full_name}`}
                          className={SELECT}
                          value={member.role}
                          disabled={busy === member.user_id}
                          onChange={(event) =>
                            requestRole(member, event.currentTarget.value as Role)
                          }
                        >
                          {grantableRoles(actor).map((role) => (
                            <option key={role} value={role}>
                              {ROLE_LABELS[role]}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <span>{ROLE_LABELS[member.role]}</span>
                      )}
                    </td>
                    <td className="hidden py-2 pr-4 whitespace-nowrap text-muted-foreground sm:table-cell">
                      {formatDate(member.joined_at)}
                    </td>
                    <td className="py-2 text-right">
                      {manageable && !self && (
                        <Button
                          variant="ghost"
                          size="sm"
                          aria-label={`Remove ${member.full_name}`}
                          onClick={() => setRemoving(member)}
                        >
                          Remove
                        </Button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
          {nextCursor && (
            <div className="mt-3 flex justify-center">
              <Button variant="outline" size="sm" disabled={loadingMore} onClick={showMore}>
                {loadingMore ? 'Loading…' : 'Show more'}
              </Button>
            </div>
          )}
        </CardContent>
      </Card>

      <AlertDialog open={selfChange !== null} onOpenChange={(open) => !open && setSelfChange(null)}>
        <AlertDialogContent className="sm:max-w-md">
          {selfChange && (
            <>
              <AlertDialogHeader>
                <AlertDialogTitle>
                  Make yourself {ROLE_LABELS[selfChange.role].toLowerCase()}?
                </AlertDialogTitle>
                <AlertDialogDescription>
                  You will no longer be able to{' '}
                  {lostAbilities(selfChange.member.role, selfChange.role)}. Only{' '}
                  {selfChange.member.role === 'OWNER' ? 'an owner' : 'an owner or admin'} can give
                  the role back.
                </AlertDialogDescription>
              </AlertDialogHeader>
              <AlertDialogFooter>
                <AlertDialogCancel>Keep my role</AlertDialogCancel>
                <AlertDialogAction
                  variant="destructive"
                  onClick={() => {
                    const { member, role } = selfChange
                    setSelfChange(null)
                    void changeRole(member, role)
                  }}
                >
                  Change my role
                </AlertDialogAction>
              </AlertDialogFooter>
            </>
          )}
        </AlertDialogContent>
      </AlertDialog>

      <RemoveDialog
        orgId={orgId}
        organization={organization}
        member={removing}
        onClose={() => setRemoving(null)}
        onRemoved={(member) => {
          setRemoving(null)
          update((list) => ({
            ...list,
            items: list.items.filter((item) => item.user_id !== member.user_id),
          }))
          push({ kind: 'success', title: `${member.full_name} removed` })
        }}
      />
    </div>
  )
}

function AddMember({
  orgId,
  actor,
  onAdded,
}: {
  orgId: string
  actor: Role
  onAdded: (member: Member) => void
}) {
  const roleId = useId()
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<Role>('MEMBER')
  const [emailError, setEmailError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (adding) return
    const address = email.trim()
    setError(null)
    if (!address) {
      setEmailError('Enter their email address.')
      return
    }
    setEmailError(undefined)
    setAdding(true)
    try {
      onAdded(await api.organizations.addMember(orgId, { email: address, role }))
      setEmail('')
      setRole('MEMBER')
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      const fields = apiFieldErrors(caught, ['email'] as const)
      if (fields.email) setEmailError(fields.email)
      else if (caught.code === 'USER_NOT_FOUND' || caught.code === 'ALREADY_MEMBER') {
        setEmailError(memberErrorMessage(caught))
      } else setError(memberErrorMessage(caught))
      if (caught.code === 'PERMISSION_DENIED') void session.reload().catch(() => {})
    } finally {
      setAdding(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Add a member</h2>
        </CardTitle>
        <CardDescription>They need a Cortex account already.</CardDescription>
      </CardHeader>
      <CardContent>
        <form noValidate onSubmit={submit} className="grid gap-4">
          <FormAlert message={error} />
          <div className="grid gap-4 sm:grid-cols-[1fr_auto]">
            <Field
              label="Email address"
              name="email"
              type="email"
              autoComplete="off"
              value={email}
              error={emailError}
              onChange={(event) => {
                setEmail(event.target.value)
                setEmailError(undefined)
              }}
            />
            <div className="space-y-1.5">
              <Label htmlFor={roleId}>Role</Label>
              <select
                id={roleId}
                className={`${SELECT} w-full`}
                value={role}
                onChange={(event) => setRole(event.currentTarget.value as Role)}
              >
                {grantableRoles(actor).map((option) => (
                  <option key={option} value={option}>
                    {ROLE_LABELS[option]}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <Button type="submit" disabled={adding}>
              {adding ? 'Adding…' : 'Add member'}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  )
}

function RemoveDialog({
  orgId,
  organization,
  member,
  onClose,
  onRemoved,
}: {
  orgId: string
  organization: string
  member: Member | null
  onClose: () => void
  onRemoved: (member: Member) => void
}) {
  const [error, setError] = useState<string | null>(null)
  const [removing, setRemoving] = useState(false)

  async function confirm(event: FormEvent) {
    event.preventDefault()
    if (!member || removing) return
    setRemoving(true)
    setError(null)
    try {
      await api.organizations.removeMember(orgId, member.user_id)
      onRemoved(member)
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      if (caught.code === 'MEMBER_NOT_FOUND') onRemoved(member)
      else {
        setError(memberErrorMessage(caught))
        if (caught.code === 'PERMISSION_DENIED') void session.reload().catch(() => {})
      }
    } finally {
      setRemoving(false)
    }
  }

  return (
    <AlertDialog
      open={member !== null}
      onOpenChange={(open) => {
        if (!open) {
          setError(null)
          onClose()
        }
      }}
    >
      <AlertDialogContent className="sm:max-w-md">
        {member && (
          <form noValidate onSubmit={confirm} className="grid gap-4">
            <AlertDialogHeader>
              <AlertDialogTitle>
                Remove {member.full_name} from “{organization}”?
              </AlertDialogTitle>
              <AlertDialogDescription>
                Their conversations in this organization are deleted. They keep their account and
                can be added again.
              </AlertDialogDescription>
            </AlertDialogHeader>
            <FormAlert message={error} />
            <AlertDialogFooter>
              <AlertDialogCancel disabled={removing}>Cancel</AlertDialogCancel>
              <AlertDialogAction type="submit" variant="destructive" disabled={removing}>
                {removing ? 'Removing…' : 'Remove member'}
              </AlertDialogAction>
            </AlertDialogFooter>
          </form>
        )}
      </AlertDialogContent>
    </AlertDialog>
  )
}
