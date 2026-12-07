/**
 * What the user sees when rendering fails (TASK-12.04): a calm message and a way out, never a
 * blank page or a stack trace. `ErrorBoundary` wraps the whole app; `RouteError` is the
 * router's error element (a failed route, or an unknown URL thrown as a 404).
 */

import { Component, type ErrorInfo, type ReactNode } from 'react'
import { isRouteErrorResponse, Link, useRouteError } from 'react-router'

import { Button, buttonVariants } from '@/components/ui/button'

function Fallback({ title, detail }: { title: string; detail: string }) {
  return (
    <main
      role="alert"
      className="flex min-h-screen flex-col items-center justify-center gap-3 p-6 text-center"
    >
      <h1 className="text-xl font-semibold">{title}</h1>
      <p className="max-w-md text-sm text-muted-foreground">{detail}</p>
      <div className="flex gap-2">
        <Button onClick={() => window.location.reload()}>Reload the page</Button>
        <Link to="/" className={buttonVariants({ variant: 'outline' })}>
          Go to the dashboard
        </Link>
      </div>
    </main>
  )
}

interface State {
  failed: boolean
}

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { failed: false }

  static getDerivedStateFromError(): State {
    return { failed: true }
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    // The console only: no user content is sent anywhere.
    console.error('Unexpected rendering error', error, info.componentStack)
  }

  render(): ReactNode {
    if (this.state.failed) {
      return (
        <main
          role="alert"
          className="flex min-h-screen flex-col items-center justify-center gap-3 p-6 text-center"
        >
          <h1 className="text-xl font-semibold">Something went wrong</h1>
          <p className="max-w-md text-sm text-muted-foreground">
            The page stopped working. Reloading usually helps.
          </p>
          <Button onClick={() => window.location.reload()}>Reload the page</Button>
        </main>
      )
    }
    return this.props.children
  }
}

export function RouteError() {
  const error = useRouteError()
  if (isRouteErrorResponse(error) && error.status === 404) {
    return (
      <Fallback
        title="Page not found"
        detail="This address does not exist, or the page has moved."
      />
    )
  }
  console.error('Route error', error)
  return (
    <Fallback
      title="Something went wrong"
      detail="This page could not be shown. Reloading usually helps."
    />
  )
}
