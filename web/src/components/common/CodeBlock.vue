<script setup lang="ts">
import { computed, ref } from 'vue'

import { useToastStore } from '@/stores/toast'
import { copyText } from '@/utils/format'

type CodeLanguage = 'yaml' | 'json' | 'bash' | 'python' | 'text' | 'auto'

const props = withDefaults(
  defineProps<{
    code: string
    language?: CodeLanguage
    title?: string
    copyable?: boolean
    maxHeight?: string
  }>(),
  {
    language: 'auto',
    title: '',
    copyable: true,
    maxHeight: '420px',
  },
)

const toast = useToastStore()
const copied = ref(false)
let resetTimer: ReturnType<typeof setTimeout> | null = null

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

interface TokenRule {
  name: string
  source: string
}

const RULES: Record<Exclude<CodeLanguage, 'auto' | 'text'>, TokenRule[]> = {
  json: [
    { name: 'key', source: '"(?:[^"\\\\]|\\\\.)*"(?=\\s*:)' },
    { name: 'string', source: '"(?:[^"\\\\]|\\\\.)*"' },
    { name: 'number', source: '-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?' },
    { name: 'literal', source: '\\b(?:true|false|null)\\b' },
  ],
  yaml: [
    { name: 'comment', source: '#[^\\n]*' },
    { name: 'key', source: '(?:^|\\n)[ \\t]*(?:-\\s*)?[A-Za-z0-9_."\'\\-]+(?=[ \\t]*:)' },
    { name: 'anchor', source: '[&*][A-Za-z0-9_\\-]+' },
    { name: 'string', source: '"(?:[^"\\\\]|\\\\.)*"|\'[^\']*\'' },
    { name: 'number', source: '(?<=[:\\s\\[])-?\\d+(?:\\.\\d+)?' },
    { name: 'literal', source: '\\b(?:true|false|yes|no|null|~)\\b' },
  ],
  bash: [
    { name: 'comment', source: '#[^\\n]*' },
    { name: 'string', source: '"(?:[^"\\\\]|\\\\.)*"|\'[^\']*\'' },
    { name: 'flag', source: '(?<=\\s)--?[\\w][\\w-]*' },
    { name: 'command', source: '(?:^|\\n)[ \\t]*(?:\\$[ \\t]+)?[\\w.\\-]+' },
  ],
  python: [
    { name: 'comment', source: '#[^\\n]*' },
    { name: 'string', source: '"""[\\s\\S]*?"""|\'\'\'[\\s\\S]*?\'\'\'|"(?:[^"\\\\]|\\\\.)*"|\'[^\']*\'' },
    {
      name: 'keyword',
      source:
        '\\b(?:def|class|return|if|elif|else|for|while|in|not|and|or|import|from|as|try|except|finally|with|lambda|None|True|False|self|await|async|pass|break|continue)\\b',
    },
    { name: 'number', source: '\\b\\d+(?:\\.\\d+)?\\b' },
  ],
}

function resolveLanguage(code: string): Exclude<CodeLanguage, 'auto'> {
  if (props.language !== 'auto') return props.language
  const trimmed = code.trimStart()
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) return 'json'
  if (/^[A-Za-z0-9_."'\-\s]+:/.test(trimmed)) return 'yaml'
  if (/^(?:\$|python|pip|cd|curl|set|export)\b/m.test(trimmed)) return 'bash'
  return 'text'
}

function highlight(code: string, language: Exclude<CodeLanguage, 'auto'>): string {
  if (!code) return ''
  if (language === 'text') return escapeHtml(code)

  const rules = RULES[language]
  const pattern = new RegExp(rules.map((rule) => `(?<${rule.name}>${rule.source})`).join('|'), 'gm')

  let out = ''
  let lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = pattern.exec(code)) !== null) {
    if (match.index > lastIndex) out += escapeHtml(code.slice(lastIndex, match.index))
    const groupName = rules.find((rule) => match?.groups?.[rule.name] !== undefined)?.name ?? ''
    out += `<span class="cb-tok cb-tok-${groupName}">${escapeHtml(match[0])}</span>`
    lastIndex = match.index + match[0].length
    if (match[0] === '') pattern.lastIndex += 1
  }
  if (lastIndex < code.length) out += escapeHtml(code.slice(lastIndex))
  return out
}

const resolvedLanguage = computed(() => resolveLanguage(props.code))
const highlightedHtml = computed(() => highlight(props.code, resolvedLanguage.value))
const lineCount = computed(() => (props.code ? props.code.replace(/\n$/, '').split('\n').length : 0))
const languageLabel = computed(() => {
  const labels: Record<string, string> = {
    yaml: 'YAML',
    json: 'JSON',
    bash: 'Shell',
    python: 'Python',
    text: 'TEXT',
  }
  return labels[resolvedLanguage.value]
})

