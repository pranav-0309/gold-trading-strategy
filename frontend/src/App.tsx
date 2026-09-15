import { Shell } from '@/components/shell/Shell'
import { useAppStore } from '@/store/app'
import LoginView from '@/views/LoginView'

function App() {
  const isAuthenticated = useAppStore((s) => s.isAuthenticated)

  return isAuthenticated ? <Shell /> : <LoginView />
}

export default App