import { useEffect } from 'react'
import { createBrowserRouter, RouterProvider } from 'react-router'

import { ErrorBoundary } from '@/components/error-boundary'
import { Toaster } from '@/components/toaster'
import { TooltipProvider } from '@/components/ui/tooltip'
import { session } from '@/lib/api'
import { routes } from '@/routes/routes'

const router = createBrowserRouter(routes)

function App() {
  // Once per page load: the refresh cookie restores the session, or the user signs in.
  useEffect(() => {
    void session.restore()
  }, [])

  return (
    <ErrorBoundary>
      <TooltipProvider>
        <RouterProvider router={router} />
        <Toaster />
      </TooltipProvider>
    </ErrorBoundary>
  )
}

export default App
