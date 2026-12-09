/**
 * The analytics page's data (TASK-12.10, on TASK-13.01's endpoints; ADR-053): the period
 * presets, filling days without data, and numbers as people read them. Days are UTC days.
 */

import type { Schemas } from '@/api'

export type UsageReport = Schemas['UsageReportOut']
export type DocumentsReport = Schemas['DocumentsReportOut']
export type RetrievalReport = Schemas['RetrievalReportOut']
export type Stage = keyof RetrievalReport['latency_ms']

export interface Report {
  usage: UsageReport
  documents: DocumentsReport
  retrieval: RetrievalReport
}

export const PERIODS = [7, 30, 90] as const
export type Period = (typeof PERIODS)[number]
export const DEFAULT_PERIOD: Period = 30

/** `?days=` → a known period, anything else → the default. */
export function parsePeriod(value: string | null): Period {
  const days = Number(value)
  return (PERIODS as readonly number[]).includes(days) ? (days as Period) : DEFAULT_PERIOD
}

const DAY_MS = 86_400_000

/** The last `days` UTC days up to `now`, both ends inclusive (ISO dates). */
export function periodRange(days: Period, now: Date = new Date()): { from: string; to: string } {
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  return { from: isoDay(today - (days - 1) * DAY_MS), to: isoDay(today) }
}

function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10)
}

/** Every ISO day from `from` to `to`, inclusive. */
export function daysBetween(from: string, to: string): string[] {
  const days: string[] = []
  for (let ms = Date.parse(from); ms <= Date.parse(to); ms += DAY_MS) days.push(isoDay(ms))
  return days
}

/** "7 Dec": a UTC day, written without converting it to the user's time zone. */
export function shortDay(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString('en-GB', {
    day: 'numeric',
    month: 'short',
    timeZone: 'UTC',
  })
}

export interface DayUsage {
  day: string
  cost: number
  tokens: number
  events: number
}

/** Usage per day over the whole range, days without usage at zero. */
export function usageByDay(report: UsageReport): DayUsage[] {
  const byDay = new Map(
    daysBetween(report.range.from, report.range.to).map((day) => [
      day,
      { day, cost: 0, tokens: 0, events: 0 },
    ]),
  )
  for (const point of report.series) {
    const entry = byDay.get(point.period)
    if (!entry) continue
    entry.cost += Number(point.cost_usd)
    entry.tokens += point.input_tokens + point.output_tokens
    entry.events += point.events
  }
  return [...byDay.values()]
}

export interface UsageLine {
  eventType: UsageReport['series'][number]['event_type']
  model: string
  events: number
  inputTokens: number
  outputTokens: number
  cost: number
}

/** Usage over the range per kind of call and model: the most expensive first, then the most
 * tokens, then by name. */
export function usageByKind(report: UsageReport): UsageLine[] {
  const lines = new Map<string, UsageLine>()
  for (const point of report.series) {
    const key = `${point.event_type} ${point.model}`
    const line = lines.get(key) ?? {
      eventType: point.event_type,
      model: point.model,
      events: 0,
      inputTokens: 0,
      outputTokens: 0,
      cost: 0,
    }
    line.events += point.events
    line.inputTokens += point.input_tokens
    line.outputTokens += point.output_tokens
    line.cost += Number(point.cost_usd)
    lines.set(key, line)
  }
  const tokens = (line: UsageLine) => line.inputTokens + line.outputTokens
  return [...lines.values()].sort(
    (a, b) =>
      b.cost - a.cost ||
      tokens(b) - tokens(a) ||
      EVENT_LABELS[a.eventType].localeCompare(EVENT_LABELS[b.eventType]) ||
      a.model.localeCompare(b.model),
  )
}

export const EVENT_LABELS: Record<UsageLine['eventType'], string> = {
  LLM_COMPLETION: 'Answers',
  QUERY_REWRITE: 'Follow-up rewriting',
  QUERY_EMBEDDING: 'Question embedding',
  DOC_EMBEDDING: 'Document embedding',
  RERANK: 'Reranking',
}

export interface DayQuestions {
  day: string
  questions: number
  failed: number
}

/** Questions per day over the whole range, days without questions at zero. */
export function questionsByDay(report: RetrievalReport): DayQuestions[] {
  const known = new Map(report.questions_per_day.map((entry) => [entry.day, entry]))
  return daysBetween(report.range.from, report.range.to).map((day) => ({
    day,
    questions: known.get(day)?.questions ?? 0,
    failed: known.get(day)?.failed ?? 0,
  }))
}

export const STAGE_LABELS: Record<Stage, string> = {
  retrieval: 'Searching the documents',
  rerank: 'Reranking',
  generation: 'Writing the answer',
  total: 'Total',
}

export const OUTCOME_LABELS: Record<keyof RetrievalReport['outcomes'], string> = {
  answered: 'Answered',
  not_found: 'Not found in the documents',
  withheld: 'Withheld',
  failed: 'Failed',
}

// --- numbers -----------------------------------------------------------------------------

/** "$12.35", "$0.0025", "$0.00"; below a hundredth of a cent, "<$0.0001". */
export function formatCost(usd: number): string {
  if (usd === 0) return '$0.00'
  if (usd < 0.0001) return '<$0.0001'
  if (usd < 0.01) return `$${usd.toFixed(4).replace(/0+$/, '')}`
  return `$${usd.toLocaleString('en', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

/** "340 ms", "1.2 s", "12 s", "3.1 min", "18.8 h"; null → "–". */
export function formatDuration(ms: number | null): string {
  if (ms === null) return '–'
  if (ms < 1000) return `${ms} ms`
  // Each unit up to where rounding would print the next one ("60 s" is "1.0 min").
  const seconds = ms / 1000
  if (seconds < 9.95) return `${seconds.toFixed(1)} s`
  if (seconds < 59.5) return `${Math.round(seconds)} s`
  const minutes = seconds / 60
  if (minutes < 59.95) return `${minutes.toFixed(1)} min`
  return `${(minutes / 60).toFixed(1)} h`
}

/** 0.2 → "20%", 0.123 → "12.3%", null → "–". */
export function formatShare(share: number | null): string {
  if (share === null) return '–'
  const percent = share * 100
  return `${Number.isInteger(percent) ? percent : percent.toFixed(1)}%`
}

/** 950, "12.9K", "4.2M": axis ticks and large counts. */
export function formatCompact(value: number): string {
  return value < 10_000
    ? value.toLocaleString('en')
    : new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

/** Clean axis ticks from 0 to at least `max`: steps of 1, 2 or 5 × 10ⁿ, four steps at most. */
export function niceTicks(max: number): number[] {
  if (max <= 0) return [0]
  const rough = max / 4
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  const step = [1, 2, 5, 10].map((m) => m * magnitude).find((s) => s >= rough) ?? rough
  const ticks: number[] = []
  for (let i = 0; ticks.length === 0 || ticks[ticks.length - 1] < max; i++) {
    ticks.push(Number((i * step).toPrecision(12)))
  }
  return ticks
}
