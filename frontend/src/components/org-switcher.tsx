/**
 * Shows the current organization and the user's role in it, and switches between the user's
 * organizations (TASK-12.04).
 */

import { Building2, Check, ChevronsUpDown } from 'lucide-react'

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { SidebarMenu, SidebarMenuButton, SidebarMenuItem } from '@/components/ui/sidebar'
import { ROLE_LABELS } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'
import { currentMembership, useOrgStore } from '@/stores/org'

export function OrgSwitcher() {
  const user = useAuthStore((state) => state.user)
  const memberships = useAuthStore((state) => state.memberships)
  const currentOrgId = useOrgStore((state) => state.currentOrgId)
  const select = useOrgStore((state) => state.select)
  const current = currentMembership(memberships, currentOrgId)

  return (
    <SidebarMenu>
      <SidebarMenuItem>
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<SidebarMenuButton size="lg" aria-label="Switch organization" />}
          >
            <Building2 className="size-4 shrink-0" aria-hidden />
            <span className="grid min-w-0 flex-1 text-left leading-tight">
              <span className="truncate font-medium">
                {current?.organization.name ?? 'No organization'}
              </span>
              {current && (
                <span className="truncate text-xs text-muted-foreground">
                  {ROLE_LABELS[current.role]}
                </span>
              )}
            </span>
            <ChevronsUpDown className="ml-auto size-4 shrink-0" aria-hidden />
          </DropdownMenuTrigger>
          <DropdownMenuContent className="min-w-56" align="start">
            <DropdownMenuGroup>
              <DropdownMenuLabel>Organizations</DropdownMenuLabel>
              {memberships.map((membership) => {
                const { id, name } = membership.organization
                return (
                  <DropdownMenuItem
                    key={id}
                    onClick={() => user && select(user.id, memberships, id)}
                  >
                    <span className="flex-1 truncate">{name}</span>
                    <span className="text-xs text-muted-foreground">
                      {ROLE_LABELS[membership.role]}
                    </span>
                    {id === currentOrgId && (
                      <Check className="size-4" aria-label="Current organization" />
                    )}
                  </DropdownMenuItem>
                )
              })}
            </DropdownMenuGroup>
          </DropdownMenuContent>
        </DropdownMenu>
      </SidebarMenuItem>
    </SidebarMenu>
  )
}
