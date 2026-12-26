import type { Metadata } from 'next'
import { Exo_2, Montserrat } from 'next/font/google'
import './globals.css'
import AppShell from '@/components/layout/AppShell'

// Downloaded at build time and served from our own domain, no request to Google.
const displayFont = Montserrat({ subsets: ['latin'], variable: '--font-display' })
const textFont = Exo_2({ subsets: ['latin'], variable: '--font-text' })

export const metadata: Metadata = {
  title: 'AI Knowledge Platform | bridging data',
  description: 'AI Knowledge Platform — platform.bridging-data.com',
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${displayFont.variable} ${textFont.variable}`}>
      <body className="flex h-dvh flex-col bg-white font-sans text-ink antialiased md:flex-row">
        <AppShell>{children}</AppShell>
      </body>
    </html>
  )
}
