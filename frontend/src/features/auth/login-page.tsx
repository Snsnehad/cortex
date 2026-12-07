/**
 * Sign in (TASK-12.05). On success the session changes and the PublicOnly guard sends the user
 * to where they were going (`?next=`), so this page never navigates by itself.
 */

import { type FormEvent, useState } from 'react'
import { Link, useSearchParams } from 'react-router'

import { ApiError } from '@/api'
import { Field, FormAlert } from '@/components/form'
import { Button } from '@/components/ui/button'
import { session } from '@/lib/api'

import { AuthCard } from './auth-form'
import { type FieldErrors, formErrors, type LoginValues, validateLogin } from './validation'

const FIELDS = ['email', 'password'] as const

export function LoginPage() {
  const [params] = useSearchParams()
  const [values, setValues] = useState<LoginValues>({ email: '', password: '' })
  const [errors, setErrors] = useState<FieldErrors<keyof LoginValues>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const change = (field: keyof LoginValues) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [field]: event.target.value }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    const problems = validateLogin(values)
    setErrors(problems)
    setFormError(null)
    if (Object.keys(problems).length > 0) return
    setSubmitting(true)
    try {
      await session.login({ email: values.email.trim(), password: values.password })
    } catch (error) {
      if (!(error instanceof ApiError)) throw error
      const mapped = formErrors(error, FIELDS)
      setErrors(mapped.fields)
      setFormError(mapped.form)
      setValues((current) => ({ ...current, password: '' }))
      setSubmitting(false)
    }
  }

  const next = params.get('next')
  const register = next ? `/register?next=${encodeURIComponent(next)}` : '/register'

  return (
    <AuthCard
      title="Sign in"
      description="Welcome back. Sign in to your workspace."
      footer={
        <>
          New to Cortex?{' '}
          <Link
            to={register}
            className="font-medium text-foreground underline-offset-4 hover:underline"
          >
            Create an account
          </Link>
        </>
      }
    >
      <form noValidate onSubmit={submit} className="space-y-4">
        <FormAlert message={formError} />
        <Field
          label="Email"
          type="email"
          name="email"
          autoComplete="username"
          inputMode="email"
          value={values.email}
          onChange={change('email')}
          error={errors.email}
          required
        />
        <Field
          label="Password"
          type="password"
          name="password"
          autoComplete="current-password"
          value={values.password}
          onChange={change('password')}
          error={errors.password}
          required
        />
        <Button type="submit" className="w-full" disabled={submitting}>
          {submitting ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
    </AuthCard>
  )
}
