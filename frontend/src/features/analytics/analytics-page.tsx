/**
 * Analytics (TASK-12.10): usage and cost, questions and answers, answer time and document
 * processing for the current organization, over the last 7, 30 or 90 UTC days. Owners and
 * admins only, like the API (ADR-053). Changing the period keeps the figures on screen, dimmed,
 * until the new ones arrive.
 */

import { type ReactNode, useState } from 'react'
import { useSearchParams } from 'react-router'

import { EmptyState, ErrorState, LoadingState } from '@/components/states'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useMembership } from '@/hooks/use-membership'
import { useRequest } from '@/hooks/use-request'
import { api } from '@/lib/api'
import { STATUS_COLORS, STATUS_LABELS, VISIBLE_STATUSES } from '@/lib/document-status'
import { cn } from '@/lib/utils'
import { PageTitle } from '@/routes/pages'

import { ColumnChart } from './column-chart'
import {
  EVENT_LABELS,
  formatCompact,
  formatCost,
  formatDuration,
  formatShare,
  OUTCOME_LABELS,
  parsePeriod,
  type Period,
  PERIODS,
  periodRange,
  questionsByDay,
  type Report,
  shortDay,
  type Stage,
  STAGE_LABELS,
  usageByDay,
  usageByKind,
} from './report'

const SELECT =
  'h-9 rounded-md border bg-background px-2 text-sm shadow-xs focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none'

async function loadReport(orgId: string, period: Period): Promise<Report> {
  const range = periodRange(period)
  const [usage, documents, retrieval] = await Promise.all([
    api.analytics.usage(orgId, range),
    api.analytics.documents(orgId, range),
    api.analytics.retrieval(orgId, range),
  ])
  return { usage, documents, retrieval }
}

export function AnalyticsPage() {
  const { membership, orgId, canManage } = useMembership()
  const [params, setParams] = useSearchParams()
  const period = parsePeriod(params.get('days'))
  const key = orgId && canManage ? `${orgId}:${period}` : null
  const { state, retry } = useRequest(key, () => loadReport(orgId as string, period))

  // The last figures shown, kept on screen (dimmed) while another period loads.
  const [shown, setShown] = useState<{ orgId: string; report: Report } | null>(null)
  if (state.status === 'ready' && orgId && shown?.report !== state.data) {
    setShown({ orgId, report: state.data })
  }

  if (!orgId || !membership) {
    return (
      <>
        <PageTitle title="Analytics" />
        <EmptyState
          title="You are not in an organization"
          description="Ask an owner or admin to add you."
        />
      </>
    )
  }
  if (!canManage) {
    return (
      <>
        <PageTitle title="Analytics" />
        <EmptyState
          title="Analytics are for owners and admins"
          description={`Ask an owner or admin of “${membership.organization.name}” if you need these figures.`}
        />
      </>
    )
  }

  const frame = shown?.orgId === orgId ? shown.report : null
  const report = state.status === 'ready' ? state.data : frame
  const range = report?.usage.range
  const picker = (
    <label className="flex items-center gap-2 text-sm">
      <span className="text-muted-foreground">Period</span>
      <select
        className={SELECT}
        value={period}
        onChange={(event) => setParams({ days: event.currentTarget.value })}
      >
        {PERIODS.map((days) => (
          <option key={days} value={days}>
            Last {days} days
          </option>
        ))}
      </select>
    </label>
  )

  return (
    <>
      <PageTitle
        title="Analytics"
        description={
          range
            ? `${shortDay(range.from)} – ${shortDay(range.to)} ${range.to.slice(0, 4)} · days in UTC`
            : 'Days in UTC'
        }
        action={picker}
      />
      {state.status === 'failed' ? (
        <ErrorState error={state.error} title="Analytics could not be loaded" onRetry={retry} />
      ) : report === null ? (
        <LoadingState />
      ) : (
        <div
          className={cn('space-y-6 transition-opacity', state.status === 'loading' && 'opacity-60')}
          aria-busy={state.status === 'loading'}
        >
          <Headlines report={report} />
          <UsageCard report={report} />
          <div className="grid gap-6 lg:grid-cols-2">
            <QuestionsCard report={report} />
            <AnswersCard report={report} />
          </div>
          <AnswerTimeCard report={report} />
          <DocumentsCard report={report} />
        </div>
      )}
    </>
  )
}

