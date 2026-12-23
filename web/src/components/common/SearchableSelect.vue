<script lang="ts">
export interface SearchableSelectOption {
  value: string
  label: string
  /** 次要英文标识，如 op id / kind，以等宽字体展示并参与搜索。 */
  english?: string
  /** 右侧补充提示。 */
  hint?: string
  /** 分组标题（同组连续选项只在首项前渲染一次，如「业务原子命令」「底层原子命令」）。 */
  group?: string
  /** 额外搜索关键字（不展示）。 */
  keywords?: string[]
  disabled?: boolean
}
</script>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { highlightParts } from '@/utils/highlight'

const props = withDefaults(
  defineProps<{
    modelValue?: string
    options: SearchableSelectOption[]
    placeholder?: string
    disabled?: boolean
    emptyText?: string
  }>(),
  {
    modelValue: undefined,
    placeholder: '请选择',
    disabled: false,
    emptyText: '无匹配项',
  },
)

const emit = defineEmits<{
  (event: 'update:modelValue', value: string): void
  (event: 'change', value: string): void
}>()

const rootRef = ref<HTMLElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const searchInputRef = ref<HTMLInputElement | null>(null)

const open = ref(false)
const keyword = ref('')
const activeIndex = ref(0)

const selected = computed<SearchableSelectOption | undefined>(() =>
  props.options.find((option) => option.value === props.modelValue),
)

const filteredOptions = computed<SearchableSelectOption[]>(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) return props.options
  return props.options.filter((option) =>
    [option.label, option.english ?? '', option.value, ...(option.keywords ?? [])].some((field) =>
      field.toLowerCase().includes(q),
    ),
  )
})

function firstEnabledIndex(): number {
  return filteredOptions.value.findIndex((option) => !option.disabled)
}

function syncActiveIndex(): void {
  const list = filteredOptions.value
  if (list.length === 0) {
    activeIndex.value = -1
    return
  }
  const current = list[activeIndex.value]
  if (activeIndex.value < 0 || activeIndex.value >= list.length || current?.disabled) {
    activeIndex.value = firstEnabledIndex()
  }
}

watch(filteredOptions, () => {
  syncActiveIndex()
})

watch(activeIndex, async () => {
  if (!open.value) return
  await nextTick()
  listRef.value
    ?.querySelector<HTMLElement>('.search-select-option.active')
    ?.scrollIntoView({ block: 'nearest' })
})

async function openDropdown(): Promise<void> {
  if (props.disabled) return
  open.value = true
  keyword.value = ''
  const selectedIndex = props.options.findIndex((option) => option.value === props.modelValue)
  activeIndex.value = selectedIndex >= 0 ? selectedIndex : firstEnabledIndex()
  await nextTick()
  searchInputRef.value?.focus()
}

function closeDropdown(): void {
  open.value = false
}

function toggleDropdown(): void {
  if (open.value) closeDropdown()
  else void openDropdown()
}

function moveActive(step: number): void {
  const list = filteredOptions.value
  if (list.length === 0) return
  let index = activeIndex.value < 0 ? (step > 0 ? -1 : 0) : activeIndex.value
  for (let n = 0; n < list.length; n += 1) {
    index = (index + step + list.length) % list.length
    if (!list[index]?.disabled) {
      activeIndex.value = index
      return
    }
  }
}

function choose(option: SearchableSelectOption | undefined): void {
  if (!option || option.disabled) return
  emit('update:modelValue', option.value)
  emit('change', option.value)
  open.value = false
  keyword.value = ''
}

function onInputKeydown(event: KeyboardEvent): void {
  if (event.key === 'ArrowDown') {
    event.preventDefault()
    moveActive(1)
  } else if (event.key === 'ArrowUp') {
    event.preventDefault()
    moveActive(-1)
  } else if (event.key === 'Enter') {
    event.preventDefault()
    choose(filteredOptions.value[activeIndex.value])
  } else if (event.key === 'Escape') {
    event.preventDefault()
    closeDropdown()
  }
}

function onTriggerKeydown(event: KeyboardEvent): void {
  if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
    event.preventDefault()
    if (!open.value) void openDropdown()
  }
}

function onDocumentMouseDown(event: MouseEvent): void {
  if (!open.value) return
  const root = rootRef.value
  const target = event.target
  if (root && target instanceof Node && root.contains(target)) return
  closeDropdown()
}

onMounted(() => {
  document.addEventListener('mousedown', onDocumentMouseDown)
})

onBeforeUnmount(() => {
  document.removeEventListener('mousedown', onDocumentMouseDown)
})
</script>

