'use client'

import { useState, useEffect } from 'react'
import { Loader2, RefreshCw, Send, Trash2, Copy, Check, Pencil, X, ExternalLink, Linkedin, ShieldOff } from 'lucide-react'
import PageHeader from '@/components/layout/PageHeader'
import { getPlatformAuth, isCorpAdmin, type PlatformAuth } from '@/lib/platform-auth'

const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? ''

interface Post {
  id: string
  domain: string
  angle: string
  company: string
  content: string
  status: string
  linkedin_post_url: string | null
  posted_at: string | null
  created_at: string
}

async function apiFetch(path: string, auth: PlatformAuth, options?: RequestInit) {
  const res = await fetch(`${API_BASE}/api/v1/kp${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(options?.headers ?? {}),
      Authorization: `Bearer ${auth.idToken}`,
    },
  })
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw new Error(err.detail ?? `HTTP ${res.status}`)
  }
  return res.json()
}

// ── Status badge ──────────────────────────────────────────────────────────────

function StatusBadge({ status }: { status: string }) {
  const styles: Record<string, string> = {
    draft:     'bg-amber-50 text-amber-800',
    published: 'bg-green-50 text-green-800',
    rejected:  'bg-red-50 text-red-800',
  }
  return (
    <span className={`px-2 py-0.5 text-sm font-medium ${styles[status] ?? 'bg-paper text-ink/75'}`}>
      {status}
    </span>
  )
}

// ── Copy button ───────────────────────────────────────────────────────────────

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false)
  function copy() {
    navigator.clipboard.writeText(text)
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }
  return (
    <button onClick={copy} title="Copy to clipboard"
      className="btn-quiet">
      {copied ? <Check size={14} className="text-green-800" /> : <Copy size={14} />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  )
}

// ── Post card ─────────────────────────────────────────────────────────────────

function PostCard({ post, auth, onUpdate, onRemove }: {
  post: Post
  auth: PlatformAuth
  onUpdate: (updated: Post) => void
  onRemove: (id: string) => void
}) {
  const [editing, setEditing] = useState(false)
  const [editContent, setEditContent] = useState(post.content)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function run(action: string, fn: () => Promise<Post | null>) {
    setBusy(action)
    setError(null)
    try {
      const result = await fn()
      if (result) onUpdate(result)
    } catch (e) {
      setError(String(e).replace('Error: ', ''))
    } finally {
      setBusy(null)
    }
  }

  async function handleEdit() {
    await run('edit', async () => {
      const data = await apiFetch(`/linkedin/${post.id}`, auth, {
        method: 'PATCH',
        body: JSON.stringify({ content: editContent }),
      })
      setEditing(false)
      return data
    })
  }

  async function handleRegenerate() {
    await run('regenerate', () =>
      apiFetch(`/linkedin/${post.id}/regenerate`, auth, { method: 'POST' })
    )
  }

  async function handlePublish() {
    await run('publish', async () => {
      const data = await apiFetch(`/linkedin/${post.id}/publish`, auth, { method: 'POST' })
      if (data.status === 'published') return { ...post, ...data }
      throw new Error(data.message)
    })
  }

  async function handleReject() {
    setBusy('reject')
    setError(null)
    try {
      await apiFetch(`/linkedin/${post.id}`, auth, { method: 'DELETE' })
      onRemove(post.id)
    } catch (e) {
      setError(String(e).replace('Error: ', ''))
      setBusy(null)
    }
  }

  const isDraft = post.status === 'draft'
  const isPublished = post.status === 'published'

  return (
    <div className="panel p-5 sm:p-6 space-y-4">
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-1">
          <div className="flex items-center gap-2 flex-wrap">
            <StatusBadge status={post.status} />
            <span className="tag">{post.domain}</span>
            <span className="tag">{post.angle}</span>
          </div>
          <p className="font-semibold">{post.company}</p>
          <p className="text-sm text-ink/70">
            {new Date(post.created_at).toLocaleDateString('de-CH', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' })}
          </p>
        </div>
        {isPublished && post.linkedin_post_url && (
          <a href={post.linkedin_post_url} target="_blank" rel="noopener noreferrer"
            className="inline-flex shrink-0 items-center gap-1.5 text-sm text-data hover:text-ink">
            <ExternalLink size={14} /> View on LinkedIn
          </a>
        )}
      </div>

      {/* Content */}
      {editing ? (
        <div className="space-y-2">
          <textarea
            value={editContent}
            onChange={(e) => setEditContent(e.target.value)}
            rows={12}
            className="field resize-y leading-relaxed"
          />
          <div className="flex gap-2">
            <button onClick={handleEdit} disabled={busy !== null}
              className="btn-solid">
              {busy === 'edit' ? <Loader2 size={14} className="animate-spin" /> : <Check size={14} />}
              Save
            </button>
            <button onClick={() => { setEditing(false); setEditContent(post.content) }}
              className="btn-quiet">
              <X size={14} /> Cancel
            </button>
          </div>
        </div>
      ) : (
        <pre className="max-h-80 overflow-y-auto whitespace-pre-wrap bg-paper px-4 py-4 font-sans leading-relaxed">
          {post.content}
        </pre>
      )}

      {/* Error */}
      {error && (
        <p className="error-note">{error}</p>
      )}

      {/* Actions */}
      {!editing && (
        <div className="flex gap-2 flex-wrap">
          <CopyButton text={post.content} />

          {isDraft && (
            <>
              <button onClick={() => { setEditing(true); setEditContent(post.content) }}
                className="btn-quiet">
                <Pencil size={14} /> Edit
              </button>

              <button onClick={handleRegenerate} disabled={busy !== null}
                className="btn-quiet">
                {busy === 'regenerate' ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
                Regenerate
              </button>

              <button onClick={handlePublish} disabled={busy !== null}
                className="btn-solid">
                {busy === 'publish' ? <Loader2 size={14} className="animate-spin" /> : <Send size={14} />}
                Publish
              </button>

              <button onClick={handleReject} disabled={busy !== null}
                className="btn-danger">
                {busy === 'reject' ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                Reject
              </button>
            </>
          )}
        </div>
      )}
    </div>
  )
}

// ── Filter tabs ───────────────────────────────────────────────────────────────

const FILTERS = [
  { label: 'Drafts', value: 'draft' },
  { label: 'Published', value: 'published' },
  { label: 'Rejected', value: 'rejected' },
  { label: 'All', value: '' },
]

// ── Page ──────────────────────────────────────────────────────────────────────

export default function LinkedInPage() {
  const [auth, setAuth] = useState<PlatformAuth | null | undefined>(undefined)
  const [posts, setPosts] = useState<Post[]>([])
  const [filter, setFilter] = useState('draft')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const stored = getPlatformAuth()
    setAuth(stored && isCorpAdmin(stored) ? stored : null)
  }, [])

  useEffect(() => {
    if (auth) load()
  }, [filter, auth])

  async function load() {
    if (!auth) return
    setLoading(true)
    setError(null)
    try {
      const params = filter ? `?status=${filter}` : ''
      const data = await apiFetch(`/linkedin${params}`, auth)
      setPosts(data.posts)
    } catch (e) {
      setError(String(e).replace('Error: ', ''))
    } finally {
      setLoading(false)
    }
  }

  function handleUpdate(updated: Post) {
    setPosts((prev) => prev.map((p) => (p.id === updated.id ? updated : p)))
  }

  function handleRemove(id: string) {
    setPosts((prev) => prev.filter((p) => p.id !== id))
  }

  // Hydrating
  if (auth === undefined) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader2 size={20} className="animate-spin text-ink/70" />
      </div>
    )
  }

  // Not admin
  if (!auth) {
    return (
      <div className="flex flex-col items-center justify-center h-full gap-3 text-ink/70">
        <ShieldOff size={32} />
        <p className="text-sm">Access restricted — admin only.</p>
      </div>
    )
  }

  const draftCount = posts.filter((p) => p.status === 'draft').length

  return (
    <div className="max-w-3xl p-5 sm:p-8">
      {/* Header */}
      <div className="flex items-start justify-between gap-4">
        <PageHeader title="LinkedIn Review" text="Review AI-generated posts before publishing" />
        <button onClick={load} disabled={loading}
          className="btn-quiet">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          Refresh
        </button>
      </div>

      {/* Filter tabs */}
      <div className="flex gap-1 mb-6 border-b border-ink/15">
        {FILTERS.map(({ label, value }) => (
          <button
            key={value}
            onClick={() => setFilter(value)}
            className={`-mb-px border-b-4 px-3 py-2 font-display text-sm font-semibold transition-colors sm:px-4 ${
              filter === value
                ? 'border-data text-data'
                : 'border-transparent hover:text-data'
            }`}
          >
            {label}
            {value === 'draft' && draftCount > 0 && filter !== 'draft' && (
              <span className="ml-1.5 bg-paper px-1.5 py-0.5 text-xs">
                {draftCount}
              </span>
            )}
          </button>
        ))}
      </div>

      {/* Content */}
      {loading ? (
        <div className="flex items-center justify-center py-16">
          <Loader2 size={20} className="animate-spin text-ink/70" />
        </div>
      ) : error ? (
        <p className="error-note">{error}</p>
      ) : posts.length === 0 ? (
        <div className="text-center py-16 text-ink/70">
          <Linkedin size={32} className="mx-auto mb-3 opacity-30" />
          <p className="text-sm">No {filter || ''} posts found.</p>
          {filter === 'draft' && (
            <p className="mt-1 text-sm">The Content Creator Lambda generates a new draft every Tuesday at 08:30 UTC.</p>
          )}
        </div>
      ) : (
        <div className="space-y-4">
          {posts.map((post) => (
            <PostCard key={post.id} post={post} auth={auth} onUpdate={handleUpdate} onRemove={handleRemove} />
          ))}
        </div>
      )}
    </div>
  )
}
