<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import * as api from '@/api'
import AppIcon from '@/components/common/AppIcon.vue'
import type { LogEvent } from '@/api/types'
import { useSceneStore } from '@/stores/scene'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { copyText, downloadText, stringify } from '@/utils/format'

const MAX_PROCESS_LINES = 5000

interface HighlightPart {
  text: string
  hit: boolean
}

const emit = defineEmits<{ (event: 'close'): void }>()

const sceneStore = useSceneStore()
const toast = useToastStore()

const activeTab = ref<'structured' | 'process'>('structured')
const sessionId = computed(() => sceneStore.runtimeSessionId)
const structuredSession = ref('')
const structuredLevel = ref('')
const structuredSource = ref('')
const structuredKeyword = ref('')
const structuredJobId = ref('')
const structuredTaskRunId = ref('')
const structuredOrder = ref<'desc' | 'asc'>('desc')
const structuredLimit = ref(100)
const structuredAutoRefresh = ref(false)

const logEntries = ref<LogEvent[]>([])
const logTotal = ref(0)
const logNextCursor = ref<string | null>(null)
const logCurrentCursor = ref(0)
const cursorStack = ref<number[]>([])
const structuredLoading = ref(false)
const structuredError = ref('')

const processLines = ref<string[]>([])
const processPath = ref('')
const processTruncated = ref(false)
const processMessage = ref('')
const processLoading = ref(false)
const processError = ref('')
const processStatus = ref<'connecting' | 'connected' | 'disconnected'>('disconnected')
const processKeyword = ref('')
const autoScroll = ref(true)
const processContainer = ref<HTMLElement | null>(null)

let logSource: EventSource | null = null
let autoRefreshTimer: number | undefined
let processGeneration = 0

const filteredProcessLines = computed(() => {
  const needle = processKeyword.value.trim().toLowerCase()
  if (!needle) return processLines.value
  return processLines.value.filter((line) => line.toLowerCase().includes(needle))
})

const processStatusText = computed(() => {
  if (processStatus.value === 'connected') return 'SSE 已连接'
  if (processStatus.value === 'connecting') return 'SSE 连接中'
  return 'SSE 未连接'
})

const processStatusClass = computed(() => {
  if (processStatus.value === 'connected') return 'ok'
  if (processStatus.value === 'connecting') return 'warn'
  return 'bad'
})

const structuredPages = computed(() => Math.floor(cursorStack.value.length))

function levelTone(level: string | undefined): string {
  const normalized = (level || '').toLowerCase()
  if (normalized === 'error' || normalized === 'critical') return 'bad'
  if (normalized === 'warning' || normalized === 'warn') return 'warn'
  if (normalized === 'debug') return ''
  return 'info'
}

function hasData(item: LogEvent): boolean {
  return Boolean(item.data && Object.keys(item.data).length > 0)
}

async function fetchStructured(cursor: number): Promise<void> {
  structuredLoading.value = true
  try {
    const page = await api.getLogEvents({
      session_id: structuredSession.value || undefined,
      level: structuredLevel.value || undefined,
      source: structuredSource.value.trim() || undefined,
      q: structuredKeyword.value.trim() || undefined,
      job_id: structuredJobId.value.trim() || undefined,
      task_run_id: structuredTaskRunId.value.trim() || undefined,
      limit: structuredLimit.value,
      cursor,
      order: structuredOrder.value,
    })
    logEntries.value = page.items || []
    logTotal.value = page.total || 0
    logNextCursor.value = page.next_cursor ?? null
    logCurrentCursor.value = cursor
    structuredError.value = ''
  } catch (error) {
    structuredError.value = `查询结构化日志失败：${errorMessage(error)}`
    logEntries.value = []
    logTotal.value = 0
    logNextCursor.value = null
  } finally {
    structuredLoading.value = false
  }
}

async function applyFilters(): Promise<void> {
  cursorStack.value = []
  await fetchStructured(0)
}

function resetFilters(): void {
  structuredLevel.value = ''
  structuredSource.value = ''
  structuredKeyword.value = ''
  structuredJobId.value = ''
  structuredTaskRunId.value = ''
  structuredOrder.value = 'desc'
  structuredLimit.value = 100
  void applyFilters()
}

async function nextPage(): Promise<void> {
  const next = logNextCursor.value
  if (!next) return
  const value = Number(next)
  if (!Number.isFinite(value)) return
  cursorStack.value = [...cursorStack.value, logCurrentCursor.value]
  await fetchStructured(value)
}

