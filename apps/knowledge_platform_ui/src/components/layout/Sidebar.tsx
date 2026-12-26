'use client'

import { useEffect, useRef } from 'react'
import Link from 'next/link'
import { usePathname } from 'next/navigation'
import {
  LayoutDashboard,
  MessageSquare,
  FileText,
  Activity,
  Cpu,
  Linkedin,
  LogOut,
} from 'lucide-react'
import Logo from '@/components/brand/Logo'
import { isCorpAdmin, type PlatformAuth } from '@/lib/platform-auth'

const NAV_PUBLIC = [
  { href: '/dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { href: '/chat',      label: 'AI Chat',   icon: MessageSquare   },
  { href: '/reports',   label: 'Reports',   icon: FileText        },
  { href: '/monitoring',label: 'Monitoring',icon: Activity        },
  { href: '/skills',    label: 'Skills Hub',icon: Cpu             },
]

const NAV_ADMIN = [
  { href: '/linkedin',  label: 'LinkedIn',  icon: Linkedin        },
  // Corp Chat (/corp) is hidden: its database is deleted between demos (scripts/corp_db_up.py
  // restores it in ~6 min). The page still works by URL for admins once the database is up.
]

interface SidebarProps {
  auth?: PlatformAuth | null
  email?: string
  onLogout?: () => void
}

export default function Sidebar({ auth, email, onLogout }: SidebarProps) {
  // trailingSlash: true makes /chat -> /chat/
  const pathname = usePathname().replace(/(.)\/$/, '$1')
  const activeLink = useRef<HTMLAnchorElement>(null)

  // On phones the menu is one scrolling row: keep the current page visible in it.
  useEffect(() => {
    activeLink.current?.scrollIntoView({ block: 'nearest', inline: 'center' })
  }, [pathname])

  const admin = auth ? isCorpAdmin(auth) : false
  const nav = admin ? [...NAV_PUBLIC, ...NAV_ADMIN] : NAV_PUBLIC

  return (
    <aside className="flex shrink-0 flex-col border-b border-ink/15 bg-white md:w-60 md:border-b-0 md:border-r">
      {/* Logo */}
      <div className="flex items-end justify-between gap-4 px-5 py-4 md:flex-col md:items-start md:py-6">
        <Logo className="text-[1.1rem] md:text-[1.3rem]" />
        <span className="font-display text-sm font-semibold">AI Knowledge Platform</span>
      </div>

      {/* Nav */}
      <nav aria-label="Main menu" className="flex overflow-x-auto px-2 md:flex-1 md:flex-col md:px-0 md:py-2">
        {nav.map(({ href, label, icon: Icon }) => {
          const active = pathname === href
          return (
            <Link
              key={href}
              ref={active ? activeLink : undefined}
              href={href}
              aria-current={active ? 'page' : undefined}
              className={`flex shrink-0 items-center gap-3 whitespace-nowrap border-b-4 px-3 py-3 font-display text-sm font-semibold transition-colors focus-visible:-outline-offset-2 md:border-b-0 md:border-l-4 md:px-4 ${
                active ? 'border-data text-data' : 'border-transparent hover:text-data'
              }`}
            >
              <Icon size={16} className="hidden md:block" aria-hidden="true" />
              {label}
            </Link>
          )
        })}
      </nav>

      {/* User + Logout */}
      <div className="flex items-center justify-between gap-4 px-5 py-2 text-sm text-ink/75 md:block md:space-y-2 md:border-t md:border-ink/15 md:py-4">
        {email && (
          <p className="truncate" title={email}>{email}</p>
        )}
        {onLogout && (
          <button
            onClick={onLogout}
            className="flex shrink-0 items-center gap-2 transition-colors hover:text-data"
          >
            <LogOut size={14} />
            Sign out
          </button>
        )}
      </div>
    </aside>
  )
}
