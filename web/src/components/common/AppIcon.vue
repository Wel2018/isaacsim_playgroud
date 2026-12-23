<script setup lang="ts">
import { computed } from 'vue'

/**
 * 全站统一的线性 SVG 图标库（24×24，stroke=currentColor，随主题变色）。
 * 新增图标时在 ICONS 中登记 inner SVG 片段即可，禁止在各页面散落裸 <svg>。
 */
const props = withDefaults(
  defineProps<{
    name: string
    size?: number | string
    strokeWidth?: number
  }>(),
  { size: 16, strokeWidth: 1.8 },
)

const ICONS: Record<string, string> = {
  search:
    '<circle cx="11" cy="11" r="7"/><path d="m20.5 20.5-4.2-4.2" stroke-linecap="round"/>',
  plus: '<path d="M12 5v14M5 12h14" stroke-linecap="round"/>',
  minus: '<path d="M5 12h14" stroke-linecap="round"/>',
  close: '<path d="M6 6l12 12M18 6 6 18" stroke-linecap="round"/>',
  check: '<path d="m4.5 12.5 5 5 10-11" stroke-linecap="round" stroke-linejoin="round"/>',
  chevronDown: '<path d="m6 9 6 6 6-6" stroke-linecap="round" stroke-linejoin="round"/>',
  chevronRight: '<path d="m9 6 6 6-6 6" stroke-linecap="round" stroke-linejoin="round"/>',
  refresh:
    '<path d="M20 11a8 8 0 1 0-2.34 6.36" stroke-linecap="round"/><path d="M20 4v7h-7" stroke-linecap="round" stroke-linejoin="round"/>',
  upload:
    '<path d="M12 15V4" stroke-linecap="round"/><path d="m7.5 8.5 4.5-4.5 4.5 4.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M4 16.5V19a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19v-2.5" stroke-linecap="round"/>',
  download:
    '<path d="M12 4v11" stroke-linecap="round"/><path d="m7.5 10.5 4.5 4.5 4.5-4.5" stroke-linecap="round" stroke-linejoin="round"/><path d="M4 17.5V19a1.5 1.5 0 0 0 1.5 1.5h13A1.5 1.5 0 0 0 20 19v-1.5" stroke-linecap="round"/>',
  trash:
    '<path d="M4 7h16" stroke-linecap="round"/><path d="M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/><path d="M6 7l1 13a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-13" stroke-linecap="round" stroke-linejoin="round"/><path d="M10 11v6M14 11v6" stroke-linecap="round"/>',
  edit: '<path d="M4 20h4L19.5 8.5a2.12 2.12 0 0 0-3-3L5 17v3Z" stroke-linejoin="round"/><path d="m13.5 6.5 3 3"/>',
  copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1"/>',
  save: '<path d="M5 3h11l3 3v15H5V3Z" stroke-linejoin="round"/><path d="M8 3v5h7V3"/><rect x="8" y="13" width="8" height="8" rx="1"/>',
  filter: '<path d="M3 5h18l-7 8v6l-4-2v-4L3 5Z" stroke-linejoin="round"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5" stroke-linecap="round"/><circle cx="12" cy="7.6" r="1.1" fill="currentColor" stroke="none"/>',
  alert:
    '<path d="M12 3 2.5 20h19L12 3Z" stroke-linejoin="round"/><path d="M12 10v4.5" stroke-linecap="round"/><circle cx="12" cy="17.4" r="1.1" fill="currentColor" stroke="none"/>',
  layers:
    '<path d="m12 3 9 5-9 5-9-5 9-5Z" stroke-linejoin="round"/><path d="m3 12.5 9 5 9-5" stroke-linejoin="round"/><path d="m3 17 9 5 9-5" stroke-linejoin="round"/>',
  workflow:
    '<circle cx="6" cy="5.5" r="2.5"/><circle cx="6" cy="18.5" r="2.5"/><circle cx="18" cy="7.5" r="2.5"/><path d="M6 8v8" stroke-linecap="round"/><path d="M18 10c0 4.5-7 3-7 7" stroke-linecap="round"/>',
  robotArm:
    '<path d="M3.5 21h7" stroke-linecap="round"/><path d="M7 21v-3.2" stroke-linecap="round"/><rect x="4.2" y="14.2" width="5.6" height="3.4" rx="1"/><path d="m9.6 14.6 5-6.8" stroke-linecap="round"/><circle cx="16" cy="6" r="2.2"/><path d="m17.8 7.4 2.7 2.1" stroke-linecap="round"/><path d="m20.5 9.5 1.4-1.6M20.5 9.5l1.7 1.1" stroke-linecap="round"/>',
  cube: '<path d="M21 7.5 12 2.5 3 7.5v9l9 5 9-5v-9Z" stroke-linejoin="round"/><path d="m3.3 7.7 8.7 4.9 8.7-4.9"/><path d="M12 12.6V21" stroke-linecap="round"/>',
  camera:
    '<path d="M3.5 8.5A1.5 1.5 0 0 1 5 7h1.6l1.4-2h8l1.4 2H19a1.5 1.5 0 0 1 1.5 1.5v9A1.5 1.5 0 0 1 19 19H5a1.5 1.5 0 0 1-1.5-1.5v-9Z" stroke-linejoin="round"/><circle cx="12" cy="12.8" r="3.2"/>',
  usdFile:
    '<path d="M14 2.5H7A1.5 1.5 0 0 0 5.5 4v16A1.5 1.5 0 0 0 7 21.5h10a1.5 1.5 0 0 0 1.5-1.5V7l-4.5-4.5Z" stroke-linejoin="round"/><path d="M14 2.5V7h4.5" stroke-linejoin="round"/><path d="m9.4 13.6 2.6-1.5 2.6 1.5v2.9L12 18l-2.6-1.5v-2.9Z" stroke-linejoin="round"/>',
  database:
    '<ellipse cx="12" cy="5" rx="7.5" ry="2.8"/><path d="M4.5 5v14c0 1.55 3.36 2.8 7.5 2.8s7.5-1.25 7.5-2.8V5"/><path d="M4.5 12c0 1.55 3.36 2.8 7.5 2.8s7.5-1.25 7.5-2.8"/>',
  activity: '<path d="M3 12h4l2.5-7 5 14L17 12h4" stroke-linecap="round" stroke-linejoin="round"/>',
  sliders:
    '<path d="M4 7h9M17 7h3M4 17h3M11 17h9" stroke-linecap="round"/><circle cx="15" cy="7" r="2.2"/><circle cx="9" cy="17" r="2.2"/>',
  grid: '<rect x="3.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.2"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.2"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.2"/>',
  book: '<path d="M4 4.5A1.5 1.5 0 0 1 5.5 3H20v15H5.5A1.5 1.5 0 0 0 4 19.5v-15Z" stroke-linejoin="round"/><path d="M4 19.5A1.5 1.5 0 0 1 5.5 18H20v3H5.5A1.5 1.5 0 0 1 4 19.5Z" stroke-linejoin="round"/>',
  play: '<path d="M7 4.5v15l13-7.5-13-7.5Z" stroke-linejoin="round"/>',
  terminal:
    '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3" stroke-linecap="round" stroke-linejoin="round"/><path d="M13 15h4" stroke-linecap="round"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z" stroke-linejoin="round"/><circle cx="12" cy="12" r="2.8"/>',
  cpu: '<rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 3v3M15 3v3M9 18v3M15 18v3M3 9h3M3 15h3M18 9h3M18 15h3" stroke-linecap="round"/>',
  tag: '<path d="M3 11.5V4a1 1 0 0 1 1-1h7.5L21 12.5 12.5 21 3 11.5Z" stroke-linejoin="round"/><circle cx="7.5" cy="7.5" r="1.3" fill="currentColor" stroke="none"/>',
  puzzle:
    '<path d="M10 4.5a2 2 0 1 1 4 0V6h4a1 1 0 0 1 1 1v4h-1.5a2 2 0 1 0 0 4H19v4a1 1 0 0 1-1 1h-4v-1.5a2 2 0 1 0-4 0V20H6a1 1 0 0 1-1-1v-4H3.5a2 2 0 1 1 0-4H5V7a1 1 0 0 1 1-1h4V4.5Z" stroke-linejoin="round"/>',
  world:
    '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3c2.5 2.5 3.8 5.6 3.8 9S14.5 18.5 12 21c-2.5-2.5-3.8-5.6-3.8-9S9.5 5.5 12 3Z"/>',
  zap: '<path d="M13 2 4 14h6l-1 8 9-12h-6l1-8Z" stroke-linejoin="round"/>',
  link: '<path d="M10 14a4 4 0 0 0 6 .5l2.5-2.5a4 4 0 1 0-5.7-5.7L11.5 7.5"/><path d="M14 10a4 4 0 0 0-6-.5l-2.5 2.5a4 4 0 1 0 5.7 5.7l1.3-1.2"/>',
  folder:
    '<path d="M3 6.5A1.5 1.5 0 0 1 4.5 5h4l2 2.5h9A1.5 1.5 0 0 1 21 9v9.5a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 3 18.5v-12Z" stroke-linejoin="round"/>',
  clipboard:
    '<rect x="5" y="4.5" width="14" height="17" rx="2"/><path d="M9 4.5a3 3 0 0 1 6 0" stroke-linecap="round"/><path d="M9 11h6M9 15h4" stroke-linecap="round"/>',
  dot: '<circle cx="12" cy="12" r="4" fill="currentColor" stroke="none"/>',
}

const inner = computed(() => ICONS[props.name] ?? ICONS.puzzle)
</script>

<template>
  <svg
    class="app-icon"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    :stroke-width="strokeWidth"
    stroke="currentColor"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
    v-html="inner"
  />
</template>

<style scoped>
.app-icon {
  flex: 0 0 auto;
  display: inline-block;
  vertical-align: -0.18em;
  pointer-events: none;
}
</style>
