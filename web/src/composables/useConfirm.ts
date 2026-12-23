import { reactive } from 'vue'

export interface ConfirmOptions {
  title?: string
  message: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
}

interface ConfirmState {
  open: boolean
  title: string
  message: string
  confirmText: string
  cancelText: string
  danger: boolean
  resolve: ((ok: boolean) => void) | null
}

const state = reactive<ConfirmState>({
  open: false,
  title: '请确认',
  message: '',
  confirmText: '确认',
  cancelText: '取消',
  danger: false,
  resolve: null,
})

export function confirmAction(options: ConfirmOptions): Promise<boolean> {
  if (state.resolve) state.resolve(false)
  return new Promise((resolve) => {
    state.open = true
    state.title = options.title || '请确认'
    state.message = options.message
    state.confirmText = options.confirmText || '确认'
    state.cancelText = options.cancelText || '取消'
    state.danger = Boolean(options.danger)
    state.resolve = resolve
  })
}

export function settleConfirm(ok: boolean): void {
  const resolver = state.resolve
  state.resolve = null
  state.open = false
  resolver?.(ok)
}

export function useConfirmState() {
  return state
}
