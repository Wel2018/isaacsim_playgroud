<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { RouterLink } from 'vue-router'

import * as api from '@/api'
import type {
  CommandJob,
  HealthResponse,
  LiveSessionInfo,
  StatusInfo,
  TaskSummary,
} from '@/api/types'
import PageHeader from '@/components/common/PageHeader.vue'
import { useRealtimeStore } from '@/stores/realtime'
import { useSceneStore } from '@/stores/scene'
import { formatRelativeAge, formatTime, statusTone } from '@/utils/format'

const sceneStore = useSceneStore()
const realtime = useRealtimeStore()

const health = ref<HealthResponse | null>(null)
const liveSessions = ref<LiveSessionInfo[]>([])
const tasks = ref<TaskSummary[]>([])
const runtimeStatus = ref<StatusInfo | null>(null)
const recentJobs = ref<CommandJob[]>([])
const loading = ref(true)

const sessionId = computed(() => sceneStore.runtimeSessionId)
const kitReady = computed(() => Boolean(runtimeStatus.value?.live))
const runningJobs = computed(() =>
  recentJobs.value.filter((job) => ['queued', 'dispatched', 'running'].includes(job.status)),
)
const validTaskCount = computed(() => tasks.value.filter((task) => task.valid).length)

interface QuickLink {
  to: string
  title: string
  desc: string
  path: string
}

const quickLinks: QuickLink[] = [
  {
    to: '/scenes',
    title: '场景管理',
    desc: '选择 USD 场景、维护 watch 资源与物理配置',
    path: 'M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3zM12 12l8-4.5M12 12v9M12 12L4 7.5',
  },
  {
    to: '/instructions',
    title: '操作指令',
    desc: '编排抓放步骤、编译任务 YAML 并试运行',
    path: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
  },
  {
    to: '/execute',
    title: '执行中心',
    desc: '启停仿真、重置场景、跟踪作业与相机预览',
    path: 'M4 6h16M4 12h16M4 18h16M8 4v4M16 10v4M10 16v4',
  },
  {
    to: '/integrations',
    title: '集成中心',
    desc: '原子命令目录与编排系统 YAML 导出',
    path: 'M10 3h4v4h3a1 1 0 0 1 1 1v3h-4v2h4v3a1 1 0 0 1-1 1h-3v4h-4v-4H7a1 1 0 0 1-1-1v-3h4v-2H6V8a1 1 0 0 1 1-1h3V3z',
  },
  {
    to: '/settings',
    title: '系统设置',
    desc: 'Isaac Sim 路径、运行参数与通道状态',
    path: 'M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.9l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.9-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1-1.5 1.7 1.7 0 0 0-1.9.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.9 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1 1.7 1.7 0 0 0-.3-1.9l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.9.3H10a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.9-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.9V10a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z',
  },
]

const kpis = computed(() => [
  {
    key: 'health',
    label: '后端服务',
    value: health.value?.status === 'ok' ? '在线' : realtime.serviceOnline ? '在线' : '检测中',
    sub: health.value?.schema ? `schema ${health.value.schema}` : 'FastAPI · :18100',
    tone: health.value?.status === 'ok' || realtime.serviceOnline ? 'ok' : 'warn',
  },
  {
    key: 'live',
    label: 'Kit 在线会话',
    value: String(liveSessions.value.length),
    sub: liveSessions.value[0]?.mode === 'gui' ? '含 GUI 会话' : '心跳租约内',
    tone: liveSessions.value.length ? 'ok' : 'muted',
  },
  {
    key: 'scenes',
    label: '场景配置',
    value: String(sceneStore.scenes.length),
    sub: sceneStore.selectedId ? `当前：${sceneStore.selectedId}` : '未选择当前场景',
    tone: sceneStore.scenes.length ? 'ok' : 'muted',
  },
  {
    key: 'tasks',
    label: '任务定义',
    value: String(tasks.value.length),
    sub: `${validTaskCount.value} 个校验通过`,
    tone: tasks.value.length ? 'ok' : 'muted',
  },
  {
    key: 'jobs',
    label: '当前会话作业',
    value: String(recentJobs.value.length),
    sub: runningJobs.value.length ? `${runningJobs.value.length} 个进行中` : '无进行中作业',
    tone: runningJobs.value.length ? 'warn' : 'muted',
  },
])

function channelLabel(status: string): string {
  if (status === 'connected') return '已连接'
  if (status === 'connecting') return '连接中'
  return '未连接'
}

