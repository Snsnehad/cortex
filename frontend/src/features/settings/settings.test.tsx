import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { type Api, ApiError, type Schemas } from '@/api'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routes } from '@/routes/routes'
import { useAuthStore } from '@/stores/auth'
import { useOrgStore } from '@/stores/org'
import { createSession } from '@/stores/session'
import { useUiStore } from '@/stores/ui'

import {
  canAddMembers,
  canManage,
  canRename,
  fullNameProblem,
  grantableRoles,
  memberErrorMessage,
  orgNameProblem,
  type Role,
  validatePasswordChange,
} from './rules'

const getOrg = vi.fn()
const renameOrg = vi.fn()
const listMembers = vi.fn()
const addMember = vi.fn()
const changeRole = vi.fn()
const removeMember = vi.fn()
const updateMe = vi.fn()
const changePassword = vi.fn()
const reload = vi.fn()
vi.mock('@/lib/api', () => ({
  api: {
    organizations: {
      get: (...args: unknown[]) => getOrg(...args),
      rename: (...args: unknown[]) => renameOrg(...args),
      members: (...args: unknown[]) => listMembers(...args),
      addMember: (...args: unknown[]) => addMember(...args),
      changeRole: (...args: unknown[]) => changeRole(...args),
      removeMember: (...args: unknown[]) => removeMember(...args),
    },
    auth: {
      updateMe: (...args: unknown[]) => updateMe(...args),
      changePassword: (...args: unknown[]) => changePassword(...args),
    },
    // The dashboard, after leaving an organization.
    knowledgeBases: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
    conversations: {
      list: () => Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    },
  },
  session: { logout: vi.fn(), restore: vi.fn(), reload: (...args: unknown[]) => reload(...args) },
}))

type Member = Schemas['MemberOut']
const USER: Schemas['UserOut'] = {
  id: 'u1',
  email: 'ada@example.com',
  full_name: 'Ada Lovelace',
  is_active: true,
  created_at: '2026-12-01T00:00:00Z',
  last_login_at: null,
}

function org(role: Role, name = 'Acme') {
  return { id: 'org-1', name, slug: 'acme', created_at: '2026-12-01T10:00:00Z', role }
}

function member(id: string, name: string, role: Role): Member {
  return {
    user_id: id,
    email: `${name.toLowerCase().split(' ')[0]}@example.com`,
    full_name: name,
    role,
    joined_at: '2026-12-02T10:00:00Z',
  }
}

const MEMBERS = (myRole: Role) => [
  member('u1', 'Ada Lovelace', myRole),
  member('u2', 'Bo Owner', 'OWNER'),
  member('u3', 'Cy Admin', 'ADMIN'),
  member('u4', 'Di Member', 'MEMBER'),
]

const page = <T,>(items: T[], next: string | null = null) => ({
  items,
  has_more: next !== null,
  next_cursor: next,
})

function apiError(code: string, status = 400, extra: Record<string, unknown> = {}) {
  return new ApiError({ status, code, message: `${code} message`, ...extra })
}

function fieldError(field: string, msg: string) {
  return apiError('VALIDATION_ERROR', 422, {
    details: { fields: [{ loc: ['body', field], msg, type: 'value_error' }] },
  })
}

