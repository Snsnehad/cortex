/**
 * Pages of the shell (TASK-12.04). Each page that later tasks build says so plainly instead of
 * pretending to work: chat (12.09), analytics (12.10) and settings (12.11). Built pages live
 * in features/ (dashboard 12.06, knowledge bases 12.07).
 */

import type { ReactNode } from 'react'
import { Link } from 'react-router'

import { EmptyState } from '@/components/states'
import { buttonVariants } from '@/components/ui/button'

export function PageTitle({
  title,
  description,
  action,
}: {
  title: string
  description?: ReactNode
  /** Buttons for the page, beside the title (below it on narrow screens). */
  action?: ReactNode
}) {
  return (
    <div className="mb-6 flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-2xl font-semibold tracking-tight break-words">{title}</h1>
        {description && <div className="text-sm text-muted-foreground">{description}</div>}
      </div>
      {action && <div className="flex shrink-0 gap-2">{action}</div>}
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

export const ChatPage = () => <Upcoming title="Chat" task="TASK-12.09" />
export const AnalyticsPage = () => <Upcoming title="Analytics" task="TASK-12.10" />
export const SettingsPage = () => <Upcoming title="Settings" task="TASK-12.11" />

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
