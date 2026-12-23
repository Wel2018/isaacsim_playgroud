import { readonly, ref } from 'vue'

export type ThemePreference = 'light' | 'dark' | 'system'
export type ResolvedTheme = 'light' | 'dark'

const THEME_KEY = 'isaacsim-playgroud-theme'

const preference = ref<ThemePreference>('system')
const resolved = ref<ResolvedTheme>('dark')
let mediaQuery: MediaQueryList | null = null
let initialized = false

function systemTheme(): ResolvedTheme {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return 'dark'
  return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
}

function readPreference(): ThemePreference {
  try {
    const saved = localStorage.getItem(THEME_KEY)
    if (saved === 'light' || saved === 'dark' || saved === 'system') return saved
  } catch {
    // localStorage 不可用时回退系统主题
  }
  return 'system'
}

function applyTheme(): void {
  const next: ResolvedTheme = preference.value === 'system' ? systemTheme() : preference.value
  resolved.value = next
  if (typeof document !== 'undefined') document.documentElement.dataset.theme = next
}

function onSystemChange(): void {
  if (preference.value === 'system') applyTheme()
}

export function initTheme(): void {
  if (initialized) return
  initialized = true
  preference.value = readPreference()
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    mediaQuery = window.matchMedia('(prefers-color-scheme: light)')
    mediaQuery.addEventListener?.('change', onSystemChange)
  }
  applyTheme()
}

export function setTheme(next: ThemePreference): void {
  preference.value = next
  try {
    localStorage.setItem(THEME_KEY, next)
  } catch {
    // 忽略持久化失败
  }
  applyTheme()
}

export function useTheme() {
  return {
    preference: readonly(preference),
    resolved: readonly(resolved),
    setTheme,
    initTheme,
  }
}

export { THEME_KEY }