function signIn(role: Role, memberships = 1) {
  const others = Array.from({ length: memberships - 1 }, (_, i) => ({
    organization: { id: `org-${i + 2}`, name: `Other ${i + 2}`, slug: `other-${i + 2}` },
    role: 'MEMBER' as Role,
  }))
  useAuthStore.setState({
    status: 'signed-in',
    accessToken: 'tok',
    user: USER,
    memberships: [{ organization: { id: 'org-1', name: 'Acme', slug: 'acme' }, role }, ...others],
  })
  useOrgStore.setState({ currentOrgId: 'org-1' })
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

const toasts = () => useUiStore.getState().toasts.map((t) => [t.kind, t.title, t.description])
const rowOf = (name: string) =>
  within(screen.getByRole('table', { name: 'Members' }))
    .getByText(name, { exact: false })
    .closest('tr') as HTMLElement

beforeEach(() => {
  for (const mock of [
    getOrg,
    renameOrg,
    listMembers,
    addMember,
    changeRole,
    removeMember,
    updateMe,
    changePassword,
    reload,
  ]) {
    mock.mockReset()
  }
  reload.mockResolvedValue(undefined)
  useAuthStore.setState(useAuthStore.getInitialState(), true)
  useOrgStore.setState(useOrgStore.getInitialState(), true)
  useUiStore.setState(useUiStore.getInitialState(), true)
})

describe('who may do what', () => {
  const roles: (Role | undefined)[] = ['OWNER', 'ADMIN', 'MEMBER', undefined]

  it.each(roles.map((role) => [role, role === 'OWNER']))('%s renames: %s', (role, expected) => {
    expect(canRename(role)).toBe(expected)
  })

  it.each(roles.map((role) => [role, role === 'OWNER' || role === 'ADMIN']))(
    '%s adds members: %s',
    (role, expected) => {
      expect(canAddMembers(role)).toBe(expected)
    },
  )

  it.each([
    ['OWNER', ['OWNER', 'ADMIN', 'MEMBER']],
    ['ADMIN', ['ADMIN', 'MEMBER']],
    ['MEMBER', []],
    [undefined, []],
  ] as const)('%s grants %o', (role, expected) => {
    expect(grantableRoles(role)).toEqual(expected)
  })

  it.each([
    ['OWNER', 'OWNER', true],
    ['OWNER', 'ADMIN', true],
    ['OWNER', 'MEMBER', true],
    ['ADMIN', 'OWNER', false],
    ['ADMIN', 'ADMIN', true],
    ['ADMIN', 'MEMBER', true],
    ['MEMBER', 'OWNER', false],
    ['MEMBER', 'ADMIN', false],
    ['MEMBER', 'MEMBER', false],
    [undefined, 'MEMBER', false],
  ] as const)('%s manages %s: %s', (actor, target, expected) => {
    expect(canManage(actor, target)).toBe(expected)
  })

  it.each([
    ['', 'Enter a name.'],
    ['   ', 'Enter a name.'],
    ['Acme', null],
    ['😀'.repeat(200), null],
    [' ' + 'a'.repeat(200) + ' ', null],
    ['a'.repeat(201), 'Use at most 200 characters; this has 201.'],
  ])('organization name %#', (name, expected) => {
    expect(orgNameProblem(name)).toBe(expected)
  })

  it.each([
    ['', 'Enter your name.'],
    ['Ada', null],
    ['a'.repeat(201), 'Use at most 200 characters; this has 201.'],
  ])('full name %#', (name, expected) => {
    expect(fullNameProblem(name)).toBe(expected)
  })

  it.each([
    ['LAST_OWNER', 'at least one owner'],
    ['PERMISSION_DENIED', 'no longer have permission'],
    ['USER_NOT_FOUND', 'need to create an account first'],
    ['ALREADY_MEMBER', 'already a member'],
    ['MEMBER_NOT_FOUND', 'no longer a member'],
    ['OTHER', 'OTHER message'],
  ])('%s', (code, expected) => {
    expect(memberErrorMessage(apiError(code))).toContain(expected)
  })

  const strong = 'correct horse battery'
  it.each([
    [
      { current_password: '', new_password: '', confirm: '' },
      {
        current_password: 'Enter your current password.',
        new_password: 'Choose a new password.',
      },
    ],
    [
      // A mismatch is not reported while the new password itself is refused.
      { current_password: 'old', new_password: 'short', confirm: 'other' },
      {
        new_password: 'Use at least 12 characters.',
      },
    ],
    [
      { current_password: 'old', new_password: 'ada@example.com', confirm: 'ada@example.com' },
      {
        new_password: 'The password must not be your email address.',
      },
    ],
    [
      { current_password: strong, new_password: strong, confirm: strong },
      {
        new_password: 'Choose a password different from the current one.',
      },
    ],
    [
      { current_password: 'old', new_password: strong, confirm: strong + '!' },
      {
        confirm: 'The passwords do not match.',
      },
    ],
    [{ current_password: 'old', new_password: strong, confirm: strong }, {}],
  ])('password change %#', (values, expected) => {
    expect(validatePasswordChange(values, 'ada@example.com')).toEqual(expected)
  })
})

describe('reading the session again', () => {
  const me = (ids: string[]) => ({
    user: USER,
    memberships: ids.map((id) => ({
      organization: { id, name: id, slug: id },
      role: 'MEMBER' as Role,
    })),
  })

  it('keeps the current organization while the user is still in it', async () => {
    signIn('OWNER')
    useOrgStore.setState({ currentOrgId: 'org-2' })
    const fake = { auth: { me: vi.fn().mockResolvedValue(me(['org-1', 'org-2'])) } }
    await createSession(fake as unknown as Api).reload()
    expect(useOrgStore.getState().currentOrgId).toBe('org-2')
    expect(useAuthStore.getState().memberships).toHaveLength(2)
  })

  it('chooses another organization after leaving the current one, or none', async () => {
    signIn('OWNER')
    const fake = { auth: { me: vi.fn().mockResolvedValue(me(['org-3'])) } }
    await createSession(fake as unknown as Api).reload()
    expect(useOrgStore.getState().currentOrgId).toBe('org-3')
    fake.auth.me.mockResolvedValue(me([]))
    await createSession(fake as unknown as Api).reload()
    expect(useOrgStore.getState().currentOrgId).toBeNull()
  })
})

describe('the settings pages', () => {
  it('open on the organization tab, with a tab for each part', async () => {
    signIn('MEMBER')
    getOrg.mockResolvedValue(org('MEMBER'))
    const router = renderAt('/settings')
    await screen.findByRole('heading', { level: 2, name: 'Organization' })
    expect(router.state.location.pathname).toBe('/settings/organization')
    const tabs = within(screen.getByRole('navigation', { name: 'Settings' })).getAllByRole('link')
    expect(tabs.map((tab) => [tab.textContent, tab.getAttribute('href')])).toEqual([
      ['Organization', '/settings/organization'],
      ['Members', '/settings/members'],
      ['Account', '/settings/account'],
    ])
    expect(tabs[0]).toHaveAttribute('aria-current', 'page')
  })

  it('say so when the user is in no organization, but the account still works', async () => {
    useAuthStore.setState({ status: 'signed-in', accessToken: 't', user: USER, memberships: [] })
    renderAt('/settings/organization')
    expect(await screen.findByText('You are not in an organization')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'Members' }))
    expect(await screen.findByText('You are not in an organization')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: 'Account' }))
    expect(await screen.findByRole('textbox', { name: 'Full name' })).toHaveValue('Ada Lovelace')
    expect(getOrg).not.toHaveBeenCalled()
    expect(listMembers).not.toHaveBeenCalled()
  })

  it('have their own page for an unknown tab', async () => {
    signIn('MEMBER')
    renderAt('/settings/billing')
    expect(await screen.findByText('This address does not exist')).toBeInTheDocument()
  })
})

