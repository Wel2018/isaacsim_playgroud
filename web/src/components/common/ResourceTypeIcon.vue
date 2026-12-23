<script setup lang="ts">
import { computed } from 'vue'

import AppIcon from './AppIcon.vue'

/**
 * 资源类型专属 SVG 图标：把后端资源类型 id（robot_arm / cube / camera …）
 * 映射到辨识度更高的线性图标；未知类型回退到 puzzle 图标。
 */
const props = withDefaults(
  defineProps<{
    typeId?: string
    size?: number | string
  }>(),
  { typeId: '', size: 16 },
)

const ICON_BY_TYPE: Record<string, string> = {
  robot_arm: 'robotArm',
  arm: 'robotArm',
  franka: 'robotArm',
  cube: 'cube',
  object: 'cube',
  box: 'cube',
  camera: 'camera',
  sensor: 'camera',
  world: 'world',
}

const iconName = computed(() => ICON_BY_TYPE[props.typeId] || 'puzzle')
</script>

<template>
  <AppIcon :name="iconName" :size="size" class="resource-type-icon" :data-type="typeId" />
</template>

<style scoped>
.resource-type-icon {
  color: var(--accent-action);
}
</style>
