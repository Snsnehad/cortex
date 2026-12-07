import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'

import {
  EMAIL_TAKEN_MESSAGE,
  formErrors,
  passwordLength,
  passwordProblems,
  validateLogin,
  validateRegister,
} from './validation'

const login = vi.fn()
const register = vi.fn()
vi.mock('@/lib/api', () => ({
  // The dashboard at / loads these; an empty organization is enough here.
  api: {
    knowledgeBases: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
    conversations: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
  },
  session: {
    login: (...args: unknown[]) => login(...args),
    register: (...args: unknown[]) => register(...args),
    logout: vi.fn(),
    restore: vi.fn(),
  },
}))

const ME: Schemas['MeResponse'] = {
  user: {
    id: 'u1',
    email: 'ada@example.com',
    full_name: 'Ada',
    is_active: true,
    created_at: '2026-12-01T00:00:00Z',
    last_login_at: null,
  },
  memberships: [{ organization: { id: 'o1', name: 'Acme', slug: 'acme' }, role: 'OWNER' }],
}

/** What the real session does on success: the guard then moves the user on. */
function signedIn() {
  useAuthStore.getState().setToken('tok')
  useAuthStore.getState().setSession(ME)
  useOrgStore.setState({ currentOrgId: 'o1' })
}

function apiError(
  status: number,
  code: string,
  extra: Partial<ConstructorParameters<typeof ApiError>[0]> = {},
) {
  return new ApiError({ status, code, message: `${code} message`, ...extra })
}

function renderAt(path: string) {
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  render(
    <TooltipProvider>
      <RouterProvider router={router} />
    </TooltipProvider>,
  )
  return router
}