function Tile({ label, value, detail }: { label: string; value: string; detail: string }) {
  return (
    <Card size="sm">
      <CardHeader>
        <CardDescription>
          <h2>{label}</h2>
        </CardDescription>
        <p className="text-2xl font-semibold tracking-tight">{value}</p>
      </CardHeader>
      <CardContent className="text-xs text-muted-foreground">{detail}</CardContent>
    </Card>
  )
}

function plural(count: number, one: string, many: string = `${one}s`): string {
  return `${formatCompact(count)} ${count === 1 ? one : many}`
}

function Headlines({ report }: { report: Report }) {
  const { totals } = report.usage
  const { outcomes, not_found_rate: rate } = report.retrieval
  const questions = Object.values(outcomes).reduce((sum, count) => sum + count, 0)
  const completed = outcomes.answered + outcomes.not_found + outcomes.withheld
  const { processed } = report.documents
  return (
    <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <Tile
        label="Estimated cost"
        value={formatCost(Number(totals.cost_usd))}
        detail={`${plural(totals.input_tokens + totals.output_tokens, 'token')} · ${plural(totals.events, 'AI call')}`}
      />
      <Tile
        label="Questions"
        value={formatCompact(questions)}
        detail={outcomes.failed ? `${formatCompact(outcomes.failed)} failed` : 'None failed'}
      />
      <Tile
        label="Not found in the documents"
        value={formatShare(rate)}
        detail={completed ? `of ${plural(completed, 'completed answer')}` : 'No completed answers'}
      />
      <Tile
        label="Documents processed"
        value={formatCompact(processed.documents)}
        detail={`${plural(processed.pages, 'page')} · ${plural(processed.chunks, 'passage')}`}
      />
    </div>
  )
}

function Section({
  title,
  description,
  children,
  action,
}: {
  title: string
  description?: string
  children: ReactNode
  action?: ReactNode
}) {
  return (
    <Card>
      <CardHeader className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <CardTitle>
            <h2>{title}</h2>
          </CardTitle>
          {description && <CardDescription>{description}</CardDescription>}
        </div>
        {action}
      </CardHeader>
      <CardContent>{children}</CardContent>
    </Card>
  )
}

function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-muted-foreground">{children}</p>
}

type Metric = 'cost' | 'tokens'

