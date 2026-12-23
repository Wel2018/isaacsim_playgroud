<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref } from 'vue'

/**
 * 轻量配置说明图标：圆形 i 按钮 + Teleport 到 body 的浮层。
 * 用 fixed 定位规避弹窗 .modal-body { overflow:auto } 的裁剪；
 * 支持 hover 预览、点击锁定、Esc / 外部点击关闭、滚动与缩放时跟随。
 */
const props = withDefaults(
  defineProps<{
    /** 浮层标题；也可使用 #title 插槽。 */
    title?: string
    /** 浮层宽度（px），窄屏会自动收窄。 */
    width?: number
    /** 图标尺寸（px）。 */
    size?: number
  }>(),
  { title: '', width: 360, size: 16 },
)

const btnRef = ref<HTMLButtonElement | null>(null)
const popRef = ref<HTMLDivElement | null>(null)
const open = ref(false)
const pinned = ref(false)
const pos = ref<{ top: number; left: number; placement: 'top' | 'bottom' }>({
  top: -9999,
  left: -9999,
  placement: 'bottom',
})
const viewportWidth = ref(window.innerWidth)
const popWidth = computed(() => Math.min(props.width, viewportWidth.value - 16))

let hoverOpenTimer: ReturnType<typeof setTimeout> | undefined
let hoverCloseTimer: ReturnType<typeof setTimeout> | undefined

function clearTimers(): void {
  if (hoverOpenTimer) clearTimeout(hoverOpenTimer)
  if (hoverCloseTimer) clearTimeout(hoverCloseTimer)
}

function updatePosition(): void {
  const btn = btnRef.value
  if (!btn) return
  const rect = btn.getBoundingClientRect()
  const gap = 8
  const width = Math.min(props.width, window.innerWidth - 16)
  const popHeight = popRef.value?.offsetHeight ?? 0

  let left = rect.left + rect.width / 2 - width / 2
  left = Math.max(8, Math.min(left, window.innerWidth - width - 8))

  const spaceBelow = window.innerHeight - rect.bottom - gap
  const spaceAbove = rect.top - gap
  const placement: 'top' | 'bottom' =
    spaceBelow >= popHeight || spaceBelow >= spaceAbove ? 'bottom' : 'top'

  const top =
    placement === 'bottom'
      ? rect.bottom + gap
      : Math.max(8, rect.top - gap - popHeight)

  pos.value = { top, left, placement }
}

async function show(): Promise<void> {
  clearTimers()
  open.value = true
  await nextTick()
  updatePosition()
}

function hide(): void {
  clearTimers()
  open.value = false
  pinned.value = false
}

function onMouseEnter(): void {
  if (pinned.value) return
  hoverOpenTimer = setTimeout(() => {
    void show()
  }, 120)
}

function onMouseLeave(): void {
  if (pinned.value) return
  clearTimers()
  hoverCloseTimer = setTimeout(() => {
    if (!pinned.value) open.value = false
  }, 180)
}

async function onToggleClick(event: MouseEvent): Promise<void> {
  event.stopPropagation()
  if (open.value && pinned.value) {
    hide()
    return
  }
  pinned.value = true
  await show()
}

function onPopMouseEnter(): void {
  clearTimers()
}

function onPopMouseLeave(): void {
  if (!pinned.value) hide()
}

function onDocumentPointerDown(event: PointerEvent): void {
  if (!open.value) return
  const target = event.target as Node | null
  if (target && (popRef.value?.contains(target) || btnRef.value?.contains(target))) return
  hide()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && open.value) {
    event.stopPropagation()
    hide()
  }
}

function onReposition(): void {
  viewportWidth.value = window.innerWidth
  if (open.value) updatePosition()
}

document.addEventListener('pointerdown', onDocumentPointerDown, true)
document.addEventListener('keydown', onKeydown, true)
window.addEventListener('resize', onReposition)
window.addEventListener('scroll', onReposition, true)

onBeforeUnmount(() => {
  clearTimers()
  document.removeEventListener('pointerdown', onDocumentPointerDown, true)
  document.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', onReposition)
  window.removeEventListener('scroll', onReposition, true)
})
</script>

