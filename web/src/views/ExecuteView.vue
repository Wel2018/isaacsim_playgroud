<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import * as api from '@/api'
import type { CommandJob, LaunchMode, StatusInfo, TaskRun, TaskSummary } from '@/api/types'
import CodeBlock from '@/components/common/CodeBlock.vue'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { confirmAction } from '@/composables/useConfirm'
import { MAIN_VIEW_CAMERA_ID, useCameraPreview } from '@/composables/useCameras'
import { useRealtimeStore } from '@/stores/realtime'
import { useSceneStore } from '@/stores/scene'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { isTerminalStatus, statusTone, stringify } from '@/utils/format'

const sceneStore = useSceneStore()
const toast = useToastStore()
const realtime = useRealtimeStore()

const selectedSceneId = computed(() => sceneStore.selectedId)
const sessionId = computed(() => sceneStore.runtimeSessionId)
const runtimeStatus = ref<StatusInfo | null>(null)
const online = computed(() =>
  Boolean(runtimeStatus.value?.playgroud_online || runtimeStatus.value?.running),
)
/**
 * Kit 扩展真正就绪：进程拉起只代表 OS 进程存在，扩展加载并开始心跳后 live 才为 true。
 * 启动/重载后的「等待就绪」门控以该信号为准。
 */
const kitReady = computed(() => Boolean(runtimeStatus.value?.live))
const currentRun = ref<TaskRun | null>(sceneStore.lastRun)
const tasks = ref<TaskSummary[]>([])
const jobs = ref<CommandJob[]>([])
const busy = ref(false)
const resetting = ref(false)
/** 启动/重载已下发，正在轮询等待 Kit 心跳就绪；期间启动按钮显示等待态并禁用。 */
const waitingReady = ref(false)
const READY_WAIT_TIMEOUT_MS = 120_000
let readyDeadline = 0
let readyWarned = false
const launchMode = ref<LaunchMode>('headless')
const launchModeTouched = ref(false)

/** 命令作业详情 tooltip：悬停/聚焦/点击「详情」时以浮层展示完整 JSON，不再撑开列表行。 */
const jobTip = ref<{
  visible: boolean
  pinned: boolean
  x: number
  y: number
  below: boolean
  job: CommandJob | null
}>({ visible: false, pinned: false, x: 0, y: 0, below: false, job: null })
let jobTipHideTimer: number | undefined

const currentLaunchMode = computed<LaunchMode | ''>(() => {
  const mode = runtimeStatus.value?.launch_mode
  return mode === 'gui' || mode === 'headless' ? mode : ''
})

const launchModeLabel = computed(() => (launchMode.value === 'gui' ? 'GUI 模式' : '无头模式'))

const {
  cameras,
  mainCameraId,
  displayCameras,
  webrtcInfo,
  fps,
  fpsChanging,
  fpsVisible,
  fpsOptions,
  loading: camerasLoading,
  error: camerasError,
  modes,
  ready,
  statsRows,
  setFrameRef,
  setCanvasRef,
  setVideoRef,
  loadCameras,
  changeFps,
} = useCameraPreview(sessionId)

const TERMINAL = new Set(['succeeded', 'failed', 'canceled', 'timed_out'])

let pollTimer: number | undefined

/** 命令作业始终最新提交的排在最上面（后端已倒序，这里再做一次防御性排序）。 */
const sortedJobs = computed<CommandJob[]>(() =>
  [...jobs.value].sort((a, b) => {
    const byTime = (b.submitted_at ?? 0) - (a.submitted_at ?? 0)
    if (byTime !== 0) return byTime
    return b.job_id.localeCompare(a.job_id)
  }),
)

/** 当前运行的步骤按最新状态在最上面展示，便于第一时间看到刚完成/失败的步骤。 */
const reversedSteps = computed(() =>
  currentRun.value ? [...currentRun.value.steps].reverse() : [],
)

function isMainCamera(name: string): boolean {
  return name === mainCameraId.value || name === MAIN_VIEW_CAMERA_ID
}

function cameraDisplayName(name: string): string {
  return isMainCamera(name) ? '主视角' : name
}

function cameraModeLabel(camera: string): string {
  const mode = modes[camera]
  if (mode === 'webrtc') return 'WebRTC'
  if (mode === 'connecting') return 'WebRTC 连接中'
  return 'JPEG 回退'
}

function cameraModeTone(camera: string): string {
  const mode = modes[camera]
  if (mode === 'webrtc') return 'ok'
  if (mode === 'connecting') return 'warn'
  return ''
}

function setLaunchMode(mode: LaunchMode): void {
  launchMode.value = mode
  launchModeTouched.value = true
}

async function refreshTasks(): Promise<void> {
  try {
    tasks.value = (await api.listTasks()).tasks ?? []
  } catch {
    // 保留上次列表
  }
}

async function refreshJobs(): Promise<void> {
  if (!sessionId.value) {
    jobs.value = []
    return
  }
  try {
    jobs.value = await api.listCommandJobs(sessionId.value, 30)
  } catch {
    // 保留上次列表
  }
}

/** 轮询到 Kit 心跳时结束等待并提示；超时仅警告一次，不终止后台轮询（慢启动仍可能就绪）。 */
function evaluateReady(status: StatusInfo | null): void {
  if (!waitingReady.value) return
  if (status?.live) {
    waitingReady.value = false
    readyWarned = false
    toast.success('Isaac Sim 已就绪：Kit 扩展心跳正常，可以运行任务与重置场景')
    return
  }
  if (!readyWarned && Date.now() > readyDeadline) {
    readyWarned = true
    waitingReady.value = false
    toast.warn('等待 Isaac Sim 就绪超时：进程仍可能在加载，可稍后观察状态标签或查看运行日志')
  }
}

