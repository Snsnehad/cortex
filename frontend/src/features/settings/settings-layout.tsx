/**
 * Settings (TASK-12.11): the organization, its members, and the user's own account, each on
 * its own tab. Everyone sees every tab; what they may change follows their role (rules.ts).
 */

import { NavLink, Outlet } from 'react-router'

import { cn } from '@/lib/utils'
import { PageTitle } from '@/routes/pages'

const TABS = [
  { to: 'organization', label: 'Organization' },
  { to: 'members', label: 'Members' },
  { to: 'account', label: 'Account' },
]

export function SettingsLayout() {
  return (
    <>
      <PageTitle title="Settings" />
      <nav aria-label="Settings" className="mb-6 border-b">
        <ul className="-mb-px flex gap-1 overflow-x-auto">
          {TABS.map((tab) => (
            <li key={tab.to}>
              <NavLink
                to={tab.to}
                className={({ isActive }) =>
                  cn(
                    'inline-block border-b-2 px-3 py-2 text-sm whitespace-nowrap',
                    isActive
                      ? 'border-primary font-medium text-foreground'
                      : 'border-transparent text-muted-foreground hover:text-foreground',
                  )
                }
              >
                {tab.label}
              </NavLink>
            </li>
          ))}
        </ul>
      </nav>
      <div className="max-w-3xl">
        <Outlet />
      </div>
    </>
  )
}
