/** The app's routes (TASK-12.04), as data so tests can mount them in a memory router. */

import { Navigate, type RouteObject } from 'react-router'

import { RouteError } from '@/components/error-boundary'
import { AnalyticsPage } from '@/features/analytics/analytics-page'
import { LoginPage } from '@/features/auth/login-page'
import { RegisterPage } from '@/features/auth/register-page'
import { ChatLayout } from '@/features/chat/chat-layout'
import { ConversationPage } from '@/features/chat/conversation-page'
import { StartPage } from '@/features/chat/start-page'
import { DashboardPage } from '@/features/dashboard/dashboard-page'
import { KnowledgeBaseDetailPage } from '@/features/knowledge-bases/detail-page'
import { KnowledgeBasesPage } from '@/features/knowledge-bases/list-page'
import { AccountSettingsPage } from '@/features/settings/account-page'
import { MembersSettingsPage } from '@/features/settings/members-page'
import { OrganizationSettingsPage } from '@/features/settings/organization-page'
import { SettingsLayout } from '@/features/settings/settings-layout'

import { PublicOnly, RequireAuth } from './guards'
import { AppLayout } from './layout'
import { NotFoundPage } from './pages'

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
              {
                path: 'chat',
                element: <ChatLayout />,
                children: [
                  { index: true, element: <StartPage /> },
                  { path: ':conversationId', element: <ConversationPage /> },
                ],
              },
              { path: 'analytics', element: <AnalyticsPage /> },
              {
                path: 'settings',
                element: <SettingsLayout />,
                children: [
                  { index: true, element: <Navigate to="organization" replace /> },
                  { path: 'organization', element: <OrganizationSettingsPage /> },
                  { path: 'members', element: <MembersSettingsPage /> },
                  { path: 'account', element: <AccountSettingsPage /> },
                  { path: '*', element: <NotFoundPage /> },
                ],
              },
              { path: '*', element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
]
