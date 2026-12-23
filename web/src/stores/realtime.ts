import { defineStore } from 'pinia'

import * as api from '@/api'
import type { HealthResponse, WsAck, WsEnvelope } from '@/api/types'
import { errorMessage } from '@/utils/errors'

export type RealtimeLevel = 'info' | 'success' | 'warn' | 'error'

export interface RealtimeEvent {
  id: number
  ts: number
  topic: string
  level: RealtimeLevel
  text: string
  sessionId: string
}

export interface TopicEvent {
  topic: string
  data: Record<string, unknown>
  source: 'ws' | 'sse'
}

type TopicListener = (event: TopicEvent) => void

interface PendingAck {
  resolve: (ack: WsAck) => void
  reject: (error: Error) => void
  timer: number
}

const TOPICS = ['status', 'assets', 'frames', 'commands', 'preview', 'live'] as const

let nextEventId = 1
let requestSeq = 1
let socket: WebSocket | null = null
let stateSource: EventSource | null = null
let reconnectTimer: number | undefined
let pingTimer: number | undefined
let healthTimer: number | undefined
let started = false
let logsSocketWarned = false
const topicListeners = new Set<TopicListener>()
const pendingAcks = new Map<string, PendingAck>()

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : {}
}

function str(value: unknown, fallback = ''): string {
  return typeof value === 'string'
    ? value
    : value === null || value === undefined
      ? fallback
      : String(value)
}

function wsUrl(): string {
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  // 不携带 session_id：UI 订阅全局事件，由页面按当前选中会话过滤，避免切换会话后因旧查询参数收不到事件。
  return `${protocol}//${window.location.host}/ws/v1/service?role=ui`
}

