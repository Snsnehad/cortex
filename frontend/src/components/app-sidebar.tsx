/**
 * The app's navigation (TASK-12.04): organization switcher, the main pages, and the user's
 * menu. On phones it opens as a sheet from the header's menu button (shadcn Sidebar).
 * Analytics is shown to admins and owners only, as the API allows.
 */

import { ChevronsUpDown, LogOut } from 'lucide-react'
import { NavLink, useLocation } from 'react-router'

import { OrgSwitcher } from '@/components/org-switcher'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from '@/components/ui/sidebar'
import { session } from '@/lib/api'
import { isActive, navItemsFor } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'
import { currentMembership, useOrgStore } from '@/stores/org'

export function AppSidebar() {
  const { pathname } = useLocation()
  const { isMobile, setOpenMobile } = useSidebar()
  const user = useAuthStore((state) => state.user)
  const memberships = useAuthStore((state) => state.memberships)
  const currentOrgId = useOrgStore((state) => state.currentOrgId)
  const role = currentMembership(memberships, currentOrgId)?.role
  const items = navItemsFor(role)

  return (
    <Sidebar>
      <SidebarHeader>
        <OrgSwitcher />
      </SidebarHeader>
      <SidebarContent>
        <SidebarGroup>
          <SidebarGroupContent>
            <SidebarMenu>
              {items.map((item) => (
                <SidebarMenuItem key={item.to}>
                  <SidebarMenuButton
                    isActive={isActive(pathname, item.to)}
                    render={
                      <NavLink
                        to={item.to}
                        end={item.to === '/'}
                        onClick={() => isMobile && setOpenMobile(false)}
                      />
                    }
                  >
                    <item.icon aria-hidden />
                    <span>{item.label}</span>
                  </SidebarMenuButton>
                </SidebarMenuItem>
              ))}
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>
      </SidebarContent>
      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <DropdownMenu>
              <DropdownMenuTrigger render={<SidebarMenuButton size="lg" aria-label="Account" />}>
                <span className="grid min-w-0 flex-1 text-left leading-tight">
                  <span className="truncate font-medium">{user?.full_name}</span>
                  <span className="truncate text-xs text-muted-foreground">{user?.email}</span>
                </span>
                <ChevronsUpDown className="ml-auto size-4 shrink-0" aria-hidden />
              </DropdownMenuTrigger>
              <DropdownMenuContent className="min-w-56" align="end" side="top">
                <DropdownMenuGroup>
                  <DropdownMenuLabel>{user?.email}</DropdownMenuLabel>
                  <DropdownMenuItem onClick={() => void session.logout()}>
                    <LogOut aria-hidden />
                    Sign out
                  </DropdownMenuItem>
                </DropdownMenuGroup>
              </DropdownMenuContent>
            </DropdownMenu>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>
  )
}
