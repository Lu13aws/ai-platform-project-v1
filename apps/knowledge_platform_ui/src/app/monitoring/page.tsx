'use client'

import { useEffect, useState } from 'react'
import Link from 'next/link'
import { AlertTriangle, CheckCircle, CircleDashed, OctagonAlert } from 'lucide-react'
import { api, type AgentStatus, type Kpi, type KpiStatus, type MonitoringResponse } from '@/lib/api'
import DailyChart from '@/components/DailyChart'
import PageHeader from '@/components/layout/PageHeader'

const PERIODS = [7, 30, 90]

const STATUS: Record<KpiStatus, { label: string; icon: React.ElementType; style: string }> = {
  good:     { label: 'Good',      icon: CheckCircle,   style: 'bg-green-50 text-green-800' },
  warning:  { label: 'Watch',     icon: AlertTriangle, style: 'bg-amber-50 text-amber-800' },
  critical: { label: 'Act',       icon: OctagonAlert,  style: 'bg-red-50 text-red-800'     },
  none:     { label: 'Not rated', icon: CircleDashed,  style: 'bg-paper text-ink/75'       },
}

const AGENT_STATUS: Record<AgentStatus['status'], KpiStatus> = { ok: 'good', warning: 'warning', unknown: 'none' }
const AGENT_LABEL: Record<AgentStatus['status'], string> = { ok: 'Yes', warning: 'Overdue', unknown: 'Not recorded' }

function StatusTag({ status, label }: { status: KpiStatus; label?: string }) {
  const { label: standard, icon: Icon, style } = STATUS[status]
  return (
    <span className={`inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap px-2 py-0.5 text-sm font-medium ${style}`}>
      <Icon size={14} aria-hidden="true" />
      {label ?? standard}
    </span>
  )
}

const usd = (value: number) => `$${value.toFixed(value > 0 && value < 0.1 ? 4 : 2)}`

const date = (value: string) =>
  new Date(value).toLocaleDateString('en-CH', { day: '2-digit', month: 'short', year: 'numeric' })

function kpiValue({ value, unit }: Kpi): string {
  if (value === null) return '—'
  switch (unit) {
    case 'percent': return `${(value * 100).toFixed(value > 0 && value < 0.1 ? 1 : 0)} %`
    case 'seconds': return `${value.toFixed(1)} s`
    case 'days':    return `${Math.round(value)} ${Math.round(value) === 1 ? 'day' : 'days'}`
    case 'usd':     return usd(value)
    case 'count':   return String(value)
  }
}

function KpiTile({ kpi }: { kpi: Kpi }) {
  return (
    <div className="panel flex flex-col p-4 sm:p-5">
      <h3 className="text-ink/75">{kpi.label}</h3>
      <div className="mb-3 mt-1 flex flex-wrap items-center justify-between gap-2">
        <span className="font-display text-3xl font-extrabold tracking-tight">{kpiValue(kpi)}</span>
        <StatusTag status={kpi.status} />
      </div>
      <p className="text-sm">Target: {kpi.target}</p>
      {kpi.detail && <p className="mt-1 text-sm text-ink/70">{kpi.detail}</p>}
    </div>
  )
}

