/**
 * Pages of the shell (TASK-12.04). Each page that later tasks build says so plainly instead of
 * pretending to work: the sign-in form (12.05), dashboard (12.06), knowledge bases (12.07),
 * chat (12.09), analytics (12.10) and settings (12.11).
 */

import { Link } from 'react-router'

import { EmptyState } from '@/components/states'
import { buttonVariants } from '@/components/ui/button'

export function PageTitle({ title, description }: { title: string; description?: string }) {
  return (
    <div className="mb-6">
      <h1 className="text-2xl font-semibold tracking-tight">{title}</h1>
      {description && <p className="text-sm text-muted-foreground">{description}</p>}
    </div>
  )
}

function Upcoming({ title, task }: { title: string; task: string }) {
  return (
    <>
      <PageTitle title={title} />
      <EmptyState title="Not built yet" description={`This page arrives with ${task}.`} />
    </>
  )
}

export const DashboardPage = () => <Upcoming title="Dashboard" task="TASK-12.06" />
export const KnowledgeBasesPage = () => <Upcoming title="Knowledge bases" task="TASK-12.07" />
export const ChatPage = () => <Upcoming title="Chat" task="TASK-12.09" />
export const AnalyticsPage = () => <Upcoming title="Analytics" task="TASK-12.10" />
export const SettingsPage = () => <Upcoming title="Settings" task="TASK-12.11" />

function AuthScreen({ title, other }: { title: string; other: { to: string; label: string } }) {
  return (
    <main className="flex min-h-screen flex-col items-center justify-center gap-4 p-6 text-center">
      <h1 className="text-3xl font-semibold tracking-tight">Cortex</h1>
      <h2 className="text-lg font-medium">{title}</h2>
      <p className="max-w-sm text-sm text-muted-foreground">The form arrives with TASK-12.05.</p>
      <Link to={other.to} className={buttonVariants({ variant: 'link' })}>
        {other.label}
      </Link>
    </main>
  )
}

export const LoginPage = () => (
  <AuthScreen title="Sign in" other={{ to: '/register', label: 'Create an account' }} />
)
export const RegisterPage = () => (
  <AuthScreen title="Create an account" other={{ to: '/login', label: 'Sign in instead' }} />
)

export function NotFoundPage() {
  return (
    <>
      <PageTitle title="Page not found" />
      <EmptyState
        title="This address does not exist"
        description="Check the link, or go back to the dashboard."
        action={
          <Link to="/" className={buttonVariants({ variant: 'outline' })}>
            Go to the dashboard
          </Link>
        }
      />
    </>
  )
}