describe('the organization tab', () => {
  it('shows the details to everyone and renaming only to owners', async () => {
    signIn('ADMIN')
    getOrg.mockResolvedValue(org('ADMIN'))
    renderAt('/settings/organization')
    const details = await screen.findByText('Address')
    expect(details.closest('dl')).toHaveTextContent(
      'NameAcmeAddressacmeYour roleAdminCreated1 Dec 2026',
    )
    expect(screen.getByText('Only owners can rename the organization.')).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Organization name' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Leave “Acme”' })).toBeInTheDocument()
  })

  it('lets an owner rename it, checking the name first', async () => {
    signIn('OWNER')
    getOrg.mockResolvedValue(org('OWNER'))
    renameOrg.mockResolvedValue(org('OWNER', 'Acme Labs'))
    renderAt('/settings/organization')
    const name = await screen.findByRole('textbox', { name: 'Organization name' })
    const save = screen.getByRole('button', { name: 'Save name' })
    expect(save).toBeDisabled()
    await userEvent.clear(name)
    await userEvent.type(name, '   ')
    await userEvent.click(save)
    expect(screen.getByText('Enter a name.')).toBeInTheDocument()
    expect(renameOrg).not.toHaveBeenCalled()
    await userEvent.clear(name)
    await userEvent.type(name, ' Acme Labs ')
    await userEvent.click(save)
    expect(renameOrg).toHaveBeenCalledWith('org-1', { name: 'Acme Labs' })
    await waitFor(() =>
      expect(screen.getByText('Address').closest('dl')).toHaveTextContent('NameAcme Labs'),
    )
    expect(toasts()).toContainEqual(['success', 'Organization renamed', undefined])
    expect(reload).toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  })

  it('places a refused name under the field, and other refusals above the form', async () => {
    signIn('OWNER')
    getOrg.mockResolvedValue(org('OWNER'))
    renameOrg
      .mockRejectedValueOnce(fieldError('name', 'Too odd.'))
      .mockRejectedValueOnce(apiError('PERMISSION_DENIED', 403))
    renderAt('/settings/organization')
    const name = await screen.findByRole('textbox', { name: 'Organization name' })
    await userEvent.type(name, '!')
    await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByText('Too odd.')).toBeInTheDocument()
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(reload).not.toHaveBeenCalled()
    await userEvent.type(name, '?')
    await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('no longer have permission')
    expect(reload).toHaveBeenCalled()
  })

  it('offers to try again when it cannot be loaded', async () => {
    signIn('MEMBER')
    getOrg.mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500)).mockResolvedValue(org('MEMBER'))
    renderAt('/settings/organization')
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Address')).toBeInTheDocument()
  })

  it.each([
    ['left', () => removeMember.mockResolvedValue(undefined)],
    ['already gone', () => removeMember.mockRejectedValue(apiError('MEMBER_NOT_FOUND', 404))],
  ])('lets anyone leave after confirming (%s)', async (_name, arrange) => {
    arrange()
    signIn('MEMBER', 2)
    getOrg.mockResolvedValue(org('MEMBER'))
    const router = renderAt('/settings/organization')
    await userEvent.click(await screen.findByRole('button', { name: 'Leave “Acme”' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Your conversations in it are deleted')
    expect(dialog).not.toHaveTextContent('your only organization')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Leave organization' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/'))
    expect(removeMember).toHaveBeenCalledWith('org-1', 'u1')
    expect(reload).toHaveBeenCalled()
    expect(toasts()).toContainEqual(['success', 'You left “Acme”', undefined])
  })

  it('warns when it is the only organization, and keeps the last owner in', async () => {
    signIn('OWNER')
    getOrg.mockResolvedValue(org('OWNER'))
    removeMember.mockRejectedValue(apiError('LAST_OWNER', 409))
    renderAt('/settings/organization')
    await userEvent.click(await screen.findByRole('button', { name: 'Leave “Acme”' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('It is your only organization')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Leave organization' }))
    expect(await within(dialog).findByText(/Make someone else an owner first/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Leave organization' })).toBeEnabled()
    expect(reload).not.toHaveBeenCalled()
  })
})

describe('the members tab', () => {
  async function open(role: Role, members = MEMBERS(role)) {
    signIn(role)
    listMembers.mockResolvedValue(page(members))
    const router = renderAt('/settings/members')
    await screen.findByRole('table', { name: 'Members' })
    return router
  }

  it('lists everyone, marking the user', async () => {
    await open('MEMBER')
    const rows = within(screen.getByRole('table', { name: 'Members' }))
      .getAllByRole('row')
      .slice(1)
    expect(rows.map((row) => row.textContent)).toEqual([
      'Ada Lovelace (you)ada@example.comMember2 Dec 2026',
      'Bo Ownerbo@example.comOwner2 Dec 2026',
      'Cy Admincy@example.comAdmin2 Dec 2026',
      'Di Memberdi@example.comMember2 Dec 2026',
    ])
    expect(listMembers).toHaveBeenCalledWith('org-1', { limit: 100 })
  })

  it('gives members nothing to change', async () => {
    await open('MEMBER')
    expect(
      screen.getByText('Only owners and admins can add members or change roles.'),
    ).toBeInTheDocument()
    expect(screen.queryByRole('textbox', { name: 'Email address' })).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Remove/ })).not.toBeInTheDocument()
  })

  it('lets admins manage admins and members but not owners', async () => {
    await open('ADMIN')
    const options = (select: HTMLElement) =>
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent)
    expect(options(screen.getByRole('combobox', { name: 'Role' }))).toEqual(['Admin', 'Member'])
    expect(within(rowOf('Bo Owner')).queryByRole('combobox')).not.toBeInTheDocument()
    expect(within(rowOf('Bo Owner')).queryByRole('button')).not.toBeInTheDocument()
    expect(options(screen.getByRole('combobox', { name: 'Role of Cy Admin' }))).toEqual([
      'Admin',
      'Member',
    ])
    expect(screen.getByRole('button', { name: 'Remove Di Member' })).toBeInTheDocument()
    // Their own role can be lowered, but leaving is on the organization tab.
    expect(screen.getByRole('combobox', { name: 'Role of Ada Lovelace' })).toHaveValue('ADMIN')
    expect(screen.queryByRole('button', { name: 'Remove Ada Lovelace' })).not.toBeInTheDocument()
  })

  it('lets owners manage everyone, owners included', async () => {
    await open('OWNER')
    expect(
      within(screen.getByRole('combobox', { name: 'Role' }))
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Owner', 'Admin', 'Member'])
    expect(screen.getByRole('combobox', { name: 'Role of Bo Owner' })).toHaveValue('OWNER')
    expect(screen.getByRole('button', { name: 'Remove Bo Owner' })).toBeInTheDocument()
  })

  it('adds a member with the chosen role', async () => {
    addMember.mockResolvedValue(member('u5', 'Eve New', 'ADMIN'))
    await open('ADMIN')
    await userEvent.click(screen.getByRole('button', { name: 'Add member' }))
    expect(screen.getByText('Enter their email address.')).toBeInTheDocument()
    expect(addMember).not.toHaveBeenCalled()
    await userEvent.type(
      screen.getByRole('textbox', { name: 'Email address' }),
      '  eve@example.com ',
    )
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Role' }), 'ADMIN')
    await userEvent.click(screen.getByRole('button', { name: 'Add member' }))
    expect(addMember).toHaveBeenCalledWith('org-1', { email: 'eve@example.com', role: 'ADMIN' })
    expect(await screen.findByText('Eve New')).toBeInTheDocument()
    expect(toasts()).toContainEqual(['success', 'Eve New added as Admin', undefined])
    expect(screen.getByRole('textbox', { name: 'Email address' })).toHaveValue('')
    expect(screen.getByRole('combobox', { name: 'Role' })).toHaveValue('MEMBER')
  })

  it.each([
    [apiError('USER_NOT_FOUND', 404), 'need to create an account first', 'field'],
    [apiError('ALREADY_MEMBER', 409), 'already a member', 'field'],
    [fieldError('email', 'Not a valid address.'), 'Not a valid address.', 'field'],
    [apiError('PERMISSION_DENIED', 403), 'no longer have permission', 'form'],
  ])('shows a refused addition %#', async (error, message, where) => {
    addMember.mockRejectedValue(error)
    await open('ADMIN')
    const email = screen.getByRole('textbox', { name: 'Email address' })
    await userEvent.type(email, 'x@example.com')
    await userEvent.click(screen.getByRole('button', { name: 'Add member' }))
    expect(await screen.findByText(message, { exact: false })).toBeInTheDocument()
    if (where === 'field') {
      expect(email).toHaveAttribute('aria-invalid', 'true')
      expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    } else {
      expect(screen.getByRole('alert')).toHaveTextContent(message)
      expect(reload).toHaveBeenCalled()
    }
    expect(email).toHaveValue('x@example.com')
  })

  it('changes a role', async () => {
    changeRole.mockResolvedValue(member('u4', 'Di Member', 'ADMIN'))
    await open('ADMIN')
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Role of Di Member' }),
      'ADMIN',
    )
    expect(changeRole).toHaveBeenCalledWith('org-1', 'u4', { role: 'ADMIN' })
    await waitFor(() =>
      expect(screen.getByRole('combobox', { name: 'Role of Di Member' })).toHaveValue('ADMIN'),
    )
    expect(toasts()).toContainEqual(['success', 'Di Member is now Admin', undefined])
    expect(reload).not.toHaveBeenCalled()
  })

  it.each([
    ['LAST_OWNER', 409, false],
    ['PERMISSION_DENIED', 403, true],
  ])('keeps the role when a change is refused (%s)', async (code, status, reloads) => {
    changeRole.mockRejectedValue(apiError(code, status))
    await open('OWNER')
    const select = screen.getByRole('combobox', { name: 'Role of Bo Owner' })
    await userEvent.selectOptions(select, 'MEMBER')
    await waitFor(() => expect(toasts()[0]?.[1]).toBe('The role could not be changed'))
    expect(toasts()[0][2]).toBe(memberErrorMessage(apiError(code)))
    expect(toasts()).toHaveLength(1)
    expect(select).toHaveValue('OWNER')
    expect(select).toBeEnabled()
    expect(reload).toHaveBeenCalledTimes(reloads ? 1 : 0)
  })

  it('asks before the user lowers their own role, then reads the session again', async () => {
    changeRole.mockResolvedValue(member('u1', 'Ada Lovelace', 'MEMBER'))
    await open('ADMIN')
    const mine = screen.getByRole('combobox', { name: 'Role of Ada Lovelace' })
    await userEvent.selectOptions(mine, 'MEMBER')
    let dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Make yourself member?')
    expect(dialog).toHaveTextContent('add members, change roles or manage knowledge bases')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Keep my role' }))
    expect(changeRole).not.toHaveBeenCalled()
    expect(mine).toHaveValue('ADMIN')

    await userEvent.selectOptions(mine, 'MEMBER')
    dialog = await screen.findByRole('alertdialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Change my role' }))
    expect(changeRole).toHaveBeenCalledWith('org-1', 'u1', { role: 'MEMBER' })
    await waitFor(() => expect(reload).toHaveBeenCalled())
  })

  it('words what an owner loses by becoming an admin', async () => {
    await open('OWNER')
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Role of Ada Lovelace' }),
      'ADMIN',
    )
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('rename the organization or manage owners. Only an owner can')
  })

  it('does not ask when an owner raises someone else', async () => {
    changeRole.mockResolvedValue(member('u3', 'Cy Admin', 'OWNER'))
    await open('OWNER')
    await userEvent.selectOptions(
      screen.getByRole('combobox', { name: 'Role of Cy Admin' }),
      'OWNER',
    )
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(changeRole).toHaveBeenCalledWith('org-1', 'u3', { role: 'OWNER' })
  })

  it.each([
    ['removed', () => removeMember.mockResolvedValue(undefined)],
    ['already gone', () => removeMember.mockRejectedValue(apiError('MEMBER_NOT_FOUND', 404))],
  ])('removes a member after confirming (%s)', async (_name, arrange) => {
    arrange()
    await open('ADMIN')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Di Member' }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Remove Di Member from “Acme”?')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove member' }))
    await waitFor(() => expect(screen.queryByText('Di Member')).not.toBeInTheDocument())
    expect(removeMember).toHaveBeenCalledWith('org-1', 'u4')
    expect(toasts()).toContainEqual(['success', 'Di Member removed', undefined])
  })

  it('keeps a member when removing is refused', async () => {
    removeMember.mockRejectedValue(apiError('LAST_OWNER', 409))
    await open('OWNER')
    await userEvent.click(screen.getByRole('button', { name: 'Remove Bo Owner' }))
    const dialog = await screen.findByRole('alertdialog')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Remove member' }))
    expect(await within(dialog).findByText(/at least one owner/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Remove member' })).toBeEnabled()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(screen.getByText('Bo Owner')).toBeInTheDocument()
  })

  it('shows more members without repeating one, and says when that fails', async () => {
    signIn('MEMBER')
    listMembers
      .mockResolvedValueOnce(page(MEMBERS('MEMBER').slice(0, 2), 'next'))
      .mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
      .mockResolvedValueOnce(page(MEMBERS('MEMBER').slice(1)))
    renderAt('/settings/members')
    expect(await screen.findByText('2+ members')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    await waitFor(() => expect(toasts()[0]?.[1]).toBe('More members could not be loaded'))
    await userEvent.click(screen.getByRole('button', { name: 'Show more' }))
    expect(await screen.findByText('4 members')).toBeInTheDocument()
    expect(within(screen.getByRole('table', { name: 'Members' })).getAllByRole('row')).toHaveLength(
      5,
    )
    expect(listMembers).toHaveBeenLastCalledWith('org-1', { limit: 100, cursor: 'next' })
    expect(screen.queryByRole('button', { name: 'Show more' })).not.toBeInTheDocument()
  })

  it('counts a single member in the singular', async () => {
    await open('OWNER', [member('u1', 'Ada Lovelace', 'OWNER')])
    expect(screen.getByText('1 member')).toBeInTheDocument()
  })

  it('offers to try again when the list fails', async () => {
    signIn('MEMBER')
    listMembers
      .mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
      .mockResolvedValue(page(MEMBERS('MEMBER')))
    renderAt('/settings/members')
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('table', { name: 'Members' })).toBeInTheDocument()
  })
})

