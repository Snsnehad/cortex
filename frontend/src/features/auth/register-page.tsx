/**
 * Create an account and its first workspace (TASK-12.05). The password rules mirror the API's
 * (validation.ts); a refusal the API still returns is shown next to its field. On success the
 * user is signed in and the PublicOnly guard takes them on.
 */

import { type FormEvent, useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { ApiError } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { Button } from '@/components/ui/button'
import { session } from '@/lib/api'

import { AuthCard } from './auth-form'
import {
  EMAIL_TAKEN_MESSAGE,
  type FieldErrors,
  formErrors,
  PASSWORD_MIN,
  type RegisterValues,
  validateRegister,
} from './validation'

const FIELDS = ['full_name', 'email', 'password', 'organization_name'] as const

export function RegisterPage() {
  const [params] = useSearchParams()
  const [values, setValues] = useState<RegisterValues>({
    full_name: '',
    email: '',
    password: '',
    organization_name: '',
  })
  const [errors, setErrors] = useState<FieldErrors<keyof RegisterValues>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [showPassword, setShowPassword] = useState(false)

  const change = (field: keyof RegisterValues) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [field]: event.target.value }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    const problems = validateRegister(values)
    setErrors(problems)
    setFormError(null)
    if (Object.keys(problems).length > 0) return
    setSubmitting(true)
    const organization = values.organization_name.trim()
    try {
      await session.register({
        full_name: values.full_name.trim(),
        email: values.email.trim(),
        password: values.password,
        ...(organization ? { organization_name: organization } : {}),
      })
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      const mapped = formErrors(error, FIELDS)
      setErrors(mapped.fields)
      setFormError(mapped.form)
      setSubmitting(false)
    }
  }

  const next = params.get('next')
  const login = next ? `/login?next=${encodeURIComponent(next)}` : '/login'

  return (
    <AuthCard
      title="Create an account"
      description="Your workspace is created with it; you can invite your team later."
      footer={
        <>
          Already have an account?{' '}
          <Link
            to={login}
            className="font-medium text-foreground underline-offset-4 hover:underline"
          >
            Sign in
          </Link>
        </>
      }
    >
      <form noValidate onSubmit={submit} className="space-y-4">
        <FormAlert message={formError} />
        <Field
          label="Full name"
          name="full_name"
          autoComplete="name"
          value={values.full_name}
          onChange={change('full_name')}
          error={errors.full_name}
          required
        />
        <Field
          label="Email"
          type="email"
          name="email"
          autoComplete="email"
          inputMode="email"
          value={values.email}
          onChange={change('email')}
          error={errors.email}
          required
        />
        {errors.email === EMAIL_TAKEN_MESSAGE && (
          <p className="-mt-2 text-xs">
            <Link to={login} className="underline underline-offset-4">
              Sign in with this email instead
            </Link>
          </p>
        )}
        <Field
          label="Password"
          type={showPassword ? 'text' : 'password'}
          name="password"
          autoComplete="new-password"
          value={values.password}
          onChange={change('password')}
          error={errors.password}
          hint={`At least ${PASSWORD_MIN} characters. A few unrelated words work well.`}
          required
        />
        <label className="flex items-center gap-2 text-sm text-muted-foreground">
          <input
            type="checkbox"
            checked={showPassword}
            onChange={(event) => setShowPassword(event.target.checked)}
          />
          Show password
        </label>
        <Field
          label="Workspace name (optional)"
          name="organization_name"
          autoComplete="organization"
          value={values.organization_name}
          onChange={change('organization_name')}
          error={errors.organization_name}
          hint="Defaults to “your name’s workspace”."
        />
        <Button type="submit" className="w-full" disabled={submitting}>
          {submitting ? 'Creating your account…' : 'Create account'}
        </Button>
      </form>
    </AuthCard>
  )
}
