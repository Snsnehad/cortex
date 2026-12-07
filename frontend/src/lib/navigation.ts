/** Navigation data and helpers shared by the shell's components (TASK-12.04). */

import {
  BarChart3,
  LayoutDashboard,
  Library,
  type LucideIcon,
  MessagesSquare,
  Settings,
} from 'lucide-react'

import type { Schemas } from '@/api'

export const ROLE_LABELS: Record<Schemas['OrgRole'], string> = {
  OWNER: 'Owner',
  ADMIN: 'Admin',
  MEMBER: 'Member',
}

export interface NavItem {
  to: string
  label: string
  icon: LucideIcon
  /** Shown to admins and owners only (the API's permission for the page). */
  adminOnly?: boolean
}

export const NAV_ITEMS: NavItem[] = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/knowledge-bases', label: 'Knowledge bases', icon: Library },
  { to: '/chat', label: 'Chat', icon: MessagesSquare },
  { to: '/analytics', label: 'Analytics', icon: BarChart3, adminOnly: true },
  { to: '/settings', label: 'Settings', icon: Settings },
]

export function navItemsFor(role: Schemas['OrgRole'] | undefined): NavItem[] {
  return NAV_ITEMS.filter((item) => !item.adminOnly || role === 'ADMIN' || role === 'OWNER')
}

export function isActive(pathname: string, to: string): boolean {
  return to === '/' ? pathname === '/' : pathname === to || pathname.startsWith(`${to}/`)
}

/** Only same-site paths: `?next=https://evil.example` must not send the user away. */
export function safeNext(next: string | null): string {
  return next && next.startsWith('/') && !next.startsWith('//') ? next : '/'
}
