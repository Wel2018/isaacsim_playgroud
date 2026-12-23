import { defineStore } from 'pinia'

export type ToastKind = 'info' | 'success' | 'error' | 'warn'

export interface ToastItem {
  id: number
  kind: ToastKind
  text: string
}

let nextToastId = 1

export const useToastStore = defineStore('toast', {
  state: () => ({
    items: [] as ToastItem[],
  }),
  actions: {
    push(text: string, kind: ToastKind = 'info', timeoutMs = 4500) {
      const id = nextToastId++
      this.items.push({ id, kind, text })
      if (timeoutMs > 0) {
        window.setTimeout(() => this.dismiss(id), timeoutMs)
      }
      return id
    },
    success(text: string) {
      return this.push(text, 'success')
    },
    error(text: string) {
      return this.push(text, 'error', 6500)
    },
    info(text: string) {
      return this.push(text, 'info')
    },
    warn(text: string) {
      return this.push(text, 'warn', 5500)
    },
    dismiss(id: number) {
      const index = this.items.findIndex((item) => item.id === id)
      if (index >= 0) this.items.splice(index, 1)
    },
  },
})
