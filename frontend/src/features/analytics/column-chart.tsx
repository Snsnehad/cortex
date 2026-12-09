/**
 * A single-series column chart (TASK-12.10): one column per UTC day, in one hue (the series
 * colour, validated for both themes). Each day's slot is the hover and keyboard target and
 * shows one tooltip; "Show table" gives the same values as a table (the chart's accessible
 * twin). Plain HTML, so it follows the card's width without measuring it.
 */

import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'

import { formatCompact, niceTicks, shortDay } from './report'

export interface ColumnPoint {
  day: string
  value: number
  /** A second line in the tooltip and the table (e.g. "2 failed"). */
  detail?: string
}

/** At most this many day labels under the axis, evenly spread, first and last included. */
const MAX_LABELS = 7

function labelledDays(count: number): Set<number> {
  if (count <= MAX_LABELS) return new Set(Array.from({ length: count }, (_, i) => i))
  const step = (count - 1) / (MAX_LABELS - 1)
  return new Set(Array.from({ length: MAX_LABELS }, (_, i) => Math.round(i * step)))
}

export function ColumnChart({
  label,
  points,
  format,
  tickFormat = formatCompact,
  valueName,
}: {
  /** What is plotted, e.g. "Estimated cost per day" (the chart's and the table's name). */
  label: string
  points: ColumnPoint[]
  /** A value as the tooltip and the table write it. */
  format: (value: number) => string
  /** An axis tick (clean numbers). */
  tickFormat?: (value: number) => string
  /** The table's value column, e.g. "Cost". */
  valueName: string
}) {
  const [active, setActive] = useState<number | null>(null)
  const [table, setTable] = useState(false)
  const ticks = niceTicks(Math.max(...points.map((point) => point.value), 0))
  const top = ticks[ticks.length - 1] || 1
  const labelled = labelledDays(points.length)
  const shown = active === null ? null : points[active]

  return (
    <figure className="space-y-2">
      <div className="flex justify-end">
        <Button variant="ghost" size="sm" onClick={() => setTable((open) => !open)}>
          {table ? 'Show chart' : 'Show table'}
        </Button>
      </div>
      {table ? (
        <div className="max-h-72 overflow-y-auto">
          <table className="w-full text-sm">
            <caption className="sr-only">{label}</caption>
            <thead className="text-left text-xs text-muted-foreground">
              <tr className="border-b">
                <th scope="col" className="py-1.5 pr-4 font-medium">
                  Day (UTC)
                </th>
                <th scope="col" className="py-1.5 text-right font-medium">
                  {valueName}
                </th>
              </tr>
            </thead>
            <tbody>
              {points.map((point) => (
                <tr key={point.day} className="border-b last:border-0">
                  <th scope="row" className="py-1.5 pr-4 text-left font-normal">
                    {shortDay(point.day)}
                  </th>
                  <td className="py-1.5 text-right tabular-nums">
                    {format(point.value)}
                    {point.detail && (
                      <span className="ml-2 text-xs text-muted-foreground">{point.detail}</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="flex gap-2">
          {/* Axis: clean ticks from 0, in text ink. */}
          <div
            className="relative h-48 w-10 shrink-0 text-right text-[11px] text-muted-foreground tabular-nums"
            aria-hidden
          >
            {ticks.map((tick) => (
              <span
                key={tick}
                className="absolute right-0 translate-y-1/2"
                style={{ bottom: `${(tick / top) * 100}%` }}
              >
                {tickFormat(tick)}
              </span>
            ))}
          </div>
          <div className="min-w-0 flex-1">
            <div
              role="list"
              aria-label={label}
              className="relative flex h-48 items-end gap-0.5 border-b border-border"
              onPointerLeave={() => setActive(null)}
            >
              {ticks.slice(1).map((tick) => (
                <div
                  key={tick}
                  className="pointer-events-none absolute inset-x-0 border-t border-border/60"
                  style={{ bottom: `${(tick / top) * 100}%` }}
                  aria-hidden
                />
              ))}
              {points.map((point, index) => (
                <div
                  key={point.day}
                  role="listitem"
                  tabIndex={0}
                  aria-label={`${shortDay(point.day)}: ${format(point.value)}${point.detail ? `, ${point.detail}` : ''}`}
                  className="group relative flex h-full min-w-0 flex-1 items-end justify-center rounded-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onPointerEnter={() => setActive(index)}
                  onFocus={() => setActive(index)}
                  onBlur={() => setActive(null)}
                >
                  {point.value > 0 && (
                    <div
                      className={cn(
                        'w-full max-w-6 rounded-t-[4px] bg-[var(--series-1)] transition-opacity',
                        active !== null && active !== index && 'opacity-60',
                      )}
                      style={{ height: `${Math.max((point.value / top) * 100, 1)}%` }}
                    />
                  )}
                </div>
              ))}
              {shown && active !== null && (
                <div
                  role="status"
                  className="pointer-events-none absolute top-0 z-10 -translate-x-1/2 rounded-md border bg-popover px-2.5 py-1.5 text-xs whitespace-nowrap text-popover-foreground shadow-md"
                  style={{
                    left: `clamp(3rem, ${((active + 0.5) / points.length) * 100}%, calc(100% - 3rem))`,
                  }}
                >
                  <div className="text-sm font-semibold tabular-nums">{format(shown.value)}</div>
                  <div className="text-muted-foreground">
                    {shortDay(shown.day)}
                    {shown.detail && ` · ${shown.detail}`}
                  </div>
                </div>
              )}
            </div>
            <div className="mt-1 flex text-[11px] text-muted-foreground" aria-hidden>
              {points.map((point, index) => (
                <span key={point.day} className="relative min-w-0 flex-1">
                  {labelled.has(index) && (
                    <span className="absolute left-1/2 -translate-x-1/2 whitespace-nowrap">
                      {shortDay(point.day)}
                    </span>
                  )}
                </span>
              ))}
            </div>
            <div className="h-4" aria-hidden />
          </div>
        </div>
      )}
    </figure>
  )
}