function jobErrorMessage(job: CommandJob): string {
  const message = job.error?.message
  return typeof message === 'string' ? message : ''
}

async function refreshAll(): Promise<void> {
  const sid = sessionId.value
  const results = await Promise.allSettled([
    api.getHealth(),
    api.listLiveSessions(),
    api.listTasks(),
    sid ? api.getSessionStatus(sid) : Promise.resolve(null),
    sid ? api.listCommandJobs(sid, 8) : Promise.resolve([]),
    sceneStore.scenes.length === 0 ? sceneStore.loadScenes() : Promise.resolve(),
  ])
  if (results[0].status === 'fulfilled') health.value = results[0].value
  if (results[1].status === 'fulfilled') liveSessions.value = results[1].value ?? []
  if (results[2].status === 'fulfilled') tasks.value = results[2].value.tasks ?? []
  if (results[3].status === 'fulfilled') runtimeStatus.value = results[3].value
  if (results[4].status === 'fulfilled') recentJobs.value = results[4].value ?? []
  loading.value = false
}

let timer: number | undefined

onMounted(() => {
  void refreshAll()
  timer = window.setInterval(() => void refreshAll(), 3000)
})

onBeforeUnmount(() => {
  if (timer !== undefined) window.clearInterval(timer)
})
</script>

