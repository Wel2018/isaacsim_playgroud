<script setup lang="ts">
import { computed } from 'vue'

import { statusTone } from '@/utils/format'

const props = defineProps<{
  status?: string | null
  label?: string
  tone?: string
}>()

const STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  dispatching: '派发中',
  running: '运行中',
  succeeded: '成功',
  failed: '失败',
  canceled: '已取消',
  timed_out: '超时',
  pending: '等待中',
  skipped: '跳过',
  canceling: '取消中',
  completed: '完成',
  stopped: '已停止',
  passed: '通过',
  fail: '失败',
  ok: '通过',
  offline: '离线',
  online: '在线',
}

const text = computed(() => {
  if (props.label) return props.label
  const key = props.status ?? ''
  return STATUS_LABELS[key] ?? (key || '—')
})

const toneClass = computed(() => `tag ${props.tone ?? statusTone(props.status)}`)
</script>

<template>
  <span :class="toneClass">{{ text }}</span>
</template>
