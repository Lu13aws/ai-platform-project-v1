'use client'

import { useEffect, useState } from 'react'
import { Search, ExternalLink } from 'lucide-react'
import { useRouter } from 'next/navigation'
import { api, SkillItem } from '@/lib/api'
import PageHeader from '@/components/layout/PageHeader'

export default function SkillsPage() {
  const [skills, setSkills] = useState<SkillItem[]>([])
  const [search, setSearch] = useState('')
  const [error, setError] = useState<string | null>(null)
  const router = useRouter()

  useEffect(() => {
    api.skills()
      .then((r) => setSkills(r.skills))
      .catch((e) => setError(String(e)))
  }, [])

  const categories = [...new Set(skills.map((s) => s.category))].sort()

  const filtered = skills.filter((s) => {
    if (!search) return true
    const q = search.toLowerCase()
    return s.title.toLowerCase().includes(q) || s.category.toLowerCase().includes(q)
  })

  const grouped = categories.reduce<Record<string, SkillItem[]>>((acc, cat) => {
    const items = filtered.filter((s) => s.category === cat)
    if (items.length > 0) acc[cat] = items
    return acc
  }, {})

  function openInChat(skill: SkillItem) {
    const q = encodeURIComponent(`Tell me about the ${skill.title} skill and its related projects`)
    router.push(`/chat?q=${q}`)
  }

  return (
    <div className="p-5 sm:p-8 max-w-5xl">
      <PageHeader title="Skills Hub" text={`${skills.length} skills indexed from personal-data-engineering-toolkit`} />

      {error && (
        <div className="error-note mb-6">
          {error}
          {skills.length === 0 && (
            <span className="block mt-1 text-ink/70">
              Run <code className="font-mono">uv run python scripts/index_skills.py</code> to index skills first.
            </span>
          )}
        </div>
      )}

      {/* Search */}
      <div className="relative mb-6">
        <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-ink/70" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search skills by name or category…"
          className={`field pl-10 ${search ? 'pr-28' : ''}`}
        />
        {search && (
          <span className="absolute right-3 top-1/2 -translate-y-1/2 text-sm text-ink/70">
            {filtered.length} result{filtered.length !== 1 ? 's' : ''}
          </span>
        )}
      </div>

      {/* Grouped by category */}
      {skills.length === 0 && !error ? (
        <p className="text-sm text-ink/70">Loading…</p>
      ) : Object.keys(grouped).length === 0 ? (
        <p className="text-sm text-ink/70">No skills match your search.</p>
      ) : (
        <div className="space-y-8">
          {Object.entries(grouped).map(([cat, items]) => (
            <div key={cat}>
              <div className="mb-3 flex items-baseline gap-3">
                <h2 className="font-display text-xl font-semibold capitalize">{cat.length <= 3 ? cat.toUpperCase() : cat.replace(/_/g, ' ')}</h2>
                <span className="text-sm text-ink/70">{items.length} skill{items.length !== 1 ? 's' : ''}</span>
              </div>
              <div className="panel overflow-x-auto">
                <table className="w-full text-sm">
                  <tbody className="divide-y divide-ink/15">
                    {items.map((skill) => (
                      <tr key={skill.document_id} className="hover:bg-paper transition-colors">
                        <td className="px-4 py-3 font-medium">
                          {skill.title}
                        </td>
                        <td className="px-4 py-3 hidden max-w-xs truncate font-mono text-sm text-ink/70 sm:table-cell">
                          {skill.source_uri.replace(/\\/g, '/').split('/skills/')[1] ?? skill.source_uri}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <button
                            onClick={() => openInChat(skill)}
                            className="inline-flex items-center gap-1.5 whitespace-nowrap text-sm text-data hover:text-ink transition-colors"
                          >
                            Ask AI <ExternalLink size={14} />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
