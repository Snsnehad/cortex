/** The current organization and the user's role in it (TASK-12.07). */

import { useAuthStore } from '@/stores/auth'
import { currentMembership, useOrgStore } from '@/stores/org'

export function useMembership() {
  const memberships = useAuthStore((state) => state.memberships)
  const orgId = useOrgStore((state) => state.currentOrgId)
  const membership = currentMembership(memberships, orgId)
  return {
    membership,
    orgId: membership?.organization.id ?? null,
    /** Owners and admins manage knowledge bases (the API's ADMIN permission). */
    canManage: membership?.role === 'OWNER' || membership?.role === 'ADMIN',
  }
}
