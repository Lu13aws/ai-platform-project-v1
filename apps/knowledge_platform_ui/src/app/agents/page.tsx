'use client'

import { useEffect, useState } from 'react'
import { CheckCircle, AlertTriangle, HelpCircle, Clock, ExternalLink } from 'lucide-react'
import { api, AgentStatus } from '@/lib/api'
import PageHeader from '@/components/layout/PageHeader'

const STATUS_CONFIG = {
  ok:      { icon: CheckCircle,   style: 'bg-green-50 text-green-800', label: 'OK'      },
  warning: { icon: AlertTriangle, style: 'bg-amber-50 text-amber-800', label: 'Warning' },
  unknown: { icon: HelpCircle,    style: 'bg-paper text-ink/75',      label: 'Unknown' },
}

function AgentCard({ agent }: { agent: AgentStatus }) {
  const cfg = STATUS_CONFIG[agent.status]
  const Icon = cfg.icon

  return (
    <div className="panel p-5">
      <div className="mb-4 flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="font-display font-semibold">{agent.name}</h3>
          <p className="mt-0.5 text-sm text-ink/70">
            {agent.domain}
          </p>
        </div>
        <span className={`inline-flex items-center shrink-0 gap-1.5 px-2 py-0.5 text-sm font-medium ${cfg.style}`}>
          <Icon size={14} />
          {cfg.label}
        </span>
      </div>

      <div className="space-y-2 text-sm">
        <div className="flex items-center justify-between gap-4">
          <span className="text-ink/70">Lambda</span>
          <span className="break-all text-right font-mono text-xs">{agent.lambda_function}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-ink/70">Schedule</span>
          <span >{agent.schedule}</span>
        </div>
        <div className="flex items-center justify-between">
          <span className="text-ink/70">Last run</span>
          <span >
            {agent.last_run
              ? new Date(agent.last_run).toLocaleDateString('en-CH', {
                  day: '2-digit', month: 'short', year: 'numeric',
                })
              : '—'}
          </span>
        </div>
        {agent.last_indexed !== undefined && agent.last_indexed !== null && (
          <div className="flex items-center justify-between">
            <span className="text-ink/70">Indexed</span>
            <span >
              {new Date(agent.last_indexed).toLocaleDateString('en-CH', {
                day: '2-digit', month: 'short', year: 'numeric',
              })}
            </span>
          </div>
        )}
      </div>

      <div className="mt-4 pt-3 border-t border-ink/15 space-y-2">
        <div className="flex items-center gap-1.5 text-sm text-ink/70">
          <Clock size={14} />
          Next: {agent.next_run}
        </div>
        {agent.last_post_url && (
          <a
            href={agent.last_post_url}
            target="_blank"
            rel="noopener noreferrer"
            className="flex items-center gap-1.5 text-sm text-data hover:text-ink transition-colors"
          >
            <ExternalLink size={14} />
            View last LinkedIn post
          </a>
        )}
      </div>
    </div>
  )
}

export default function AgentsPage() {
  const [agents, setAgents] = useState<AgentStatus[]>([])
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.agents()
      .then((r) => setAgents(r.agents))
      .catch((e) => setError(String(e)))
  }, [])

  const okCount = agents.filter((a) => a.status === 'ok').length
  const warnCount = agents.filter((a) => a.status === 'warning').length

  return (
    <div className="p-5 sm:p-8 max-w-5xl">
      <PageHeader title="Agent Center" text="All Lambda functions. The status comes from the last generated report." />

      {error && (
        <div className="error-note mb-6">
          {error}
        </div>
      )}

      {agents.length > 0 && (
        <div className="mb-6 flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
          <span className="flex items-center gap-1.5 text-green-800">
            <CheckCircle size={14} /> {okCount} OK
          </span>
          {warnCount > 0 && (
            <span className="flex items-center gap-1.5 text-amber-800">
              <AlertTriangle size={14} /> {warnCount} Warning
            </span>
          )}
          <span className="text-ink/70 sm:ml-auto">
            Status: OK = last report &lt; 8 days ago
          </span>
        </div>
      )}

      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {agents.length === 0 && !error ? (
          <p className="text-sm text-ink/70 col-span-3">Loading…</p>
        ) : (
          agents.map((a) => <AgentCard key={a.lambda_function} agent={a} />)
        )}
      </div>
    </div>
  )
}
