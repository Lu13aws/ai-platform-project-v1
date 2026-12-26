'use client'

import { useEffect, useState, useRef } from 'react'
import { FileText, Zap, BarChart3, Bot, Cpu, TrendingUp } from 'lucide-react'
import { api, StatsResponse, ActivityItem } from '@/lib/api'
import PageHeader from '@/components/layout/PageHeader'

function useCountUp(target: number | undefined, duration = 900): number | undefined {
  const [display, setDisplay] = useState<number | undefined>(undefined)
  const rafRef = useRef<number | null>(null)

  useEffect(() => {
    if (target === undefined) return
    const start = performance.now()
    const from = 0

    const tick = (now: number) => {
      const elapsed = now - start
      const progress = Math.min(elapsed / duration, 1)
      // ease-out cubic
      const eased = 1 - Math.pow(1 - progress, 3)
      setDisplay(Math.round(from + (target - from) * eased))
      if (progress < 1) rafRef.current = requestAnimationFrame(tick)
    }

    rafRef.current = requestAnimationFrame(tick)
    return () => { if (rafRef.current) cancelAnimationFrame(rafRef.current) }
  }, [target, duration])

  return display
}

const TYPE_LABELS: Record<string, string> = {
  document: 'Document ingested',
  radar_signal: 'Tech signal',
  competitor_signal: 'Competitor signal',
  report: 'Report generated',
}

function KpiCard({
  label,
  value,
  icon: Icon,
}: {
  label: string
  value: number | undefined
  icon: React.ElementType
}) {
  const animated = useCountUp(value)
  return (
    <div className="panel p-4 sm:p-5">
      <div className="mb-3 flex items-start justify-between gap-2">
        <span className="text-ink/75">{label}</span>
        <Icon size={18} className="mt-0.5 shrink-0 text-ink/50" aria-hidden="true" />
      </div>
      <div className="font-display text-3xl font-extrabold tracking-tight">
        {animated === undefined ? '—' : animated.toLocaleString()}
      </div>
    </div>
  )
}

function ActivityFeed({ items }: { items: ActivityItem[] }) {
  return (
    <div className="space-y-2">
      {items.slice(0, 15).map((item, i) => (
        <div key={i} className="flex items-start gap-3 border-b border-ink/15 py-3 last:border-0">
          <div className="mt-2 h-1.5 w-1.5 shrink-0 bg-data" />
          <div className="flex-1 min-w-0">
            <p className="truncate">{item.title}</p>
            <p className="mt-0.5 text-sm text-ink/70">
              {[
                item.domain,
                TYPE_LABELS[item.type] ?? item.type,
                new Date(item.timestamp).toLocaleDateString('en-CH', {
                  day: '2-digit', month: 'short', year: 'numeric',
                }),
              ].filter(Boolean).join(' · ')}
            </p>
          </div>
        </div>
      ))}
    </div>
  )
}

export default function DashboardPage() {
  const [stats, setStats] = useState<StatsResponse | undefined>()
  const [activity, setActivity] = useState<ActivityItem[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    api.stats()
      .then((s) => { if (!cancelled) setStats(s) })
      .catch((e) => { if (!cancelled) setError(String(e)) })
    api.recent()
      .then((r) => { if (!cancelled) setActivity(r.items) })
      .catch(() => {})
    return () => { cancelled = true }
  }, [])

  return (
    <div className="p-5 sm:p-8 max-w-6xl">
      <PageHeader title="Dashboard" text="Platform overview with live data from PostgreSQL" />

      {error && (
        <div className="error-note mb-6">
          Could not load stats: {error}
        </div>
      )}

      {/* KPI Grid */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-8">
        <KpiCard label="Documents Indexed" value={stats?.documents_indexed} icon={FileText} />
        <KpiCard label="Skills Indexed" value={stats?.skills_indexed} icon={Cpu} />
        <KpiCard label="Radar Signals" value={stats && stats.radar_signals + stats.competitor_signals + stats.regulatory_changes} icon={Zap} />
        <KpiCard label="Reports Generated" value={stats?.reports_generated} icon={BarChart3} />
        <KpiCard label="Agents Active" value={stats?.agents_active} icon={Bot} />
        <KpiCard label="Tech Signals" value={stats?.radar_signals} icon={TrendingUp} />
        <KpiCard label="Competitor Signals" value={stats?.competitor_signals} icon={TrendingUp} />
        <KpiCard label="Regulatory Changes" value={stats?.regulatory_changes} icon={TrendingUp} />
      </div>

      {/* Recent Activity */}
      <div className="panel p-5 sm:p-6">
        <h2 className="mb-2 font-display text-xl font-semibold">
          Recent Activity
        </h2>
        {activity.length === 0 && !error ? (
          <p className="text-sm text-ink/70">Loading activity…</p>
        ) : (
          <ActivityFeed items={activity} />
        )}
      </div>
    </div>
  )
}
