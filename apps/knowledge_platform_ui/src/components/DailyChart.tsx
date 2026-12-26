'use client'

import { useState } from 'react'

export interface Series {
  name: string
  color: string // Tailwind background class
  values: number[]
}

/** Smallest "round" number that is not below the highest day, so the axis ends on a readable value. */
function axisMax(highest: number): number {
  if (highest <= 0) return 1
  const power = 10 ** Math.floor(Math.log10(highest))
  return [1, 2, 5, 10].map((step) => step * power).find((max) => max >= highest * 0.999) ?? highest
}

const dayLabel = (day: string) =>
  new Date(`${day}T00:00:00Z`).toLocaleDateString('en-CH', { day: 'numeric', month: 'short', timeZone: 'UTC' })

/** One stacked column per day. The day under the pointer, or the one reached with the arrow keys, is read out above. */
export default function DailyChart({ title, days, series, format }: {
  title: string
  days: string[]
  series: Series[]
  format: (value: number) => string
}) {
  const [active, setActive] = useState<number | null>(null)
  const totals = days.map((_, i) => series.reduce((sum, s) => sum + s.values[i], 0))
  const max = axisMax(Math.max(...totals))
  const label = (i: number) =>
    `${dayLabel(days[i])}: ${series.map((s) => (series.length > 1 ? `${s.name} ` : '') + format(s.values[i])).join(', ')}`

  function onKeyDown(e: React.KeyboardEvent) {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key]
    if (!step) return
    e.preventDefault()
    setActive((i) => Math.min(days.length - 1, Math.max(0, (i ?? days.length - 1) + (i === null ? 0 : step))))
  }

  return (
    <figure className="panel min-w-0 p-4 sm:p-5">
      <figcaption className="font-display font-semibold">{title}</figcaption>
      <div className="mt-1 min-h-10 text-sm text-ink/75" aria-live="polite">
        {active !== null ? label(active) : series.length > 1 && (
          <ul className="flex flex-wrap gap-x-4">
            {series.map((s) => (
              <li key={s.name} className="flex items-center gap-1.5">
                <span className={`h-2.5 w-2.5 ${s.color}`} aria-hidden="true" />
                {s.name}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div className="flex gap-2">
        <div className="flex h-36 flex-col justify-between text-right text-xs tabular-nums text-ink/70" aria-hidden="true">
          <span className="-translate-y-1/2">{format(max)}</span>
          <span className="translate-y-1/2">{format(0)}</span>
        </div>
        <div
          role="group"
          aria-label={`${title}. Use the arrow keys to read single days, or open the table below.`}
          tabIndex={0}
          onKeyDown={onKeyDown}
          onBlur={() => setActive(null)}
          onPointerLeave={() => setActive(null)}
          className="flex h-36 min-w-0 flex-1 border-b border-t border-b-ink/50 border-t-ink/15"
        >
          {days.map((day, i) => (
            <div
              key={day}
              onPointerEnter={() => setActive(i)}
              onPointerDown={() => setActive(i)}
              className={`flex h-full min-w-0 flex-1 flex-col-reverse items-center gap-px px-px ${active === i ? 'bg-paper' : ''}`}
            >
              {series.map((s) => s.values[i] > 0 && (
                <div key={s.name} className={`w-full max-w-6 ${s.color}`} style={{ height: `${(s.values[i] / max) * 100}%` }} />
              ))}
            </div>
          ))}
        </div>
      </div>
      <div className="mt-1.5 flex justify-between pl-8 text-xs text-ink/70" aria-hidden="true">
        <span>{dayLabel(days[0])}</span>
        <span>{dayLabel(days[days.length - 1])}</span>
      </div>
    </figure>
  )
}
