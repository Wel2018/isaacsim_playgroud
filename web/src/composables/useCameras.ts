import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch, type Ref } from 'vue'

import * as api from '@/api'
import type { PreviewSettings, WebrtcInfo } from '@/api/types'
import { useRealtimeStore } from '@/stores/realtime'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { formatFps, formatMbps, formatMs } from '@/utils/format'

export interface CameraStatItem {
  label: string
  value: string
  title?: string
}

export interface CameraStatRow {
  camera: string
  mode: string
  fallback: boolean
  items: CameraStatItem[]
}

type CameraMode = 'jpeg' | 'webrtc' | 'connecting'

/** 主视角稳定相机名：GUI 模式映射 Isaac Sim 活动视口，无头模式由 Kit 自动创建同名 USD 相机。 */
export const MAIN_VIEW_CAMERA_ID = 'viewport'
/** 旧版本 Kit 在无头模式使用的自动相机名，展示时并入主视角卡片。 */
const LEGACY_MAIN_VIEW_ID = 'auto_view'

interface WebrtcStreamEntry {
  path: string
  whepUrl: string
  pc: RTCPeerConnection | null
  sessionUrl: string | null
  active: boolean
  stopped: boolean
  retryTimer: number | null
  retryDelay: number
  stream: MediaStream | null
  statsSample: {
    at: number
    bytes: number
    frames: number
    emitted: number
    jitterDelay: number
  } | null
}

interface JpegStat {
  bytes: number
  width: number
  height: number
  fetchMs: number
  frames: number[]
}

interface WebrtcStatsResult {
  width: number
  height: number
  fps: number | null
  mbps: number | null
  latencyMs: number | null
  rttMs: number | null
  jitterBufferMs: number | null
  jitterMs: number | null
  lossPercent: number | null
  codec: string
}

function num(record: Record<string, unknown>, key: string): number | null {
  const value = record[key]
  return typeof value === 'number' && Number.isFinite(value) ? value : null
}

function webrtcBaseUrl(info: WebrtcInfo): string {
  const host = info.public_host || window.location.hostname || '127.0.0.1'
  const scheme = window.location.protocol === 'https:' ? 'https:' : 'http:'
  const bracketed = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host
  return `${scheme}//${bracketed}:${info.port}`
}

function waitIceGathering(pc: RTCPeerConnection, timeoutMs = 1500): Promise<void> {
  if (pc.iceGatheringState === 'complete') return Promise.resolve()
  return new Promise((resolve) => {
    let settled = false
    const finish = () => {
      if (settled) return
      settled = true
      window.clearTimeout(timer)
      pc.removeEventListener('icegatheringstatechange', onChange)
      resolve()
    }
    const onChange = () => {
      if (pc.iceGatheringState === 'complete') finish()
    }
    const timer = window.setTimeout(finish, timeoutMs)
    pc.addEventListener('icegatheringstatechange', onChange)
  })
}

async function decodeBlob(blob: Blob): Promise<ImageBitmap | HTMLImageElement> {
  if (typeof createImageBitmap === 'function') {
    return createImageBitmap(blob)
  }
  return new Promise((resolve, reject) => {
    const image = new Image()
    const url = URL.createObjectURL(blob)
    image.onload = () => {
      URL.revokeObjectURL(url)
      resolve(image)
    }
    image.onerror = () => {
      URL.revokeObjectURL(url)
      reject(new Error('图片解码失败'))
    }
    image.src = url
  })
}

function closeDecoded(source: ImageBitmap | HTMLImageElement): void {
  if ('close' in source) source.close()
}

function decodedSize(source: ImageBitmap | HTMLImageElement): { width: number; height: number } {
  if ('naturalWidth' in source) {
    return {
      width: source.naturalWidth || source.width,
      height: source.naturalHeight || source.height,
    }
  }
  return { width: source.width, height: source.height }
}