async function prevPage(): Promise<void> {
  if (cursorStack.value.length === 0) return
  const stack = [...cursorStack.value]
  const previous = stack.pop() ?? 0
  cursorStack.value = stack
  await fetchStructured(previous)
}

function closeProcessSource(): void {
  if (logSource) {
    logSource.onopen = null
    logSource.onerror = null
    logSource.close()
    logSource = null
  }
  processStatus.value = 'disconnected'
}

function scrollToBottom(): void {
  const el = processContainer.value
  if (!el) return
  el.scrollTop = el.scrollHeight
}

function pushProcessLine(line: string): void {
  processLines.value.push(line)
  if (processLines.value.length > MAX_PROCESS_LINES) {
    processLines.value.splice(0, processLines.value.length - MAX_PROCESS_LINES)
  }
}

async function connectProcessLogs(): Promise<void> {
  const gen = ++processGeneration
  closeProcessSource()
  processError.value = ''
  processMessage.value = ''
  processTruncated.value = false
  processPath.value = ''
  processLines.value = []
  const sid = sessionId.value
  if (!sid) {
    processStatus.value = 'disconnected'
    return
  }
  processLoading.value = true
  try {
    const initial = await api.getProcessLogs(sid, 300)
    if (gen !== processGeneration || sessionId.value !== sid) return
    processLines.value = [...(initial.lines || [])]
    processPath.value = initial.path || ''
    processTruncated.value = Boolean(initial.truncated)
    processMessage.value = initial.message || ''
    if (autoScroll.value) void nextTick(scrollToBottom)
  } catch (error) {
    if (gen !== processGeneration || sessionId.value !== sid) return
    processError.value = `加载进程日志失败：${errorMessage(error)}`
  } finally {
    if (gen === processGeneration) processLoading.value = false
  }
  if (gen !== processGeneration || sessionId.value !== sid) return
  processStatus.value = 'connecting'
  const params = new URLSearchParams({ session_id: sid })
  const source = new EventSource(`/sse/v1/logs?${params.toString()}`)
  logSource = source
  source.onopen = () => {
    if (logSource !== source) return
    processStatus.value = 'connected'
  }
  source.onerror = () => {
    if (logSource !== source) return
    processStatus.value = 'disconnected'
  }
  source.addEventListener('line', (raw) => {
    if (logSource !== source) return
    try {
      const data = JSON.parse(String((raw as MessageEvent).data)) as {
        session_id?: string
        line?: string
      }
      if (data.session_id && data.session_id !== sid) return
      if (typeof data.line !== 'string') return
      pushProcessLine(data.line)
    } catch {
      // 忽略坏帧
    }
  })
}

function clearProcessLogs(): void {
  processLines.value = []
}

function downloadLogs(): void {
  if (filteredProcessLines.value.length === 0) {
    toast.info('当前没有可下载的日志')
    return
  }
  const sid = sessionId.value || 'scene'
  const suffix = processKeyword.value.trim() ? '-filtered' : ''
  downloadText(`isaacsim-${sid}${suffix}-process.log`, `${filteredProcessLines.value.join('\n')}\n`)
}

async function copyPath(): Promise<void> {
  if (!processPath.value) return
  const ok = await copyText(processPath.value)
  if (ok) toast.success('已复制日志路径')
  else toast.error('复制失败')
}

function highlightParts(line: string): HighlightPart[] {
  const needle = processKeyword.value.trim()
  if (!needle) return [{ text: line, hit: false }]
  const lower = line.toLowerCase()
  const target = needle.toLowerCase()
  const parts: HighlightPart[] = []
  let start = 0
  while (start < line.length) {
    const index = lower.indexOf(target, start)
    if (index < 0) {
      parts.push({ text: line.slice(start), hit: false })
      break
    }
    if (index > start) parts.push({ text: line.slice(start, index), hit: false })
    parts.push({ text: line.slice(index, index + needle.length), hit: true })
    start = index + needle.length
  }
  return parts.length > 0 ? parts : [{ text: line, hit: false }]
}

function toggleAutoRefresh(): void {
  if (autoRefreshTimer !== undefined) {
    window.clearInterval(autoRefreshTimer)
    autoRefreshTimer = undefined
  }
  if (structuredAutoRefresh.value) {
    autoRefreshTimer = window.setInterval(() => {
      void fetchStructured(logCurrentCursor.value)
    }, 3000)
  }
}