<template>
  <section class="page dashboard-page">
    <PageHeader
      eyebrow="DASHBOARD / OVERVIEW"
      title="仪表盘"
      description="汇总服务健康、Isaac Sim 在线会话、场景与任务资产，以及当前场景的最新命令作业。"
    >
      <template #actions>
        <RouterLink class="btn primary" to="/execute">前往执行中心</RouterLink>
      </template>
    </PageHeader>

    <div class="kpi-grid">
      <div v-for="kpi in kpis" :key="kpi.key" class="panel kpi-card" :class="`tone-${kpi.tone}`">
        <span class="kpi-label">{{ kpi.label }}</span>
        <span class="kpi-value">{{ kpi.value }}</span>
        <span class="kpi-sub">{{ kpi.sub }}</span>
      </div>
    </div>

    <div class="dash-grid">
      <div class="dash-col-main">
        <article class="panel">
          <div class="panel-head">
            <h2>Isaac Sim 在线会话</h2>
            <span class="sub">由 Kit 扩展心跳租约判定 · 每 3 秒刷新</span>
          </div>
          <div class="panel-pad">
            <div v-if="loading && liveSessions.length === 0" class="empty-state sm">加载中…</div>
            <div v-else-if="liveSessions.length === 0" class="empty-state sm">
              暂无在线的 Isaac Sim 会话。前往「执行中心」启动仿真，或在外部以托管模式启动 Kit 扩展。
            </div>
            <div v-else class="live-list">
              <div v-for="s in liveSessions" :key="s.session_id" class="live-row">
                <div class="live-main">
                  <strong class="cell-mono">{{ s.session_name || s.session_id }}</strong>
                  <small class="cell-mono">{{ s.session_id }}<span v-if="s.host"> · {{ s.host }}</span></small>
                </div>
                <div class="live-meta">
                  <span class="tag" :class="s.mode === 'gui' ? 'info' : 'ok'">
                    {{ s.mode === 'gui' ? 'GUI' : 'Headless' }}
                  </span>
                  <span class="tag" :class="s.live === false ? 'warn' : 'ok'">
                    {{ s.phase || 'running' }}
                  </span>
                  <span class="hint">{{ formatRelativeAge(s.age_seconds ?? 0) }}心跳</span>
                  <span v-if="s.cameras?.length" class="hint">{{ s.cameras.length }} 路相机</span>
                </div>
              </div>
            </div>
          </div>
        </article>

        <article class="panel">
          <div class="panel-head">
            <h2>任务定义</h2>
            <span class="sub">{{ tasks.length }} 个 · 来自 tasks/ 目录与场景编译产物</span>
            <RouterLink class="head-link" to="/execute">执行中心 →</RouterLink>
          </div>
          <div class="panel-pad flush">
            <div v-if="tasks.length === 0" class="empty-state sm">暂无任务定义。</div>
            <div v-else class="task-table">
              <div class="task-row task-row-head">
                <span>任务</span>
                <span>标签</span>
                <span>校验</span>
                <span>文件</span>
              </div>
              <RouterLink
                v-for="task in tasks.slice(0, 8)"
                :key="task.id"
                class="task-row"
                to="/execute"
                :title="`在执行中心运行 ${task.name || task.id}`"
              >
                <span class="task-name">
                  <strong>{{ task.name || task.id }}</strong>
                  <small class="cell-mono">{{ task.id }}</small>
                </span>
                <span class="task-tags">
                  <span v-for="tag in task.tags.slice(0, 3)" :key="tag" class="tag info">{{ tag }}</span>
                  <span v-if="task.tags.length === 0" class="hint">—</span>
                </span>
                <span>
                  <span class="tag" :class="task.valid ? 'ok' : 'bad'">
                    {{ task.valid ? '通过' : `${task.errors.length} 个错误` }}
                  </span>
                </span>
                <span class="task-file cell-mono" :title="task.file">{{ task.file }}</span>
              </RouterLink>
            </div>
          </div>
        </article>

        <article class="panel">
          <div class="panel-head">
            <h2>当前场景最新作业</h2>
            <span class="sub">{{ sessionId || '未选择场景' }}</span>
            <RouterLink class="head-link" to="/execute">全部作业 →</RouterLink>
          </div>
          <div class="panel-pad flush">
            <div v-if="!sessionId" class="empty-state sm">请先在「场景」页选择场景。</div>
            <div v-else-if="recentJobs.length === 0" class="empty-state sm">当前会话暂无命令作业。</div>
            <div v-else class="job-table">
              <div v-for="job in recentJobs" :key="job.job_id" class="job-row">
                <span class="job-kind cell-mono">{{ job.kind }}</span>
                <span class="tag" :class="statusTone(job.status)">{{ job.status }}</span>
                <span class="job-time hint">{{ formatTime(job.submitted_at) }}</span>
                <span v-if="jobErrorMessage(job)" class="job-error" :title="jobErrorMessage(job)">
                  {{ jobErrorMessage(job) }}
                </span>
              </div>
            </div>
          </div>
        </article>
      </div>

      <div class="dash-col-side">
        <article class="panel">
          <div class="panel-head">
            <h2>当前运行时</h2>
          </div>
          <div class="panel-pad">
            <div class="rt-scene">
              <span class="hint">场景</span>
              <strong>{{ sceneStore.detail?.name || sceneStore.selectedId || '未选择' }}</strong>
            </div>
            <div class="rt-scene">
              <span class="hint">会话 ID</span>
              <strong class="cell-mono">{{ sessionId || '—' }}</strong>
            </div>
            <div class="rt-status">
              <span class="tag" :class="kitReady ? 'ok' : runtimeStatus?.running ? 'warn' : 'bad'">
                {{
                  !sessionId
                    ? '未选择场景'
                    : kitReady
                      ? 'Kit 就绪'
                      : runtimeStatus?.running
                        ? '进程已启动 · 等待心跳'
                        : '仿真离线'
                }}
              </span>
              <span v-if="runtimeStatus?.phase" class="hint">phase: {{ runtimeStatus.phase }}</span>
              <span v-if="runtimeStatus?.pid" class="hint">PID {{ runtimeStatus.pid }}</span>
            </div>
            <div class="rt-actions">
              <RouterLink class="btn sm primary" to="/execute">打开执行中心</RouterLink>
              <RouterLink class="btn sm" to="/scenes">切换场景</RouterLink>
            </div>
          </div>
        </article>

        <article class="panel">
          <div class="panel-head">
            <h2>实时通道</h2>
          </div>
          <div class="panel-pad channel-list">
            <div class="channel-row">
              <span>HTTP API</span>
              <span class="tag" :class="realtime.serviceOnline ? 'ok' : 'bad'">
                {{ realtime.serviceOnline ? '在线' : '不可用' }}
              </span>
            </div>
            <div class="channel-row">
              <span>WebSocket 实时事件</span>
              <span class="tag" :class="realtime.wsStatus === 'connected' ? 'ok' : 'warn'">
                {{ channelLabel(realtime.wsStatus) }}
              </span>
            </div>
            <div class="channel-row">
              <span>SSE 日志流</span>
              <span class="tag" :class="realtime.sseStatus === 'connected' ? 'ok' : 'warn'">
                {{ channelLabel(realtime.sseStatus) }}
              </span>
            </div>
          </div>
        </article>

        <article class="panel quick-panel">
          <div class="panel-head">
            <h2>快捷入口</h2>
          </div>
          <div class="quick-grid">
            <RouterLink v-for="link in quickLinks" :key="link.to" :to="link.to" class="quick-card">
              <span class="quick-icon" aria-hidden="true">
                <svg
                  width="18"
                  height="18"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="1.7"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                >
                  <path :d="link.path" />
                </svg>
              </span>
              <span class="quick-text">
                <strong>{{ link.title }}</strong>
                <small>{{ link.desc }}</small>
              </span>
            </RouterLink>
          </div>
        </article>
      </div>
    </div>
  </section>