<template>
  <button
    ref="btnRef"
    type="button"
    class="info-hint-btn"
    :style="{ width: `${size}px`, height: `${size}px` }"
    :aria-label="title || '配置说明'"
    :aria-expanded="open"
    @mouseenter="onMouseEnter"
    @mouseleave="onMouseLeave"
    @click="onToggleClick"
    @focus="show"
    @blur="onMouseLeave"
  >
    <svg viewBox="0 0 16 16" width="100%" height="100%" aria-hidden="true">
      <circle cx="8" cy="8" r="7.2" fill="none" stroke="currentColor" stroke-width="1.3" />
      <text
        x="8"
        y="11.4"
        text-anchor="middle"
        font-size="9.5"
        font-weight="700"
        fill="currentColor"
        font-family="var(--font-mono, monospace)"
      >i</text>
    </svg>
  </button>

  <Teleport to="body">
    <div
      v-if="open"
      ref="popRef"
      class="info-hint-pop"
      :class="`is-${pos.placement}`"
      :style="{ top: `${pos.top}px`, left: `${pos.left}px`, width: `${popWidth}px` }"
      role="tooltip"
      @mouseenter="onPopMouseEnter"
      @mouseleave="onPopMouseLeave"
    >
      <div v-if="title || $slots.title" class="info-hint-title">
        <slot name="title">{{ title }}</slot>
      </div>
      <div class="info-hint-body">
        <slot />
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.info-hint-btn {
  flex: 0 0 auto;
  display: inline-grid;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--text-muted);
  cursor: help;
  transition:
    color 0.15s ease,
    background-color 0.15s ease,
    box-shadow 0.15s ease;
}

.info-hint-btn:hover,
.info-hint-btn:focus-visible,
.info-hint-btn[aria-expanded='true'] {
  color: var(--accent-action);
  background: var(--accent-action-soft);
  box-shadow: 0 0 0 3px var(--accent-action-soft-border);
  outline: none;
}

.info-hint-pop {
  position: fixed;
  z-index: 1200;
  max-height: min(60vh, 520px);
  overflow-y: auto;
  padding: 12px 14px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-lg, 10px);
  background: var(--surface-panel);
  box-shadow: var(--shadow-overlay, 0 18px 48px rgb(15 23 42 / 22%));
  color: var(--text-default);
  font-size: 12.5px;
  line-height: 1.65;
  animation: info-hint-in 0.14s ease-out;
}

.info-hint-pop.is-top {
  transform-origin: bottom center;
}

.info-hint-pop.is-bottom {
  transform-origin: top center;
}

@keyframes info-hint-in {
  from {
    opacity: 0;
    transform: translateY(-3px) scale(0.985);
  }
  to {
    opacity: 1;
    transform: translateY(0) scale(1);
  }
}

.info-hint-title {
  margin-bottom: 6px;
  padding-bottom: 7px;
  border-bottom: 1px solid var(--border-subtle, var(--border-default));
  font-size: 12.5px;
  font-weight: 700;
  color: var(--text-strong, var(--text-default));
}

.info-hint-body :deep(p) {
  margin: 0 0 7px;
}

.info-hint-body :deep(p:last-child) {
  margin-bottom: 0;
}

.info-hint-body :deep(ul) {
  margin: 4px 0 8px;
  padding-left: 17px;
  display: grid;
  gap: 4px;
}

.info-hint-body :deep(li) {
  margin: 0;
}

.info-hint-body :deep(code) {
  padding: 1px 5px;
  border-radius: 5px;
  background: var(--surface-subtle);
  color: var(--accent-action, #0f766e);
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 11.5px;
}

.info-hint-body :deep(.ih-sub) {
  margin: 9px 0 4px;
  font-weight: 700;
  color: var(--text-strong, var(--text-default));
}

.info-hint-body :deep(.ih-sub:first-child) {
  margin-top: 0;
}

.info-hint-body :deep(.ih-note) {
  margin-top: 8px;
  padding: 7px 9px;
  border-left: 3px solid var(--accent-action, #0f766e);
  border-radius: 0 6px 6px 0;
  background: var(--surface-subtle);
  color: var(--text-muted);
}

.info-hint-body :deep(.ih-code) {
  margin: 2px 0 9px;
  padding: 8px 10px;
  border: 1px solid var(--border-subtle, var(--border-default));
  border-radius: 6px;
  background: var(--surface-subtle);
  color: var(--text-default);
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
  font-size: 11px;
  line-height: 1.6;
  white-space: pre;
  overflow-x: auto;
}

.info-hint-body :deep(table.ih-table) {
  width: 100%;
  margin: 4px 0 9px;
  border-collapse: collapse;
  font-size: 11.5px;
  line-height: 1.5;
}

.info-hint-body :deep(.ih-table th),
.info-hint-body :deep(.ih-table td) {
  border: 1px solid var(--border-subtle, var(--border-default));
  padding: 4px 7px;
  text-align: left;
  vertical-align: top;
}

.info-hint-body :deep(.ih-table th) {
  background: var(--surface-subtle);
  font-weight: 700;
  color: var(--text-strong, var(--text-default));
  white-space: nowrap;
}

.info-hint-body :deep(.ih-table td:first-child) {
  white-space: nowrap;
  color: var(--text-muted);
}
</style>