function UsageCard({ report }: { report: Report }) {
  const days = usageByDay(report.usage)
  const lines = usageByKind(report.usage)
  const totalCost = Number(report.usage.totals.cost_usd)
  // Until the user picks one: cost when anything cost money, otherwise tokens.
  const [chosen, setChosen] = useState<Metric | null>(null)
  const metric = chosen ?? (totalCost > 0 ? 'cost' : 'tokens')

  const toggle = (
    <div role="group" aria-label="Show" className="flex rounded-md border p-0.5">
      {(['cost', 'tokens'] as const).map((option) => (
        <Button
          key={option}
          size="sm"
          variant={metric === option ? 'secondary' : 'ghost'}
          aria-pressed={metric === option}
          onClick={() => setChosen(option)}
        >
          {option === 'cost' ? 'Cost' : 'Tokens'}
        </Button>
      ))}
    </div>
  )

  return (
    <Section
      title="Usage and cost"
      description="Estimated from the configured price table; local models cost nothing."
      action={lines.length > 0 ? toggle : undefined}
    >
      {lines.length === 0 ? (
        <Empty>No AI calls in this period.</Empty>
      ) : (
        <div className="space-y-6">
          {metric === 'cost' ? (
            <ColumnChart
              label="Estimated cost per day"
              valueName="Cost"
              points={days.map((day) => ({ day: day.day, value: day.cost }))}
              format={formatCost}
              tickFormat={(value) => (value === 0 ? '$0' : formatCost(value))}
            />
          ) : (
            <ColumnChart
              label="Tokens per day"
              valueName="Tokens"
              points={days.map((day) => ({
                day: day.day,
                value: day.tokens,
                detail: plural(day.events, 'call'),
              }))}
              format={(value) =>
                `${value.toLocaleString('en')} ${value === 1 ? 'token' : 'tokens'}`
              }
            />
          )}
          <div className="overflow-x-auto">
            {/* One line per cell: on a phone the table scrolls rather than breaking model names. */}
            <table className="w-full text-sm whitespace-nowrap">
              <caption className="sr-only">Usage by kind of call and model</caption>
              <thead className="text-left text-xs text-muted-foreground">
                <tr className="border-b">
                  <th scope="col" className="py-2 pr-4 font-medium">
                    Kind
                  </th>
                  <th scope="col" className="py-2 pr-4 font-medium">
                    Model
                  </th>
                  <th scope="col" className="py-2 pr-4 text-right font-medium">
                    Calls
                  </th>
                  <th scope="col" className="py-2 pr-4 text-right font-medium">
                    Tokens in
                  </th>
                  <th scope="col" className="py-2 pr-4 text-right font-medium">
                    Tokens out
                  </th>
                  <th scope="col" className="py-2 text-right font-medium">
                    Cost
                  </th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {lines.map((line) => (
                  <tr key={`${line.eventType} ${line.model}`} className="border-b last:border-0">
                    <th scope="row" className="py-2 pr-4 text-left font-normal">
                      {EVENT_LABELS[line.eventType]}
                    </th>
                    <td className="py-2 pr-4 break-all text-muted-foreground">{line.model}</td>
                    <td className="py-2 pr-4 text-right">{line.events.toLocaleString('en')}</td>
                    <td className="py-2 pr-4 text-right">
                      {line.inputTokens.toLocaleString('en')}
                    </td>
                    <td className="py-2 pr-4 text-right">
                      {line.outputTokens.toLocaleString('en')}
                    </td>
                    <td className="py-2 text-right">{formatCost(line.cost)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Section>
  )
}

function QuestionsCard({ report }: { report: Report }) {
  const days = questionsByDay(report.retrieval)
  const any = days.some((day) => day.questions > 0)
  return (
    <Section title="Questions per day" description="Every answer given, failed ones included.">
      {any ? (
        <ColumnChart
          label="Questions per day"
          valueName="Questions"
          points={days.map((day) => ({
            day: day.day,
            value: day.questions,
            detail: day.failed ? `${day.failed} failed` : undefined,
          }))}
          format={(value) => plural(value, 'question')}
        />
      ) : (
        <Empty>No questions in this period.</Empty>
      )}
    </Section>
  )
}

function AnswersCard({ report }: { report: Report }) {
  const { outcomes } = report.retrieval
  const total = Object.values(outcomes).reduce((sum, count) => sum + count, 0)
  const order = ['answered', 'not_found', 'withheld', 'failed'] as const
  return (
    <Section
      title="How questions ended"
      description="Not found: the documents did not contain the answer. Withheld: a safety filter stopped it."
    >
      {total === 0 ? (
        <Empty>No questions in this period.</Empty>
      ) : (
        <ul className="space-y-3 text-sm">
          {order.map((outcome) => {
            const count = outcomes[outcome]
            const share = count / total
            return (
              <li key={outcome} className="grid grid-cols-[minmax(0,1fr)_auto] gap-x-3 gap-y-1">
                <span>{OUTCOME_LABELS[outcome]}</span>
                <span className="text-right tabular-nums">
                  {count.toLocaleString('en')}
                  <span className="ml-2 text-xs text-muted-foreground">{formatShare(share)}</span>
                </span>
                <div className="col-span-2 h-2 rounded-full bg-muted" aria-hidden>
                  {count > 0 && (
                    <div
                      className="h-full rounded-full bg-[var(--series-1)]"
                      style={{ width: `${Math.max(share * 100, 1)}%` }}
                    />
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      )}
    </Section>
  )
}

const STAGES: Stage[] = ['retrieval', 'rerank', 'generation', 'total']

function AnswerTimeCard({ report }: { report: Report }) {
  const latency = report.retrieval.latency_ms
  if (latency.total.count === 0) {
    return (
      <Section title="Answer time">
        <Empty>No completed answers in this period.</Empty>
      </Section>
    )
  }
  return (
    <Section
      title="Answer time"
      description="Completed answers. The median is the typical answer; the 95th and 99th percentiles are the slow ones."
    >
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <caption className="sr-only">Answer time by stage</caption>
          <thead className="text-left text-xs text-muted-foreground">
            <tr className="border-b">
              <th scope="col" className="py-2 pr-4 font-medium">
                Stage
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                Median
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                95th
              </th>
              <th scope="col" className="py-2 pr-4 text-right font-medium">
                99th
              </th>
              <th scope="col" className="py-2 text-right font-medium">
                Answers
              </th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {STAGES.map((stage) => {
              const value = latency[stage]
              return (
                <tr
                  key={stage}
                  className={cn('border-b last:border-0', stage === 'total' && 'font-medium')}
                >
                  <th scope="row" className="py-2 pr-4 text-left font-[inherit]">
                    {STAGE_LABELS[stage]}
                    {value.count === 0 && (
                      <span className="ml-2 text-xs font-normal text-muted-foreground">
                        not used
                      </span>
                    )}
                  </th>
                  <td className="py-2 pr-4 text-right">{formatDuration(value.p50)}</td>
                  <td className="py-2 pr-4 text-right">{formatDuration(value.p95)}</td>
                  <td className="py-2 pr-4 text-right">{formatDuration(value.p99)}</td>
                  <td className="py-2 text-right">{value.count.toLocaleString('en')}</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Section>
  )
}

function DocumentsCard({ report }: { report: Report }) {
  const documents = report.documents
  const figures: [string, string][] = [
    ['Uploaded', formatCompact(documents.uploaded)],
    ['Became ready', formatCompact(documents.processed.documents)],
    ['Pages', formatCompact(documents.processed.pages)],
    ['Passages', formatCompact(documents.processed.chunks)],
  ]
  const timing: [string, number | null, number | null][] = [
    ['Processing', documents.processing_ms.p50, documents.processing_ms.p95],
    ['Including the wait', documents.end_to_end_ms.p50, documents.end_to_end_ms.p95],
  ]
  return (
    <Section
      title="Documents"
      description="Statuses are as of now; everything else is for the period."
    >
      <div className="grid gap-6 md:grid-cols-3">
        <div className="space-y-2">
          <h3 className="text-sm font-medium">Status now</h3>
          <dl className="space-y-1.5 text-sm">
            {VISIBLE_STATUSES.map((status) => (
              <div key={status} className="flex items-center gap-2">
                <span className={cn('size-2 rounded-full', STATUS_COLORS[status])} aria-hidden />
                <dt className="text-muted-foreground">{STATUS_LABELS[status]}</dt>
                <dd className="ml-auto tabular-nums">
                  {documents.by_status[status].toLocaleString('en')}
                </dd>
              </div>
            ))}
          </dl>
        </div>
        <div className="space-y-2">
          <h3 className="text-sm font-medium">In the period</h3>
          <dl className="space-y-1.5 text-sm">
            {figures.map(([label, value]) => (
              <div key={label} className="flex">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="ml-auto tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
        </div>
        <div className="space-y-2">
          <h3 className="text-sm font-medium">Processing time</h3>
          {documents.processing_ms.count === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing processed in this period.</p>
          ) : (
            <table className="w-full text-sm">
              <caption className="sr-only">Processing time</caption>
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <td />
                  <th scope="col" className="pb-1 text-right font-medium">
                    Median
                  </th>
                  <th scope="col" className="pb-1 text-right font-medium">
                    95th
                  </th>
                </tr>
              </thead>
              <tbody className="tabular-nums">
                {timing.map(([label, p50, p95]) => (
                  <tr key={label}>
                    <th scope="row" className="py-0.5 text-left font-normal text-muted-foreground">
                      {label}
                    </th>
                    <td className="py-0.5 text-right">{formatDuration(p50)}</td>
                    <td className="py-0.5 text-right">{formatDuration(p95)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
      <div className="mt-6 space-y-2">
        <h3 className="text-sm font-medium">Processing failures</h3>
        {documents.failures.length === 0 ? (
          <p className="text-sm text-muted-foreground">No processing failures in this period.</p>
        ) : (
          <table className="w-full text-sm">
            <caption className="sr-only">Processing failures by error</caption>
            <thead className="text-left text-xs text-muted-foreground">
              <tr className="border-b">
                <th scope="col" className="py-1.5 pr-4 font-medium">
                  Error
                </th>
                <th scope="col" className="py-1.5 text-right font-medium">
                  Failed runs
                </th>
              </tr>
            </thead>
            <tbody>
              {documents.failures.map((failure) => (
                <tr key={failure.error_code} className="border-b last:border-0">
                  <th scope="row" className="py-1.5 pr-4 text-left font-mono text-xs font-normal">
                    {failure.error_code}
                  </th>
                  <td className="py-1.5 text-right tabular-nums">
                    {failure.count.toLocaleString('en')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Section>
  )
}
