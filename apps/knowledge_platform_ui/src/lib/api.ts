const BASE = process.env.NEXT_PUBLIC_API_BASE ?? 'http://localhost:8002'

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${BASE}${path}`, { cache: 'no-store' })
  if (!res.ok) throw new Error(`GET ${path} → ${res.status}`)
  return res.json() as Promise<T>
}

export class RateLimitError extends Error {}

async function post<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    if (res.status === 429) {
      const data = await res.json().catch(() => null)
      throw new RateLimitError(
        data?.detail ?? 'The demo is receiving too many requests right now. Please try again in a moment.'
      )
    }
    throw new Error(`POST ${path} → ${res.status}`)
  }
  return res.json() as Promise<T>
}

// ── Types ─────────────────────────────────────────────────────────────────────

export interface StatsResponse {
  documents_indexed: number
  radar_signals: number
  competitor_signals: number
  regulatory_changes: number
  reports_generated: number
  agents_active: number
  skills_indexed: number
}

export interface ActivityItem {
  type: string
  title: string
  domain: string | null
  timestamp: string
}

export interface RecentActivityResponse {
  items: ActivityItem[]
}

export interface ReportItem {
  id: string
  domain: string
  generated_at: string
  signal_count: number
  s3_key_html: string | null
  s3_key_json: string | null
}

export interface ReportsResponse {
  total: number
  reports: ReportItem[]
}

export interface AgentStatus {
  name: string
  lambda_function: string
  domain: string
  schedule: string
  last_run: string | null
  last_indexed: string | null
  next_run: string
  status: 'ok' | 'warning' | 'unknown'
  last_post_url: string | null
}

export interface AgentsResponse {
  agents: AgentStatus[]
}

export type KpiStatus = 'good' | 'warning' | 'critical' | 'none'

export interface Kpi {
  id: string
  label: string
  value: number | null
  unit: 'percent' | 'days' | 'seconds' | 'usd' | 'count'
  status: KpiStatus
  target: string
  detail: string
}

export interface DailyUsage {
  day: string
  answered: number
  no_hits: number
  errors: number
  tokens: number
  cost_usd: number
}

export interface MonitoringResponse {
  days: number
  measured_since: string | null
  requests: number
  kpis: Kpi[]
  daily: DailyUsage[]
  model_usage: {
    model: string
    requests: number
    input_tokens: number
    output_tokens: number
    cost_usd: number | null
  }[]
  /** Missing until the API is deployed: the UI goes live on its own. */
  consulting?: {
    measured_since: string | null
    calls: number
    cost_usd: number
    steps: {
      step: string
      calls: number
      errors: number
      input_tokens: number
      output_tokens: number
      cost_usd: number | null
      median_seconds: number
    }[]
  }
  models: {
    component: string
    model: string
    shutdown: string | null
    days_left: number | null
    checked: boolean
    status: KpiStatus
  }[]
  models_checked_on: string
  open_points: { title: string; due: string | null; note: string }[]
  agents: AgentStatus[]
}

export interface SkillItem {
  document_id: string
  title: string
  source_uri: string
  category: string
  created_at: string
}

export interface SkillsResponse {
  total: number
  skills: SkillItem[]
}

export interface SourceReference {
  chunk_id: string
  source_uri: string
  score: number | null // null: read from a table, not found by similarity
  excerpt: string
}

export interface QueryResponse {
  answer: string
  sources: SourceReference[]
  model: string
  input_tokens: number
  output_tokens: number
}

// ── API calls ─────────────────────────────────────────────────────────────────

export const api = {
  stats: () => get<StatsResponse>('/api/v1/kp/stats'),
  recent: () => get<RecentActivityResponse>('/api/v1/kp/recent'),
  reports: () => get<ReportsResponse>('/api/v1/kp/reports'),
  agents: () => get<AgentsResponse>('/api/v1/kp/agents'),
  monitoring: (days: number) => get<MonitoringResponse>(`/api/v1/kp/monitoring?days=${days}`),
  skills: () => get<SkillsResponse>('/api/v1/kp/skills'),
  query: (question: string, top_k = 5) =>
    post<QueryResponse>('/api/v1/kp/query', { question, top_k }),
}
