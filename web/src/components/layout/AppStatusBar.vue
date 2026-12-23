<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

import * as api from '@/api'
import type { StatusInfo, SystemInfo } from '@/api/types'
import AppIcon from '@/components/common/AppIcon.vue'
import { useRealtimeStore } from '@/stores/realtime'
import { useSceneStore } from '@/stores/scene'
import { formatClock } from '@/utils/format'

defineProps<{ logsOpen?: boolean }>()
const emit = defineEmits<{ (event: 'toggle-logs'): void }>()

const realtime = useRealtimeStore()
const sceneStore = useSceneStore()

const now = ref(new Date())
let clockTimer: number | undefined
let statusTimer: number | undefined

const systemInfo = ref<SystemInfo | null>(null)
const runtimeStatus = ref<StatusInfo | null>(null)

const sessionId = computed(() => sceneStore.runtimeSessionId)

const servicePill = computed(() => {
  if (realtime.serviceOnline) return { text: '服务在线', tone: 'ok' }
  if (realtime.sseStatus === 'connecting' || realtime.wsStatus === 'connecting') {
    return { text: '服务连接中', tone: 'warn' }
  }
  return { text: '服务不可用', tone: 'bad' }
})

const latencyPill = computed(() => {
  const ms = realtime.latencyMs
  if (ms === null) return { text: '延迟 --', tone: 'bad' }
  if (ms < 100) return { text: `延迟 ${ms} ms`, tone: 'ok' }
  if (ms < 400) return { text: `延迟 ${ms} ms`, tone: 'warn' }
  return { text: `延迟 ${ms} ms`, tone: 'bad' }
})

const modePill = computed(() => {
  if (!sessionId.value) return { text: '未选场景', tone: '' }
  const status = runtimeStatus.value
  if (!status) return { text: '模式检测中', tone: '' }
  const mode =
    status.launch_mode === 'gui'
      ? 'GUI'
      : status.launch_mode === 'headless'
        ? '无头'
        : '默认模式'
  if (status.live) return { text: `${mode} · Kit 就绪`, tone: 'ok' }
  if (status.running || status.playgroud_online) {
    return { text: `${mode} · 启动中`, tone: 'warn' }
  }
  return { text: `${mode} · 未运行`, tone: '' }
})

const modeTitle = computed(() => {
  if (!sessionId.value) return '当前未选择场景'
  const status = runtimeStatus.value
  if (!status) return `会话 ${sessionId.value} 状态检测中…`
  return [
    `会话：${status.session_id}`,
    `阶段：${status.phase || '未知'}`,
    status.pid ? `PID：${status.pid}` : '',
    status.message ? `消息：${status.message}` : '',
  ]
    .filter(Boolean)
    .join('\n')
})

const wsPill = computed(() => {
  if (realtime.wsStatus === 'connected') return { text: 'WS 已连接', tone: 'ok' }
  if (realtime.wsStatus === 'connecting') return { text: 'WS 连接中', tone: 'warn' }
  return { text: 'WS 未连接', tone: 'bad' }
})

const ssePill = computed(() => {
  if (realtime.sseStatus === 'connected') return { text: 'SSE 已连接', tone: 'ok' }
  if (realtime.sseStatus === 'connecting') return { text: 'SSE 连接中', tone: 'warn' }
  return { text: 'SSE 未连接', tone: 'bad' }
})

const shortIsaacVersion = computed(() => {
  const version = systemInfo.value?.isaacsim_version
  if (!version) return '未知'
  // 6.2.0-rc.14+release.xxx → 6.2.0-rc.14
  return version.split('+')[0]
})

const versionTitle = computed(() => {
  const info = systemInfo.value
  if (!info) return '系统版本信息加载中…'
  return [
    `服务版本：${info.service_version}`,
    `Isaac Sim：${info.isaacsim_version ?? '未知'}`,
    `安装目录：${info.isaacsim_root}`,
    `Python：${info.python_version}`,
    `平台：${info.platform}`,
  ].join('\n')
})

async function refreshRuntime(): Promise<void> {
  const sid = sessionId.value
  if (!sid) {
    runtimeStatus.value = null
    return
  }
  try {
    runtimeStatus.value = await api.getSessionStatus(sid)
  } catch {
    runtimeStatus.value = null
  }
}

onMounted(() => {
  clockTimer = window.setInterval(() => {
    now.value = new Date()
  }, 1000)
  void api
    .getSystemInfo()
    .then((info) => {
      systemInfo.value = info
    })
    .catch(() => {
      systemInfo.value = null
    })
  void refreshRuntime()
  statusTimer = window.setInterval(() => {
    void refreshRuntime()
    // 5s 粒度刷新一次 RTT，15s 的健康检查定时器仍保留。
    void realtime.checkHealth()
  }, 5000)
})

onBeforeUnmount(() => {
  if (clockTimer !== undefined) window.clearInterval(clockTimer)
  if (statusTimer !== undefined) window.clearInterval(statusTimer)
})
</script>

<template>
  <header class="statusbar" role="status" aria-label="系统状态栏">
    <span class="statusbar-label">状态栏</span>
    <div class="status-group">
      <span class="pill" :class="servicePill.tone">{{ servicePill.text }}</span>
      <span class="pill" :class="latencyPill.tone" title="到后端 API 的往返延迟（每 5 秒探测）">
        {{ latencyPill.text }}
      </span>
      <span class="pill" :class="modePill.tone" :title="modeTitle">{{ modePill.text }}</span>
      <span class="pill" :class="wsPill.tone">{{ wsPill.text }}</span>
      <span class="pill" :class="ssePill.tone">{{ ssePill.text }}</span>
    </div>
    <div class="version-meta" :title="versionTitle">
      <span class="meta-chip">服务 v{{ systemInfo?.service_version ?? '--' }}</span>
      <span class="meta-chip">Isaac Sim {{ shortIsaacVersion }}</span>
    </div>
    <div class="grow" />
    <button
      type="button"
      class="logs-toggle"
      :class="{ active: logsOpen }"
      :aria-pressed="Boolean(logsOpen)"
      title="打开 / 关闭日志面板（快捷键 ~）"
      @click="emit('toggle-logs')"
    >
      <AppIcon name="terminal" :size="14" />
      日志 <kbd>~</kbd>
    </button>
    <span class="clock">{{ formatClock(now) }}</span>
  </header>
</template>

<style scoped>
.statusbar {
  z-index: 8;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
  padding: 6px 24px;
  border-top: 1px solid var(--border-default);
  background: color-mix(in srgb, var(--surface-panel) 94%, var(--surface-app));
}

.statusbar-label {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  font-weight: 700;
  letter-spacing: 0.08em;
  white-space: nowrap;
}

.status-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.version-meta {
  display: inline-flex;
  align-items: center;
  gap: 10px;
  padding-left: 12px;
  border-left: 1px solid var(--border-default);
}

.meta-chip {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

.logs-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 9px;
  border: 1px solid var(--border-default);
  border-radius: 999px;
  background: var(--surface-panel-2);
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  cursor: pointer;
  white-space: nowrap;
}

.logs-toggle:hover,
.logs-toggle.active {
  border-color: var(--accent-action);
  color: var(--text-strong);
}

.logs-toggle kbd {
  padding: 0 5px;
  border: 1px solid var(--border-default);
  border-radius: 4px;
  background: var(--surface-panel);
  font-size: 10px;
  line-height: 1.5;
}

.clock {
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

@media (max-width: 920px) {
  .statusbar {
    padding: 6px 12px;
  }

  .version-meta {
    padding-left: 0;
    border-left: none;
  }
}
</style>
