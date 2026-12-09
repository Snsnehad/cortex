/**
 * The dashboard (TASK-12.06): knowledge bases, documents by status and the user's recent
 * conversations in the current organization, and for owners and admins a usage snapshot of the
 * last 7 days. Switching organization reloads it, and a slow answer for the previous
 * organization is never shown for the new one.
 */

import { AlertTriangle, ArrowRight, MessagesSquare } from 'lucide-react'
import { Link } from 'react-router'

import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { buttonVariants } from '@/components/ui/button'
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { formatCompact, formatCost, shortDay } from '@/features/analytics/report'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { STATUS_COLORS, STATUS_LABELS } from '@/lib/document-status'
import { cn } from '@/lib/utils'
import { PageTitle } from '@/routes/pages'

import {
  type DashboardData,
  formatBytes,
  loadDashboard,
  loadUsageSnapshot,
  timeAgo,
  totals,
  type Totals,
  USAGE_DAYS,
  VISIBLE_STATUSES,
} from './summary'

export function DashboardPage() {
  const { membership, orgId, canManage } = useMembership()
  const { state, retry } = useRequest(orgId, () => loadDashboard(api, orgId as string))

  if (!membership) {
    return (
      <>
        <PageTitle title="Dashboard" />
        <EmptyState
          title="You are not in an organization"
          description="Ask an owner or admin to invite you."
        />
      </>
    )
  }

  return (
    <>
      <PageTitle title="Dashboard" description={membership.organization.name} />
      {state.status === 'loading' && <LoadingState label="Loading the dashboard…" />}
      {state.status === 'failed' && (
        <ErrorState error={state.error} title="The dashboard could not be loaded" onRetry={retry} />
      )}
      {state.status === 'ready' && (
        <Overview data={state.data} canManage={canManage} orgId={orgId} />
      )}
    </>
  )
}

function Overview({
  data,
  canManage,
  orgId,
}: {
  data: DashboardData
  canManage: boolean
  orgId: string | null
}) {
  if (data.knowledgeBases.length === 0) {
    return (
      <EmptyState
        title="No knowledge bases yet"
        description={
          canManage
            ? 'Create a knowledge base, upload documents to it, then ask questions about them.'
            : 'An owner or admin of this organization creates knowledge bases; ask them to add one.'
        }
        action={
          canManage && (
            <Link to="/knowledge-bases" className={buttonVariants()}>
              Create a knowledge base
            </Link>
          )
        }
      />
    )
  }
  const sums = totals(data.knowledgeBases)
  const names = new Map(data.knowledgeBases.map((kb) => [kb.id, kb.name]))
  return (
    <div className="space-y-4">
      {data.partial && (
        <p className="text-sm text-muted-foreground">
          This organization has more knowledge bases than the dashboard reads; the totals cover the
          first {data.knowledgeBases.length}.
        </p>
      )}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Knowledge bases" value={sums.knowledgeBases} to="/knowledge-bases" />
        <Stat
          label="Documents"
          value={sums.documents}
          detail={`${formatBytes(sums.bytes)} stored`}
        />
        <Stat
          label="Ready to search"
          value={sums.byStatus.READY}
          detail={`${sums.chunks.toLocaleString('en')} ${sums.chunks === 1 ? 'passage' : 'passages'} indexed`}
        />
        <Stat
          label="Failed"
          value={sums.byStatus.FAILED}
          detail={sums.byStatus.FAILED > 0 ? 'Open the knowledge base to see why' : 'None'}
          alert={sums.byStatus.FAILED > 0}
        />
      </div>
      <div className="grid gap-4 lg:grid-cols-2">
        <DocumentsByStatus totals={sums} />
        <RecentConversations conversations={data.conversations} names={names} />
      </div>
      {canManage && orgId && <UsageCard orgId={orgId} />}
    </div>
  )
}

/** Owners and admins: the last 7 days' usage, loaded on its own so a failure here leaves the
 * rest of the dashboard in place. */
