'use client'

import { useEffect, useState } from 'react'
import { ExternalLink, Filter } from 'lucide-react'
import { api, ReportItem } from '@/lib/api'
import PageHeader from '@/components/layout/PageHeader'

const DOMAINS = ['All', 'Technology', 'Regulatory', 'Competitor']

export default function ReportsPage() {
  const [reports, setReports] = useState<ReportItem[]>([])
  const [filter, setFilter] = useState('All')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.reports()
      .then((r) => setReports(r.reports))
      .catch((e) => setError(String(e)))
  }, [])

  const filtered = filter === 'All' ? reports : reports.filter((r) => r.domain === filter)

  return (
    <div className="p-5 sm:p-8 max-w-5xl">
      <PageHeader title="Reports Center" text="All generated radar reports across domains" />

      {error && (
        <div className="error-note mb-6">
          {error}
        </div>
      )}

      {/* Filter bar */}
      <div className="mb-6 flex flex-wrap items-center gap-2">
        <Filter size={14} className="text-ink/70" />
        {DOMAINS.map((d) => (
          <button
            key={d}
            onClick={() => setFilter(d)}
            className={`border px-3 py-1.5 font-display text-sm font-semibold transition-colors ${
              filter === d ? 'border-data bg-data text-white' : 'border-ink/30 hover:border-ink'
            }`}
          >
            {d}
          </button>
        ))}
        <span className="ml-auto text-sm text-ink/70">{filtered.length} reports</span>
      </div>

      {/* Table */}
      <div className="panel overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-ink/15">
              <th className="text-left px-4 py-3 text-sm font-semibold text-ink/75">Domain</th>
              <th className="text-left px-4 py-3 text-sm font-semibold text-ink/75">Generated</th>
              <th className="text-right px-4 py-3 text-sm font-semibold text-ink/75">Signals</th>
              <th className="text-right px-4 py-3 text-sm font-semibold text-ink/75">Links</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-ink/15">
            {filtered.length === 0 ? (
              <tr>
                <td colSpan={4} className="px-4 py-8 text-center text-ink/70 text-sm">
                  {reports.length === 0 ? 'Loading…' : 'No reports for this filter.'}
                </td>
              </tr>
            ) : (
              filtered.map((r) => (
                <tr key={r.id} className="hover:bg-paper transition-colors">
                  <td className="px-4 py-3">
                    <span className="tag">
                      {r.domain}
                    </span>
                  </td>
                  <td className="whitespace-nowrap px-4 py-3">
                    {new Date(r.generated_at).toLocaleString('en-CH', {
                      day: '2-digit', month: 'short', year: 'numeric',
                      hour: '2-digit', minute: '2-digit',
                    })}
                  </td>
                  <td className="px-4 py-3 text-right text-ink/70 font-mono">
                    {r.signal_count}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <div className="flex items-center justify-end gap-2">
                      {r.s3_key_html && (
                        <a
                          href={`https://ai-platform-documents-dev.s3.eu-central-1.amazonaws.com/${r.s3_key_html}`}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-sm text-data hover:text-ink"
                        >
                          HTML <ExternalLink size={14} />
                        </a>
                      )}
                      {r.s3_key_json && r.s3_key_json !== r.s3_key_html && (
                        <a
                          href={`https://ai-platform-documents-dev.s3.eu-central-1.amazonaws.com/${r.s3_key_json}`}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-sm text-ink/75 hover:text-ink"
                        >
                          JSON <ExternalLink size={14} />
                        </a>
                      )}
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
