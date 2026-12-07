/**
 * Route guards (TASK-12.04).
 *
 * - `RequireAuth`: while the session is being restored (status unknown) a loading screen;
 *   signed out → the sign-in page, remembering where the user was going (`?next=`);
 *   signed in → the page.
 * - `PublicOnly`: sign-in and sign-up pages send a signed-in user on to the app.
 *
 * Guards only decide what to show. The API checks every request itself: hiding a page is
 * never what protects data.
 */

import { Navigate, Outlet, useLocation, useSearchParams } from 'react-router'

import { LoadingState } from '@/components/states'
import { safeNext } from '@/lib/navigation'
import { useAuthStore } from '@/stores/auth'

export function RequireAuth() {
  const status = useAuthStore((state) => state.status)
  const location = useLocation()
  if (status === 'unknown') {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <LoadingState label="Signing you in…" />
      </div>
    )
  }
  if (status === 'signed-out') {
    const next = location.pathname + location.search
    const target = next === '/' ? '/login' : `/login?next=${encodeURIComponent(next)}`
    return <Navigate to={target} replace />
  }
  return <Outlet />
}

export function PublicOnly() {
  const status = useAuthStore((state) => state.status)
  const [params] = useSearchParams()
  if (status === 'signed-in') return <Navigate to={safeNext(params.get('next'))} replace />
  if (status === 'unknown') {
    return (
      <div className="flex min-h-screen items-center justify-center">
        <LoadingState />
      </div>
    )
  }
  return <Outlet />
}
