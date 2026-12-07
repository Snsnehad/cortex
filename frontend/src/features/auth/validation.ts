/**
 * Form checks for signing in and registering (TASK-12.05).
 *
 * Registration mirrors the API's password policy (ADR-021, backend/app/core/passwords.py):
 * 12 to 128 characters after Unicode NFKC normalisation, not only whitespace, not the email
 * address or its local part, and no composition rules. The API stays the judge: whatever it
 * still refuses is shown next to the field it names (`formErrors`).
 */

import type { ApiError } from '@/api'

export const PASSWORD_MIN = 12
export const PASSWORD_MAX = 128
export const NAME_MAX = 200
export const EMAIL_TAKEN_MESSAGE = 'An account with this email already exists.'

export type FieldErrors<F extends string> = Partial<Record<F, string>>

export interface LoginValues {
  email: string
  password: string
}

export interface RegisterValues {
  full_name: string
  email: string
  password: string
  organization_name: string
}

/** Characters as the API counts them (code points after NFKC). */
export function passwordLength(password: string): number {
  return [...password.normalize('NFKC')].length
}

export function passwordProblems(password: string, email: string): string[] {
  const normalized = password.normalize('NFKC')
  const problems: string[] = []
  const length = passwordLength(password)
  if (length < PASSWORD_MIN) problems.push(`Use at least ${PASSWORD_MIN} characters.`)
  if (length > PASSWORD_MAX) problems.push(`Use at most ${PASSWORD_MAX} characters.`)
  if (normalized.length > 0 && normalized.trim() === '') {
    problems.push('The password cannot be only spaces.')
  }
  const address = email.normalize('NFKC').trim().toLocaleLowerCase()
  const lowered = normalized.toLocaleLowerCase()
  if (address && (lowered === address || lowered === address.split('@')[0])) {
    problems.push('The password must not be your email address.')
  }
  return problems
}

// Deliberately loose: the API decides what a deliverable address is.
const EMAIL_SHAPE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/

/** Sign-in checks only that both fields are filled (the API never reveals which is wrong). */
export function validateLogin(values: LoginValues): FieldErrors<keyof LoginValues> {
  const errors: FieldErrors<keyof LoginValues> = {}
  if (!values.email.trim()) errors.email = 'Enter your email address.'
  if (!values.password) errors.password = 'Enter your password.'
  return errors
}

export function validateRegister(values: RegisterValues): FieldErrors<keyof RegisterValues> {
  const errors: FieldErrors<keyof RegisterValues> = {}
  const name = values.full_name.trim()
  if (!name) errors.full_name = 'Enter your name.'
  else if (name.length > NAME_MAX) errors.full_name = `Use at most ${NAME_MAX} characters.`
  if (!values.email.trim()) errors.email = 'Enter your email address.'
  else if (!EMAIL_SHAPE.test(values.email.trim())) errors.email = 'Enter a valid email address.'
  const problems = passwordProblems(values.password, values.email)
  if (!values.password) errors.password = 'Choose a password.'
  else if (problems.length) errors.password = problems.join(' ')
  if (values.organization_name.trim().length > NAME_MAX) {
    errors.organization_name = `Use at most ${NAME_MAX} characters.`
  }
  return errors
}

export interface FormErrors<F extends string> {
  fields: FieldErrors<F>
  /** A message for the whole form (credentials, rate limits, the network). */
  form: string | null
}

/** Where a failed request's error belongs: next to a field, or above the form. */
export function formErrors<F extends string>(
  error: ApiError,
  fieldNames: readonly F[],
): FormErrors<F> {
  if (error.code === 'INVALID_CREDENTIALS') {
    return { fields: {}, form: 'The email address or password is incorrect.' }
  }
  if (error.code === 'EMAIL_TAKEN' && (fieldNames as readonly string[]).includes('email')) {
    return { fields: { email: EMAIL_TAKEN_MESSAGE } as FieldErrors<F>, form: null }
  }
  if (error.code === 'RATE_LIMITED') {
    const wait = error.retryAfterSeconds
    const when = wait ? `in ${wait} second${wait === 1 ? '' : 's'}` : 'later'
    return { fields: {}, form: `Too many attempts. Please try again ${when}.` }
  }
  const fields: FieldErrors<F> = {}
  for (const fieldError of error.fieldErrors) {
    const name = fieldError.loc[fieldError.loc.length - 1]
    if (typeof name === 'string' && (fieldNames as readonly string[]).includes(name)) {
      const key = name as F
      fields[key] = fields[key] ? `${fields[key]} ${fieldError.msg}` : fieldError.msg
    }
  }
  if (Object.keys(fields).length > 0) return { fields, form: null }
  return { fields: {}, form: error.message }
}
