import { ref } from 'vue'
import type { Ref } from 'vue'

export interface RowContextMenuState<T> {
  visible: boolean
  x: number
  y: number
  row: T | null
}

export interface UseRowContextMenuReturn<T> {
  menu: Ref<RowContextMenuState<T>>
  open: (event: MouseEvent, row: T) => void
  close: () => void
  onSelect: (handler: (key: string, row: T) => void) => (key: string) => void
}

/**
 * 表格行右键菜单状态：同一表格共用一个菜单实例，
 * 重复右键只更新坐标与当前行，不会残留多个菜单。
 */
export function useRowContextMenu<T = unknown>(): UseRowContextMenuReturn<T> {
  // 整体替换状态且 row 为泛型，这里经 unknown 收窄，避免 Vue UnwrapRef<T> 与 T 不兼容。
  const menu = ref({
    visible: false,
    x: 0,
    y: 0,
    row: null as T | null,
  }) as unknown as Ref<RowContextMenuState<T>>

  function open(event: MouseEvent, row: T): void {
    menu.value = {
      visible: true,
      x: event.clientX,
      y: event.clientY,
      row,
    }
  }

  function close(): void {
    menu.value.visible = false
  }

  /** 返回直接绑定到 ContextMenu `@select` 的包装函数。 */
  function onSelect(handler: (key: string, row: T) => void): (key: string) => void {
    return (key: string) => {
      const row = menu.value.row
      if (row !== null) handler(key, row)
      close()
    }
  }

  return { menu, open, close, onSelect }
}
