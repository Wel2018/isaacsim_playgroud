<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'

import { highlightJson, validateJson } from '@/utils/highlight'

const props = withDefaults(
  defineProps<{
    modelValue: string
    height?: number | string
    placeholder?: string
  }>(),
  {
    height: 280,
    placeholder: '{\n  "key": "value"\n}',
  },
)

const emit = defineEmits<{
  'update:modelValue': [value: string]
}>()

const taRef = ref<HTMLTextAreaElement | null>(null)
const preRef = ref<HTMLPreElement | null>(null)

const text = computed({
  get: () => props.modelValue,
  set: (value) => emit('update:modelValue', value),
})

// 末尾补一个换行，保证高亮层最后一行 / 空行与 textarea 高度对齐。
const highlightedHtml = computed(() => highlightJson(props.modelValue) + '\n')
const validity = computed(() => validateJson(props.modelValue))
const bodyHeight = computed(() =>
  typeof props.height === 'number' ? `${props.height}px` : props.height,
)

function syncScroll(): void {
  const ta = taRef.value
  const pre = preRef.value
  if (!ta || !pre) return
  pre.scrollTop = ta.scrollTop
  pre.scrollLeft = ta.scrollLeft
}

function insertIndent(event: KeyboardEvent): void {
  const ta = taRef.value
  if (!ta) return
  event.preventDefault()
  const start = ta.selectionStart
  const end = ta.selectionEnd
  const next = `${props.modelValue.slice(0, start)}  ${props.modelValue.slice(end)}`
  emit('update:modelValue', next)
  void nextTick(() => {
    ta.selectionStart = ta.selectionEnd = start + 2
  })
}

function formatJson(): void {
  const current = props.modelValue.trim()
  if (!current) return
  try {
    emit('update:modelValue', JSON.stringify(JSON.parse(current), null, 2))
  } catch {
    // 非法 JSON 时状态栏已展示错误，不打断输入。
  }
}

function clearJson(): void {
  emit('update:modelValue', '')
  void nextTick(() => taRef.value?.focus())
}
</script>

<template>
  <div class="json-editor" :class="{ 'is-invalid': validity?.valid === false }">
    <div class="je-toolbar">
      <span class="je-lang">JSON</span>
      <span
        v-if="validity"
        class="je-status"
        :class="validity.valid ? 'is-ok' : 'is-err'"
        :title="validity.message"
      >
        <span class="je-dot" />
        {{ validity.valid ? '格式合法' : '语法错误' }}
      </span>
      <span class="je-spacer" />
      <button type="button" class="je-tool-btn" :disabled="!modelValue.trim()" @click="formatJson">
        格式化
      </button>
      <button type="button" class="je-tool-btn" :disabled="!modelValue" @click="clearJson">
        清空
      </button>
    </div>
    <div class="je-body" :style="{ height: bodyHeight }">
      <pre ref="preRef" class="je-highlight" aria-hidden="true"><code v-html="highlightedHtml"></code></pre>
      <textarea
        ref="taRef"
        v-model="text"
        class="je-textarea"
        spellcheck="false"
        autocapitalize="off"
        autocomplete="off"
        autocorrect="off"
        wrap="off"
        :placeholder="placeholder"
        aria-label="JSON 模板编辑器"
        @scroll="syncScroll"
        @keydown.tab="insertIndent"
      ></textarea>
    </div>
    <p v-if="validity && !validity.valid" class="je-error-text">{{ validity.message }}</p>
  </div>
</template>

<style scoped>
.json-editor {
  display: flex;
  flex-direction: column;
  border: 1px solid var(--code-border, var(--border-default));
  border-radius: var(--radius-md);
  overflow: hidden;
  background: var(--surface-code);
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.json-editor:focus-within {
  border-color: var(--accent-action);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-action) 16%, transparent);
}

.json-editor.is-invalid {
  border-color: var(--danger, #dc2626);
}

.je-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 5px 10px;
  border-bottom: 1px solid var(--code-border, var(--border-subtle));
  background: var(--code-head-bg, var(--surface-subtle));
}

.je-lang {
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.08em;
  color: var(--code-lang, var(--text-muted));
}

.je-status {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 11px;
  font-weight: 600;
  min-width: 0;
}

.je-status.is-ok {
  color: var(--success, #16a34a);
}

.je-status.is-err {
  color: var(--danger, #dc2626);
}

.je-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}

.je-spacer {
  flex: 1;
}

.je-tool-btn {
  padding: 2px 9px;
  border: 1px solid var(--code-border, var(--border-default));
  border-radius: var(--radius-sm);
  background: var(--surface-panel);
  color: var(--text-muted);
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: color 0.15s ease, border-color 0.15s ease, background 0.15s ease;
}

.je-tool-btn:hover:not(:disabled) {
  color: var(--accent-action);
  border-color: var(--accent-action);
}

.je-tool-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.je-body {
  position: relative;
  min-height: 160px;
  resize: vertical;
  overflow: hidden;
}

.je-highlight,
.je-textarea {
  margin: 0;
  padding: 12px 14px;
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace);
  font-size: 12.5px;
  line-height: 1.65;
  letter-spacing: 0;
  tab-size: 2;
  white-space: pre;
  word-wrap: normal;
  overflow-wrap: normal;
}

.je-highlight {
  position: absolute;
  inset: 0;
  overflow: hidden;
  pointer-events: none;
  color: var(--surface-code-text, var(--text-primary));
}

.je-highlight code {
  font: inherit;
  background: none;
  padding: 0;
}

.je-textarea {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  resize: none;
  border: 0;
  outline: none;
  background: transparent;
  color: transparent;
  caret-color: var(--surface-code-text, var(--text-primary));
  overflow: auto;
}

.je-textarea::placeholder {
  color: var(--text-muted);
  opacity: 0.55;
}

.je-textarea::selection {
  background: color-mix(in srgb, var(--accent-action) 28%, transparent);
}

.je-error-text {
  margin: 0;
  padding: 6px 12px;
  border-top: 1px solid var(--code-border, var(--border-subtle));
  background: color-mix(in srgb, var(--danger, #dc2626) 8%, transparent);
  color: var(--danger, #dc2626);
  font-size: 11px;
  line-height: 1.5;
  word-break: break-all;
}

:deep(.je-tok-key) {
  color: var(--code-tok-key, #0b5cad);
}

:deep(.je-tok-string) {
  color: var(--code-tok-string, #0a7d38);
}

:deep(.je-tok-number) {
  color: var(--code-tok-number, #b3541e);
}

:deep(.je-tok-literal) {
  color: var(--code-tok-literal, #8250df);
}
</style>
