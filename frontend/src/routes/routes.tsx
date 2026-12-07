/** The app's routes (TASK-12.04), as data so tests can mount them in a memory router. */

import type { RouteObject } from 'react-router'

import { RouteError } from '@/components/error-boundary'
import { LoginPage } from '@/features/auth/login-page'
import { RegisterPage } from '@/features/auth/register-page'
import { DashboardPage } from '@/features/dashboard/dashboard-page'

import { PublicOnly, RequireAuth } from './guards'
import { AppLayout } from './layout'
import { AnalyticsPage, ChatPage, KnowledgeBasesPage, NotFoundPage, SettingsPage } from './pages'

export const routes: RouteObject[] = [
  {
    errorElement: <RouteError />,
    children: [
      {
        element: <PublicOnly />,
        children: [
          { path: '/login', element: <LoginPage /> },
          { path: '/register', element: <RegisterPage /> },
        ],
      },
      {
        element: <RequireAuth />,
        children: [
          {
            element: <AppLayout />,
            children: [
              { index: true, element: <DashboardPage /> },
              { path: 'knowledge-bases/*', element: <KnowledgeBasesPage /> },
              { path: 'chat/*', element: <ChatPage /> },
              { path: 'analytics', element: <AnalyticsPage /> },
              { path: 'settings/*', element: <SettingsPage /> },
              { path: '*', element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
]
