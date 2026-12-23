export const TERMINAL_STATUSES = new Set(['succeeded', 'failed', 'canceled', 'timed_out'])

export function isTerminalStatus(status: string | null | undefined): boolean {
  return Boolean(status && TERMINAL_STATUSES.has(status))
}

export function statusTone(status: string | null | undefined): 'ok' | 'bad' | 'warn' | '' {
  if (!status) return ''
  if (['succeeded', 'completed', 'passed', 'ok'].includes(status)) return 'ok'
  if (['failed', 'timed_out', 'canceled', 'error', 'fail'].includes(status)) return 'bad'
  if (['running', 'dispatching', 'queued', 'pending', 'canceling', 'skipped'].includes(status)) {
    return 'warn'
  }
  return ''
}

export function formatTime(ts: number | null | undefined): string {
  if (!ts) return '—'
  const ms = ts > 1e12 ? ts : ts * 1000
  return new Date(ms).toLocaleString('zh-CN', { hour12: false })
}

export function formatClock(date: Date): string {
  return date.toLocaleString('zh-CN', { hour12: false })
}

export function formatDuration(
  start: number | null | undefined,
  end: number | null | undefined,
): string {
  if (!start || !end || end < start) return '—'
  const ms = (end - start) * 1000
  if (ms < 1000) return `${Math.round(ms)} ms`
  return `${(ms / 1000).toFixed(2)} s`
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined || !Number.isFinite(bytes)) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / 1024 / 1024).toFixed(2)} MB`
}

export function formatMbps(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  if (value >= 1) return `${value.toFixed(2)} Mbps`
  return `${Math.round(value * 1000)} kbps`
}

export function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ms`
}

export function formatFps(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return '—'
  return `${value.toFixed(1)} fps`
}

export function formatRelativeAge(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  if (seconds < 60) return `${Math.max(0, Math.round(seconds))}s 前`
  if (seconds < 3600) return `${Math.round(seconds / 60)}m 前`
  return `${Math.round(seconds / 3600)}h 前`
}

export function stringify(value: unknown, space = 2): string {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, space)
  } catch {
    return String(value)
  }
}

export function issueText(issue: { message?: unknown; code?: unknown; path?: unknown }): string {
  const message = typeof issue.message === 'string' ? issue.message : ''
  if (message) {
    const path = typeof issue.path === 'string' && issue.path ? ` [${issue.path}]` : ''
    return `${message}${path}`
  }
  if (typeof issue.code === 'string') return issue.code
  return JSON.stringify(issue)
}

export function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    return navigator.clipboard
      .writeText(text)
      .then(() => true)
      .catch(() => fallbackCopy(text))
  }
  return Promise.resolve(fallbackCopy(text))
}

function fallbackCopy(text: string): boolean {
  try {
    const area = document.createElement('textarea')
    area.value = text
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(area)
    return ok
  } catch {
    return false
  }
}

export function downloadText(
  filename: string,
  text: string,
  mime = 'text/plain;charset=utf-8',
): void {
  const blob = new Blob([text], { type: mime })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