async function onCopy(): Promise<void> {
  const ok = await copyText(props.code)
  if (ok) {
    copied.value = true
    if (resetTimer) clearTimeout(resetTimer)
    resetTimer = setTimeout(() => {
      copied.value = false
    }, 1600)
  } else {
    toast.error('复制失败，请手动选择文本复制')
  }
}
</script>

<template>
  <div class="cb-shell" :class="{ 'cb-wrap': true }">
    <div v-if="title || copyable" class="cb-head">
      <div class="cb-title">
        <span class="cb-dot cb-dot-r" aria-hidden="true" />
        <span class="cb-dot cb-dot-y" aria-hidden="true" />
        <span class="cb-dot cb-dot-g" aria-hidden="true" />
        <span v-if="title" class="cb-title-text">{{ title }}</span>
        <span v-else class="cb-lang">{{ languageLabel }}</span>
        <span v-if="lineCount > 1" class="cb-lines">{{ lineCount }} 行</span>
      </div>
      <button
        v-if="copyable"
        type="button"
        class="cb-copy"
        :class="{ copied }"
        :aria-label="copied ? '已复制' : '复制代码'"
        @click="onCopy"
      >
        <svg
          v-if="!copied"
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="1.8"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <rect x="9" y="9" width="12" height="12" rx="2" />
          <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
        </svg>
        <svg
          v-else
          width="13"
          height="13"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
          aria-hidden="true"
        >
          <path d="M20 6L9 17l-5-5" />
        </svg>
        {{ copied ? '已复制' : '复制' }}
      </button>
    </div>
    <pre class="cb-pre" :style="{ maxHeight }"><code v-html="highlightedHtml" /></pre>
  </div>
</template>

<style scoped>
.cb-shell {
  margin: 0;
  border: 1px solid var(--code-border);
  border-radius: var(--radius-md);
  background: var(--surface-code);
  overflow: hidden;
}

.cb-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  padding: 6px 10px 6px 12px;
  border-bottom: 1px solid var(--code-head-border);
  background: var(--code-head-bg);
}

.cb-title {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.cb-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex: none;
  opacity: 0.85;
}

.cb-dot-r {
  background: #ff5f57;
}

.cb-dot-y {
  background: #febc2e;
}

.cb-dot-g {
  background: #28c840;
}

.cb-title-text {
  margin-left: 6px;
  color: var(--code-title-text);
  font-size: var(--font-size-2xs);
  font-weight: 600;
  letter-spacing: 0.02em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cb-lang {
  margin-left: 6px;
  color: var(--code-lang);
  font-family: var(--font-mono);
  font-size: 10px;
  letter-spacing: 0.08em;
}

.cb-lines {
  color: var(--code-lines);
  font-size: 10px;
}

.cb-copy {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border: 1px solid var(--code-copy-border);
  border-radius: var(--radius-sm);
  background: var(--code-copy-bg);
  color: var(--code-copy-text);
  font-size: var(--font-size-2xs);
  line-height: 1.5;
  cursor: pointer;
  transition:
    background 0.15s ease,
    border-color 0.15s ease,
    color 0.15s ease;
}

.cb-copy:hover {
  background: var(--code-copy-hover-bg);
  border-color: var(--code-copy-hover-border);
  color: var(--code-copy-hover-text);
}

.cb-copy.copied {
  border-color: var(--code-copied-border);
  background: var(--code-copied-bg);
  color: var(--code-copied-text);
}

.cb-pre {
  margin: 0;
  padding: 10px 12px;
  max-height: 420px;
  overflow: auto;
  color: var(--surface-code-text);
  font-family: var(--font-mono);
  font-size: var(--font-size-xs);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 2;
}

.cb-pre :deep(code) {
  font-family: inherit;
  background: none;
}

/* token span 由 v-html 注入，scoped 选择器必须经 :deep() 才能命中 */
.cb-pre :deep(.cb-tok-comment) {
  color: var(--code-tok-comment);
  font-style: italic;
}

.cb-pre :deep(.cb-tok-key) {
  color: var(--code-tok-key);
}

.cb-pre :deep(.cb-tok-string) {
  color: var(--code-tok-string);
}

.cb-pre :deep(.cb-tok-number) {
  color: var(--code-tok-number);
}

.cb-pre :deep(.cb-tok-literal),
.cb-pre :deep(.cb-tok-keyword),
.cb-pre :deep(.cb-tok-anchor) {
  color: var(--code-tok-literal);
}

.cb-pre :deep(.cb-tok-flag) {
  color: var(--code-tok-flag);
}

.cb-pre :deep(.cb-tok-command) {
  color: var(--code-tok-command);
}
</style>
