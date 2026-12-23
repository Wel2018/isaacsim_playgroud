<script setup lang="ts">
import { computed } from 'vue'

import CodeBlock from '@/components/common/CodeBlock.vue'
import PageHeader from '@/components/common/PageHeader.vue'
import RuntimeSettingsPanel from '@/components/settings/RuntimeSettingsPanel.vue'
import { useRealtimeStore } from '@/stores/realtime'
import { useSceneStore } from '@/stores/scene'
import { stringify } from '@/utils/format'

const sceneStore = useSceneStore()
const realtime = useRealtimeStore()

const resourceTypesText = computed(() => stringify(sceneStore.resourceTypes, 2))
const resourceTypeCount = computed(() => sceneStore.resourceTypes.length)

type Tone = 'ok' | 'warn' | 'muted'

interface StatItem {
  label: string
  value: string
  tone: Tone
  dot: boolean
}

function channelLabel(status: string): string {
  if (status === 'connected') return '已连接'
  if (status === 'connecting') return '连接中'
  return '未连接'
}

function channelTone(status: string): Tone {
  if (status === 'connected') return 'ok'
  if (status === 'connecting') return 'warn'
  return 'muted'
}

const stats = computed<StatItem[]>(() => {
  const online = realtime.serviceOnline
  const sceneId = sceneStore.selectedId
  return [
    { label: '服务状态', value: online ? '在线' : '不可用', tone: online ? 'ok' : 'warn', dot: true },
    {
      label: 'WebSocket',
      value: channelLabel(realtime.wsStatus),
      tone: channelTone(realtime.wsStatus),
      dot: true,
    },
    {
      label: 'SSE 事件流',
      value: channelLabel(realtime.sseStatus),
      tone: channelTone(realtime.sseStatus),
      dot: true,
    },
    {
      label: '当前场景',
      value: sceneId || '未选择',
      tone: sceneId ? 'ok' : 'muted',
      dot: false,
    },
    {
      label: '派生会话',
      value: sceneStore.runtimeSessionId || '—',
      tone: 'muted',
      dot: false,
    },
    { label: '场景数量', value: String(sceneStore.scenes.length), tone: 'muted', dot: false },
    { label: '资源类型', value: String(sceneStore.resourceTypes.length), tone: 'muted', dot: false },
  ]
})
</script>

<template>
  <section class="page settings-page">
    <PageHeader
      eyebrow="SETTINGS / RUNTIME"
      title="设置"
      description="管理 Isaac Sim 路径与服务运行参数；默认对本机绝对路径脱敏，可在各路径项中临时显示并编辑。"
    />

    <RuntimeSettingsPanel />

    <article class="panel status-panel">
      <div class="panel-head">
        <h2>系统状态</h2>
        <span class="sub">实时通道与当前场景</span>
      </div>
      <div class="panel-pad">
        <div class="stats-grid">
          <div v-for="item in stats" :key="item.label" class="stat-cell" :class="`tone-${item.tone}`">
            <span class="stat-label">{{ item.label }}</span>
            <span class="stat-value">
              <i v-if="item.dot" class="stat-dot" aria-hidden="true" />
              {{ item.value }}
            </span>
          </div>
        </div>
        <p class="hint status-hint">
          场景配置保存在 SQLite；运行时按当前场景的 watch 资源自动派生内部会话，无需手动编辑会话 JSON。
        </p>
      </div>
    </article>

    <details class="fold resource-fold">
      <summary class="resource-summary">
        <span class="resource-summary-text">
          <span class="resource-title">资源类型定义</span>
          <span class="resource-sub">只读 JSON · {{ resourceTypeCount }} 个类型 · configs/scenes/resource-types.yaml</span>
        </span>
      </summary>
      <div class="fold-body">
        <CodeBlock :code="resourceTypesText" language="json" title="resource-types.yaml" />
      </div>
    </details>
  </section>
</template>

<style scoped>
.settings-page {
  display: grid;
  gap: 18px;
  max-width: 1180px;
  margin: 0 auto;
}

.status-panel .sub {
  margin-left: 8px;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
}

.stat-cell {
  display: grid;
  gap: 5px;
  padding: 11px 13px;
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-md);
  background: var(--surface-panel-2);
  min-width: 0;
}

.stat-label {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  letter-spacing: 0.02em;
}

.stat-value {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  font-family: var(--font-mono);
  font-size: var(--font-size-sm);
  font-weight: 700;
  color: var(--text-strong);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.stat-dot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--text-disabled);
}

.tone-ok .stat-value {
  color: var(--status-success-text);
}

.tone-ok .stat-dot {
  background: var(--status-success);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--status-success) 18%, transparent);
}

.tone-warn .stat-value {
  color: var(--status-warn-text);
}

.tone-warn .stat-dot {
  background: var(--status-running);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--status-running) 18%, transparent);
}

.status-hint {
  margin: 12px 0 0;
}

.resource-fold {
  background: var(--surface-panel);
  box-shadow: var(--shadow-panel);
}

.resource-summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  list-style: none;
}

.resource-summary::-webkit-details-marker {
  display: none;
}

.resource-summary-text {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
  flex-wrap: wrap;
}

.resource-title {
  font-size: var(--font-size-md);
  font-weight: 700;
  color: var(--text-strong);
}

.resource-sub {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  font-family: var(--font-mono);
}

.json-preview {
  max-height: 460px;
}

@media (max-width: 720px) {
  .settings-page {
    gap: 14px;
  }

  .resource-summary {
    align-items: flex-start;
    flex-direction: column;
  }
}
</style>