export function useCameraPreview(sessionId: Ref<string>) {
  const realtime = useRealtimeStore()
  const toast = useToastStore()

  const cameras = ref<string[]>([])
  const webrtcInfo = ref<WebrtcInfo | null>(null)
  const previewSettings = ref<PreviewSettings | null>(null)
  const fps = ref(30)
  const fpsChanging = ref(false)
  const loading = ref(false)
  const error = ref('')
  const modes = reactive<Record<string, CameraMode>>({})
  const ready = reactive<Record<string, boolean>>({})
  const statsRows = ref<CameraStatRow[]>([])

  // 主视角固定为第一路：优先 viewport；旧 Kit 会话只有 auto_view 时沿用其画面；
  // 即使相机列表暂时为空（Kit 尚未推帧），也保留主视角占位卡片。
  const mainCameraId = computed<string>(() => {
    if (cameras.value.includes(MAIN_VIEW_CAMERA_ID)) return MAIN_VIEW_CAMERA_ID
    if (cameras.value.includes(LEGACY_MAIN_VIEW_ID)) return LEGACY_MAIN_VIEW_ID
    return MAIN_VIEW_CAMERA_ID
  })

  const displayCameras = computed<string[]>(() => {
    const main = mainCameraId.value
    const rest = cameras.value.filter(
      (name) => name !== MAIN_VIEW_CAMERA_ID && name !== LEGACY_MAIN_VIEW_ID,
    )
    return [main, ...rest]
  })

  const frameRefs = new Map<string, HTMLElement>()
  const canvasRefs = new Map<string, HTMLCanvasElement>()
  const videoRefs = new Map<string, HTMLVideoElement>()
  const streams = new Map<string, WebrtcStreamEntry>()
  const jpegStats = new Map<string, JpegStat>()
  const loadingFrames = new Set<string>()

  let generation = 0
  let refreshBusy = false
  let refreshPending = false
  let statsBusy = false
  let statsTimer: number | undefined
  let fallbackTimer: number | undefined
  let lastLoadCamerasAt = 0

  function setFrameRef(camera: string, el: unknown): void {
    if (el instanceof HTMLElement) frameRefs.set(camera, el)
    else frameRefs.delete(camera)
  }

  function setCanvasRef(camera: string, el: unknown): void {
    if (el instanceof HTMLCanvasElement) canvasRefs.set(camera, el)
    else canvasRefs.delete(camera)
  }

  function setVideoRef(camera: string, el: unknown): void {
    if (el instanceof HTMLVideoElement) videoRefs.set(camera, el)
    else videoRefs.delete(camera)
  }

  function attachVideo(camera: string, stream: MediaStream): void {
    const video = videoRefs.get(camera)
    if (!video) return
    if (video.srcObject !== stream) video.srcObject = stream
    void video.play().catch(() => undefined)
  }

  function scheduleWebrtcRetry(camera: string, entry: WebrtcStreamEntry, gen: number): void {
    if (entry.stopped || streams.get(camera) !== entry || entry.retryTimer !== null) return
    const delay = entry.retryDelay
    entry.retryDelay = Math.min(10000, entry.retryDelay * 2)
    entry.retryTimer = window.setTimeout(() => {
      entry.retryTimer = null
      if (entry.stopped || streams.get(camera) !== entry || gen !== generation) return
      void connectWebrtc(camera, entry, gen)
    }, delay)
  }

  async function connectWebrtc(
    camera: string,
    entry: WebrtcStreamEntry,
    gen: number,
  ): Promise<void> {
    if (entry.stopped || streams.get(camera) !== entry || gen !== generation) return
    if (entry.retryTimer !== null) {
      window.clearTimeout(entry.retryTimer)
      entry.retryTimer = null
    }
    if (entry.pc) {
      const previous = entry.pc
      entry.pc = null
      try {
        previous.close()
      } catch {
        // 忽略已关闭连接
      }
    }
    const pc = new RTCPeerConnection({ iceServers: [] })
    entry.pc = pc
    const stream = new MediaStream()
    entry.stream = stream
    pc.addTransceiver('video', { direction: 'recvonly' })
    pc.ontrack = (event) => {
      if (entry.stopped || pc !== entry.pc || gen !== generation) return
      if (event.track.kind !== 'video') return
      if (!stream.getTracks().some((track) => track.id === event.track.id)) {
        stream.addTrack(event.track)
      }
      attachVideo(camera, stream)
    }
    pc.onconnectionstatechange = () => {
      if (entry.stopped || pc !== entry.pc) return
      const state = pc.connectionState
      if (state === 'connected') {
        entry.active = true
        entry.retryDelay = 1500
        modes[camera] = 'webrtc'
        // 视频开始播放时 ready 由 <video> @playing 事件置 true；这里先保持 false 直到首帧
        ready[camera] = false
        attachVideo(camera, stream)
      } else if (state === 'failed' || state === 'disconnected') {
        entry.active = false
        modes[camera] = 'jpeg'
        ready[camera] = false
        scheduleWebrtcRetry(camera, entry, gen)
      }
    }
    try {
      const offer = await pc.createOffer()
      await pc.setLocalDescription(offer)
      await waitIceGathering(pc, 1500)
      if (entry.stopped || pc !== entry.pc || gen !== generation) return
      const sdp = pc.localDescription?.sdp ?? offer.sdp ?? ''
      const response = await fetch(entry.whepUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/sdp' },
        body: sdp,
      })
      if (!response.ok) throw new Error(`WHEP ${response.status}`)
      const location = response.headers.get('Location')
      entry.sessionUrl = location ? new URL(location, entry.whepUrl).toString() : null
      const answer = await response.text()
      if (entry.stopped || pc !== entry.pc || gen !== generation) return
      await pc.setRemoteDescription({ type: 'answer', sdp: answer })
    } catch {
      if (entry.stopped || pc !== entry.pc || gen !== generation) return
      entry.active = false
      modes[camera] = 'jpeg'
      scheduleWebrtcRetry(camera, entry, gen)
    }
  }

  function ensureWebrtcStream(
    camera: string,
    path: string,
    whepUrl: string,
    gen: number,
  ): WebrtcStreamEntry {
    const existing = streams.get(camera)
    if (existing && existing.path === path && existing.whepUrl === whepUrl && !existing.stopped) {
      return existing
    }
    if (existing) stopCameraStream(camera)
    const entry: WebrtcStreamEntry = {
      path,
      whepUrl,
      pc: null,
      sessionUrl: null,
      active: false,
      stopped: false,
      retryTimer: null,
      retryDelay: 1500,
      stream: null,
      statsSample: null,
    }
    streams.set(camera, entry)
    void connectWebrtc(camera, entry, gen)
    return entry
  }

  function closeEntry(entry: WebrtcStreamEntry, camera: string): void {
    entry.stopped = true
    entry.active = false
    if (entry.retryTimer !== null) {
      window.clearTimeout(entry.retryTimer)
      entry.retryTimer = null
    }
    const pc = entry.pc
    entry.pc = null
    if (pc) {
      try {
        pc.close()
      } catch {
        // 忽略已关闭连接
      }
    }
    if (entry.sessionUrl) {
      fetch(entry.sessionUrl, { method: 'DELETE', keepalive: true }).catch(() => undefined)
      entry.sessionUrl = null
    }
    const video = videoRefs.get(camera)
    if (video) video.srcObject = null
  }

  function stopCameraStream(camera: string): void {
    const entry = streams.get(camera)
    if (!entry) return
    streams.delete(camera)
    jpegStats.delete(camera)
    closeEntry(entry, camera)
  }

  function stopAllCameraStreams(): void {
    for (const camera of Array.from(streams.keys())) stopCameraStream(camera)
  }

  async function refreshCameraImage(camera: string, gen: number): Promise<void> {
    if (loadingFrames.has(camera)) return
    const canvas = canvasRefs.get(camera)
    if (!canvas) return
    const sid = sessionId.value
    if (!sid) return
    loadingFrames.add(camera)
    const startedAt = performance.now()
    try {
      const query = new URLSearchParams({ session_id: sid, v: String(Date.now()) })
      const response = await fetch(
        `/api/v1/frames/${encodeURIComponent(camera)}?${query.toString()}`,
        { cache: 'no-store' },
      )
      if (!response.ok) return
      const blob = await response.blob()
      const source = await decodeBlob(blob)
      if (gen !== generation || sessionId.value !== sid) {
        closeDecoded(source)
        return
      }
      const target = canvasRefs.get(camera)
      if (!target) {
        closeDecoded(source)
        return
      }
      const { width, height } = decodedSize(source)
      if (width && height && (target.width !== width || target.height !== height)) {
        target.width = width
        target.height = height
      }
      const context = target.getContext('2d')
      if (context) context.drawImage(source, 0, 0)
      closeDecoded(source)
      const finishedAt = performance.now()
      const current = jpegStats.get(camera) ?? {
        bytes: 0,
        width: 0,
        height: 0,
        fetchMs: 0,
        frames: [],
      }
      current.bytes = blob.size
      current.width = width || 0
      current.height = height || 0
      current.fetchMs = finishedAt - startedAt
      current.frames.push(finishedAt)
      if (current.frames.length > 80) current.frames.shift()
      jpegStats.set(camera, current)
      ready[camera] = true
    } catch {
      // 保留上一帧，避免闪烁
    } finally {
      loadingFrames.delete(camera)
    }
  }

  async function loadCameras(): Promise<void> {
    const sid = sessionId.value
    if (!sid) return
    if (refreshBusy) {
      refreshPending = true
      return
    }
    // 防抖：距上次成功 loadCameras 不足 2 秒则跳过，避免频繁重建 WebRTC 连接
    const now = performance.now()
    if (now - lastLoadCamerasAt < 2000) {
      return
    }
    lastLoadCamerasAt = now
    const gen = generation
    refreshBusy = true
    loading.value = true
    try {
      const data = await api.getFramesInfo(sid)
      if (gen !== generation || sessionId.value !== sid) return
      error.value = ''
      const list = data.cameras || []
      for (const camera of cameras.value) {
        if (!list.includes(camera)) {
          stopCameraStream(camera)
          delete modes[camera]
          delete ready[camera]
        }
      }
      cameras.value = list
      webrtcInfo.value = data.webrtc
      previewSettings.value = data.preview
      if (data.preview && typeof data.preview.fps === 'number') fps.value = data.preview.fps
      for (const camera of list) {
        if (!(camera in modes)) modes[camera] = 'jpeg'
        if (!(camera in ready)) ready[camera] = false
      }
      // 主视角占位卡片：若 Kit 尚未上报 viewport/auto_view，给初始 JPEG 模式而非卡在 connecting
      const mainId = mainCameraId.value
      if (!list.includes(mainId)) {
        if (!(mainId in modes)) modes[mainId] = 'jpeg'
        if (!(mainId in ready)) ready[mainId] = false
      }
      await nextTick()
      if (gen !== generation || sessionId.value !== sid) return
      const paths = data.webrtc?.enabled && data.webrtc.paths ? data.webrtc.paths : {}
      const supported = typeof RTCPeerConnection === 'function'
      for (const camera of list) {
        const path = supported ? paths[camera] : undefined
        if (path && data.webrtc) {
          const whepUrl = `${webrtcBaseUrl(data.webrtc)}/${path}/whep`
          const entry = ensureWebrtcStream(camera, path, whepUrl, gen)
          if (entry.active) {
            modes[camera] = 'webrtc'
            continue
          }
          modes[camera] = 'connecting'
          void refreshCameraImage(camera, gen)
          continue
        }
        stopCameraStream(camera)
        modes[camera] = 'jpeg'
        void refreshCameraImage(camera, gen)
      }
      for (const camera of Array.from(streams.keys())) {
        if (!list.includes(camera)) stopCameraStream(camera)
      }
      if (list.length === 0) statsRows.value = []
    } catch (caught) {
      if (gen === generation) error.value = errorMessage(caught)
    } finally {
      refreshBusy = false
      loading.value = false
      if (refreshPending) {
        refreshPending = false
        if (generation === gen) void loadCameras()
      }
    }
  }

  function collectJpegStats(camera: string): {
    width: number
    height: number
    fps: number
    mbps: number | null
    fetchMs: number
  } | null {
    const stat = jpegStats.get(camera)
    if (!stat || stat.frames.length === 0) return null
    const now = performance.now()
    while (stat.frames.length > 0 && now - (stat.frames[0] ?? 0) > 2000) stat.frames.shift()
    let frameRate = 0
    if (stat.frames.length >= 2) {
      const first = stat.frames[0] ?? 0
      const last = stat.frames[stat.frames.length - 1] ?? 0
      const span = last - first
      if (span > 0) frameRate = ((stat.frames.length - 1) * 1000) / span
    }
    const mbps = stat.bytes ? (stat.bytes * 8 * frameRate) / 1e6 : null
    return {
      width: stat.width,
      height: stat.height,
      fps: frameRate,
      mbps,
      fetchMs: stat.fetchMs,
    }
  }

  async function collectWebrtcStats(entry: WebrtcStreamEntry): Promise<WebrtcStatsResult | null> {
    const pc = entry.pc
    if (!pc || pc.connectionState !== 'connected') return null
    let report: RTCStatsReport
    try {
      report = await pc.getStats()
    } catch {
      return null
    }
    const byId = new Map<string, Record<string, unknown>>()
    const inbounds: Record<string, unknown>[] = []
    let selectedPairId = ''
    report.forEach((stat) => {
      const record = stat as unknown as Record<string, unknown>
      const id = typeof record.id === 'string' ? record.id : ''
      if (id) byId.set(id, record)
      if (
        record.type === 'inbound-rtp' &&
        (record.kind === 'video' || record.mediaType === 'video') &&
        record.isRemote !== true
      ) {
        inbounds.push(record)
      }
      if (record.type === 'transport' && typeof record.selectedCandidatePairId === 'string') {
        selectedPairId = record.selectedCandidatePairId
      }
    })
    const inbound = inbounds[inbounds.length - 1]
    if (!inbound) return null
    let pair = selectedPairId ? byId.get(selectedPairId) : undefined
    if (!pair) {
      const candidates: Record<string, unknown>[] = []
      report.forEach((stat) => {
        const record = stat as unknown as Record<string, unknown>
        if (record.type === 'candidate-pair' && record.state === 'succeeded')
          candidates.push(record)
      })
      pair = candidates.find((item) => item.nominated === true) ?? candidates[0]
    }
    const codecId = typeof inbound.codecId === 'string' ? inbound.codecId : ''
    const codec = codecId ? byId.get(codecId) : undefined
    const now = performance.now()
    const bytes = num(inbound, 'bytesReceived') ?? 0
    const frames = num(inbound, 'framesDecoded') ?? num(inbound, 'framesReceived') ?? 0
    const emitted = num(inbound, 'jitterBufferEmittedCount') ?? 0
    const jitterDelay = num(inbound, 'jitterBufferDelay') ?? 0
    const previous = entry.statsSample
    entry.statsSample = { at: now, bytes, frames, emitted, jitterDelay }
    let mbps: number | null = null
    let frameRate: number | null = null
    if (previous && now > previous.at) {
      const seconds = (now - previous.at) / 1000
      mbps = Math.max(0, ((bytes - previous.bytes) * 8) / seconds / 1e6)
      frameRate = Math.max(0, (frames - previous.frames) / seconds)
    }
    if (frameRate === null) frameRate = num(inbound, 'framesPerSecond')
    let jitterBufferMs: number | null = null
    if (previous && emitted > previous.emitted && jitterDelay >= previous.jitterDelay) {
      jitterBufferMs = ((jitterDelay - previous.jitterDelay) / (emitted - previous.emitted)) * 1000
    } else if (emitted > 0) {
      jitterBufferMs = (jitterDelay / emitted) * 1000
    }
    const rtt = pair ? num(pair, 'currentRoundTripTime') : null
    const rttMs = rtt !== null ? rtt * 1000 : null
    const jitter = num(inbound, 'jitter')
    const jitterMs = jitter !== null ? jitter * 1000 : null
    const lost = num(inbound, 'packetsLost') ?? 0
    const received = num(inbound, 'packetsReceived') ?? 0
    const lossPercent = received + lost > 0 ? (Math.max(0, lost) / (received + lost)) * 100 : null
    const latencyMs =
      rttMs !== null || jitterBufferMs !== null
        ? (rttMs !== null ? rttMs / 2 : 0) + (jitterBufferMs ?? 0)
        : null
    const mime = codec && typeof codec.mimeType === 'string' ? codec.mimeType : ''
    return {
      width: num(inbound, 'frameWidth') ?? 0,
      height: num(inbound, 'frameHeight') ?? 0,
      fps: frameRate,
      mbps,
      latencyMs,
      rttMs,
      jitterBufferMs,
      jitterMs,
      lossPercent,
      codec: mime ? mime.replace(/^video\//, '') : 'H.264',
    }
  }

  async function refreshCameraStats(): Promise<void> {
    if (statsBusy || document.hidden) return
    if (!sessionId.value || cameras.value.length === 0) {
      if (statsRows.value.length > 0) statsRows.value = []
      return
    }
    statsBusy = true
    try {
      const rows = await Promise.all(
        displayCameras.value.map(async (camera): Promise<CameraStatRow | null> => {
          const entry = streams.get(camera)
          if (entry?.active) {
            const stats = await collectWebrtcStats(entry)
            if (stats) {
              const detail = [
                stats.rttMs !== null ? `RTT ${formatMs(stats.rttMs)}` : null,
                stats.jitterBufferMs !== null ? `抖动缓冲 ${formatMs(stats.jitterBufferMs)}` : null,
                stats.jitterMs !== null ? `抖动 ${formatMs(stats.jitterMs)}` : null,
              ]
                .filter(Boolean)
                .join(' + ')
              return {
                camera,
                mode: 'WebRTC',
                fallback: false,
                items: [
                  {
                    label: '分辨率',
                    value: stats.width && stats.height ? `${stats.width}×${stats.height}` : '—',
                  },
                  { label: '帧率', value: formatFps(stats.fps) },
                  { label: '带宽', value: formatMbps(stats.mbps) },
                  {
                    label: '延迟',
                    value: stats.latencyMs !== null ? `≈ ${formatMs(stats.latencyMs)}` : '—',
                    title: detail ? `RTT/2 + 抖动缓冲（${detail}）` : '',
                  },
                  {
                    label: '丢包',
                    value: stats.lossPercent !== null ? `${stats.lossPercent.toFixed(1)}%` : '—',
                  },
                  { label: '编码', value: stats.codec },
                ],
              }
            }
          }
          const jpeg = collectJpegStats(camera)
          if (!jpeg) return null
          return {
            camera,
            mode: 'JPEG 回退',
            fallback: true,
            items: [
              {
                label: '分辨率',
                value: jpeg.width && jpeg.height ? `${jpeg.width}×${jpeg.height}` : '—',
              },
              { label: '帧率', value: formatFps(jpeg.fps) },
              { label: '带宽', value: formatMbps(jpeg.mbps) },
              {
                label: '拉取耗时',
                value: formatMs(jpeg.fetchMs),
                title: '浏览器拉取并解码一帧 JPEG 的耗时',
              },
            ],
          }
        }),
      )
      statsRows.value = rows.filter((row): row is CameraStatRow => row !== null)
    } finally {
      statsBusy = false
    }
  }

  const fpsVisible = computed(
    () =>
      Boolean(webrtcInfo.value?.enabled) &&
      cameras.value.length > 0 &&
      typeof RTCPeerConnection === 'function',
  )

  const fpsOptions = computed(() => {
    const values = new Set([15, 30, 60, 90, 120, fps.value])
    return Array.from(values).sort((a, b) => a - b)
  })

  async function changeFps(next: number): Promise<void> {
    const sid = sessionId.value
    if (!sid || fpsChanging.value) return
    const previous = fps.value
    fpsChanging.value = true
    try {
      const settings = await api.putPreviewFps(sid, next)
      if (sessionId.value === sid) fps.value = settings.fps
      toast.success(`相机预览帧率已切换为 ${settings.fps} fps`)
    } catch (caught) {
      fps.value = previous
      toast.error(`切换相机预览帧率失败：${errorMessage(caught)}`)
    } finally {
      fpsChanging.value = false
    }
  }

  function handlePageHide(): void {
    for (const [camera, entry] of streams) {
      closeEntry(entry, camera)
    }
    streams.clear()
  }

  function resetForSession(): void {
    generation += 1
    stopAllCameraStreams()
    loadingFrames.clear()
    frameRefs.clear()
    canvasRefs.clear()
    videoRefs.clear()
    for (const key of Object.keys(modes)) delete modes[key]
    for (const key of Object.keys(ready)) delete ready[key]
    cameras.value = []
    webrtcInfo.value = null
    previewSettings.value = null
    statsRows.value = []
    fps.value = 30
    error.value = ''
    lastLoadCamerasAt = 0
  }

  watch(
    sessionId,
    async (id) => {
      resetForSession()
      if (id) await loadCameras()
    },
    { immediate: true },
  )

  watch(
    () => realtime.framesTick,
    () => {
      const sid = sessionId.value
      if (!sid) return
      if (realtime.framesSessionId && realtime.framesSessionId !== sid) return
      // 仅当存在未连接的相机且列表有变化时才重建，避免每帧 framesTick 触发全量刷新
      const hasInactive = cameras.value.some((camera) => !streams.get(camera)?.active)
      if (!hasInactive) return
      // 防抖：距上次 loadCameras 至少 2 秒才再次执行，避免频繁重建 WebRTC
      void loadCameras()
    },
  )

  watch(
    () => realtime.previewFps,
    (value) => {
      if (!value) return
      if (value.sessionId && value.sessionId !== sessionId.value) return
      if (value.fps !== fps.value) fps.value = value.fps
    },
  )

  onMounted(() => {
    window.addEventListener('pagehide', handlePageHide)
    statsTimer = window.setInterval(() => {
      void refreshCameraStats()
    }, 1000)
    fallbackTimer = window.setInterval(() => {
      if (!sessionId.value || cameras.value.length === 0 || document.hidden) return
      const needsFallback = cameras.value.some((camera) => !streams.get(camera)?.active)
      if (needsFallback) void loadCameras()
    }, 1200)
  })

  onBeforeUnmount(() => {
    window.removeEventListener('pagehide', handlePageHide)
    if (statsTimer !== undefined) window.clearInterval(statsTimer)
    if (fallbackTimer !== undefined) window.clearInterval(fallbackTimer)
    resetForSession()
  })

  return {
    cameras,
    mainCameraId,
    displayCameras,
    webrtcInfo,
    previewSettings,
    fps,
    fpsChanging,
    fpsVisible,
    fpsOptions,
    loading,
    error,
    modes,
    ready,
    statsRows,
    setFrameRef,
    setCanvasRef,
    setVideoRef,
    loadCameras,
    changeFps,
  }
}