async function refreshStatus(): Promise<void> {
  const sid = sessionId.value
  if (!sid) {
    runtimeStatus.value = null
    return
  }
  try {
    const status = await api.getSessionStatus(sid)
    if (sessionId.value === sid) {
      runtimeStatus.value = status
      evaluateReady(status)
    }
  } catch {
    if (sessionId.value === sid) runtimeStatus.value = null
  }
}

async function syncSceneSession(): Promise<void> {
  if (!selectedSceneId.value) return
  try {
    await sceneStore.syncSession()
  } catch {
    // 错误由 sceneStore.error 保留
  }
  await refreshStatus()
}

async function refreshRun(): Promise<void> {
  if (!currentRun.value) return
  if (TERMINAL.has(currentRun.value.status)) return
  try {
    currentRun.value = await api.getTaskRun(currentRun.value.run_id)
    if (TERMINAL.has(currentRun.value.status)) {
      void refreshJobs()
      void refreshTasks()
    }
  } catch {
    // 短暂失败保留状态
  }
}

function startPolling(): void {
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
  pollTimer = window.setInterval(() => {
    void refreshRun()
    void refreshJobs()
    void refreshStatus()
  }, 1200)
}

onMounted(() => {
  void Promise.allSettled([refreshTasks(), refreshJobs(), loadCameras()])
  startPolling()
  window.addEventListener('keydown', onDocumentKeydown)
})

onBeforeUnmount(() => {
  if (pollTimer !== undefined) window.clearInterval(pollTimer)
  window.removeEventListener('keydown', onDocumentKeydown)
  hideJobTip()
  if (jobTipHideTimer !== undefined) window.clearTimeout(jobTipHideTimer)
  cancelViewDrag()
})

watch(
  () => [selectedSceneId.value, sessionId.value] as const,
  ([sceneId]) => {
    currentRun.value = null
    launchModeTouched.value = false
    if (!sceneId) {
      runtimeStatus.value = null
      jobs.value = []
      return
    }
    void syncSceneSession().then(() => {
      void Promise.allSettled([refreshJobs(), loadCameras()])
    })
  },
  { immediate: true },
)

watch(currentLaunchMode, (mode) => {
  if (mode && !launchModeTouched.value) launchMode.value = mode
})

watch(
  () => sceneStore.lastRun,
  (run) => {
    if (run) currentRun.value = run
  },
)

