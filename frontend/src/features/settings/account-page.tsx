/**
 * The account tab (TASK-12.11): the user's name, and changing the password. The password
 * rules are the API's (ADR-021, shared with registration); changing it signs out every other
 * session but keeps this one.
 */

import { type FormEvent, useState } from 'react'

import { ApiError } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { PASSWORD_MIN } from '@/features/auth/validation'
import { api } from '@/lib/api'
import { apiFieldErrors, type FieldErrors } from '@/lib/form-errors'
import { useAuthStore } from '@/stores/auth'
import { useUiStore } from '@/stores/ui'

import { fullNameProblem, type PasswordField, validatePasswordChange } from './rules'

export function AccountSettingsPage() {
  const user = useAuthStore((s) => s.user)
  if (!user) return null
  return (
    <div className="space-y-6">
      <Profile key={`${user.id}:${user.full_name}`} name={user.full_name} email={user.email} />
      <PasswordForm email={user.email} />
    </div>
  )
}

function Profile({ name: saved, email }: { name: string; email: string }) {
  const setSession = useAuthStore((s) => s.setSession)
  const push = useUiStore((s) => s.push)
  const [name, setName] = useState(saved)
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const unchanged = name.trim() === saved

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (saving || unchanged) return
    const problem = fullNameProblem(name)
    setFieldError(problem ?? undefined)
    setError(null)
    if (problem) return
    setSaving(true)
    try {
      setSession(await api.auth.updateMe({ full_name: name.trim() }))
      push({ kind: 'success', title: 'Name saved' })
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      setSaving(false)
      const fields = apiFieldErrors(caught, ['full_name'] as const)
      if (fields.full_name) setFieldError(fields.full_name)
      else setError(caught.message)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Profile</h2>
        </CardTitle>
        <CardDescription>
          Signed in as {email}. The email address cannot be changed.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form noValidate onSubmit={submit} className="grid gap-4">
          <FormAlert message={error} />
          <Field
            label="Full name"
            name="full_name"
            autoComplete="name"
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

const EMPTY = { current_password: '', new_password: '', confirm: '' }

function PasswordForm({ email }: { email: string }) {
  const push = useUiStore((s) => s.push)
  const [values, setValues] = useState(EMPTY)
  const [errors, setErrors] = useState<FieldErrors<PasswordField>>({})
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const field = (name: PasswordField) => ({
    name,
    type: 'password',
    value: values[name],
    error: errors[name],
    onChange: (event: { target: { value: string } }) => {
      setValues((current) => ({ ...current, [name]: event.target.value }))
      setErrors((current) => ({ ...current, [name]: undefined }))
    },
  })

  async function submit(event: FormEvent) {
    event.preventDefault()
    if (saving) return
    const found = validatePasswordChange(values, email)
    setErrors(found)
    setError(null)
    if (Object.keys(found).length > 0) return
    setSaving(true)
    try {
      await api.auth.changePassword({
        current_password: values.current_password,
        new_password: values.new_password,
      })
      setValues(EMPTY)
      push({
        kind: 'success',
        title: 'Password changed',
        description: 'You were signed out everywhere else.',
      })
    } catch (caught) {
      if (!(caught instanceof ApiError)) throw caught
      const fields = apiFieldErrors(caught, ['current_password', 'new_password'] as const)
      if (Object.keys(fields).length > 0) setErrors(fields)
      else if (caught.code === 'RATE_LIMITED') {
        const wait = caught.retryAfterSeconds
        setError(
          `Too many attempts. Try again ${wait ? `in ${wait} second${wait === 1 ? '' : 's'}` : 'later'}.`,
        )
      } else setError(caught.message)
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Password</h2>
        </CardTitle>
        <CardDescription>Changing it signs you out on every other device.</CardDescription>
      </CardHeader>
      <CardContent>
        <form noValidate onSubmit={submit} className="grid gap-4">
          <FormAlert message={error} />
          <Field
            label="Current password"
            autoComplete="current-password"
            {...field('current_password')}
          />
          <Field
            label="New password"
            autoComplete="new-password"
            hint={`At least ${PASSWORD_MIN} characters, and not your email address.`}
            {...field('new_password')}
          />
          <Field
            label="Repeat the new password"
            autoComplete="new-password"
            {...field('confirm')}
          />
          <div>
            <Button type="submit" disabled={saving}>
              {saving ? 'Changing…' : 'Change password'}
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  )
}
