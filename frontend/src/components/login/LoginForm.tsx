import { useRef, useState, type FormEvent } from 'react'
import { ArrowRight, KeyRound } from 'lucide-react'
import { gsap, prefersReducedMotion, useGSAP } from '@/lib/gsap'
import { useAppStore } from '@/store/app'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

interface LoginFormProps {
  /** Called when the exit animation is complete; perform the actual store flip here. */
  onExitComplete: () => void
}

export function LoginForm({ onExitComplete }: LoginFormProps) {
  const login = useAppStore((s) => s.login)
  const sessionExpired = useAppStore((s) => s.sessionExpired)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const formRef = useRef<HTMLFormElement>(null)
  const fieldRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const submittedRef = useRef(false)

  useGSAP(
    () => {
      const form = formRef.current
      if (!form) return

      if (prefersReducedMotion()) {
        gsap.set(gsap.utils.toArray('[data-form-item]', form), { opacity: 1, y: 0 })
        inputRef.current?.focus()
        return
      }

      gsap.fromTo(
        gsap.utils.toArray('[data-form-item]', form),
        { opacity: 0, y: 14 },
        {
          opacity: 1,
          y: 0,
          duration: 0.55,
          stagger: 0.08,
          delay: 0.25,
          ease: 'power3.out',
          onComplete: () => inputRef.current?.focus(),
        },
      )
    },
    { scope: formRef },
  )

  const shake = () => {
    if (!prefersReducedMotion() && fieldRef.current) {
      gsap.fromTo(
        fieldRef.current,
        { x: 0 },
        {
          duration: 0.45,
          ease: 'power2.out',
          keyframes: [{ x: -7 }, { x: 7 }, { x: -4 }, { x: 4 }, { x: 0 }],
        },
      )
    }
    inputRef.current?.focus()
  }

  const playExit = () => {
    setSubmitting(true)
    const left = document.getElementById('login-left')
    const right = document.getElementById('login-right')
    if (prefersReducedMotion() || !left || !right) {
      onExitComplete()
      return
    }
    gsap
      .timeline({
        defaults: { duration: 0.6, ease: 'power4.in' },
        onComplete: () => {
          onExitComplete()
        },
      })
      .to(left, { xPercent: -100 }, 0)
      .to(right, { xPercent: 100 }, 0.08)
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (submittedRef.current || submitting) return
    if (username.trim().length === 0 || password.length === 0) {
      setError('Username and access phrase are required')
      shake()
      return
    }
    submittedRef.current = true
    setSubmitting(true)
    void login(username.trim(), password).then((ok) => {
      if (!ok) {
        // Bad credentials (or unreachable backend) — stay on the form and say so.
        setError(useAppStore.getState().loginError ?? 'Login failed — try again')
        shake()
        submittedRef.current = false
        setSubmitting(false)
        return
      }
      playExit()
    })
  }

  return (
    <form
      ref={formRef}
      onSubmit={handleSubmit}
      noValidate
      className="mx-auto flex w-full max-w-[17.5rem] flex-col gap-7"
    >
      <div data-form-item style={prefersReducedMotion() ? undefined : { opacity: 0 }} className="flex flex-col gap-2">
        <span className="flex size-9 items-center justify-center rounded-[7px] border border-border">
          <KeyRound size={15} strokeWidth={1.5} />
        </span>
        <span className="mt-1 font-sans text-sm font-medium tracking-wide">Operator access</span>
        {sessionExpired ? (
          <p role="status" className="text-xs text-foreground">
            Session expired — please log in again.
          </p>
        ) : null}
      </div>

      <div data-form-item style={prefersReducedMotion() ? undefined : { opacity: 0 }} className="flex flex-col gap-2">
        <div ref={fieldRef} className="flex flex-col gap-2">
          <label htmlFor="login-username" className="sr-only">
            Username
          </label>
          <Input
            id="login-username"
            ref={inputRef}
            type="text"
            autoComplete="username"
            placeholder="Username"
            value={username}
            aria-invalid={error != null}
            disabled={submitting}
            onChange={(e) => {
              if (error) setError(null)
              setUsername(e.target.value)
            }}
            className={cn(
              'h-10 font-mono',
              error &&
                'border-foreground! aria-invalid:ring-foreground/20! focus-visible:ring-foreground/30!',
            )}
          />
          <label htmlFor="login-password" className="sr-only">
            Access phrase
          </label>
          <Input
            id="login-password"
            type="password"
            autoComplete="current-password"
            placeholder="Access phrase"
            value={password}
            aria-invalid={error != null}
            disabled={submitting}
            onChange={(e) => {
              if (error) setError(null)
              setPassword(e.target.value)
            }}
            // Strict monochrome screen — error state stays grayscale (overrides
            // the shadcn input's red aria-invalid styling via `!`).
            className={cn(
              'h-10 font-mono',
              error &&
                'border-foreground! aria-invalid:ring-foreground/20! focus-visible:ring-foreground/30!',
            )}
          />
        </div>
        <p className={cn('text-xs text-muted-foreground', error && 'text-foreground')}>
          {error ?? 'Sign in with your operator credentials'}
        </p>
      </div>

      <div data-form-item style={prefersReducedMotion() ? undefined : { opacity: 0 }}>
        <Button type="submit" disabled={submitting} className="h-10 w-full text-sm">
          Enter console
          <ArrowRight size={15} strokeWidth={1.5} data-icon="inline-end" />
        </Button>
      </div>
    </form>
  )
}