async function runTask(taskId: string): Promise<void> {
  if (!kitReady.value) {
    toast.warn('Isaac Sim 尚未就绪，请等待状态标签变为「Kit 就绪」后再运行任务')
    return
  }
  busy.value = true
  try {
    const run = await api.runTask(taskId, {})
    currentRun.value = run
    toast.success(`已提交任务：${taskId}`)
    void refreshJobs()
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}

async function cancelRun(): Promise<void> {
  if (!currentRun.value) return
  try {
    currentRun.value = await api.cancelTaskRun(currentRun.value.run_id)
    toast.success('已请求取消运行')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

async function cancelJob(jobId: string): Promise<void> {
  try {
    await api.cancelCommandJob(jobId)
    toast.success('已请求取消命令作业')
    void refreshJobs()
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

function beginReadyWait(action: 'start' | 'reload'): void {
  waitingReady.value = true
  readyWarned = false
  readyDeadline = Date.now() + READY_WAIT_TIMEOUT_MS
  toast.info(
    action === 'start'
      ? 'Isaac Sim 进程启动中，等待 Kit 扩展加载并上报心跳（最多等待 120 秒）…'
      : '仿真重载中，等待 Isaac Sim 重新就绪…',
  )
}

async function lifecycle(action: 'start' | 'reload' | 'stop'): Promise<void> {
  if (!sessionId.value || !selectedSceneId.value) return
  if (action !== 'start') {
    const ok = await confirmAction({
      title: action === 'stop' ? '停止仿真' : '重载仿真',
      message:
        action === 'stop'
          ? '确定停止当前场景的 Isaac Sim 仿真进程？'
          : `确定停掉当前场景仿真，并以${launchModeLabel.value}重新启动？`,
      confirmText: action === 'stop' ? '停止' : '重载',
    })
    if (!ok) return
  }
  busy.value = true
  try {
    if (action !== 'stop') await sceneStore.syncSession()
    const sid = sessionId.value
    const result =
      action === 'start'
        ? await api.startRuntime(sid, launchMode.value)
        : action === 'reload'
          ? await api.reloadRuntime(sid, launchMode.value)
          : await api.stopRuntime(sid)
    if (action === 'stop') {
      waitingReady.value = false
      toast.success(result.message || '已停止 Isaac Sim 仿真进程')
    } else {
      // 接口仅代表进程已拉起/重启指令已接受；就绪以 1.2s 轮询到的 Kit 心跳（live）为准。
      beginReadyWait(action)
    }
    await refreshStatus()
  } catch (err) {
    waitingReady.value = false
    toast.error(errorMessage(err))
  } finally {
    busy.value = false
  }
}

/**
 * 场景重置：不重启 Isaac Sim、不重新加载 USD，
 * 由 Kit 侧执行 timeline stop → 复位脚本态/初始位姿 → play，使场景回到未执行前状态。
 */
async function resetScene(): Promise<void> {
  if (!sessionId.value || resetting.value) return
  const ok = await confirmAction({
    title: '重置场景',
    message:
      '通过「停止 → 播放」时间轴并复位物体位姿，让场景回到任务执行前的初始状态；不会重启 Isaac Sim 进程，也不会重新加载 USD。',
    confirmText: '重置',
  })
  if (!ok) return
  resetting.value = true
  try {
    const result = await api.controlWorldReset(sessionId.value, selectedSceneId.value ?? '')
    toast.success(result.message ? `重置指令已下发：${result.message}` : '场景重置指令已下发，等待 Kit 执行 stop→play 复位')
    await refreshStatus()
    void refreshJobs()
  } catch (err) {
    toast.error(errorMessage(err))
  } finally {
    resetting.value = false
  }
}

function onFpsChange(event: Event): void {
  const value = Number((event.target as HTMLSelectElement).value)
  if (!Number.isFinite(value) || value === fps.value) return
  void changeFps(value)
}

// ---------------------------------------------------------------------------
// 主视角视频窗口鼠标交互：左键拖动环绕、右键/中键/Shift+拖动平移、滚轮缩放，
// 手势增量经 WebSocket viewport.control 转发到 Kit，由仿真主线程驱动活动视口相机。
// ---------------------------------------------------------------------------
interface ViewDragState {
  pointerId: number
  mode: 'orbit' | 'pan'
  lastX: number
  lastY: number
  accDx: number
  accDy: number
  raf: number | null
}

let viewDrag: ViewDragState | null = null
const viewDragging = ref(false)

function onViewPointerDown(event: PointerEvent, camera: string): void {
  if (!isMainCamera(camera) || !sessionId.value) return
  const pan = event.button === 1 || event.button === 2 || event.shiftKey
  if (event.button !== 0 && !pan) return
  event.preventDefault()
  const frame = event.currentTarget as HTMLElement
  try {
    frame.setPointerCapture(event.pointerId)
  } catch {
    // 个别浏览器在指针已释放时调用会抛错，忽略即可
  }
  viewDrag = {
    pointerId: event.pointerId,
    mode: pan ? 'pan' : 'orbit',
    lastX: event.clientX,
    lastY: event.clientY,
    accDx: 0,
    accDy: 0,
    raf: null,
  }
  viewDragging.value = true
}

function flushViewDrag(): void {
  const drag = viewDrag
  if (!drag) return
  drag.raf = null
  const dx = drag.accDx
  const dy = drag.accDy
  drag.accDx = 0
  drag.accDy = 0
  if (dx !== 0 || dy !== 0) {
    realtime.sendViewportControl(sessionId.value, { action: drag.mode, dx, dy })
  }
}

function onViewPointerMove(event: PointerEvent): void {
  const drag = viewDrag
  if (!drag || drag.pointerId !== event.pointerId) return
  drag.accDx += event.clientX - drag.lastX
  drag.accDy += event.clientY - drag.lastY
  drag.lastX = event.clientX
  drag.lastY = event.clientY
  // 用 rAF 合并同一帧内的多次 pointermove，避免高频 WS 消息。
  if (drag.raf === null) drag.raf = window.requestAnimationFrame(flushViewDrag)
}

function finishViewDrag(event?: PointerEvent): void {
  const drag = viewDrag
  if (!drag) return
  if (event && drag.pointerId !== event.pointerId) return
  if (drag.raf !== null) {
    window.cancelAnimationFrame(drag.raf)
    drag.raf = null
  }
  flushViewDrag()
  viewDrag = null
  viewDragging.value = false
}

function cancelViewDrag(): void {
  const raf = viewDrag?.raf
  if (raf !== undefined && raf !== null) window.cancelAnimationFrame(raf)
  viewDrag = null
  viewDragging.value = false
}

function onViewWheel(event: WheelEvent, camera: string): void {
  if (!isMainCamera(camera) || !sessionId.value) return
  event.preventDefault()
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? window.innerHeight : 1
  // 滚轮向上 deltaY<0 → delta>0 → 相机靠近目标（Kit 侧按 exp(-delta) 缩放半径）
  const delta = Math.max(-1, Math.min(1, (-event.deltaY * unit) / 100))
  if (delta !== 0) {
    realtime.sendViewportControl(sessionId.value, { action: 'zoom', delta })
  }
}

// ---------------------------------------------------------------------------
// 命令作业详情 tooltip（Teleport 到 body，避免被列表滚动容器裁剪）
// ---------------------------------------------------------------------------
const jobTipRef = ref<HTMLElement | null>(null)
const JOB_TIP_WIDTH = 420

function positionJobTip(rect: DOMRect): { x: number; y: number; below: boolean } {
  const width = Math.min(JOB_TIP_WIDTH, window.innerWidth - 16)
  const x = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))
  // 触发按钮靠近视口顶部时向下展开，否则向上展开
  const below = rect.top < 300
  const y = below ? rect.bottom + 8 : rect.top - 8
  return { x, y, below }
}

function clearJobTipTimer(): void {
  if (jobTipHideTimer !== undefined) {
    window.clearTimeout(jobTipHideTimer)
    jobTipHideTimer = undefined
  }
}

function scheduleHideJobTip(): void {
  if (jobTip.value.pinned) return
  clearJobTipTimer()
  jobTipHideTimer = window.setTimeout(() => hideJobTip(), 120)
}

function keepJobTip(): void {
  clearJobTipTimer()
}

function onJobTipScroll(event: Event): void {
  // tooltip 内部 JSON 区域滚动时保留浮层；页面/列表滚动则关闭，避免位置错位。
  if (jobTipRef.value && event.target instanceof Node && jobTipRef.value.contains(event.target)) {
    return
  }
  hideJobTip()
}

function hideJobTip(): void {
  clearJobTipTimer()
  window.removeEventListener('scroll', onJobTipScroll, true)
  window.removeEventListener('resize', hideJobTip)
  if (!jobTip.value.visible) return
  jobTip.value = { visible: false, pinned: false, x: 0, y: 0, below: false, job: null }
}

// ---- 任务行 / 作业行右键菜单（原行内按钮迁移） ------------------------------

const {
  menu: taskMenu,
  open: openTaskMenu,
  close: closeTaskMenu,
  onSelect: onTaskMenuSelect,
} = useRowContextMenu<TaskSummary>()

const taskMenuItems = computed<ContextMenuItem[]>(() => {
  const task = taskMenu.value.row
  if (!task) return []
  return [{ key: 'run', label: '运行任务', disabled: !task.valid || busy.value }]
})

const onTaskSelect = onTaskMenuSelect((key, task) => {
  if (key === 'run') void runTask(task.id)
})

const {
  menu: jobMenu,
  open: openJobMenuRaw,
  close: closeJobMenu,
  onSelect: onJobMenuSelect,
} = useRowContextMenu<CommandJob>()

/** 记录右键所在行的位置，供「查看详情」浮层定位（替代原详情按钮的 rect）。 */
const jobMenuTargetRect = ref<DOMRect | null>(null)

function openJobMenu(event: MouseEvent, job: CommandJob): void {
  jobMenuTargetRect.value =
    event.currentTarget instanceof HTMLElement ? event.currentTarget.getBoundingClientRect() : null
  openJobMenuRaw(event, job)
}

const jobMenuItems = computed<ContextMenuItem[]>(() => {
  const job = jobMenu.value.row
  if (!job) return []
  const items: ContextMenuItem[] = [{ key: 'detail', label: '查看详情' }]
  if (!TERMINAL.has(job.status)) {
    items.push({ key: 'cancel', label: '取消作业', danger: true, dividerBefore: true })
  }
  return items
})

function pinJobTipFromMenu(job: CommandJob): void {
  if (jobTip.value.visible && jobTip.value.pinned && jobTip.value.job?.job_id === job.job_id) {
    hideJobTip()
    return
  }
  const rect = jobMenuTargetRect.value
  if (!rect) return
  const pos = positionJobTip(rect)
  clearJobTipTimer()
  jobTip.value = { visible: true, pinned: true, job, ...pos }
  window.addEventListener('scroll', onJobTipScroll, true)
  window.addEventListener('resize', hideJobTip)
}

const onJobSelect = onJobMenuSelect((key, job) => {
  if (key === 'detail') pinJobTipFromMenu(job)
  else if (key === 'cancel') void cancelJob(job.job_id)
})

function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') hideJobTip()
}
</script>

<template>
  <section class="page execute-page">
    <div class="panel lifecycle-bar">
      <span class="tag" :class="kitReady ? 'ok' : online ? 'warn' : 'bad'">
        {{
          sessionId
            ? kitReady
              ? 'Kit 就绪'
              : online
                ? waitingReady
                  ? '等待 Kit 就绪…'
                  : '进程启动中'
                : '仿真离线'
            : '未选择场景'
        }}
      </span>
      <span v-if="online && currentLaunchMode" class="tag info">
        {{ currentLaunchMode === 'gui' ? 'GUI 模式' : '无头模式' }}
      </span>
      <span v-if="sceneStore.detail" class="inline-code">
        {{ sceneStore.detail.name || sceneStore.selectedId }}
      </span>
      <span v-if="sessionId" class="hint">运行时 {{ sessionId }}</span>
      <span v-else class="hint">请先在「场景」页选择场景</span>
      <div class="grow" />
      <div class="mode-switch" role="group" aria-label="启动模式">
        <span class="mode-label">启动模式</span>
        <button
          type="button"
          class="mode-btn"
          :class="{ active: launchMode === 'headless' }"
          :aria-pressed="launchMode === 'headless'"
          :disabled="!sessionId || busy || waitingReady"
          title="无头模式：不打开 Isaac Sim 主窗口（--no-window）"
          @click="setLaunchMode('headless')"
        >
          无头
        </button>
        <button
          type="button"
          class="mode-btn"
          :class="{ active: launchMode === 'gui' }"
          :aria-pressed="launchMode === 'gui'"
          :disabled="!sessionId || busy || waitingReady"
          title="GUI 模式：打开 Isaac Sim 主窗口"
          @click="setLaunchMode('gui')"
        >
          GUI
        </button>
      </div>
      <button
        type="button"
        class="btn sm"
        :disabled="!sessionId || busy || waitingReady || kitReady"
        :title="kitReady ? 'Isaac Sim 已在运行且扩展就绪' : '启动 Isaac Sim 并等待 Kit 扩展就绪'"
        @click="lifecycle('start')"
      >
        <span v-if="waitingReady" class="spinner" aria-hidden="true" />
        {{ waitingReady ? '等待就绪…' : '启动仿真' }}
      </button>
      <button
        type="button"
        class="btn sm"
        :disabled="!sessionId || busy || waitingReady"
        title="停止进程后以当前启动模式重新拉起 Isaac Sim"
        @click="lifecycle('reload')"
      >
        重载配置
      </button>
      <button
        type="button"
        class="btn sm"
        :disabled="!sessionId || resetting || !kitReady"
        title="不重启进程、不重载 USD：通过时间轴停止/播放将场景恢复到初始状态"
        @click="resetScene"
      >
        {{ resetting ? '重置中…' : '重置场景' }}
      </button>
      <button
        type="button"
        class="btn sm danger"
        :disabled="!sessionId || busy"
        @click="lifecycle('stop')"
      >
        停止仿真
      </button>
    </div>

    <div class="exec-workspace">
      <!-- 顶部：相机预览横向并排显示 -->
      <section class="panel camera-strip" aria-label="相机预览">
        <div class="panel-head camera-strip-head">
          <h2>相机预览 <span class="sub">{{ displayCameras.length }} 路</span></h2>
          <div class="toolbar">
            <label v-if="fpsVisible" class="inline-field">
              <span>帧率</span>
              <select
                class="field-select sm"
                :value="fps"
                :disabled="fpsChanging"
                aria-label="相机预览帧率"
                @change="onFpsChange"
              >
                <option v-for="option in fpsOptions" :key="option" :value="option">
                  {{ option }} fps
                </option>
              </select>
            </label>
            <button
              type="button"
              class="btn sm"
              :disabled="!sessionId || camerasLoading"
              @click="loadCameras"
            >
              刷新
            </button>
          </div>
        </div>
        <div class="camera-strip-body">
          <div v-if="camerasError" class="msg-banner error">{{ camerasError }}</div>
          <div v-if="webrtcInfo" class="hint camera-webrtc-hint">
            WebRTC {{ webrtcInfo.enabled ? '已启用' : '未启用' }}
            <template v-if="webrtcInfo.enabled">
              · {{ webrtcInfo.public_host || '127.0.0.1' }}:{{ webrtcInfo.port }}
            </template>
          </div>
          <div v-if="!sessionId" class="empty-state camera-empty">请先在「场景」页选择场景。</div>
          <template v-else>
            <div class="camera-grid camera-grid-strip">
              <div
                v-for="name in displayCameras"
                :key="name"
                class="camera-card"
                :class="{ 'is-main': isMainCamera(name) }"
              >
                <div class="camera-head">
                  <strong>
                    {{ cameraDisplayName(name) }}
                    <span v-if="isMainCamera(name)" class="main-badge" title="与 Isaac Sim 活动视口实时同步">
                      主视角
                    </span>
                  </strong>
                  <span class="tag" :class="cameraModeTone(name)">{{ cameraModeLabel(name) }}</span>
                </div>
                <div
                  class="camera-frame"
                  :class="{
                    interactive: isMainCamera(name),
                    dragging: isMainCamera(name) && viewDragging,
                  }"
                  :ref="(el) => setFrameRef(name, el)"
                  :title="isMainCamera(name) ? '左键拖动环绕 · 右键/Shift+拖动平移 · 滚轮缩放（同步到 Isaac Sim）' : undefined"
                  @pointerdown="onViewPointerDown($event, name)"
                  @pointermove="onViewPointerMove"
                  @pointerup="finishViewDrag($event)"
                  @pointercancel="finishViewDrag()"
                  @wheel="onViewWheel($event, name)"
                  @contextmenu.prevent
                >
                  <canvas
                    :ref="(el) => setCanvasRef(name, el)"
                    class="camera-canvas"
                    :class="{ hidden: modes[name] === 'webrtc' }"
                  />
                  <video
                    :ref="(el) => setVideoRef(name, el)"
                    class="camera-video"
                    :class="{ hidden: modes[name] !== 'webrtc' }"
                    autoplay
                    playsinline
                    muted
                    @playing="ready[name] = true"
                    @waiting="ready[name] = false"
                  />
                  <div v-if="!ready[name]" class="camera-placeholder">
                    {{
                      modes[name] === 'connecting'
                        ? 'WebRTC 连接中…'
                        : modes[name] === 'webrtc'
                          ? '等待视频流…'
                          : isMainCamera(name)
                            ? '等待主视角画面…'
                            : '等待相机帧…'
                    }}
                  </div>
                  <div v-if="isMainCamera(name)" class="camera-hint">
                    左键旋转 · 右键/Shift 平移 · 滚轮缩放
                  </div>
                </div>
              </div>
            </div>
            <div v-if="cameras.length === 0 && !camerasLoading" class="hint camera-empty-hint">
              暂未收到相机帧；主视角会在仿真启动并出帧后自动显示，若配置了 cam_overhead 等相机将一并展示。
            </div>
          </template>
          <div v-if="statsRows.length" class="camera-stats">
            <div v-for="row in statsRows" :key="row.camera" class="camera-stat-row">
              <span class="stat-camera" :title="row.camera">{{ row.camera }}</span>
              <span class="stat-mode" :class="row.fallback ? 'is-jpeg' : 'is-webrtc'">
                {{ row.mode }}
              </span>
              <span class="stat-items">
                <span v-for="item in row.items" :key="item.label" class="stat-item" :title="item.title">
                  <span class="stat-label">{{ item.label }}</span>
                  <span class="stat-value">{{ item.value }}</span>
                </span>
              </span>
            </div>
          </div>
        </div>
      </section>

      <!-- 下方三列：左列任务列表；右侧两列并排命令作业 / 当前运行 -->
      <div class="exec-columns">
        <section class="panel exec-pane exec-tasks-pane" aria-label="任务列表">
          <div class="pane-head">
            <h2>任务列表 <span class="tab-count">{{ tasks.length }}</span></h2>
            <span class="pane-head-hint">悬停行点 ▶ 运行 · 右键打开菜单</span>
          </div>
          <div class="pane-body">
            <div v-if="tasks.length === 0" class="empty-state sm">暂无任务定义</div>
            <div v-else class="list task-list">
              <div
                v-for="task in tasks"
                :key="task.id"
                class="list-item task-row context-row"
                title="悬停点 ▶ 运行 · 右键打开任务操作菜单"
                @contextmenu.prevent="openTaskMenu($event, task)"
              >
                <div class="task-info">
                  <strong>{{ task.name || task.id }}</strong>
                  <small>{{ task.id }} · {{ task.file }}</small>
                  <span v-if="!task.valid" class="tag bad">校验失败</span>
                </div>
                <button
                  type="button"
                  class="task-play"
                  :disabled="busy"
                  :title="`运行任务 ${task.id}`"
                  aria-label="运行任务"
                  @click.stop="runTask(task.id)"
                >
                  <AppIcon name="play" :size="14" />
                </button>
              </div>
            </div>
          </div>
        </section>

        <div class="exec-right">
          <section class="panel exec-pane exec-jobs-pane" aria-label="命令作业">
            <div class="pane-head">
              <h2>命令作业 <span class="tab-count">{{ jobs.length }}</span></h2>
              <button type="button" class="btn sm" @click="refreshJobs">刷新</button>
            </div>
            <div class="pane-body">
              <div v-if="!sessionId" class="empty-state">请先在「场景」页选择场景。</div>
              <div v-else-if="sortedJobs.length === 0" class="empty-state sm">当前场景暂无命令作业</div>
              <div v-else class="list compact-list jobs-list">
                <div
                  v-for="job in sortedJobs"
                  :key="job.job_id"
                  class="list-item job-row context-row"
                  title="右键打开作业操作菜单"
                  @contextmenu.prevent="openJobMenu($event, job)"
                >
                  <div class="job-main">
                    <strong>{{ job.kind }}</strong>
                    <span class="hint">{{ job.target || '—' }}</span>
                    <span class="tag" :class="statusTone(job.status)">{{ job.status }}</span>
                    <span class="hint">{{ job.job_id }}</span>
                  </div>
                </div>
              </div>
            </div>
          </section>

          <section class="panel exec-pane exec-run-pane" aria-label="当前运行">
            <div class="pane-head">
              <h2>
                当前运行
                <span v-if="currentRun" class="tag" :class="statusTone(currentRun.status)">
                  {{ currentRun.status }}
                </span>
              </h2>
              <button
                v-if="currentRun && !isTerminalStatus(currentRun.status)"
                type="button"
                class="btn sm danger"
                @click="cancelRun"
              >
                取消运行
              </button>
            </div>
            <div class="pane-body">
              <div v-if="!currentRun" class="empty-state">
                尚无运行记录。可在「指令」页运行操作指令，或在左侧任务列表右键选择任务运行。
              </div>
              <div v-else class="run-body">
                <div class="run-head">
                  <strong>{{ currentRun.task_name || currentRun.task_id }}</strong>
                  <span class="tag" :class="statusTone(currentRun.status)">{{ currentRun.status }}</span>
                </div>
                <div class="hint">{{ currentRun.run_id }} · 会话 {{ currentRun.session_id }}</div>
                <div class="progress">
                  <div
                    class="progress-fill"
                    :style="{ width: `${Math.round(currentRun.progress * 100)}%` }"
                  />
                </div>
                <div v-if="currentRun.error" class="msg-banner error">
                  {{ currentRun.error.code }}：{{ currentRun.error.message }}
                </div>
                <div class="list compact-list steps-list">
                  <div v-for="step in reversedSteps" :key="step.id" class="list-item step-row">
                    <span>{{ step.name || step.id }}</span>
                    <span class="hint">{{ step.kind || step.type }}</span>
                    <span class="tag" :class="statusTone(step.status)">{{ step.status }}</span>
                  </div>
                </div>
                <details v-if="currentRun.outputs && Object.keys(currentRun.outputs).length">
                  <summary>输出 JSON</summary>
                  <CodeBlock :code="stringify(currentRun.outputs)" language="json" title="run.outputs" />
                </details>
              </div>
            </div>
          </section>
        </div>
      </div>
    </div>

    <Teleport to="body">
      <div
        v-if="jobTip.visible && jobTip.job"
        ref="jobTipRef"
        id="job-detail-tooltip"
        class="job-tooltip"
        :class="{ below: jobTip.below, pinned: jobTip.pinned }"
        :style="{ left: `${jobTip.x}px`, top: `${jobTip.y}px` }"
        role="tooltip"
        @mouseenter="keepJobTip"
        @mouseleave="scheduleHideJobTip"
      >
        <div class="job-tooltip-head">
          <strong>{{ jobTip.job.kind }} · {{ jobTip.job.job_id }}</strong>
          <span class="tag" :class="statusTone(jobTip.job.status)">{{ jobTip.job.status }}</span>
          <button
            type="button"
            class="job-tooltip-close"
            aria-label="关闭详情"
            @click="hideJobTip"
          >
            ×
          </button>
        </div>
        <pre class="code-block job-tooltip-body">{{ stringify(jobTip.job) }}</pre>
        <div class="job-tooltip-foot">右键作业行选择「查看详情」可固定浮层 · 点击 × 或按 Esc 关闭</div>
      </div>
    </Teleport>

    <ContextMenu
      :visible="taskMenu.visible"
      :x="taskMenu.x"
      :y="taskMenu.y"
      :items="taskMenuItems"
      @select="onTaskSelect"
      @close="closeTaskMenu"
    />
    <ContextMenu
      :visible="jobMenu.visible"
      :x="jobMenu.x"
      :y="jobMenu.y"
      :items="jobMenuItems"
      @select="onJobSelect"
      @close="closeJobMenu"
    />
  </section>
</template>

<style scoped>
.page {
  display: grid;
  gap: 10px;
}

/* 执行工作台填满 main.layout 的剩余高度（flex 填充，不再使用 magic calc）：
   生命周期条固定，下方工作区内部各自滚动，列表长度随视口高度自适应而不撑开整页。 */
.execute-page {
  flex: 1 1 auto;
  min-height: 480px;
  height: auto;
  grid-template-rows: auto minmax(0, 1fr);
}

.lifecycle-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 6px 12px;
}

