/**
 * Who may do what in an organization's settings (TASK-12.11), mirroring the API
 * (backend/app/services/organizations.py; API_SPECIFICATION.md §2). The API decides; these
 * rules only decide which controls are shown, so nobody is offered an action certain to fail.
 *
 * * Any member sees the organization and its members, and may leave it.
 * * Only an OWNER renames the organization.
 * * ADMIN and OWNER add members, change roles and remove members; anything that involves the
 *   OWNER role (granting it, or changing or removing an owner) needs an OWNER.
 * * An organization keeps at least one owner (LAST_OWNER), which only the API can know for sure.
 */

import type { ApiError, Schemas } from '@/api'
import { passwordProblems } from '@/features/auth/validation'
import { characters, type FieldErrors } from '@/lib/form-errors'

export type Role = Schemas['OrgRole']

export const ROLES: Role[] = ['OWNER', 'ADMIN', 'MEMBER']
export const NAME_MAX = 200

const atLeastAdmin = (role: Role | undefined) => role === 'OWNER' || role === 'ADMIN'

export function canRename(actor: Role | undefined): boolean {
  return actor === 'OWNER'
}

export function canAddMembers(actor: Role | undefined): boolean {
  return atLeastAdmin(actor)
}

/** The roles the actor may give (when adding someone, or as a new role). */
export function grantableRoles(actor: Role | undefined): Role[] {
  if (actor === 'OWNER') return ROLES
  if (actor === 'ADMIN') return ['ADMIN', 'MEMBER']
  return []
}

/** Whether the actor may change this member's role or remove them (themselves included). */
export function canManage(actor: Role | undefined, target: Role): boolean {
  return atLeastAdmin(actor) && (target !== 'OWNER' || actor === 'OWNER')
}

/** Why this organization name cannot be saved, or null. */
export function orgNameProblem(name: string): string | null {
  const length = characters(name.trim())
  if (length === 0) return 'Enter a name.'
  if (length > NAME_MAX) return `Use at most ${NAME_MAX} characters; this has ${length}.`
  return null
}

/** Why this full name cannot be saved, or null. */
export function fullNameProblem(name: string): string | null {
  const length = characters(name.trim())
  if (length === 0) return 'Enter your name.'
  if (length > NAME_MAX) return `Use at most ${NAME_MAX} characters; this has ${length}.`
  return null
}

/** A refused membership change in a few words. */
export function memberErrorMessage(error: ApiError): string {
  switch (error.code) {
    case 'LAST_OWNER':
      return 'An organization must keep at least one owner. Make someone else an owner first.'
    case 'PERMISSION_DENIED':
      return 'You no longer have permission to do this. Your role may have changed.'
    case 'USER_NOT_FOUND':
      return 'No account uses this email address. They need to create an account first.'
    case 'ALREADY_MEMBER':
      return 'This person is already a member.'
    case 'MEMBER_NOT_FOUND':
      return 'This person is no longer a member.'
    default:
      return error.message
  }
}

/** The checks before changing a password (the API's rules, ADR-021). */
export type PasswordField = 'current_password' | 'new_password' | 'confirm'

export function validatePasswordChange(
  values: Record<PasswordField, string>,
  email: string,
): FieldErrors<PasswordField> {
  const errors: FieldErrors<PasswordField> = {}
  if (!values.current_password) errors.current_password = 'Enter your current password.'
  const problems = passwordProblems(values.new_password, email)
  if (!values.new_password) errors.new_password = 'Choose a new password.'
  else if (problems.length) errors.new_password = problems.join(' ')
  else if (values.new_password === values.current_password) {
    errors.new_password = 'Choose a password different from the current one.'
  }
  if (!errors.new_password && values.confirm !== values.new_password) {
    errors.confirm = 'The passwords do not match.'
  }
  return errors
}
