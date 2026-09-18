import { useState } from 'react'
import type { AgentName } from '@/api/contract'
import { Loader2, Plug } from 'lucide-react'
import { toast } from 'sonner'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

/** Plausible OpenRouter model identifiers (static list). */
const MODELS = [
  'anthropic/claude-sonnet-4.6',
  'openai/gpt-5.2',
  'google/gemini-3-pro',
  'deepseek/deepseek-v4',
  'qwen/qwen3.5-397b',
  'meta/llama-4-maverick',
  'mistralai/mistral-large-3',
] as const

const AGENT_ROWS: { agent: AgentName; label: string; defaultModel: (typeof MODELS)[number] }[] = [
  { agent: 'technical', label: 'Technical', defaultModel: 'anthropic/claude-sonnet-4.6' },
  { agent: 'forecast', label: 'Forecast', defaultModel: 'google/gemini-3-pro' },
  { agent: 'macro', label: 'Macro', defaultModel: 'openai/gpt-5.2' },
  { agent: 'trader', label: 'Trader', defaultModel: 'deepseek/deepseek-v4' },
  { agent: 'risk', label: 'Risk Manager', defaultModel: 'anthropic/claude-sonnet-4.6' },
]

/** Static spend estimate — fine-print readout, muted mono. */
const SPEND_ESTIMATE = '$1.20/day · ~$36/month'

export function AgentConfigCard() {
  // All values are LOCAL component state — the dashboard never persists them
  // (the API key lives in the backend .env; this input is for reference only).
  const [apiKey, setApiKey] = useState('sk-or-v1-•••••••••••••••••••••')
  const [models, setModels] = useState<Record<string, string>>(() =>
    Object.fromEntries(AGENT_ROWS.map((r) => [r.agent, r.defaultModel])),
  )
  const [temps, setTemps] = useState<Record<string, number>>({
    technical: 0.2,
    forecast: 0.3,
    macro: 0.4,
    trader: 0.2,
    risk: 0.1,
  })
  const [testing, setTesting] = useState(false)

  const testConnection = async () => {
    if (testing) return
    setTesting(true)
    // Simulated check: pretend to hit the OpenRouter /models endpoint.
    await new Promise((resolve) => setTimeout(resolve, 1200))
    setTesting(false)
    toast.success('Simulated check passed — no request sent')
  }

  return (
    <div className="flex flex-col gap-6">
      {/* OpenRouter key */}
      <div>
        <Label htmlFor="openrouter-key" className="text-[13px]">
          OpenRouter API key
        </Label>
        <Input
          id="openrouter-key"
          type="password"
          value={apiKey}
          onChange={(e) => setApiKey(e.target.value)}
          className="mt-2 h-8 max-w-md font-mono text-[13px]"
          autoComplete="off"
        />
        <p className="mt-1.5 text-xs text-muted-foreground">
          Stored in backend .env — not persisted by the dashboard
        </p>
      </div>

      {/* Per-agent model + temperature */}
      <div className="flex flex-col gap-5">
        {AGENT_ROWS.map(({ agent, label }) => (
          <div key={agent} className="grid grid-cols-[110px_minmax(0,1fr)_150px] items-center gap-4">
            <span className="text-[13px]">{label}</span>
            <Select
              value={models[agent]}
              onValueChange={(v) => setModels({ ...models, [agent]: v })}
            >
              <SelectTrigger
                className="h-8 w-full max-w-64 font-mono text-xs"
                aria-label={`${label} model`}
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {MODELS.map((m) => (
                  <SelectItem key={m} value={m} className="font-mono text-xs">
                    {m}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <div className="flex items-center gap-2.5">
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                value={temps[agent]}
                onChange={(e) => setTemps({ ...temps, [agent]: Number(e.target.value) })}
                className="h-1 flex-1 cursor-pointer appearance-none rounded-full bg-foreground/15 accent-foreground"
                aria-label={`${label} temperature`}
              />
              <span className="w-8 text-right font-mono text-xs tabular-nums text-muted-foreground">
                {temps[agent].toFixed(2)}
              </span>
            </div>
          </div>
        ))}
      </div>

      {/* Spend estimate + connection test */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-4">
        <span className="font-mono text-xs text-muted-foreground">
          Estimated spend: {SPEND_ESTIMATE}
        </span>
        <Button
          variant="ghost"
          size="sm"
          className="gap-1.5"
          onClick={() => void testConnection()}
          disabled={testing}
        >
          {testing ? (
            <Loader2 className="size-3.5 animate-spin" strokeWidth={1.5} />
          ) : (
            <Plug className="size-3.5" strokeWidth={1.5} />
          )}
          {testing ? 'Simulating…' : 'Simulated check'}
        </Button>
      </div>
    </div>
  )
}