.mode-switch {
  display: inline-flex;
  align-items: center;
  padding: 2px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  background: var(--surface-subtle);
}

.mode-label {
  padding: 0 8px 0 8px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
  white-space: nowrap;
}

.mode-btn {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}

.mode-btn:hover:not(:disabled) {
  color: var(--text-default);
}

.mode-btn.active {
  background: var(--surface-panel);
  color: var(--accent-action);
  box-shadow: var(--shadow-panel);
}

.mode-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

/* 工作区两行：顶部相机条按内容高度，下方两列占满剩余高度 */
.exec-workspace {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  gap: 10px;
  min-height: 0;
}

.tab-count {
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 500;
  font-variant-numeric: tabular-nums;
}

/* 下方整体三列：左任务列表（较窄），右侧 .exec-right 内命令作业 / 当前运行左右并排 */
.exec-columns {
  display: grid;
  grid-template-columns: minmax(220px, 0.82fr) minmax(0, 2.18fr);
  grid-template-rows: minmax(0, 1fr);
  gap: 10px;
  min-height: 0;
}

.exec-right {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  grid-template-rows: minmax(0, 1fr);
  gap: 10px;
  min-height: 0;
}

.exec-pane {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}

.pane-head {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 4px 10px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--border-subtle);
}

.pane-head h2 {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  font-size: var(--font-size-sm);
}