export const useRealtimeStore = defineStore('realtime', {
  state: () => ({
    wsStatus: 'disconnected' as 'connecting' | 'connected' | 'disconnected',
    sseStatus: 'disconnected' as 'connecting' | 'connected' | 'disconnected',
    serviceOnline: false,
    health: null as HealthResponse | null,
    latencyMs: null as number | null,
    events: [] as RealtimeEvent[],
    framesTick: 0,
    framesSessionId: '',
    commandsTick: 0,
    tasksTick: 0,
    previewFps: null as { sessionId: string; fps: number } | null,
  }),
  actions: {
    start(): void {
      if (started) return
      started = true
      this.connectWs()
      this.connectStateSse()
      void this.checkHealth()
      healthTimer = window.setInterval(() => void this.checkHealth(), 15000)
      window.addEventListener('pagehide', this.handlePageHide)
    },
    stop(): void {
      started = false
      window.removeEventListener('pagehide', this.handlePageHide)
      if (reconnectTimer !== undefined) window.clearTimeout(reconnectTimer)
      if (pingTimer !== undefined) window.clearInterval(pingTimer)
      if (healthTimer !== undefined) window.clearInterval(healthTimer)
      reconnectTimer = undefined
      pingTimer = undefined
      healthTimer = undefined
      for (const pending of pendingAcks.values()) {
        window.clearTimeout(pending.timer)
        pending.reject(new Error('实时通道已断开'))
      }
      pendingAcks.clear()
      if (socket) {
        socket.onclose = null
        socket.onmessage = null
        socket.close()
        socket = null
      }
      stateSource?.close()
      stateSource = null
      this.wsStatus = 'disconnected'
      this.sseStatus = 'disconnected'
    },
    handlePageHide(): void {
      const store = useRealtimeStore()
      store.stop()
    },
    async checkHealth(): Promise<void> {
      const startedAt = performance.now()
      try {
        const health = await api.getHealth()
        this.health = health
        this.serviceOnline = true
        this.latencyMs = Math.max(0, Math.round(performance.now() - startedAt))
      } catch {
        this.serviceOnline = false
        this.latencyMs = null
      }
    },
    connectWs(): void {
      if (!started) return
      if (
        socket &&
        (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)
      ) {
        return
      }
      this.wsStatus = 'connecting'
      logsSocketWarned = false
      let ws: WebSocket
      try {
        ws = new WebSocket(wsUrl())
      } catch (error) {
        this.pushEvent('ws', `WebSocket 创建失败：${errorMessage(error)}`, 'error')
        this.scheduleReconnect()
        return
      }
      socket = ws
      ws.onopen = () => {
        if (socket !== ws) return
        this.wsStatus = 'connected'
        this.pushEvent('ws', 'WebSocket 实时通道已连接', 'success')
        if (pingTimer !== undefined) window.clearInterval(pingTimer)
        pingTimer = window.setInterval(() => {
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ type: 'ping', request_id: `ping-${Date.now()}` }))
          }
        }, 15000)
      }
      ws.onmessage = (raw) => {
        if (socket !== ws) return
        let message: WsEnvelope
        try {
          message = JSON.parse(String(raw.data)) as WsEnvelope
        } catch {
          return
        }
        this.handleWsMessage(message)
      }
      ws.onerror = () => {
        if (!logsSocketWarned) {
          logsSocketWarned = true
          this.pushEvent('ws', 'WebSocket 连接异常', 'warn')
        }
      }
      ws.onclose = () => {
        if (socket !== ws) return
        socket = null
        if (pingTimer !== undefined) window.clearInterval(pingTimer)
        pingTimer = undefined
        this.wsStatus = 'disconnected'
        if (started) {
          this.pushEvent('ws', 'WebSocket 断开，2 秒后重连', 'warn')
          this.scheduleReconnect()
        }
      }
    },
    scheduleReconnect(): void {
      if (!started || reconnectTimer !== undefined) return
      reconnectTimer = window.setTimeout(() => {
        reconnectTimer = undefined
        this.connectWs()
      }, 2000)
    },
    connectStateSse(): void {
      if (!started) return
      stateSource?.close()
      this.sseStatus = 'connecting'
      const source = new EventSource('/sse/v1/state')
      stateSource = source
      source.onopen = () => {
        if (stateSource !== source) return
        this.sseStatus = 'connected'
        this.serviceOnline = true
      }
      source.onerror = () => {
        if (stateSource !== source) return
        this.sseStatus = 'disconnected'
      }
      source.addEventListener('ready', () => {
        if (stateSource !== source) return
        this.serviceOnline = true
        this.pushEvent('sse', 'SSE 状态流已就绪', 'info')
      })
      for (const topic of TOPICS) {
        source.addEventListener(topic, (raw) => {
          if (stateSource !== source) return
          try {
            const data = asRecord(JSON.parse(String((raw as MessageEvent).data)) as unknown)
            this.handleTopic(topic, data, 'sse')
          } catch {
            // 忽略坏帧
          }
        })
      }
    },
    handleWsMessage(message: WsEnvelope): void {
      const type = str(message.type)
      if (type === 'hello' || type === 'pong') return
      if (type === 'error') {
        this.pushEvent('ws', `实时通道错误：${str(message.message, '未知错误')}`, 'error')
        return
      }
      if (type === 'command.ack') {
        this.resolveAck(message as WsAck)
        const accepted = message.status === 'accepted'
        const target = str(message.command_id) || str(message.command)
        const job = message.job_id ? `（作业 ${str(message.job_id)}）` : ''
        this.pushEvent(
          'commands',
          accepted
            ? `命令已受理 ${target}${job}`
            : `命令被拒绝：${str(message.message, '未知原因')}`,
          accepted ? 'success' : 'error',
        )
        return
      }
      const topic = str(message.topic)
      if (topic) {
        const data = message.data !== undefined ? asRecord(message.data) : asRecord(message)
        this.handleTopic(topic, data, 'ws')
      }
    },
    handleTopic(topic: string, data: Record<string, unknown>, source: 'ws' | 'sse'): void {
      if (source === 'sse' && this.wsStatus === 'connected') {
        // WS 已连通时由 WS 处理同一主题，避免重复刷新/重复事件。
        if (topic !== 'live') return
      }
      const sid = str(data.session_id)
      if (topic === 'frames') {
        this.framesTick += 1
        this.framesSessionId = sid
      } else if (topic === 'commands') {
        this.commandsTick += 1
        const kind = str(data.kind) || str(data.command_id)
        const event = str(data.event)
        const status = str(data.status)
        const target = str(data.target)
        const jobId = str(data.job_id)
        this.pushEvent(
          'commands',
          `命令 ${kind}${target ? ` · ${target}` : ''} ${event}${status ? ` → ${status}` : ''}${jobId ? ` (${jobId})` : ''}`.trim(),
          status === 'failed' || status === 'timed_out' ? 'error' : 'info',
          sid,
        )
      } else if (topic === 'tasks') {
        this.tasksTick += 1
        const task = str(data.task_name) || str(data.task_id)
        const event = str(data.event)
        const step = str(data.step_id)
        const stepStatus = str(data.step_status)
        this.pushEvent(
          'tasks',
          `任务 ${task} ${event}${step ? ` · 步骤 ${step}` : ''}${stepStatus ? ` (${stepStatus})` : ''}`.trim(),
          event === 'task.finished' && data.status === 'failed' ? 'error' : 'info',
          sid,
        )
      } else if (topic === 'preview') {
        const fps = typeof data.fps === 'number' ? data.fps : null
        if (fps !== null) {
          this.previewFps = { sessionId: sid, fps }
          this.pushEvent('preview', `会话 ${sid || '—'} 预览帧率切换为 ${fps} fps`, 'info', sid)
        }
      } else if (topic === 'status') {
        const phase = str(data.phase)
        const action = str(data.action)
        const command = str(data.command)
        if (phase || action || command) {
          this.pushEvent(
            'status',
            `会话 ${sid || '—'} 状态 ${[action, phase, command].filter(Boolean).join(' / ')}`,
            'info',
            sid,
          )
        }
      } else if (topic === 'live') {
        const live = data.live !== false
        this.pushEvent(
          'live',
          `会话 ${sid || '—'} ${live ? '上线' : '离线'}`,
          live ? 'success' : 'warn',
          sid,
        )
      }
      for (const listener of topicListeners) {
        try {
          listener({ topic, data, source })
        } catch {
          // 单个订阅者异常不影响其他页面
        }
      }
    },
    pushEvent(topic: string, text: string, level: RealtimeLevel = 'info', sessionId = ''): void {
      this.events.unshift({ id: nextEventId++, ts: Date.now(), topic, level, text, sessionId })
      if (this.events.length > 160) this.events.length = 160
    },
    clearEvents(): void {
      this.events = []
    },
    onTopic(listener: TopicListener): () => void {
      topicListeners.add(listener)
      return () => {
        topicListeners.delete(listener)
      }
    },
    sendSocketRequest(
      type: string,
      sessionId: string,
      payload: Record<string, unknown>,
    ): Promise<WsAck> {
      return new Promise((resolve, reject) => {
        if (!socket || socket.readyState !== WebSocket.OPEN) {
          reject(new Error('WebSocket 未连接，请稍后重试'))
          return
        }
        const requestId = `${type}-${Date.now()}-${requestSeq++}`
        const timer = window.setTimeout(() => {
          pendingAcks.delete(requestId)
          reject(new Error('等待服务端确认超时'))
        }, 8000)
        pendingAcks.set(requestId, { resolve, reject, timer })
        socket.send(
          JSON.stringify({
            type,
            session_id: sessionId,
            request_id: requestId,
            payload,
          }),
        )
      })
    },
    resolveAck(ack: WsAck): void {
      const requestId = str(ack.request_id)
      if (!requestId) return
      const pending = pendingAcks.get(requestId)
      if (!pending) return
      pendingAcks.delete(requestId)
      window.clearTimeout(pending.timer)
      pending.resolve(ack)
    },
    async sendWorldControl(
      sessionId: string,
      command: string,
      extra: { frames?: number; scene?: string } = {},
    ): Promise<WsAck> {
      return this.sendSocketRequest('world.control', sessionId, { command, ...extra })
    },
    /**
     * 主视角鼠标交互（拖动环绕/平移、滚轮缩放）。
     * 服务端只做总线转发、不回 ack，因此这里直接发送、不挂等待确认，避免高频手势堆积超时请求。
     */
    sendViewportControl(
      sessionId: string,
      payload: { action: 'orbit' | 'pan' | 'zoom'; dx?: number; dy?: number; delta?: number },
    ): void {
      if (!socket || socket.readyState !== WebSocket.OPEN || !sessionId) return
      socket.send(
        JSON.stringify({
          type: 'viewport.control',
          session_id: sessionId,
          request_id: `viewport-${Date.now()}-${requestSeq++}`,
          payload,
        }),
      )
    },
  },
})