function UsageCard({ orgId }: { orgId: string }) {
  const { state, retry } = useRequest(orgId, () => loadUsageSnapshot(api, orgId))
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Usage, last {USAGE_DAYS} days</h2>
        </CardTitle>
        <CardDescription>
          {state.status === 'ready'
            ? `${shortDay(state.data.range.from)} – ${shortDay(state.data.range.to)} · days in UTC`
            : 'Days in UTC'}
        </CardDescription>
        <CardAction>
          <Link
            to={`/analytics?days=${USAGE_DAYS}`}
            className={buttonVariants({ variant: 'outline', size: 'sm' })}
          >
            Open analytics <ArrowRight aria-hidden />
          </Link>
        </CardAction>
      </CardHeader>
      <CardContent>
        {state.status === 'loading' && <LoadingState label="Loading usage…" />}
        {state.status === 'failed' && (
          <ErrorState error={state.error} title="Usage could not be loaded" onRetry={retry} />
        )}
        {state.status === 'ready' && (
          <dl className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <Figure label="Estimated cost" value={formatCost(state.data.cost)} />
            <Figure label="Questions" value={formatCompact(state.data.questions)} />
            <Figure label="Tokens" value={formatCompact(state.data.tokens)} />
            <Figure label="AI calls" value={formatCompact(state.data.calls)} />
          </dl>
        )}
      </CardContent>
    </Card>
  )
}

function Figure({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-sm text-muted-foreground">{label}</dt>
      <dd className="text-xl font-semibold tracking-tight tabular-nums">{value}</dd>
    </div>
  )
}

function Stat({
  label,
  value,
  detail,
  to,
  alert = false,
}: {
  label: string
  value: number
  detail?: string
  to?: string
  alert?: boolean
}) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardDescription>
          <h2>{label}</h2>
        </CardDescription>
        {/* Not CardTitle: a small card's title style would shrink the number. */}
        <p
          className={cn(
            'text-2xl font-semibold tracking-tight tabular-nums',
            alert && 'text-destructive',
          )}
        >
          {value.toLocaleString('en')}
        </p>
      </CardHeader>
      {(detail || to) && (
        <CardContent className="text-xs text-muted-foreground">
          {alert && <AlertTriangle className="mr-1 inline size-3.5 text-destructive" aria-hidden />}
          {detail}
          {to && (
            <Link
              to={to}
              className="inline-flex items-center gap-1 underline-offset-4 hover:underline"
            >
              View all <ArrowRight className="size-3" aria-hidden />
            </Link>
          )}
        </CardContent>
      )}
    </Card>
  )
}

function DocumentsByStatus({ totals: sums }: { totals: Totals }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Documents by status</h2>
        </CardTitle>
        <CardDescription>Across all knowledge bases</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {sums.documents > 0 ? (
          <div className="flex h-2 overflow-hidden rounded-full bg-muted" aria-hidden>
            {VISIBLE_STATUSES.map((status) =>
              sums.byStatus[status] > 0 ? (
                <div
                  key={status}
                  className={STATUS_COLORS[status]}
                  style={{ width: `${(sums.byStatus[status] / sums.documents) * 100}%` }}
                />
              ) : null,
            )}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">No documents uploaded yet.</p>
        )}
        <dl className="grid grid-cols-2 gap-2 text-sm">
          {VISIBLE_STATUSES.map((status) => (
            <div key={status} className="flex items-center gap-2">
              <span className={cn('size-2 rounded-full', STATUS_COLORS[status])} aria-hidden />
              <dt className="text-muted-foreground">{STATUS_LABELS[status]}</dt>
              <dd className="ml-auto font-medium tabular-nums">
                {sums.byStatus[status].toLocaleString('en')}
              </dd>
            </div>
          ))}
        </dl>
      </CardContent>
    </Card>
  )
}

function RecentConversations({
  conversations,
  names,
}: {
  conversations: DashboardData['conversations']
  names: Map<string, string>
}) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>
          <h2>Recent conversations</h2>
        </CardTitle>
        <CardDescription>Yours only; conversations are private</CardDescription>
      </CardHeader>
      <CardContent>
        {conversations.length === 0 ? (
          <div className="flex flex-col items-start gap-2 text-sm text-muted-foreground">
            <p>You have not asked anything yet.</p>
            <Link to="/chat" className={buttonVariants({ variant: 'outline', size: 'sm' })}>
              <MessagesSquare aria-hidden /> Start a conversation
            </Link>
          </div>
        ) : (
          <ul className="divide-y">
            {conversations.map((conversation) => (
              <li key={conversation.id}>
                <Link
                  to={`/chat/${encodeURIComponent(conversation.id)}`}
                  className="flex items-baseline gap-3 rounded-md py-2 text-sm hover:bg-muted/50"
                >
                  <span className="min-w-0 flex-1 truncate font-medium">{conversation.title}</span>
                  <span className="hidden shrink-0 truncate text-xs text-muted-foreground sm:inline">
                    {names.get(conversation.knowledge_base_id) ?? 'Knowledge base'}
                  </span>
                  <time
                    dateTime={conversation.updated_at}
                    className="shrink-0 text-xs text-muted-foreground"
                  >
                    {timeAgo(conversation.updated_at)}
                  </time>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  )
}