.pane-head-hint {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  white-space: nowrap;
}

.pane-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  min-height: 0;
  padding: 8px 10px;
  overflow: hidden;
}

.run-body,
.step-row,
.task-row,
.job-row {
  display: grid;
  gap: 6px;
}

.task-row.context-row,
.job-row.context-row {
  cursor: context-menu;
}

/* 当前运行面板：头部/进度固定，步骤列表占据剩余高度并内部滚动 */
.run-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding-right: 2px;
}

/* 任务/作业列表：填满窗格剩余高度，行数多时仅列表内部滚动，页面整体不增高。
   align-content:start 防止只有少量行时 grid auto 行被拉伸填满整个列表高度。 */
.pane-body > .list {
  flex: 1;
  min-height: 0;
  align-content: start;
  overflow-y: auto;
  overscroll-behavior: contain;
}

/* 当前运行 / 命令作业：紧凑行 + 自适应填充滚动，避免长列表撑开页面高度 */
.compact-list {
  display: grid;
  gap: 4px;
  align-content: start;
  padding-right: 2px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.steps-list,
.jobs-list {
  flex: 1;
  min-height: 96px;
  max-height: none;
}

.compact-list .list-item {
  padding: 5px 8px;
  gap: 6px;
  border-radius: 6px;
}

.compact-list .step-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto auto;
  align-items: center;
  gap: 4px 8px;
}

