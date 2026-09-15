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
  const [password, setPassword] = useState('')
  const [error, setError] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const formRef = useRef<HTMLFormElement>(null)
  const fieldRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const submittedRef = useRef(false)
  const loginFiredRef = useRef(false)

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

  const fireLoginOnce = () => {
    if (loginFiredRef.current) return
    loginFiredRef.current = true
    login(password)
  }

  const playExit = () => {
    setSubmitting(true)
    const left = document.getElementById('login-left')
    const right = document.getElementById('login-right')
    if (prefersReducedMotion() || !left || !right) {
      fireLoginOnce()
      onExitComplete()
      return
    }
    gsap
      .timeline({
        defaults: { duration: 0.6, ease: 'power4.in' },
        onComplete: () => {
          fireLoginOnce()
          onExitComplete()
        },
      })
      .to(left, { xPercent: -100 }, 0)
      .to(right, { xPercent: 100 }, 0.08)
      .add(() => fireLoginOnce(), 0.25)
  }

  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    if (submittedRef.current) return
    if (password.trim().length === 0) {
      setError(true)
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
      return
    }
    submittedRef.current = true
    playExit()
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
      </div>

      <div data-form-item style={prefersReducedMotion() ? undefined : { opacity: 0 }} className="flex flex-col gap-2">
        <div ref={fieldRef}>
          <label htmlFor="login-password" className="sr-only">
            Access phrase
          </label>
          <Input
            id="login-password"
            ref={inputRef}
            type="password"
            autoComplete="current-password"
            placeholder="Access phrase"
            value={password}
            aria-invalid={error}
            disabled={submitting}
            onChange={(e) => {
              if (error) setError(false)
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
          {error ? 'Access phrase is required' : 'Demo build — any phrase unlocks during Phase 1'}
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