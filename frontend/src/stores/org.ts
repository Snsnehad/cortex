/**
 * The organization the user is working in (TASK-12.03).
 *
 * The last choice is remembered per user in localStorage: an id and nothing else, a
 * convenience only. It is used again only while the user is still a member of that
 * organization; otherwise the first membership is chosen. Storage that is unavailable
 * (private mode, blocked) is ignored.
 */

import { create } from 'zustand'

import type { Schemas } from '@/api'

type Membership = Schemas['MembershipOut']

export const LAST_ORG_KEY = 'cortex:last-org:'

function remembered(userId: string): string | null {
  try {
    return window.localStorage.getItem(LAST_ORG_KEY + userId)
  } catch {
    return null
  }
}

function remember(userId: string, orgId: string): void {
  try {
    window.localStorage.setItem(LAST_ORG_KEY + userId, orgId)
  } catch {
    // a convenience only
  }
}

interface OrgState {
  currentOrgId: string | null
  /** Picks the organization for a freshly loaded session. */
  choose: (userId: string, memberships: Membership[]) => void
  /** The user switches organization (only to one of their memberships). */
  select: (userId: string, memberships: Membership[], orgId: string) => void
  clear: () => void
}

export const useOrgStore = create<OrgState>()((set) => ({
  currentOrgId: null,
  choose: (userId, memberships) => {
    const ids = memberships.map((m) => m.organization.id)
    const last = remembered(userId)
    set({ currentOrgId: last !== null && ids.includes(last) ? last : (ids[0] ?? null) })
  },
  select: (userId, memberships, orgId) => {
    if (!memberships.some((m) => m.organization.id === orgId)) return
    remember(userId, orgId)
    set({ currentOrgId: orgId })
  },
  clear: () => set({ currentOrgId: null }),
}))

/** The current membership (organization and role), or null. */
export function currentMembership(
  memberships: Membership[],
  currentOrgId: string | null,
): Membership | null {
  return memberships.find((m) => m.organization.id === currentOrgId) ?? null
}