.compact-list .step-row > span:first-child {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.compact-list .step-row .hint {
  font-size: var(--font-size-xs);
  white-space: nowrap;
}

.compact-list .job-row {
  gap: 4px 8px;
}

.compact-list .job-main {
  gap: 6px;
  min-width: 0;
}

.compact-list .job-main strong {
  font-size: var(--font-size-sm);
}

.compact-list .job-row .toolbar {
  gap: 4px;
}

.compact-list .job-row .btn.sm {
  height: 26px;
  padding: 0 8px;
}

.compact-list .code-block,
.run-body .code-block {
  max-height: 160px;
  overflow: auto;
}

.run-head,
.task-info,
.job-main {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.task-info small,
.job-main .hint {
  color: var(--text-muted);
}

.task-row,
.job-row {
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: center;
}

/* 任务行信息不溢出：名称/id/文件名截断省略，防止撑破窄列 */
.task-info {
  min-width: 0;
}

.task-info strong,
.task-info small {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 悬停任务行时浮现的绿色播放键：点击直接运行该任务 */
.task-play {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  flex: none;
  border: none;
  border-radius: 50%;
  background: var(--status-success, #22c55e);
  color: #06210f;
  cursor: pointer;
  opacity: 0;
  transform: scale(0.82);
  transition: opacity 0.15s ease, transform 0.15s ease;
  box-shadow: 0 2px 6px rgba(34, 197, 94, 0.35);
}

.task-row:hover .task-play {
  opacity: 1;
  transform: scale(1);
}

.task-play:hover:not(:disabled) {
  background: color-mix(in srgb, var(--status-success, #22c55e) 82%, white);
}

.task-play:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.task-row .code-block,
.job-row .code-block {
  grid-column: 1 / -1;
}

/* 顶部相机预览条：高度随内容，内部相机横向并排，超出时横向滚动 */
.camera-strip {
  display: flex;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
}

.camera-strip-head {
  flex: none;
  padding: 6px 10px;
}

.camera-strip-head h2 {
  margin: 0;
  font-size: var(--font-size-sm);
}

.camera-strip-body {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
  padding: 8px 10px;
}

.camera-webrtc-hint {
  margin: 0;
}

.camera-empty {
  padding: 18px;
}

.inline-field {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
}

.camera-grid {
  display: grid;
  grid-template-columns: 1fr;
  gap: 10px;
}

/* 顶部并排模式：相机卡片按最小宽度横向排列，列宽封顶 460px，
   保证 16:10 画面在常规屏幕上不至于过高；容器横向滚动而不撑开页面高度 */
.camera-grid-strip {
  grid-auto-flow: column;
  grid-auto-columns: minmax(320px, 460px);
  grid-template-columns: none;
  align-items: stretch;
  overflow-x: auto;
  overscroll-behavior-x: contain;
  padding-bottom: 2px;
}

/* 顶部横条中作为统一的深色播放器瓷砖：每路窗口固定 16:10 比例并水平居中，
   宽度由卡片列宽（minmax(280px,1fr)）决定、高度由 aspect-ratio 算出，
   不再写死 height（否则 height 与 aspect-ratio 同时约束会破坏比例）；
   画面由 canvas/video 的 object-fit: contain 在瓷砖内等比居中（黑边） */
.camera-grid-strip .camera-frame {
  display: block;
  width: 100%;
  max-width: 100%;
  height: auto;
  margin: 0 auto;
  aspect-ratio: 16 / 10;
}

.camera-card {
  border: 1px solid var(--border-default);
  border-radius: 8px;
  overflow: hidden;
}

.camera-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 10px;
  background: var(--surface-subtle);
  font-size: var(--font-size-xs);
}

.camera-card.is-main {
  border-color: color-mix(in srgb, var(--accent-action) 45%, var(--border-default));
  box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent-action) 22%, transparent);
}

.camera-head strong {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.main-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--accent-action) 16%, transparent);
  color: var(--accent-action);
  font-size: 10px;
  font-weight: 700;
  letter-spacing: 0.04em;
  white-space: nowrap;
}

.camera-frame {
  position: relative;
  aspect-ratio: 16 / 10;
  background: #0b0d11;
}

/* 主视角视频窗口承接鼠标手势，交互时禁用触摸滚动/文本选择 */
.camera-frame.interactive {
  cursor: grab;
  touch-action: none;
  user-select: none;
  -webkit-user-select: none;
}

.camera-frame.interactive.dragging {
  cursor: grabbing;
}

.camera-hint {
  position: absolute;
  left: 6px;
  bottom: 6px;
  padding: 2px 8px;
  border-radius: 999px;
  background: rgba(8, 10, 14, 0.62);
  color: rgba(231, 237, 246, 0.82);
  font-size: 11px;
  line-height: 1.6;
  pointer-events: none;
  opacity: 0.72;
  transition: opacity 0.15s ease;
}

.camera-frame.interactive:hover .camera-hint,
.camera-frame.interactive.dragging .camera-hint {
  opacity: 1;
}

.camera-empty-hint {
  line-height: 1.6;
}

.camera-canvas,
.camera-video {
  width: 100%;
  height: 100%;
  object-fit: contain;
  display: block;
}

.hidden {
  display: none;
}

.camera-placeholder {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #9aa5b4;
  font-size: 12px;
  /* 不拦截鼠标事件，确保 WebRTC 连接中也能拖动主视角 */
  pointer-events: none;
}

.camera-stats {
  margin-top: 4px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-variant-numeric: tabular-nums;
}

.camera-stat-row {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
  padding: 2px 0;
  line-height: 1.7;
}

.stat-camera {
  flex: 0 0 auto;
  width: 110px;
  font-weight: 600;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stat-mode {
  flex: 0 0 auto;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: 10px;
  font-weight: 600;
  letter-spacing: 0.02em;
}

.stat-mode.is-webrtc {
  background: rgba(34, 197, 94, 0.14);
  color: #16a34a;
}

.stat-mode.is-jpeg {
  background: rgba(245, 158, 11, 0.14);
  color: #d97706;
}

.stat-items {
  display: flex;
  flex: 1 1 auto;
  flex-wrap: wrap;
  gap: 2px 14px;
  min-width: 0;
}

.stat-item {
  display: inline-flex;
  align-items: baseline;
  gap: 4px;
  white-space: nowrap;
}

.stat-label {
  color: var(--text-muted);
  opacity: 0.85;
}

.stat-value {
  color: var(--text);
  font-weight: 500;
}

.empty-state.sm {
  padding: 12px;
}

details summary {
  cursor: pointer;
  font-size: var(--font-size-xs);
  color: var(--text-muted);
}

/* 命令作业详情 tooltip：Teleport 到 body 后仍带本组件 scope 属性，样式生效 */
.job-tooltip {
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

.job-tooltip:not(.below) {
  transform: translateY(-100%);
}

.job-tooltip.pinned {
  border-color: color-mix(in srgb, var(--accent-action) 45%, var(--border-default));
}

.job-tooltip-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-subtle);
}

.job-tooltip-head strong {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--font-size-sm);
}

