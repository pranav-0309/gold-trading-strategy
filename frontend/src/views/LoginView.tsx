import { useState } from 'react'
import { LoginForm } from '@/components/login/LoginForm'
import { PriceArtPanel } from '@/components/login/PriceArtPanel'

export default function LoginView() {
  const [exited, setExited] = useState(false)

  return (
    <div className="fixed inset-0 flex flex-col bg-background md:flex-row">
      <div
        id="login-left"
        className={`relative h-[45vh] w-full shrink-0 md:h-full md:w-[55%] md:overflow-hidden ${
          exited ? 'invisible' : ''
        }`}
      >
        <PriceArtPanel />
      </div>
      <div
        id="login-right"
        className={`flex min-h-0 flex-1 items-center justify-center bg-background px-6 py-12 md:h-full md:w-[45%] md:shrink-0 md:px-24 ${
          exited ? 'invisible' : ''
        }`}
      >
        <LoginForm onExitComplete={() => setExited(true)} />
      </div>
    </div>
  )
}