describe('the account tab', () => {
  beforeEach(() => signIn('MEMBER'))

  it('saves the name, checking it first', async () => {
    updateMe.mockResolvedValue({
      user: { ...USER, full_name: 'Ada King' },
      memberships: useAuthStore.getState().memberships,
    })
    renderAt('/settings/account')
    expect(await screen.findByText(/Signed in as ada@example.com/)).toBeInTheDocument()
    const name = screen.getByRole('textbox', { name: 'Full name' })
    const save = screen.getByRole('button', { name: 'Save name' })
    expect(save).toBeDisabled()
    await userEvent.clear(name)
    await userEvent.type(name, ' ')
    await userEvent.click(save)
    expect(screen.getByText('Enter your name.')).toBeInTheDocument()
    await userEvent.clear(name)
    await userEvent.type(name, ' Ada King ')
    await userEvent.click(save)
    expect(updateMe).toHaveBeenCalledWith({ full_name: 'Ada King' })
    await waitFor(() => expect(useAuthStore.getState().user?.full_name).toBe('Ada King'))
    expect(toasts()).toContainEqual(['success', 'Name saved', undefined])
    expect(screen.getByRole('textbox', { name: 'Full name' })).toHaveValue('Ada King')
    expect(screen.getByRole('button', { name: 'Save name' })).toBeDisabled()
  })

  it('places a refused name under the field, and other refusals above the form', async () => {
    updateMe
      .mockRejectedValueOnce(fieldError('full_name', 'Odd name.'))
      .mockRejectedValueOnce(apiError('INTERNAL_ERROR', 500))
    renderAt('/settings/account')
    const name = await screen.findByRole('textbox', { name: 'Full name' })
    await userEvent.type(name, '!')
    await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByText('Odd name.')).toBeInTheDocument()
    await userEvent.type(name, '?')
    await userEvent.click(screen.getByRole('button', { name: 'Save name' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('INTERNAL_ERROR message')
  })

  async function fill(current: string, next: string, again = next) {
    const box = (label: string) => screen.getByLabelText(label)
    await screen.findByLabelText('Current password')
    if (current) await userEvent.type(box('Current password'), current)
    if (next) await userEvent.type(box('New password'), next)
    if (again) await userEvent.type(box('Repeat the new password'), again)
    await userEvent.click(screen.getByRole('button', { name: 'Change password' }))
  }

  it('sends nothing when only the repeated password differs', async () => {
    renderAt('/settings/account')
    await fill('old secret value', 'correct horse battery', 'correct horse batterz')
    expect(screen.getByText('The passwords do not match.')).toBeInTheDocument()
    expect(changePassword).not.toHaveBeenCalled()
  })

  it('changes the password after checking it', async () => {
    changePassword.mockResolvedValue(undefined)
    renderAt('/settings/account')
    await fill('', 'short')
    expect(screen.getByText('Enter your current password.')).toBeInTheDocument()
    expect(screen.getByText('Use at least 12 characters.')).toBeInTheDocument()
    expect(changePassword).not.toHaveBeenCalled()
    for (const label of ['Current password', 'New password', 'Repeat the new password']) {
      await userEvent.clear(screen.getByLabelText(label))
    }
    await fill('old secret value', 'correct horse battery')
    expect(changePassword).toHaveBeenCalledWith({
      current_password: 'old secret value',
      new_password: 'correct horse battery',
    })
    await waitFor(() =>
      expect(toasts()).toContainEqual([
        'success',
        'Password changed',
        'You were signed out everywhere else.',
      ]),
    )
    expect(screen.getByLabelText('Current password')).toHaveValue('')
    expect(screen.getByLabelText('New password')).toHaveValue('')
  })

  it.each([
    [
      apiError('INVALID_CURRENT_PASSWORD', 422, {
        details: {
          fields: [
            { loc: ['body', 'current_password'], msg: 'The current password is incorrect.' },
          ],
        },
      }),
      'Current password',
      'The current password is incorrect.',
    ],
    [
      fieldError('new_password', 'This password is too common.'),
      'New password',
      'This password is too common.',
    ],
  ])('places a refused password under its field %#', async (error, label, message) => {
    changePassword.mockRejectedValue(error)
    renderAt('/settings/account')
    await fill('old secret value', 'correct horse battery')
    expect(await screen.findByText(message)).toBeInTheDocument()
    expect(screen.getByLabelText(label)).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('New password')).toHaveValue('correct horse battery')
  })

  it.each([
    [
      apiError('RATE_LIMITED', 429, { retryAfterSeconds: 1 }),
      'Too many attempts. Try again in 1 second.',
    ],
    [
      apiError('RATE_LIMITED', 429, { retryAfterSeconds: 30 }),
      'Too many attempts. Try again in 30 seconds.',
    ],
    [apiError('RATE_LIMITED', 429), 'Too many attempts. Try again later.'],
    [apiError('INTERNAL_ERROR', 500), 'INTERNAL_ERROR message'],
  ])('shows other refusals above the form %#', async (error, message) => {
    changePassword.mockRejectedValue(error)
    renderAt('/settings/account')
    await fill('old secret value', 'correct horse battery')
    expect(await screen.findByRole('alert')).toHaveTextContent(message)
    expect(screen.getByRole('button', { name: 'Change password' })).toBeEnabled()
  })
})