<template>
  <div ref="rootRef" class="search-select" :class="{ open, disabled }">
    <button
      type="button"
      class="search-select-trigger"
      :disabled="disabled"
      aria-haspopup="listbox"
      :aria-expanded="open"
      @click="toggleDropdown"
      @keydown="onTriggerKeydown"
    >
      <span class="search-select-value">
        <template v-if="selected">
          <span class="search-select-label">{{ selected.label }}</span>
          <span v-if="selected.english" class="search-select-english">（{{ selected.english }}）</span>
        </template>
        <span v-else class="search-select-placeholder">{{ placeholder }}</span>
      </span>
      <svg
        class="search-select-caret"
        :class="{ up: open }"
        viewBox="0 0 12 12"
        width="12"
        height="12"
        aria-hidden="true"
      >
        <path
          d="M2.5 4.5L6 8l3.5-3.5"
          fill="none"
          stroke="currentColor"
          stroke-width="1.5"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
    </button>

    <div v-if="open" class="search-select-dropdown">
      <div class="search-select-search">
        <svg class="search-select-search-icon" viewBox="0 0 16 16" width="13" height="13" aria-hidden="true">
          <circle cx="7" cy="7" r="4.5" fill="none" stroke="currentColor" stroke-width="1.5" />
          <path d="M10.5 10.5L14 14" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" />
        </svg>
        <input
          ref="searchInputRef"
          v-model="keyword"
          type="text"
          class="search-select-input"
          placeholder="输入关键字筛选…"
          aria-label="筛选选项"
          @keydown="onInputKeydown"
        />
      </div>

      <div ref="listRef" class="search-select-list" role="listbox">
        <div v-if="filteredOptions.length === 0" class="search-select-empty">{{ emptyText }}</div>
        <template v-for="(option, index) in filteredOptions" :key="option.value">
          <div
            v-if="option.group && (index === 0 || filteredOptions[index - 1]?.group !== option.group)"
            class="search-select-group"
          >
            {{ option.group }}
          </div>
          <button
            type="button"
            role="option"
            class="search-select-option"
            :class="{ active: index === activeIndex }"
            :disabled="option.disabled"
            :aria-selected="index === activeIndex"
            @mouseenter="activeIndex = index"
            @click="choose(option)"
          >
            <span class="option-main">
              <span class="option-label">
                <template
                  v-for="(part, partIndex) in highlightParts(option.label, keyword)"
                  :key="`label-${partIndex}`"
                >
                  <mark v-if="part.match" class="search-hl">{{ part.text }}</mark>
                  <template v-else>{{ part.text }}</template>
                </template>
              </span>
              <span v-if="option.english" class="option-english">
                <template
                  v-for="(part, partIndex) in highlightParts(option.english, keyword)"
                  :key="`english-${partIndex}`"
                >
                  <mark v-if="part.match" class="search-hl">{{ part.text }}</mark>
                  <template v-else>{{ part.text }}</template>
                </template>
              </span>
            </span>
            <span v-if="option.hint" class="option-hint">{{ option.hint }}</span>
          </button>
        </template>
      </div>
    </div>
  </div>
</template>

<style scoped>
.search-select {
  position: relative;
  width: 100%;
  min-width: 0;
}

.search-select-trigger {
  display: flex;
  width: 100%;
  height: 30px;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 0 8px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius-sm);
  background: var(--surface-input);
  color: var(--text-strong);
  font-size: var(--font-size-xs);
  line-height: 1.4;
  text-align: left;
  cursor: pointer;
  transition:
    border-color 140ms ease,
    box-shadow 140ms ease,
    background 140ms ease;
}

.search-select-trigger:hover:not(:disabled) {
  border-color: var(--text-disabled);
}

.search-select.open .search-select-trigger {
  border-color: var(--accent-action);
  background: var(--surface-panel);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-action) 18%, transparent);
}

.search-select-trigger:disabled {
  color: var(--text-disabled);
  background: var(--surface-subtle);
  cursor: not-allowed;
}

.search-select-value {
  display: inline-flex;
  min-width: 0;
  align-items: baseline;
  gap: 6px;
}

.search-select-label {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.search-select-english {
  flex: none;
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: var(--font-size-2xs);
  color: var(--text-muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.search-select-placeholder {
  color: var(--text-disabled);
}

.search-select-caret {
  flex: none;
  color: var(--text-muted);
  transition: transform 140ms ease;
}

.search-select-caret.up {
  transform: rotate(180deg);
}

.search-select-dropdown {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  left: 0;
  z-index: 1000;
  display: grid;
  gap: 6px;
  padding: 6px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--surface-dropdown);
  box-shadow: var(--shadow-dropdown);
}

.search-select-search {
  position: relative;
  display: flex;
  align-items: center;
}

.search-select-search-icon {
  position: absolute;
  left: 8px;
  flex: none;
  color: var(--text-muted);
  pointer-events: none;
}

.search-select-input {
  box-sizing: border-box;
  width: 100%;
  height: 30px;
  padding: 0 8px 0 28px;
  border: 1px solid var(--border-control);
  border-radius: var(--radius-sm);
  background: var(--surface-input);
  color: var(--text-strong);
  font-size: var(--font-size-xs);
}

.search-select-input:focus {
  outline: none;
  border-color: var(--accent-action);
  background: var(--surface-panel);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-action) 18%, transparent);
}

.search-select-list {
  display: flex;
  max-height: 280px;
  flex-direction: column;
  gap: 2px;
  overflow-y: auto;
}

.search-select-empty {
  padding: 14px 8px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  text-align: center;
}

.search-select-group {
  position: sticky;
  top: 0;
  z-index: 1;
  padding: 5px 8px 3px;
  background: var(--surface-dropdown);
  color: var(--text-muted);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.06em;
  border-bottom: 1px solid var(--border-subtle);
}

.search-select-option {
  display: flex;
  width: 100%;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 8px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-default);
  font-size: var(--font-size-xs);
  line-height: 1.45;
  text-align: left;
  cursor: pointer;
}

.search-select-option.active,
.search-select-option:hover:not(:disabled) {
  background: var(--surface-hover);
}

.search-select-option:disabled {
  color: var(--text-disabled);
  cursor: not-allowed;
}

.option-main {
  display: flex;
  min-width: 0;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 8px;
}

.option-label {
  color: var(--text-strong);
  font-weight: 600;
}

.search-select-option:disabled .option-label {
  color: var(--text-disabled);
}

.option-english {
  font-family: var(--font-mono);
  font-size: var(--font-size-2xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}

.option-hint {
  flex: none;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
}

.search-hl {
  padding: 0 2px;
  border-radius: 3px;
  background: var(--status-running-soft);
  color: var(--status-running-text);
}
</style>