beforeEach(() => {
  useAuthStore.setState({ ...useAuthStore.getInitialState(), status: 'signed-out' }, true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  login.mockReset()
  register.mockReset()
})

// --- rules ------------------------------------------------------------------------------

describe('password rules (mirroring ADR-021)', () => {
  it('count characters as the API does, after NFKC', () => {
    expect(passwordLength('ﬁ')).toBe(2) // the "fi" ligature becomes two letters
    expect(passwordLength('😀😀')).toBe(2) // code points, not UTF-16 units
  })

  it.each([
    ['x'.repeat(11), 'ada@example.com', 'Use at least 12 characters.'],
    ['x'.repeat(129), 'ada@example.com', 'Use at most 128 characters.'],
    [' '.repeat(12), 'ada@example.com', 'The password cannot be only spaces.'],
    [
      'ADA.LOVELACE@example.com',
      'ada.lovelace@example.com',
      'The password must not be your email address.',
    ],
    ['ada.lovelace!', 'ada.lovelace!@example.com', 'The password must not be your email address.'],
  ])('refuse %j for %s', (password, email, problem) => {
    expect(passwordProblems(password, email)).toContain(problem)
  })

  it.each(['x'.repeat(12), 'x'.repeat(128), 'correct horse battery staple'])(
    'accept %j (no composition rules)',
    (password) => {
      expect(passwordProblems(password, 'ada@example.com')).toEqual([])
    },
  )
})

describe('form checks', () => {
  it('sign-in only requires both fields', () => {
    expect(validateLogin({ email: ' ', password: '' })).toEqual({
      email: 'Enter your email address.',
      password: 'Enter your password.',
    })
    expect(validateLogin({ email: 'not an email', password: 'x' })).toEqual({})
  })

  it('registration checks every field', () => {
    expect(
      validateRegister({
        full_name: ' ',
        email: 'nope',
        password: 'short',
        organization_name: 'x'.repeat(201),
      }),
    ).toEqual({
      full_name: 'Enter your name.',
      email: 'Enter a valid email address.',
      password: 'Use at least 12 characters.',
      organization_name: 'Use at most 200 characters.',
    })
    expect(
      validateRegister({
        full_name: 'Ada',
        email: 'ada@example.com',
        password: 'twelve chars!',
        organization_name: '',
      }),
    ).toEqual({})
  })
})

describe('server errors', () => {
  const FIELDS = ['email', 'password'] as const

  it('wrong credentials are a form message, never a field', () => {
    expect(formErrors(apiError(401, 'INVALID_CREDENTIALS'), FIELDS)).toEqual({
      fields: {},
      form: 'The email address or password is incorrect.',
    })
  })

  it('a taken email belongs to the email field', () => {
    expect(formErrors(apiError(409, 'EMAIL_TAKEN'), FIELDS).fields).toEqual({
      email: EMAIL_TAKEN_MESSAGE,
    })
  })

  it.each([
    [17, 'Too many attempts. Please try again in 17 seconds.'],
    [1, 'Too many attempts. Please try again in 1 second.'],
    [null, 'Too many attempts. Please try again later.'],
  ])('rate limits say how long to wait (%s)', (seconds, message) => {
    expect(
      formErrors(apiError(429, 'RATE_LIMITED', { retryAfterSeconds: seconds }), FIELDS).form,
    ).toBe(message)
  })

  it('policy errors land on their field, several messages joined', () => {
    const error = apiError(422, 'PASSWORD_POLICY', {
      details: {
        fields: [
          { loc: ['body', 'password'], msg: 'Too short.' },
          { loc: ['body', 'password'], msg: 'Matches your email.' },
        ],
      },
    })
    expect(formErrors(error, FIELDS)).toEqual({
      fields: { password: 'Too short. Matches your email.' },
      form: null,
    })
  })

  it('anything else is shown above the form', () => {
    const unknownField = apiError(422, 'VALIDATION_ERROR', {
      details: { fields: [{ loc: ['body', 'surprise'], msg: 'Unexpected.' }] },
    })
    expect(formErrors(unknownField, FIELDS)).toEqual({
      fields: {},
      form: 'VALIDATION_ERROR message',
    })
    expect(formErrors(apiError(0, 'NETWORK_ERROR'), FIELDS).form).toBe('NETWORK_ERROR message')
  })
})

// --- sign-in page -----------------------------------------------------------------------

describe('sign-in page', () => {
  it('labels its fields for password managers and screen readers', async () => {
    renderAt('/login')
    const email = await screen.findByLabelText('Email')
    expect(email).toHaveAttribute('autocomplete', 'username')
    expect(screen.getByLabelText('Password')).toHaveAttribute('autocomplete', 'current-password')
  })

  it('an empty form never reaches the API, and errors are announced on the fields', async () => {
    renderAt('/login')
    await userEvent.click(await screen.findByRole('button', { name: 'Sign in' }))

    expect(login).not.toHaveBeenCalled()
    const email = screen.getByLabelText('Email')
    expect(email).toHaveAttribute('aria-invalid', 'true')
    expect(email).toHaveAccessibleDescription('Enter your email address.')
  })

  it('signs in and continues to where the user was going', async () => {
    login.mockImplementation(async () => signedIn())
    const router = renderAt('/login?next=%2Fchat')

    await userEvent.type(await screen.findByLabelText('Email'), '  ada@example.com ')
    await userEvent.type(screen.getByLabelText('Password'), 'correct horse battery')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(login).toHaveBeenCalledWith({
      email: 'ada@example.com',
      password: 'correct horse battery',
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/chat'))
  })

  it('wrong credentials: one message, the password cleared, the form usable again', async () => {
    login.mockRejectedValue(apiError(401, 'INVALID_CREDENTIALS'))
    renderAt('/login')

    await userEvent.type(await screen.findByLabelText('Email'), 'ada@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'The email address or password is incorrect.',
    )
    expect(screen.getByLabelText('Password')).toHaveValue('')
    expect(screen.getByLabelText('Email')).toHaveValue('ada@example.com')
    expect(screen.getByRole('button', { name: 'Sign in' })).toBeEnabled()
  })

  it('is disabled while signing in', async () => {
    let finish: () => void = () => {}
    login.mockImplementation(() => new Promise<void>((resolve) => (finish = resolve)))
    renderAt('/login')

    await userEvent.type(await screen.findByLabelText('Email'), 'ada@example.com')
    await userEvent.type(screen.getByLabelText('Password'), 'any password')
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    expect(screen.getByRole('button', { name: 'Signing in…' })).toBeDisabled()
    finish()
  })

  it('keeps the destination when switching to registration', async () => {
    renderAt('/login?next=%2Fsettings')
    expect(await screen.findByRole('link', { name: 'Create an account' })).toHaveAttribute(
      'href',
      '/register?next=%2Fsettings',
    )
  })
})

// --- registration page ------------------------------------------------------------------

interface Registration {
  name: string
  email: string
  password: string
  org?: string
}

async function fillRegistration(values: Partial<Registration> = {}) {
  const v: Registration = {
    name: 'Ada Lovelace',
    email: 'ada@example.com',
    password: 'analytical engine',
    ...values,
  }
  await userEvent.type(await screen.findByLabelText('Full name'), v.name)
  await userEvent.type(screen.getByLabelText('Email'), v.email)
  await userEvent.type(screen.getByLabelText('Password'), v.password)
  if (v.org) await userEvent.type(screen.getByLabelText('Workspace name (optional)'), v.org)
}

describe('registration page', () => {
  it('checks the password before sending', async () => {
    renderAt('/register')
    await fillRegistration({ password: 'ada@example.com' })
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(register).not.toHaveBeenCalled()
    expect(screen.getByLabelText('Password')).toHaveAccessibleDescription(
      'The password must not be your email address.',
    )
  })

  it('creates the account (without a workspace name, the API names it) and signs in', async () => {
    register.mockImplementation(async () => signedIn())
    const router = renderAt('/register')

    await fillRegistration()
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(register).toHaveBeenCalledWith({
      full_name: 'Ada Lovelace',
      email: 'ada@example.com',
      password: 'analytical engine',
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/'))
  })

  it('sends a workspace name when one is given', async () => {
    register.mockImplementation(async () => signedIn())
    renderAt('/register')
    await fillRegistration({ org: '  Engine Room ' })
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))
    expect(register).toHaveBeenCalledWith(
      expect.objectContaining({ organization_name: 'Engine Room' }),
    )
  })

  it('shows a taken email under the field, with a way to sign in instead', async () => {
    register.mockRejectedValue(apiError(409, 'EMAIL_TAKEN'))
    renderAt('/register?next=%2Fchat')
    await fillRegistration()
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(await screen.findByText(EMAIL_TAKEN_MESSAGE)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Sign in with this email instead' })).toHaveAttribute(
      'href',
      '/login?next=%2Fchat',
    )
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it("shows the API's own policy refusal under the password", async () => {
    register.mockRejectedValue(
      apiError(422, 'PASSWORD_POLICY', {
        details: {
          fields: [{ loc: ['body', 'password'], msg: 'Password must not be your email address.' }],
        },
      }),
    )
    renderAt('/register')
    await fillRegistration()
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }))

    expect(await screen.findByText('Password must not be your email address.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Create account' })).toBeEnabled()
  })

  it('can show the password while typing', async () => {
    renderAt('/register')
    const password = await screen.findByLabelText('Password')
    expect(password).toHaveAttribute('type', 'password')
    expect(password).toHaveAttribute('autocomplete', 'new-password')
    await userEvent.click(screen.getByLabelText('Show password'))
    expect(password).toHaveAttribute('type', 'text')
  })
})