.job-tooltip-close {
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

.job-tooltip-close:hover {
  background: var(--surface-subtle);
  color: var(--text-strong);
}

.job-tooltip-body {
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

.job-tooltip-foot {
  color: var(--text-muted);
  font-size: 11px;
}

@media (max-width: 1080px) {
  /* 窄屏改为自然文档流：页面整体滚动，各窗格列表恢复限高，避免固定高度挤压 */
  .execute-page {
    flex: none;
    height: auto;
    min-height: 0;
    grid-template-rows: none;
  }

  .exec-workspace {
    grid-template-rows: none;
  }

  .exec-columns,
  .exec-right {
    grid-template-columns: 1fr;
    grid-template-rows: none;
  }

  .exec-pane {
    overflow: visible;
  }

  .pane-body {
    overflow: visible;
  }

  .run-body {
    overflow: visible;
  }

  .steps-list,
  .jobs-list,
  .task-list,
  .pane-body > .list {
    max-height: 46vh;
    min-height: 120px;
  }

  /* 相机条在窄屏改为纵向堆叠，不再横向滚动 */
  .camera-grid-strip {
    grid-auto-flow: row;
    grid-template-columns: 1fr;
    grid-auto-columns: auto;
    overflow-x: visible;
  }

  .camera-grid-strip .camera-frame {
    aspect-ratio: 16 / 10;
    height: auto;
  }

  /* 窄屏下相机名缩短为自适应宽度，指标自动换行 */
  .stat-camera {
    width: auto;
    min-width: 72px;
    max-width: 140px;
  }
}
</style>