// ---------------------------------------------------------------------------
// 结构化日志「数据」tooltip（Teleport 到 body，避免被日志滚动容器裁剪）
// ---------------------------------------------------------------------------
const dataTipRef = ref<HTMLElement | null>(null)
const DATA_TIP_WIDTH = 420
const dataTip = ref<{
  visible: boolean
  pinned: boolean
  x: number
  y: number
  below: boolean
  item: LogEvent | null
}>({ visible: false, pinned: false, x: 0, y: 0, below: false, item: null })
let dataTipHideTimer: number | undefined
/** 日志行悬停 1s 后自动弹出数据浮层的定时器。 */
let rowHoverTimer: number | undefined
const ROW_HOVER_DELAY_MS = 1000

function positionDataTip(rect: DOMRect): { x: number; y: number; below: boolean } {
  const width = Math.min(DATA_TIP_WIDTH, window.innerWidth - 16)
  const x = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))
  // 触发行靠近视口顶部时向下展开，否则向上展开（日志抽屉通常位于视口下部）
  const below = rect.top < 300
  const y = below ? rect.bottom + 8 : rect.top - 8
  return { x, y, below }
}

function clearDataTipTimer(): void {
  if (dataTipHideTimer !== undefined) {
    window.clearTimeout(dataTipHideTimer)
    dataTipHideTimer = undefined
  }
}

function clearRowHoverTimer(): void {
  if (rowHoverTimer !== undefined) {
    window.clearTimeout(rowHoverTimer)
    rowHoverTimer = undefined
  }
}

function showDataTipFor(trigger: HTMLElement, item: LogEvent, pinned: boolean): void {
  clearDataTipTimer()
  const pos = positionDataTip(trigger.getBoundingClientRect())
  dataTip.value = { visible: true, pinned, item, ...pos }
  window.addEventListener('scroll', onDataTipScroll, true)
  window.addEventListener('resize', hideDataTip)
}

/** 鼠标悬停日志行满 1s 且该行含 data 时，自动显示数据浮层。 */
function onRowEnter(event: MouseEvent, item: LogEvent): void {
  clearRowHoverTimer()
  if (!hasData(item)) return
  const row = event.currentTarget as HTMLElement
  rowHoverTimer = window.setTimeout(() => {
    if (!dataTip.value.pinned) showDataTipFor(row, item, false)
  }, ROW_HOVER_DELAY_MS)
}

function onRowLeave(): void {
  clearRowHoverTimer()
  scheduleHideDataTip()
}

/** 点击日志行可固定/关闭数据浮层（替代原行尾「数据」按钮）。 */
function onRowClick(event: MouseEvent, item: LogEvent): void {
  if (!hasData(item)) return
  const row = event.currentTarget as HTMLElement
  if (dataTip.value.visible && dataTip.value.pinned && dataTip.value.item === item) {
    hideDataTip()
    return
  }
  clearRowHoverTimer()
  showDataTipFor(row, item, true)
}