function Section({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) {
  return (
    <section className="mt-10">
      <h2 className="font-display text-xl font-semibold">{title}</h2>
      {note && <p className="mt-1 text-sm text-ink/70">{note}</p>}
      <div className="mt-4">{children}</div>
    </section>
  )
}

/** Columns whose name is in `numeric` are right-aligned. */
function Table({ head, rows, numeric = [] }: { head: string[]; rows: React.ReactNode[][]; numeric?: string[] }) {
  const align = (i: number) => (numeric.includes(head[i]) ? 'text-right tabular-nums' : 'text-left')
  return (
    <div className="panel overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-ink/15">
            {head.map((h, i) => (
              <th key={h} className={`whitespace-nowrap px-4 py-3 font-semibold text-ink/75 ${align(i)}`}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody className="divide-y divide-ink/15">
          {rows.map((row, r) => (
            <tr key={r}>
              {row.map((cell, i) => <td key={i} className={`px-4 py-3 ${align(i)}`}>{cell}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Report({ data }: { data: MonitoringResponse }) {
  const { daily, consulting } = data
  const days = daily.map((d) => d.day)
  return (
    <>
      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {data.kpis.map((kpi) => <KpiTile key={kpi.id} kpi={kpi} />)}
      </div>

      <Section
        title="Chat usage"
        note={data.measured_since
          ? `${data.requests.toLocaleString('en-CH')} requests in both chats. Measured since ${date(data.measured_since)}, days in UTC.`
          : 'No request has been measured yet.'}
      >
        {data.requests > 0 && (
          <div className="space-y-4">
            <div className="grid gap-4 lg:grid-cols-2">
              <DailyChart
                title="Requests per day"
                days={days}
                series={[
                  { name: 'Answered', color: 'bg-data', values: daily.map((d) => d.answered) },
                  { name: 'No hit', color: 'bg-ink/40', values: daily.map((d) => d.no_hits) },
                  { name: 'Failed', color: 'bg-red-600', values: daily.map((d) => d.errors) },
                ]}
                format={(v) => String(v)}
              />
              <DailyChart
                title="Cost per day (USD, estimate)"
                days={days}
                series={[{ name: 'Cost', color: 'bg-data', values: daily.map((d) => d.cost_usd) }]}
                format={usd}
              />
            </div>
            <details>
              <summary className="cursor-pointer text-sm font-semibold hover:text-data">Show days as a table</summary>
              <div className="mt-3">
                <Table
                  head={['Day', 'Answered', 'No hit', 'Failed', 'Tokens', 'Cost']}
                  numeric={['Answered', 'No hit', 'Failed', 'Tokens', 'Cost']}
                  rows={daily.filter((d) => d.answered + d.no_hits + d.errors > 0).reverse().map((d) => [
                    date(d.day), d.answered, d.no_hits, d.errors, d.tokens.toLocaleString('en-CH'), usd(d.cost_usd),
                  ])}
                />
              </div>
            </details>
            <Table
              head={['Model', 'Requests', 'Input tokens', 'Output tokens', 'Cost']}
              numeric={['Requests', 'Input tokens', 'Output tokens', 'Cost']}
              rows={data.model_usage.map((m) => [
                m.model, m.requests, m.input_tokens.toLocaleString('en-CH'), m.output_tokens.toLocaleString('en-CH'),
                m.cost_usd === null ? 'No price known' : usd(m.cost_usd),
              ])}
            />
          </div>
        )}
      </Section>

      {consulting && (
        <Section
          title="Consulting Accelerator"
          note={consulting.measured_since
            ? `${consulting.calls.toLocaleString('en-CH')} model calls, ${usd(consulting.cost_usd)} estimated. Measured since ${date(consulting.measured_since)}, not part of the figures above.`
            : 'No model call has been measured yet.'}
        >
          {consulting.calls > 0 && (
            <Table
              head={['Step', 'Calls', 'Failed', 'Input tokens', 'Output tokens', 'Cost', 'Median time']}
              numeric={['Calls', 'Failed', 'Input tokens', 'Output tokens', 'Cost', 'Median time']}
              rows={consulting.steps.map((s) => [
                s.step, s.calls, s.errors, s.input_tokens.toLocaleString('en-CH'), s.output_tokens.toLocaleString('en-CH'),
                s.cost_usd === null ? 'No price known' : usd(s.cost_usd), `${s.median_seconds.toFixed(1)} s`,
              ])}
            />
          )}
        </Section>
      )}

      <Section title="Models in use" note={`Shutdown dates checked with the provider on ${date(data.models_checked_on)}`}>
        <Table
          head={['Used for', 'Status', 'Model', 'Shutdown']}
          rows={data.models.map((m) => [
            m.component,
            <StatusTag key="status" status={m.status} />,
            <span key="model" className="whitespace-nowrap">{m.model}</span>,
            !m.checked ? 'Not checked'
              : m.shutdown === null || m.days_left === null ? 'None announced'
              : `${date(m.shutdown)} (${m.days_left < 0 ? 'already shut down' : `in ${m.days_left} days`})`,
          ])}
        />
      </Section>

      <Section title="Open points">
        {data.open_points.length === 0 ? <p>None</p> : (
          <Table
            head={['What', 'Due']}
            rows={data.open_points.map((p) => [p.title, p.due ? date(p.due) : p.note || 'No date'])}
          />
        )}
      </Section>

      <Section title="Agents">
        <Table
          head={['Agent', 'Last run', 'Ran on schedule']}
          rows={data.agents.filter((a) => a.schedule !== 'On-demand').map((a) => [
            a.name,
            a.last_run ? date(a.last_run) : '—',
            <StatusTag key="status" status={AGENT_STATUS[a.status]} label={AGENT_LABEL[a.status]} />,
          ])}
        />
        <Link href="/agents" className="mt-3 inline-block text-sm text-data hover:text-ink">Schedules and details</Link>
      </Section>
    </>
  )
}

export default function MonitoringPage() {
  const [days, setDays] = useState(30)
  const [data, setData] = useState<MonitoringResponse | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    setError(null)
    api.monitoring(days)
      .then((d) => { if (!cancelled) setData(d) })
      .catch((e) => { if (!cancelled) { setData(null); setError(String(e)) } })
    return () => { cancelled = true }
  }, [days])

  return (
    <div className="max-w-6xl p-5 sm:p-8">
      <PageHeader title="Monitoring" text="Do the chats answer well, at what cost, and what needs attention?" />

      <div className="mb-6 flex flex-wrap gap-2" role="group" aria-label="Period">
        {PERIODS.map((p) => (
          <button
            key={p}
            onClick={() => setDays(p)}
            aria-pressed={days === p}
            className={`border px-3 py-1.5 font-display text-sm font-semibold transition-colors ${
              days === p ? 'border-data bg-data text-white' : 'border-ink/30 hover:border-ink'
            }`}
          >
            {p} days
          </button>
        ))}
      </div>

      {error && <div className="error-note">Could not load the monitoring data: {error}</div>}
      {!data && !error && <p className="text-ink/70">Loading…</p>}
      {data && (
        <div className={data.days === days ? '' : 'opacity-50'}>
          <Report data={data} />
        </div>
      )}
    </div>
  )
}
