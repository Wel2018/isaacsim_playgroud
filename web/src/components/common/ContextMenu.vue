<script lang="ts">
export interface ContextMenuItem {
  key: string
  label: string
  danger?: boolean
  disabled?: boolean
  /** 在该菜单项之前渲染一条分隔线。 */
  dividerBefore?: boolean
}
</script>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{
  visible: boolean
  x: number
  y: number
  items: ContextMenuItem[]
}>()

const emit = defineEmits<{
  (event: 'select', key: string): void
  (event: 'close'): void
}>()

const menuRef = ref<HTMLElement | null>(null)
const pos = ref({ x: props.x, y: props.y })

// 打开 / 位置变化后按视口边界回拉，避免菜单溢出右下角。
watch(
  () => [props.visible, props.x, props.y] as const,
  async () => {
    if (!props.visible) return
    pos.value = { x: props.x, y: props.y }
    await nextTick()
    const el = menuRef.value
    if (!el) return
    const margin = 8
    const width = el.offsetWidth
    const height = el.offsetHeight
    let x = props.x
    let y = props.y
    if (x + width + margin > window.innerWidth) {
      x = Math.max(margin, window.innerWidth - width - margin)
    }
    if (y + height + margin > window.innerHeight) {
      y = Math.max(margin, window.innerHeight - height - margin)
    }
    pos.value = { x, y }
  },
  { immediate: true },
)

function emitClose(): void {
  if (props.visible) emit('close')
}

function onDocumentMouseDown(event: MouseEvent): void {
  if (!props.visible) return
  const el = menuRef.value
  const target = event.target
  if (el && target instanceof Node && el.contains(target)) return
  emitClose()
}

function onDocumentKeyDown(event: KeyboardEvent): void {
  if (!props.visible) return
  if (event.key === 'Escape') emitClose()
}

function onDocumentScroll(event: Event): void {
  if (!props.visible) return
  const el = menuRef.value
  const target = event.target
  // 菜单自身内部滚动不关闭（当前条目很少，保留兜底判断）。
  if (el && target instanceof Node && el.contains(target)) return
  emitClose()
}

function choose(item: ContextMenuItem): void {
  if (item.disabled) return
  emit('select', item.key)
  emit('close')
}

onMounted(() => {
  document.addEventListener('mousedown', onDocumentMouseDown, true)
  document.addEventListener('keydown', onDocumentKeyDown, true)
  document.addEventListener('scroll', onDocumentScroll, true)
  window.addEventListener('blur', emitClose)
  window.addEventListener('resize', emitClose)
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onDocumentMouseDown, true)
  document.removeEventListener('keydown', onDocumentKeyDown, true)
  document.removeEventListener('scroll', onDocumentScroll, true)
  window.removeEventListener('blur', emitClose)
  window.removeEventListener('resize', emitClose)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="visible"
      ref="menuRef"
      class="context-menu"
      role="menu"
      :style="{ left: `${pos.x}px`, top: `${pos.y}px` }"
      @contextmenu.prevent.stop
    >
      <template v-for="item in items" :key="item.key">
        <div v-if="item.dividerBefore" class="context-menu-separator" role="separator" />
        <button
          type="button"
          role="menuitem"
          class="context-menu-item"
          :class="{ danger: item.danger }"
          :disabled="item.disabled"
          @click="choose(item)"
        >
          {{ item.label }}
        </button>
      </template>
    </div>
  </Teleport>
</template>

<style scoped>
.context-menu {
  position: fixed;
  z-index: 3000;
  min-width: 160px;
  padding: 5px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--surface-panel);
  box-shadow: var(--shadow-overlay);
}

.context-menu-separator {
  height: 1px;
  margin: 5px 6px;
  background: var(--border-subtle);
}

.context-menu-item {
  display: flex;
  width: 100%;
  align-items: center;
  gap: 8px;
  padding: 7px 10px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-default);
  font-size: var(--font-size-xs);
  line-height: 1.4;
  text-align: left;
  white-space: nowrap;
  cursor: pointer;
}

.context-menu-item:hover:not(:disabled) {
  background: var(--surface-hover);
  color: var(--text-strong);
}

.context-menu-item:focus-visible {
  outline: 2px solid var(--focus-ring);
  outline-offset: -2px;
}

.context-menu-item.danger {
  color: var(--status-error-text);
}

.context-menu-item.danger:hover:not(:disabled) {
  background: var(--status-error-soft);
  color: var(--status-error-text);
}

.context-menu-item:disabled {
  color: var(--text-disabled);
  cursor: not-allowed;
}
</style>
