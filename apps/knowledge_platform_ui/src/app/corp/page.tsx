'use client'

import { useState, useRef, useEffect } from 'react'
import { Send, Loader2, ShieldOff, ChevronDown, ChevronRight } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { getPlatformAuth, isCorpAdmin, type PlatformAuth } from '@/lib/platform-auth'
import PageHeader from '@/components/layout/PageHeader'
import { corpQuery, type CorpQueryResponse } from '@/lib/corp-api'

// ── Sources panel ──────────────────────────────────────────────────────────────

function CorpSourcesPanel({ sources }: { sources: CorpQueryResponse['sources'] }) {
  const [open, setOpen] = useState(false)
  if (sources.length === 0) return null
  return (
    <div className="mt-2 border border-ink/15">
      <button
        onClick={() => setOpen(!open)}
        className="w-full flex items-center justify-between px-4 py-2 text-sm font-semibold hover:text-data"
      >
        <span>{sources.length} source{sources.length !== 1 ? 's' : ''}</span>
        {open ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
      </button>
      {open && (
        <div className="divide-y divide-ink/15 border-t border-ink/15">
          {sources.map((s, i) => (
            <div key={i} className="px-4 py-3">
              <div className="flex items-center gap-2">
                <span className="text-sm font-semibold">[{i + 1}]</span>
                <span className="truncate text-sm font-semibold">{s.source_uri}</span>
                <span className="text-sm text-ink/70 ml-auto shrink-0">
                  {(s.similarity * 100).toFixed(0)}%
                </span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// ── Corp chat ──────────────────────────────────────────────────────────────────

type ChatMessage =
  | { role: 'user'; content: string }
  | { role: 'assistant'; response: CorpQueryResponse }

const SUGGESTED = [
  'What is the current status of Phase 6?',
  'What compliance frameworks are required for Phase 6?',
  'Which agents are deployed and what do they do?',
  'What are the data retention policies for each application?',
]

function CorpChat({ auth }: { auth: PlatformAuth }) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, loading])

  async function submit(question: string) {
    if (!question.trim() || loading) return
    setInput('')
    setMessages((m) => [...m, { role: 'user', content: question }])
    setLoading(true)
    try {
      const response = await corpQuery(question, auth.idToken)
      setMessages((m) => [...m, { role: 'assistant', response }])
    } catch (e) {
      setMessages((m) => [
        ...m,
        {
          role: 'assistant',
          response: { answer: `Error: ${String(e)}`, sources: [], user_id: '' },
        },
      ])
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex h-full max-w-4xl flex-col">
      {/* Header */}
      <div className="px-5 pt-6 sm:px-8 sm:pt-8">
        <PageHeader title="Corporate Chat" text={`Private documents, signed in as ${auth.email}`} />
      </div>

      {/* Messages */}
      <div className="flex-1 space-y-6 overflow-y-auto px-5 py-2 sm:px-8">
        {messages.length === 0 && (
          <div className="space-y-3">
            <p className="mb-4 font-semibold">Suggested questions:</p>
            {SUGGESTED.map((q) => (
              <button
                key={q}
                onClick={() => submit(q)}
                className="block w-full border border-ink/15 px-4 py-3 text-left transition-colors hover:border-data hover:text-data"
              >
                {q}
              </button>
            ))}
          </div>
        )}

        {messages.map((msg, i) => (
          <div key={i}>
            {msg.role === 'user' ? (
              <div className="flex justify-end">
                <div className="max-w-lg bg-data px-4 py-3 text-white">
                  <p className="break-words">{msg.content}</p>
                </div>
              </div>
            ) : (
              <div className="max-w-3xl">
                <div className="bg-paper px-5 py-4">
                  <div className="answer">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{msg.response.answer}</ReactMarkdown>
                  </div>
                </div>
                <CorpSourcesPanel sources={msg.response.sources} />
              </div>
            )}
          </div>
        ))}

        {loading && (
          <div className="flex items-center gap-2 text-sm text-ink/70">
            <Loader2 size={14} className="animate-spin" />
            Thinking…
          </div>
        )}

        <div ref={bottomRef} />
      </div>

      {/* Input */}
      <div className="border-t border-ink/15 px-5 py-4 sm:px-8">
        <div className="flex gap-3">
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && !e.shiftKey && submit(input)}
            placeholder="Ask about private corporate documents…"
            className="field flex-1"
            disabled={loading}
          />
          <button
            onClick={() => submit(input)}
            disabled={loading || !input.trim()}
            className="btn-solid px-5"
            aria-label="Send"
          >
            <Send size={16} />
          </button>
        </div>
      </div>
    </div>
  )
}

// ── Page ───────────────────────────────────────────────────────────────────────

export default function CorpPage() {
  const [auth, setAuth] = useState<PlatformAuth | null | undefined>(undefined)

  useEffect(() => {
    setAuth(getPlatformAuth())
  }, [])

  // Still hydrating
  if (auth === undefined) {
    return (
      <div className="flex items-center justify-center h-full">
        <Loader2 size={20} className="animate-spin text-ink/70" />
      </div>
    )
  }

  // Not in corp-admins group
  if (!auth || !isCorpAdmin(auth)) {
    return (
      <div className="flex flex-col items-center justify-center h-full gap-4 px-8">
        <ShieldOff size={40} className="text-ink/70" />
        <h2 className="text-lg font-semibold">Access Restricted</h2>
        <p className="text-sm text-ink/70 text-center max-w-sm">
          Corporate Chat is available to authorised administrators only.
          Contact the platform owner to request access.
        </p>
      </div>
    )
  }

  return <CorpChat auth={auth} />
}