</template>

<style scoped>
.dashboard-page {
  display: grid;
  gap: 14px;
  max-width: 1440px;
  margin: 0 auto;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 12px;
}

.kpi-card {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px 16px;
  box-shadow: var(--shadow-panel);
}

.kpi-label {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
}

.kpi-value {
  color: var(--text-strong);
  font-size: var(--font-size-2xl);
  font-weight: 700;
  line-height: 1.2;
}

.kpi-sub {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.kpi-card.tone-ok .kpi-value {
  color: var(--status-success-text);
}

.kpi-card.tone-warn .kpi-value {
  color: var(--status-running-text);
}

.dash-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.7fr) minmax(300px, 1fr);
  gap: 14px;
  align-items: start;
}

.dash-col-main,
.dash-col-side {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.panel-head .head-link {
  margin-left: auto;
  font-size: var(--font-size-2xs);
  color: var(--accent-navigation);
  text-decoration: none;
  white-space: nowrap;
}

.panel-head .head-link:hover {
  text-decoration: underline;
}

.panel-pad.flush {
  padding: 0;
}

/* 在线会话 */
.live-list {
  display: grid;
  gap: 8px;
}

.live-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-panel-2);
}

.live-main {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.live-main strong {
  color: var(--text-strong);
  font-size: var(--font-size-sm);
}

.live-main small {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  overflow-wrap: anywhere;
}

.live-meta {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* 任务表 */
.task-table {
  display: grid;
}

.task-row {
  display: grid;
  grid-template-columns: minmax(0, 1.5fr) minmax(0, 1.2fr) auto minmax(0, 1fr);
  gap: 10px;
  align-items: center;
  padding: 10px 16px;
  border-bottom: 1px solid var(--border-subtle);
  color: inherit;
  text-decoration: none;
}

a.task-row:hover {
  background: var(--surface-hover);
}

.task-row-head {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  border-bottom: 1px solid var(--border-default);
}

.task-name {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.task-name strong {
  color: var(--text-strong);
  font-size: var(--font-size-sm);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-name small {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.task-tags {
  display: flex;
  gap: 4px;
  flex-wrap: wrap;
}

.task-file {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 作业列表 */
.job-table {
  display: grid;
}

.job-row {
  display: grid;
  grid-template-columns: minmax(140px, 1.4fr) auto minmax(130px, 0.8fr) minmax(0, 1.2fr);
  gap: 10px;
  align-items: center;
  padding: 8px 16px;
  border-bottom: 1px solid var(--border-subtle);
}

.job-kind {
  color: var(--text-strong);
  font-size: var(--font-size-xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.job-time {
  font-size: var(--font-size-2xs);
}

.job-error {
  color: var(--status-error-text);
  font-size: var(--font-size-2xs);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 侧栏卡片 */
.rt-scene {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 6px 0;
}

.rt-scene strong {
  color: var(--text-strong);
  font-size: var(--font-size-sm);
  text-align: right;
  overflow-wrap: anywhere;
}

.rt-status {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 10px 0 14px;
}

.rt-actions {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
}

.channel-list {
  display: grid;
  gap: 10px;
}

.channel-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  color: var(--text-default);
  font-size: var(--font-size-sm);
}

.quick-grid {
  display: grid;
  gap: 8px;
  padding: 12px;
}

.quick-card {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-panel-2);
  color: inherit;
  text-decoration: none;
  transition:
    border-color 0.15s ease,
    background 0.15s ease,
    transform 0.15s ease;
}

.quick-card:hover {
  border-color: var(--accent-action-soft-border);
  background: var(--surface-selected);
  transform: translateY(-1px);
}

.quick-icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: var(--radius-md);
  background: var(--accent-navigation-soft);
  color: var(--accent-navigation);
  flex: none;
}

.quick-text {
  display: grid;
  gap: 2px;
  min-width: 0;
}

.quick-text strong {
  color: var(--text-strong);
  font-size: var(--font-size-sm);
}

.quick-text small {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.5;
}

@media (max-width: 1080px) {
  .dash-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 720px) {
  .task-row {
    grid-template-columns: 1fr auto;
  }

  .task-tags,
  .task-file,
  .job-time {
    display: none;
  }

  .job-row {
    grid-template-columns: minmax(0, 1fr) auto;
  }
}
</style>
