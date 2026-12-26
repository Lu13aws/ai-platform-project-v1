'use client'

import { useState } from 'react'
import { useRouter } from 'next/navigation'
import { Loader2, Eye, EyeOff } from 'lucide-react'
import Logo from '@/components/brand/Logo'
import { platformLogin, platformSignUp, platformConfirmSignUp } from '@/lib/platform-auth'

type Step = 'login' | 'register' | 'verify'

export default function LoginPage() {
  const router = useRouter()
  const [step, setStep] = useState<Step>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [code, setCode] = useState('')
  const [showPw, setShowPw] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  function clearError() { setError(null) }

  async function handleLogin(e: React.FormEvent) {
    e.preventDefault()
    setLoading(true); clearError()
    try {
      await platformLogin(email, password)
      router.replace('/dashboard')
    } catch (err) {
      setError(String(err).replace('Error: ', ''))
    } finally {
      setLoading(false)
    }
  }

  async function handleRegister(e: React.FormEvent) {
    e.preventDefault()
    setLoading(true); clearError()
    try {
      await platformSignUp(email, password)
      setStep('verify')
    } catch (err) {
      setError(String(err).replace('Error: ', ''))
    } finally {
      setLoading(false)
    }
  }

  async function handleVerify(e: React.FormEvent) {
    e.preventDefault()
    setLoading(true); clearError()
    try {
      await platformConfirmSignUp(email, code)
      // Auto-login after verification
      await platformLogin(email, password)
      router.replace('/dashboard')
    } catch (err) {
      setError(String(err).replace('Error: ', ''))
    } finally {
      setLoading(false)
    }
  }

  const emailPwFields = (
    <>
      <div>
        <label className="mb-1.5 block font-semibold">Email</label>
        <input
          type="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@company.com"
          required
          disabled={loading}
          className="field"
        />
      </div>
      <div>
        <label className="mb-1.5 block font-semibold">Password</label>
        <div className="relative">
          <input
            type={showPw ? 'text' : 'password'}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            placeholder="••••••••"
            required
            disabled={loading}
            className="field pr-10"
          />
          <button type="button" onClick={() => setShowPw(!showPw)}
            className="absolute right-3 top-1/2 -translate-y-1/2 text-ink/70 hover:text-ink">
            {showPw ? <EyeOff size={16} /> : <Eye size={16} />}
          </button>
        </div>
      </div>
    </>
  )

  return (
    <div className="min-h-dvh flex items-center justify-center px-4">
      <div className="w-full max-w-sm">

        {/* Branding */}
        <div className="mb-8">
          <Logo className="text-[1.3rem]" />
          <p className="mt-12 font-display font-semibold">AI Knowledge Platform</p>
          <h1 className="display mt-2 text-4xl">
            {step === 'login' && 'Sign in'}
            {step === 'register' && 'Create account'}
            {step === 'verify' && 'Verify your email'}
          </h1>
          <span className="lead-line mt-5" aria-hidden="true" />
          {step === 'login' && (
            <p className="mt-5 text-ink/75">
              Access technology radar, competitor intelligence, and AI chat.
            </p>
          )}
          {step === 'register' && (
            <p className="mt-5 text-ink/75">
              Free access. A verification code will be sent to your email.
            </p>
          )}
          {step === 'verify' && (
            <p className="mt-5 text-ink/75">
              Enter the code sent to <span >{email}</span>
            </p>
          )}
        </div>

        {/* Login form */}
        {step === 'login' && (
          <form onSubmit={handleLogin} className="space-y-4">
            {emailPwFields}
            {error && <ErrorBox msg={error} />}
            <button type="submit" disabled={loading || !email || !password}
              className="btn-solid w-full py-3">
              {loading && <Loader2 size={14} className="animate-spin" />}
              {loading ? 'Signing in…' : 'Sign in'}
            </button>
            <p className="pt-1 text-sm text-ink/70">
              Accounts are created by the platform owner; self-registration is closed.
            </p>
          </form>
        )}

        {/* Register form (unreachable while self-registration is closed) */}
        {step === 'register' && (
          <form onSubmit={handleRegister} className="space-y-4">
            {emailPwFields}
            <p className="text-sm text-ink/70">
              Min. 8 characters, must include uppercase, lowercase, and a number.
            </p>
            {error && <ErrorBox msg={error} />}
            <button type="submit" disabled={loading || !email || !password}
              className="btn-solid w-full py-3">
              {loading && <Loader2 size={14} className="animate-spin" />}
              {loading ? 'Creating account…' : 'Create account'}
            </button>
            <p className="pt-1 text-sm text-ink/70">
              Already have an account?{' '}
              <button type="button" onClick={() => { setStep('login'); clearError() }}
                className="text-data hover:text-ink underline">
                Sign in
              </button>
            </p>
          </form>
        )}

        {/* Verify form */}
        {step === 'verify' && (
          <form onSubmit={handleVerify} className="space-y-4">
            <div>
              <label className="mb-1.5 block font-semibold">Verification code</label>
              <input
                type="text"
                value={code}
                onChange={(e) => setCode(e.target.value.trim())}
                placeholder="123456"
                maxLength={6}
                required
                disabled={loading}
                className="field tracking-widest text-center"
              />
            </div>
            {error && <ErrorBox msg={error} />}
            <button type="submit" disabled={loading || code.length < 6}
              className="btn-solid w-full py-3">
              {loading && <Loader2 size={14} className="animate-spin" />}
              {loading ? 'Verifying…' : 'Verify and sign in'}
            </button>
          </form>
        )}
      </div>
    </div>
  )
}

function ErrorBox({ msg }: { msg: string }) {
  return (
    <p className="error-note">
      {msg}
    </p>
  )
}
