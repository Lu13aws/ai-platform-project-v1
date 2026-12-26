'use client'

import { useState, useRef, useEffect, Suspense } from 'react'
import { useSearchParams } from 'next/navigation'
import { Send, Loader2, ChevronDown, ChevronRight } from 'lucide-react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { api, QueryResponse, RateLimitError } from '@/lib/api'
import PageHeader from '@/components/layout/PageHeader'

type Message =
  | { role: 'user'; content: string }
  | { role: 'assistant'; response: QueryResponse }

const SUGGESTED = [
  'What does the Regulatory Radar monitor?',
  'Summarize the latest competitor signals',
  'How does this platform avoid re-embedding unchanged documents?',
  'What are the layers of this AI platform?',
  'What is the MVP roadmap for this platform?',
]

function SourcesPanel({ sources }: { sources: QueryResponse['sources'] }) {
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
            <div key={s.chunk_id} className="px-4 py-3">
              <div className="flex items-center gap-2 mb-1">
                <span className="text-sm font-semibold">[{i + 1}]</span>
                <span className="truncate text-sm font-semibold">{s.source_uri}</span>
                {s.score !== null && (
                  <span className="text-sm text-ink/70 ml-auto shrink-0">
                    {(s.score * 100).toFixed(0)}%
                  </span>
                )}
              </div>
              <p className="line-clamp-2 text-sm text-ink/75">{s.excerpt}</p>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

function ChatPageInner() {
  const searchParams = useSearchParams()
  const [messages, setMessages] = useState<Message[]>([])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const bottomRef = useRef<HTMLDivElement>(null)
  const initialQueryFired = useRef(false)

  useEffect(() => {
    const q = searchParams.get('q')
    if (q && !initialQueryFired.current) {
      initialQueryFired.current = true
      submit(q)
    }
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages, loading])

  async function submit(question: string) {
    if (!question.trim() || loading) return
    setInput('')
    setMessages((m) => [...m, { role: 'user', content: question }])
    setLoading(true)
    try {
      const response = await api.query(question)
      setMessages((m) => [...m, { role: 'assistant', response }])
    } catch (e) {
      setMessages((m) => [
        ...m,
        {
          role: 'assistant',
          response: {
            answer: e instanceof RateLimitError ? e.message : `Error: ${String(e)}`,
            sources: [],
            model: '',
            input_tokens: 0,
            output_tokens: 0,
          },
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
        <PageHeader title="AI Chat" text="Ask questions across all indexed knowledge" />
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
                  {msg.response.model && (
                    <p className="text-sm text-ink/70 mt-2">
                      {msg.response.model} · {msg.response.input_tokens + msg.response.output_tokens} tokens
                    </p>
                  )}
                </div>
                <SourcesPanel sources={msg.response.sources} />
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
            placeholder="Ask the Knowledge Hub…"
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

export default function ChatPage() {
  return (
    <Suspense>
      <ChatPageInner />
    </Suspense>
  )
}