/** 把 ISO 时间压缩成 HH:mm:ss（无法解析时回退为原始字符串尾部）。 */
function shortTime(ts: string | undefined): string {
  if (!ts) return ''
  const date = new Date(ts)
  if (!Number.isNaN(date.getTime())) {
    const pad = (value: number) => String(value).padStart(2, '0')
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`
  }
  return ts.length > 19 ? ts.slice(11, 19) : ts
}

/** 单行日志的原生 title：补充行内省略掉的上下文字段。 */
function rowTitle(item: LogEvent): string {
  const parts = [
    item.ts ? `时间：${item.ts}` : '',
    item.level ? `级别：${item.level}` : '',
    item.source ? `来源：${item.source}` : '',
    item.event ? `事件：${item.event}` : '',
    item.message ? `消息：${item.message}` : '',
    item.session_id ? `会话：${item.session_id}` : '',
    item.job_id ? `作业：${item.job_id}` : '',
    item.task_run_id ? `运行：${item.task_run_id}` : '',
    item.step_id ? `步骤：${item.step_id}` : '',
    item.logger ? `logger：${item.logger}` : '',
  ].filter(Boolean)
  if (hasData(item)) parts.push('该行含结构化数据：悬停 1 秒自动显示，点击可固定')
  return parts.join('\n')
}

function scheduleHideDataTip(): void {
  if (dataTip.value.pinned) return
  clearDataTipTimer()
  dataTipHideTimer = window.setTimeout(() => hideDataTip(), 120)
}

function keepDataTip(): void {
  clearDataTipTimer()
}

function onDataTipScroll(event: Event): void {
  // tooltip 内部 JSON 区域滚动时保留浮层；页面/日志列表滚动则关闭，避免位置错位。
  if (dataTipRef.value && event.target instanceof Node && dataTipRef.value.contains(event.target)) {
    return
  }
  hideDataTip()
}

function hideDataTip(): void {
  clearDataTipTimer()
  window.removeEventListener('scroll', onDataTipScroll, true)
  window.removeEventListener('resize', hideDataTip)
  if (!dataTip.value.visible) return
  dataTip.value = { visible: false, pinned: false, x: 0, y: 0, below: false, item: null }
}

function onDocumentKeydown(event: KeyboardEvent): void {
  // tooltip 打开时 Esc 只关闭浮层，并阻断 App 层的 Esc 关抽屉逻辑
  if (event.key === 'Escape' && dataTip.value.visible) {
    event.stopPropagation()
    hideDataTip()
  }
}

watch(sessionId, (id) => {
  structuredSession.value = id
  void applyFilters()
  void connectProcessLogs()
})

watch(structuredAutoRefresh, () => {
  toggleAutoRefresh()
})

watch(activeTab, (tab) => {
  if (tab === 'process' && autoScroll.value) void nextTick(scrollToBottom)
})

watch(
  () => [processLines.value.length, processKeyword.value, autoScroll.value],
  () => {
    if (!autoScroll.value) return
    void nextTick(scrollToBottom)
  },
)

onMounted(() => {
  structuredSession.value = sessionId.value
  void applyFilters()
  void connectProcessLogs()
  window.addEventListener('keydown', onDocumentKeydown, true)
})

onBeforeUnmount(() => {
  processGeneration += 1
  closeProcessSource()
  if (autoRefreshTimer !== undefined) window.clearInterval(autoRefreshTimer)
  window.removeEventListener('keydown', onDocumentKeydown, true)
  hideDataTip()
  clearDataTipTimer()
  clearRowHoverTimer()
})
</script>

<template>
  <aside class="logs-drawer" role="dialog" aria-modal="false" aria-label="日志面板">
    <header class="drawer-head">
      <div class="drawer-title">
        <strong>日志</strong>
        <span v-if="sessionId" class="inline-code">{{ sessionId }}</span>
      </div>

      <div class="drawer-tabs" role="tablist" aria-label="日志类型">
        <button
          type="button"
          role="tab"
          class="tab-btn"
          :class="{ active: activeTab === 'structured' }"
          :aria-selected="activeTab === 'structured'"
          @click="activeTab = 'structured'"
        >
          结构化日志 <span class="count">{{ logTotal }}</span>
        </button>
        <button
          type="button"
          role="tab"
          class="tab-btn"
          :class="{ active: activeTab === 'process' }"
          :aria-selected="activeTab === 'process'"
          @click="activeTab = 'process'"
        >
          进程日志（SSE） <span class="count">{{ processLines.length }}</span>
          <span class="pill mini-pill" :class="processStatusClass">{{ processStatusText }}</span>
        </button>
      </div>

      <div class="grow" />
      <span class="shortcut-hint">按 <kbd>~</kbd> 或 <kbd>Esc</kbd> 关闭</span>
      <button type="button" class="btn sm" aria-label="关闭日志面板" @click="emit('close')">
        关闭
      </button>
    </header>

    <div class="drawer-body">
      <section v-if="activeTab === 'structured'" class="tab-pane">
        <div class="filter-bar-compact">
          <div class="search-box log-keyword-box">
            <AppIcon name="search" :size="13" class="search-box-icon" />
            <input
              v-model="structuredKeyword"
              class="field-input sm"
              type="text"
              placeholder="搜索消息 / 事件关键字"
              aria-label="关键字"
              @keyup.enter="applyFilters"
            />
          </div>
          <select
            v-model="structuredLevel"
            class="field-select sm compact-ctl"
            title="级别阈值"
            aria-label="级别阈值"
          >
            <option value="">全部级别</option>
            <option value="debug">debug+</option>
            <option value="info">info+</option>
            <option value="warning">warning+</option>
            <option value="error">error+</option>
            <option value="critical">critical</option>
          </select>
          <input
            v-model="structuredSource"
            class="field-input sm compact-ctl ctl-source"
            placeholder="来源 source"
            aria-label="来源"
            list="log-source-options"
          />
          <datalist id="log-source-options">
            <option value="service"></option>
            <option value="command"></option>
            <option value="task"></option>
            <option value="runner"></option>
            <option value="command_service"></option>
          </datalist>
          <select
            v-model="structuredSession"
            class="field-select sm compact-ctl ctl-session"
            title="会话"
            aria-label="会话"
          >
            <option value="">全部会话</option>
            <option v-if="sessionId" :value="sessionId">{{ sessionId }}</option>
          </select>
          <input
            v-model="structuredJobId"
            class="field-input sm compact-ctl ctl-id"
            placeholder="作业 ID"
            aria-label="作业 ID"
          />
          <input
            v-model="structuredTaskRunId"
            class="field-input sm compact-ctl ctl-id"
            placeholder="运行 ID"
            aria-label="运行 ID"
          />
          <select
            v-model="structuredOrder"
            class="field-select sm compact-ctl"
            title="排序"
            aria-label="排序"
          >
            <option value="desc">最新在前</option>
            <option value="asc">最早在前</option>
          </select>
          <select
            v-model.number="structuredLimit"
            class="field-select sm compact-ctl ctl-limit"
            title="每页条数"
            aria-label="每页条数"
          >
            <option :value="50">50/页</option>
            <option :value="100">100/页</option>
            <option :value="200">200/页</option>
            <option :value="500">500/页</option>
          </select>
          <button
            type="button"
            class="btn sm primary"
            :disabled="structuredLoading"
            @click="applyFilters"
          >
            <AppIcon name="search" :size="13" />
            {{ structuredLoading ? '查询中' : '查询' }}
          </button>
          <button
            type="button"
            class="btn sm"
            :disabled="structuredLoading"
            title="重置筛选"
            @click="resetFilters"
          >
            <AppIcon name="refresh" :size="13" />
            重置
          </button>
          <label class="check sm auto-check" title="每 3 秒自动刷新当前查询">
            <input v-model="structuredAutoRefresh" type="checkbox" />
            自动刷新
          </label>
        </div>

        <div v-if="structuredError" class="msg-banner error">{{ structuredError }}</div>
        <div v-else-if="structuredLoading && logEntries.length === 0" class="empty-state">
          正在查询结构化日志…
        </div>
        <div v-else-if="logEntries.length === 0" class="empty-state">没有匹配的结构化日志。</div>
        <template v-else>
          <div class="log-columns" aria-hidden="true">
            <span class="lc-time">时间</span>
            <span class="lc-level">级别</span>
            <span class="lc-source">来源</span>
            <span class="lc-main">事件 / 消息（悬停该行 1 秒查看数据）</span>
            <span class="lc-repeat"></span>
            <span class="lc-data"></span>
          </div>
          <div class="structured-list">
            <div
              v-for="(item, index) in logEntries"
              :key="index"
              class="log-event"
              :class="[`tone-${levelTone(item.level) || 'plain'}`, { 'has-data': hasData(item) }]"
              :title="rowTitle(item)"
              @mouseenter="onRowEnter($event, item)"
              @mouseleave="onRowLeave"
              @click="onRowClick($event, item)"
            >
              <time class="le-time">{{ shortTime(item.ts) }}</time>
              <span class="tag le-level" :class="levelTone(item.level)">{{ item.level }}</span>
              <span class="le-source">{{ item.source || '—' }}</span>
              <span class="le-main">
                <strong class="le-name">{{ item.event || 'event' }}</strong>
                <span v-if="item.message" class="le-msg">{{ item.message }}</span>
              </span>
              <span
                v-if="item.repeat_count && item.repeat_count > 1"
                class="tag warn le-repeat"
              >×{{ item.repeat_count }}</span>
              <AppIcon v-if="hasData(item)" name="database" :size="12" class="le-data-icon" />
            </div>
          </div>
          <div class="drawer-footer">
            <span class="footer-summary">
              第 {{ structuredPages + 1 }} 页 · 本页 {{ logEntries.length }} 条 · 共
              {{ logTotal }} 条 · 游标 {{ logCurrentCursor }}
            </span>
            <div class="footer-pager">
              <button
                type="button"
                class="btn sm"
                :disabled="structuredLoading || cursorStack.length === 0"
                @click="prevPage"
              >
                <AppIcon name="chevronRight" :size="13" class="flip-x" />
                上一页
              </button>
              <button
                type="button"
                class="btn sm"
                :disabled="structuredLoading || !logNextCursor"
                @click="nextPage"
              >
                下一页
                <AppIcon name="chevronRight" :size="13" />
              </button>
            </div>
          </div>
        </template>
      </section>

      <section v-else class="tab-pane">
        <div class="process-toolbar">
          <span class="pill" :class="processStatusClass">{{ processStatusText }}</span>
          <button
            type="button"
            class="btn sm"
            :disabled="processLoading"
            @click="connectProcessLogs"
          >
            <AppIcon name="refresh" :size="13" />
            {{ processLoading ? '加载中' : '重新加载' }}
          </button>
          <button type="button" class="btn sm" title="清空当前日志视图" @click="clearProcessLogs">
            <AppIcon name="trash" :size="13" />
            清空
          </button>
          <button type="button" class="btn sm" @click="downloadLogs">
            <AppIcon name="download" :size="13" />
            下载
          </button>
          <label class="inline-field grow">
            <AppIcon name="search" :size="13" class="inline-field-icon" />
            <input
              v-model="processKeyword"
              class="field-input sm"
              placeholder="关键字过滤（高亮匹配）"
              aria-label="过滤进程日志"
            />
          </label>
          <label class="check sm" title="新日志到达时自动滚动到底部">
            <input v-model="autoScroll" type="checkbox" />
            自动滚动
          </label>
          <button type="button" class="btn sm" @click="scrollToBottom">
            <AppIcon name="chevronDown" :size="13" />
            滚到底部
          </button>
          <span v-if="filteredProcessLines.length !== processLines.length" class="hint">
            {{ filteredProcessLines.length }}/{{ processLines.length }} 行
          </span>
        </div>

        <div v-if="processPath" class="process-path">
          <span class="hint">日志文件：</span>
          <code class="inline-code">{{ processPath }}</code>
          <button type="button" class="btn ghost sm" @click="copyPath">复制路径</button>
        </div>
        <div v-if="processTruncated" class="msg-banner warn">
          日志文件较大，仅加载了末尾部分内容。
        </div>
        <div v-if="processMessage" class="msg-banner info">{{ processMessage }}</div>
        <div v-if="processError" class="msg-banner error">{{ processError }}</div>

        <div v-if="!sessionId" class="empty-state">请先在「场景」页选择场景。</div>
        <div v-else-if="processLoading && processLines.length === 0" class="empty-state">
          正在加载进程日志…
        </div>
        <div v-else class="process-output-wrap">
          <div ref="processContainer" class="process-output" role="log" aria-live="off">
            <div v-if="filteredProcessLines.length === 0" class="empty-state">
              {{ processLines.length === 0 ? '暂无进程日志。' : '没有匹配过滤关键字的日志行。' }}
            </div>
            <div v-for="(line, index) in filteredProcessLines" :key="index" class="process-line">
              <template v-for="(part, partIndex) in highlightParts(line)" :key="partIndex">
                <mark v-if="part.hit" class="log-hit">{{ part.text }}</mark>
                <template v-else>{{ part.text }}</template>
              </template>
            </div>
          </div>
        </div>
      </section>
    </div>

    <Teleport to="body">
      <div
        v-if="dataTip.visible && dataTip.item"
        ref="dataTipRef"
        id="log-data-tooltip"
        class="log-data-tooltip"
        :class="{ below: dataTip.below, pinned: dataTip.pinned }"
        :style="{ left: `${dataTip.x}px`, top: `${dataTip.y}px` }"
        role="tooltip"
        @mouseenter="keepDataTip"
        @mouseleave="scheduleHideDataTip"
      >
        <div class="log-data-tooltip-head">
          <strong>
            {{ dataTip.item.event || 'event' }}
            <span class="log-data-tooltip-sub">{{ dataTip.item.source }}</span>
          </strong>
          <button
            type="button"
            class="log-data-tooltip-close"
            aria-label="关闭数据详情"
            @click="hideDataTip"
          >
            ×
          </button>
        </div>
        <pre class="code-block log-data-tooltip-body">{{ stringify(dataTip.item.data) }}</pre>
        <div class="log-data-tooltip-foot">
          {{ dataTip.pinned ? '已固定 · 再次点击日志行、× 或按 Esc 关闭' : '悬停日志行 1 秒自动显示 · 点击日志行可固定' }}
        </div>
      </div>
    </Teleport>
  </aside>
</template>

<style scoped>
.logs-drawer {
  position: fixed;
  right: 0;
  bottom: 0;
  left: 0;
  z-index: 900;
  display: flex;
  flex-direction: column;
  height: 52vh;
  min-height: 320px;
  max-height: 72vh;
  border-top: 1px solid var(--border-default);
  background: var(--surface-panel);
  box-shadow: 0 -12px 32px rgb(0 0 0 / 22%);
}

.logs-drawer-enter-active,
.logs-drawer-leave-active {
  transition:
    transform 0.18s ease,
    opacity 0.18s ease;
}

.logs-drawer-enter-from,
.logs-drawer-leave-to {
  transform: translateY(100%);
  opacity: 0;
}

.drawer-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 14px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--border-subtle);
  background: var(--surface-panel-2);
}

.drawer-title {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.drawer-title strong {
  font-size: var(--font-size-sm);
}

.drawer-tabs {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border: 1px solid transparent;
  border-radius: 999px;
  background: transparent;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  cursor: pointer;
}

.tab-btn:hover {
  background: var(--surface-hover);
  color: var(--text-strong);
}

.tab-btn.active {
  border-color: var(--accent-action);
  background: var(--surface-panel);
  color: var(--text-strong);
  font-weight: 600;
}

.tab-btn .count {
  color: var(--text-muted);
  font-variant-numeric: tabular-nums;
}

.mini-pill {
  padding: 0 5px;
  font-size: 10px;
}

.shortcut-hint {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  white-space: nowrap;
}

.shortcut-hint kbd {
  padding: 0 4px;
  border: 1px solid var(--border-default);
  border-radius: 4px;
  background: var(--surface-panel);
  font-size: 10px;
}

.drawer-body {
  display: flex;
  flex: 1;
  min-height: 0;
  padding: 10px 16px 12px;
}

.tab-pane {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 8px;
  min-width: 0;
  min-height: 0;
}

/* ── 紧凑单行筛选栏：所有控件集成一行，窄屏横向滚动 ── */
.filter-bar-compact {
  display: flex;
  flex: none;
  flex-wrap: nowrap;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  padding-bottom: 3px;
  scrollbar-width: thin;
}

.filter-bar-compact .btn {
  flex: none;
  white-space: nowrap;
}

.log-keyword-box {
  position: relative;
  display: flex;
  flex: 0 1 230px;
  min-width: 150px;
}

.log-keyword-box .field-input {
  width: 100%;
  min-width: 0;
  padding-left: 26px;
}

.log-keyword-box .search-box-icon {
  position: absolute;
  top: 50%;
  left: 8px;
  flex: none;
  color: var(--text-muted);
  pointer-events: none;
  transform: translateY(-50%);
}

.compact-ctl {
  flex: none;
  width: auto;
  max-width: 170px;
  padding-top: 3px;
  padding-bottom: 3px;
  font-size: var(--font-size-2xs);
}

.ctl-source {
  width: 108px;
}

.ctl-session {
  width: 150px;
}

.ctl-id {
  width: 96px;
}

.ctl-limit {
  width: 82px;
}

.auto-check {
  flex: none;
  white-space: nowrap;
}

.check.sm {
  font-size: var(--font-size-xs);
}

/* ── 日志列表：表头与每一行共用同一栅格，单行显示不换行 ── */
.log-columns,
.log-event {
  display: grid;
  grid-template-columns: 58px 54px minmax(86px, 132px) minmax(0, 1fr) auto 16px;
  align-items: center;
  gap: 8px;
}

.log-columns {
  flex: none;
  padding: 2px 10px 5px;
  border-bottom: 1px solid var(--border-subtle);
  color: var(--text-muted);
  font-size: 10.5px;
  white-space: nowrap;
}

.structured-list {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 1px;
  min-height: 0;
  overflow: auto;
  padding: 4px 2px 4px 0;
}

.log-event {
  min-width: 0;
  padding: 3px 10px;
  border-radius: 6px;
  cursor: default;
}

.log-event.has-data {
  cursor: pointer;
}

.log-event:hover {
  background: var(--surface-hover);
}

.le-time {
  color: var(--text-muted);
  font-family: var(--font-mono);
  font-size: 10.5px;
  white-space: nowrap;
}

.le-level {
  justify-self: start;
  max-width: 54px;
  padding: 0 6px;
  overflow: hidden;
  font-size: 10px;
  line-height: 16px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.le-source {
  min-width: 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 11px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.le-main {
  display: flex;
  min-width: 0;
  align-items: baseline;
}

.le-name {
  flex: none;
  max-width: 42%;
  overflow: hidden;
  color: var(--text-strong);
  font-family: var(--font-mono);
  font-size: 11.5px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.le-msg {
  min-width: 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.le-msg::before {
  content: '·';
  margin: 0 6px;
  color: var(--text-disabled);
}

.le-repeat {
  justify-self: end;
  padding: 0 5px;
  font-size: 10px;
  line-height: 16px;
}

.le-data-icon {
  justify-self: center;
  color: var(--text-disabled);
}

.log-event:hover .le-data-icon {
  color: var(--accent-action);
}

/* ── 抽屉底部固定分页栏 ── */
.drawer-footer {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 6px 2px 0;
  border-top: 1px solid var(--border-subtle);
}

.footer-summary {
  min-width: 0;
  overflow: hidden;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.footer-pager {
  display: flex;
  flex: none;
  gap: 6px;
}

.flip-x {
  transform: rotate(180deg);
}

.inline-field-icon {
  flex: none;
  color: var(--text-muted);
}

.process-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 10px;
}

.inline-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  white-space: nowrap;
}

.inline-field.grow {
  flex: 1;
  min-width: 180px;
}

.inline-field.grow .field-input {
  flex: 1;
  width: auto;
  min-width: 0;
}

.process-path {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.process-output-wrap {
  display: flex;
  flex: 1;
  min-height: 0;
}

.process-output {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 8px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-code);
  color: var(--surface-code-text);
  font-family: var(--font-mono);
  font-size: var(--font-size-xs);
  line-height: 1.5;
}

.process-line {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  min-height: 1.5em;
}

.process-output .empty-state {
  color: var(--text-disabled);
}

.log-hit {
  padding: 0 1px;
  border-radius: 2px;
  background: var(--status-running);
  color: #1b1b1b;
}

/* 结构化日志数据 tooltip：Teleport 到 body 后仍带本组件 scope 属性，样式生效 */
.log-data-tooltip {
  position: fixed;
  z-index: 1200;
  display: flex;
  flex-direction: column;
  width: min(420px, calc(100vw - 16px));
  max-height: min(62vh, 540px);
  padding: 10px 12px 8px;
  border: 1px solid var(--border-default);
  border-radius: 10px;
  background: var(--surface-panel);
  box-shadow: 0 18px 48px rgba(0, 0, 0, 0.32);
  font-size: var(--font-size-xs);
}

.log-data-tooltip:not(.below) {
  transform: translateY(-100%);
}

.log-data-tooltip.pinned {
  border-color: color-mix(in srgb, var(--accent-action) 45%, var(--border-default));
}

.log-data-tooltip-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-subtle);
}

.log-data-tooltip-head strong {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--font-size-sm);
}

.log-data-tooltip-sub {
  margin-left: 6px;
  color: var(--text-muted);
  font-weight: 400;
  font-size: var(--font-size-2xs);
}

.log-data-tooltip-close {
  width: 24px;
  height: 24px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--text-muted);
  font-size: 18px;
  line-height: 1;
  cursor: pointer;
}

.log-data-tooltip-close:hover {
  background: var(--surface-subtle);
  color: var(--text-strong);
}

.log-data-tooltip-body {
  flex: 1;
  min-height: 0;
  margin: 8px 0;
  padding: 8px 10px;
  overflow: auto;
  overscroll-behavior: contain;
  border-radius: 8px;
  font-size: 11px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
}

.log-data-tooltip-foot {
  color: var(--text-muted);
  font-size: 11px;
}

@media (max-width: 920px) {
  .logs-drawer {
    height: 72vh;
    max-height: 82vh;
  }

  .drawer-body {
    padding: 8px 10px 10px;
  }

  .shortcut-hint {
    display: none;
  }
}
</style>
