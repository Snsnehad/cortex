/** The app's routes (TASK-12.04), as data so tests can mount them in a memory router. */

import type { RouteObject } from 'react-router'

import { RouteError } from '@/components/error-boundary'
import { LoginPage } from '@/features/auth/login-page'
import { RegisterPage } from '@/features/auth/register-page'
import { DashboardPage } from '@/features/dashboard/dashboard-page'
import { KnowledgeBaseDetailPage } from '@/features/knowledge-bases/detail-page'
import { KnowledgeBasesPage } from '@/features/knowledge-bases/list-page'

import { PublicOnly, RequireAuth } from './guards'
import { AppLayout } from './layout'
import { AnalyticsPage, ChatPage, NotFoundPage, SettingsPage } from './pages'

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
              {
                path: 'knowledge-bases',
                children: [
                  { index: true, element: <KnowledgeBasesPage /> },
                  { path: ':kbId', element: <KnowledgeBaseDetailPage /> },
                ],
              },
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
