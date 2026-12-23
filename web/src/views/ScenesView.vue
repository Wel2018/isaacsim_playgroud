<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { ApiError } from '@/api/http'
import type { Candidate, ResourceTypeSpec, UsdPrimNode, WatchResource } from '@/api/types'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import AppIcon from '@/components/common/AppIcon.vue'
import ResourceTypeIcon from '@/components/common/ResourceTypeIcon.vue'
import PageHeader from '@/components/common/PageHeader.vue'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { confirmAction } from '@/composables/useConfirm'
import { useSceneStore } from '@/stores/scene'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { downloadText } from '@/utils/format'

const sceneStore = useSceneStore()
const toast = useToastStore()
const router = useRouter()

const treeFilter = ref('')
const draft = ref<WatchResource[]>([])
const activePrimPath = ref('')
const sceneName = ref('')
const sceneDescription = ref('')
const sessionId = ref('')
const importInput = ref<HTMLInputElement | null>(null)
const usdInput = ref<HTMLInputElement | null>(null)

const activeResource = computed<WatchResource | null>(() => {
  return (
    draft.value.find((item) => item.prim_path === activePrimPath.value) ?? draft.value[0] ?? null
  )
})

interface TreeRow {
  path: string
  name: string
  type: string
  depth: number
  hasChildren: boolean
  expanded: boolean
}

// 默认展开 USD 树的第一个层级（合成根 '/' 下的直接子 Prim）。
function firstLevelPaths(root: UsdPrimNode | null | undefined): Set<string> {
  const next = new Set<string>()
  for (const child of root?.children ?? []) {
    const path = child.path || ''
    if (path && path !== '/') next.add(path)
  }
  return next
}

const expandedPaths = ref<Set<string>>(firstLevelPaths(sceneStore.detail?.tree))
// 首次进入页面时场景详情可能尚未加载，待 tree 到达后补一次默认展开。
const defaultExpandPending = ref(sceneStore.detail?.tree == null)

const filtering = computed(() => treeFilter.value.trim().length > 0)

function primName(node: UsdPrimNode, path: string): string {
  return node.name || path.split('/').filter(Boolean).pop() || '/'
}

function collectPaths(node: UsdPrimNode, into: Set<string>): void {
  for (const child of node.children || []) {
    const path = child.path || '/'
    if (path !== '/') into.add(path)
    collectPaths(child, into)
  }
}

const totalPrimCount = computed(() => {
  const root = sceneStore.detail?.tree
  if (!root) return sceneStore.detail?.prim_count ?? 0
  const paths = new Set<string>()
  collectPaths(root, paths)
  return paths.size
})

const treeRows = computed<TreeRow[]>(() => {
  const root = sceneStore.detail?.tree
  if (!root) return []
  const needle = treeFilter.value.trim().toLowerCase()
  const rows: TreeRow[] = []

  if (needle) {
    const keep = new Set<string>()
    function mark(node: UsdPrimNode, ancestors: string[]): boolean {
      const path = node.path || '/'
      let hit = path !== '/' && path.toLowerCase().includes(needle)
      for (const child of node.children || []) {
        if (mark(child, [...ancestors, path])) hit = true
      }
      if (hit && path !== '/') {
        keep.add(path)
        for (const ancestor of ancestors) keep.add(ancestor)
      }
      return hit
    }
    mark(root, [])

    function emitFiltered(node: UsdPrimNode, depth: number): void {
      const path = node.path || '/'
      const children = node.children || []
      if (path === '/') {
        for (const child of children) emitFiltered(child, 0)
        return
      }
      if (!keep.has(path)) return
      rows.push({
        path,
        name: primName(node, path),
        type: node.type || '',
        depth,
        hasChildren: children.length > 0,
        expanded: true,
      })
      for (const child of children) emitFiltered(child, depth + 1)
    }
    emitFiltered(root, 0)
    return rows
  }

  function emit(node: UsdPrimNode, depth: number): void {
    const path = node.path || '/'
    if (path === '/') {
      for (const child of node.children || []) emit(child, 0)
      return
    }
    const children = node.children || []
    const expanded = expandedPaths.value.has(path)
    rows.push({
      path,
      name: primName(node, path),
      type: node.type || '',
      depth,
      hasChildren: children.length > 0,
      expanded,
    })
    if (expanded) {
      for (const child of children) emit(child, depth + 1)
    }
  }
  emit(root, 0)
  return rows
})

function toggleExpand(path: string): void {
  const next = new Set(expandedPaths.value)
  if (next.has(path)) next.delete(path)
  else next.add(path)
  expandedPaths.value = next
}

function expandAll(): void {
  const root = sceneStore.detail?.tree
  if (!root) return
  const next = new Set<string>()
  collectPaths(root, next)
  expandedPaths.value = next
}

function collapseAll(): void {
  expandedPaths.value = new Set()
}

const candidateByPath = computed<Map<string, Candidate>>(() => {
  const map = new Map<string, Candidate>()
  for (const item of sceneStore.detail?.candidates ?? []) map.set(item.prim_path, item)
  return map
})

const watchedByPath = computed<Map<string, WatchResource>>(() => {
  const map = new Map<string, WatchResource>()
  for (const item of draft.value) map.set(item.prim_path, item)
  return map
})

const unwatchedCandidates = computed<Candidate[]>(() =>
  (sceneStore.detail?.candidates ?? []).filter((item) => !watchedByPath.value.has(item.prim_path)),
)

const dirty = computed(() => {
  const detail = sceneStore.detail
  if (!detail) return false
  return (
    JSON.stringify(draft.value) !== JSON.stringify(detail.resources ?? []) ||
    sceneName.value !== (detail.name ?? '') ||
    sceneDescription.value !== (detail.description ?? '') ||
    sessionId.value !== (detail.session_id ?? '')
  )
})

function syncDraft(): void {
  const detail = sceneStore.detail
  draft.value = JSON.parse(JSON.stringify(detail?.resources ?? [])) as WatchResource[]
  sceneName.value = detail?.name ?? ''
  sceneDescription.value = detail?.description ?? ''
  sessionId.value = detail?.session_id ?? ''
  if (!draft.value.some((item) => item.prim_path === activePrimPath.value)) {
    activePrimPath.value = draft.value[0]?.prim_path ?? ''
  }
}

watch(() => sceneStore.detail, syncDraft, { immediate: true })

watch(
  () => sceneStore.selectedId,
  () => {
    expandedPaths.value = new Set()
    treeFilter.value = ''
    // 新场景的 tree 随详情异步到达，到达后默认展开其第一个层级。
    defaultExpandPending.value = true
  },
)

watch(
  () => sceneStore.detail?.tree,
  (tree) => {
    if (defaultExpandPending.value && tree) {
      expandedPaths.value = firstLevelPaths(tree)
      defaultExpandPending.value = false
    }
  },
)

function typeSpec(typeId: string): ResourceTypeSpec | undefined {
  return sceneStore.typeSpec(typeId)
}

function isWatched(path: string): boolean {
  return watchedByPath.value.has(path)
}

function uniqueId(base: string): string {
  const used = new Set(draft.value.map((item) => item.id))
  if (!used.has(base)) return base
  let index = 2
  while (used.has(`${base}_${index}`)) index += 1
  return `${base}_${index}`
}

function addResource(
  primPath: string,
  name: string,
  preferredType?: string,
  preferredId?: string,
): void {
  if (isWatched(primPath)) return
  const candidate = candidateByPath.value.get(primPath)
  const typeId =
    preferredType || candidate?.suggested_type || sceneStore.resourceTypes[0]?.id || 'cube'
  const spec = typeSpec(typeId)
  draft.value.push({
    id: uniqueId(preferredId || candidate?.suggested_id || 'resource'),
    prim_path: primPath,
    type: typeId,
    label: name,
    ops: (spec?.ops ?? []).map((op) => op.id),
  })
  activePrimPath.value = primPath
}

function removeResource(primPath: string): void {
  const target = draft.value.find((item) => item.prim_path === primPath)
  if (!target) return
  const used = (sceneStore.detail?.instructions ?? []).some((instruction) =>
    instruction.steps.some((step) => step.resource === target.id),
  )
  if (used) {
    toast.error('该资源已被操作指令引用，请先到「指令」页移除相关步骤')
    return
  }
  draft.value = draft.value.filter((item) => item.prim_path !== primPath)
  if (activePrimPath.value === primPath) {
    activePrimPath.value = draft.value[0]?.prim_path ?? ''
  }
}

// ---- watch 资源行右键菜单（移除；沿用 removeResource 引用校验） --------------

const {
  menu: resourceMenu,
  open: openResourceMenu,
  close: closeResourceMenu,
  onSelect: onResourceMenuSelect,
} = useRowContextMenu<WatchResource>()

const resourceMenuItems = computed<ContextMenuItem[]>(() => [
  { key: 'remove', label: '移除资源', danger: true },
])

const onResourceSelect = onResourceMenuSelect((key, row) => {
  if (key === 'remove') removeResource(row.prim_path)
})

function togglePrim(prim: { path: string; name: string }, checked: boolean): void {
  if (checked) {
    const candidate = candidateByPath.value.get(prim.path)
    addResource(prim.path, prim.name, candidate?.suggested_type, candidate?.suggested_id)
  } else {
    const watched = watchedByPath.value.get(prim.path)
    if (watched) removeResource(watched.prim_path)
  }
}

function onTypeChange(resource: WatchResource, event: Event): void {
  const typeId = (event.target as HTMLSelectElement).value
  const spec = typeSpec(typeId)
  resource.type = typeId
  resource.ops = (spec?.ops ?? []).map((op) => op.id)
}

async function save(): Promise<void> {
  if (!sceneStore.selectedId) return
  const ids = new Set<string>()
  for (const item of draft.value) {
    const clean = item.id.trim()
    if (!clean || /\s/.test(clean) || ids.has(clean)) {
      toast.error(`资源 id 非法或重复：${item.id || '(空)'}`)
      return
    }
    ids.add(clean)
    item.id = clean
  }
  try {
    await sceneStore.saveResources(draft.value, {
      name: sceneName.value,
      description: sceneDescription.value,
      session_id: sessionId.value,
    })
    toast.success('watch 资源配置已保存')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

async function resetConfig(): Promise<void> {
  if (!sceneStore.selectedId) return
  const ok = await confirmAction({
    title: '清除场景配置',
    message: '将删除 SQLite 中该场景的 watch 资源与操作指令配置，不会修改 USD 文件。确定继续？',
    confirmText: '清除配置',
  })
  if (!ok) return
  try {
    await sceneStore.deleteConfig()
    toast.success('场景配置已清除')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

async function exportYaml(): Promise<void> {
  if (!sceneStore.selectedId) return
  try {
    const text = await sceneStore.exportYaml()
    downloadText(`${sceneStore.selectedId}.scene.yaml`, text, 'application/yaml')
    toast.success('已导出场景配置 YAML')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

function pickImportFile(): void {
  importInput.value?.click()
}

async function onImportFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || !sceneStore.selectedId) return
  try {
    await sceneStore.importYaml(await file.text())
    toast.success('已从 YAML 导入场景配置')
  } catch (err) {
    toast.error(errorMessage(err))
  }
}

function pickUsdFile(): void {
  usdInput.value?.click()
}

async function onUsdFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return
  try {
    const summary = await sceneStore.uploadUsd(file, false)
    toast.success(`USD 场景已上传：${summary.name || summary.id}`)
  } catch (err) {
    if (err instanceof ApiError && err.status === 409) {
      const ok = await confirmAction({
        title: '覆盖同名场景文件？',
        message: `服务端 scenes/ 目录已存在 ${file.name}。覆盖会替换 USD 文件本身（已保存的资源与指令配置保留），确定继续？`,
        confirmText: '覆盖上传',
        danger: true,
      })
      if (!ok) return
      try {
        const summary = await sceneStore.uploadUsd(file, true)
        toast.success(`已覆盖并上传：${summary.name || summary.id}`)
      } catch (err2) {
        toast.error(errorMessage(err2))
      }
      return
    }
    toast.error(errorMessage(err))
  }
}

function nextStep(): void {
  void router.push('/instructions')
}
</script>

<template>
  <section class="page scenes-page">
    <PageHeader
      eyebrow="SCENE / WATCH RESOURCES"
      title="场景与 watch 资源"
      description="上传或选择 USD 场景，从 Prim 树中挑出要操作或观察的对象并指定资源类型；每个资源默认支持所属类型的全部原子操作，无需逐项赋能。"
    />

    <div class="panel scene-bar">
      <label class="scene-picker">
        <span class="pick-label"><AppIcon name="usdFile" :size="15" />选择场景</span>
        <select
          class="field-select"
          :value="sceneStore.selectedId"
          :disabled="sceneStore.loading"
          aria-label="选择 USD 场景"
          @change="sceneStore.selectScene(($event.target as HTMLSelectElement).value)"
        >
          <option v-if="sceneStore.scenes.length === 0" value="">scenes/ 下暂无 USD 文件</option>
          <option v-for="item in sceneStore.scenes" :key="item.id" :value="item.id">
            {{ item.name || item.id }}（{{ item.id }}）{{ item.configured ? ' · 已配置' : '' }}
          </option>
        </select>
      </label>
      <div v-if="sceneStore.detail" class="scene-meta">
        <span class="inline-code">{{ sceneStore.detail.usd }}</span>
        <span class="tag">{{ sceneStore.detail.prim_count }} Prims</span>
        <span v-if="sceneStore.detail.configured" class="tag ok">已配置</span>
        <span v-else class="tag warn">未配置</span>
      </div>
      <div class="grow" />
      <input
        ref="usdInput"
        class="file-input"
        type="file"
        accept=".usd,.usda,.usdc,.usdz"
        aria-label="上传本地 USD 场景"
        @change="onUsdFile"
      />
      <input
        ref="importInput"
        class="file-input"
        type="file"
        accept=".yaml,.yml,application/yaml,text/yaml"
        aria-label="导入场景配置 YAML"
        @change="onImportFile"
      />
      <button
        type="button"
        class="btn primary"
        :disabled="sceneStore.uploading"
        :title="'上传本地 .usd/.usda/.usdc/.usdz 场景到服务端 scenes/ 目录'"
        @click="pickUsdFile"
      >
        <AppIcon name="upload" :size="15" />
        {{ sceneStore.uploading ? '上传中…' : '上传 USD 场景' }}
      </button>
      <button
        type="button"
        class="btn"
        :disabled="!sceneStore.detail?.configured || sceneStore.saving"
        @click="exportYaml"
      >
        <AppIcon name="download" :size="15" />
        导出 YAML
      </button>
      <button
        type="button"
        class="btn"
        :disabled="!sceneStore.detail || sceneStore.saving"
        @click="pickImportFile"
      >
        <AppIcon name="upload" :size="15" />
        导入 YAML
      </button>
      <button
        type="button"
        class="btn"
        :disabled="!sceneStore.detail?.configured || sceneStore.saving"
        @click="resetConfig"
      >
        <AppIcon name="trash" :size="15" />
        清除配置
      </button>
      <button
        type="button"
        class="btn primary"
        :disabled="!sceneStore.selectedId"
        @click="nextStep"
      >
        配置操作指令
        <AppIcon name="chevronRight" :size="15" />
      </button>
    </div>

    <div v-if="sceneStore.error" class="msg-banner error">{{ sceneStore.error }}</div>
    <div v-if="sceneStore.detail?.tree_error" class="msg-banner warn">
      USD 解析失败：{{ sceneStore.detail.tree_error }}（仍可编辑已有配置）
    </div>

    <div v-if="!sceneStore.selectedId" class="empty-state scene-empty">
      <AppIcon name="usdFile" :size="40" class="scene-empty-icon" />
      <div>
        点击右上角「上传 USD 场景」选择本地 <code>.usd/.usda/.usdc/.usdz</code> 文件，或将文件放入
        <code>scenes/</code> 目录后刷新页面。
      </div>
    </div>
    <div v-else-if="sceneStore.loading" class="empty-state">正在解析 USD Prim 树…</div>
    <div v-else-if="sceneStore.detail" class="scene-grid">
      <article class="panel">
        <div class="panel-head">
          <h2 class="title-with-icon">
            <AppIcon name="cube" :size="17" />
            USD Prim 树 <span class="sub">{{ totalPrimCount }}</span>
          </h2>
          <div class="toolbar">
            <button type="button" class="btn sm" :disabled="filtering" @click="expandAll">
              展开全部
            </button>
            <button
              type="button"
              class="btn sm"
              :disabled="filtering || expandedPaths.size === 0"
              @click="collapseAll"
            >
              折叠全部
            </button>
          </div>
        </div>
        <div class="panel-pad">
          <input
            v-model="treeFilter"
            class="field-input"
            type="search"
            placeholder="过滤 Prim 路径，如 Franka / block_a"
            aria-label="过滤 Prim 路径"
          />
          <div class="prim-list" role="tree" aria-label="USD Prim 树">
            <div
              v-for="prim in treeRows"
              :key="prim.path"
              class="prim-row"
              :class="{
                ancestor:
                  filtering && !prim.path.toLowerCase().includes(treeFilter.trim().toLowerCase()),
              }"
              :style="{ paddingLeft: `${6 + Math.min(prim.depth, 12) * 12}px` }"
              role="treeitem"
              :aria-expanded="prim.hasChildren ? prim.expanded : undefined"
            >
              <button
                v-if="prim.hasChildren"
                type="button"
                class="prim-toggle"
                :disabled="filtering"
                :aria-label="`${prim.expanded ? '折叠' : '展开'} ${prim.name}`"
                @click="toggleExpand(prim.path)"
              >
                <svg
                  class="chevron"
                  :class="{ open: prim.expanded }"
                  width="12"
                  height="12"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2.5"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="M9 6l6 6-6 6" />
                </svg>
              </button>
              <span v-else class="prim-toggle-spacer" aria-hidden="true" />
              <input
                type="checkbox"
                :checked="isWatched(prim.path)"
                :aria-label="`watch ${prim.path}`"
                @change="togglePrim(prim, ($event.target as HTMLInputElement).checked)"
              />
              <span class="prim-name" :title="prim.path">{{ prim.name }}</span>
              <span v-if="prim.type" class="prim-type">{{ prim.type }}</span>
              <span v-if="candidateByPath.get(prim.path)" class="tag mini">
                推荐 {{ candidateByPath.get(prim.path)?.suggested_type }}
              </span>
              <span v-if="isWatched(prim.path)" class="tag ok mini">watch</span>
            </div>
            <div v-if="treeRows.length === 0" class="empty-state sm">没有匹配的 Prim</div>
          </div>
        </div>
      </article>

      <article class="panel">
        <div class="panel-head">
          <h2 class="title-with-icon">
            <AppIcon name="layers" :size="17" />
            watch 资源 <span class="sub">{{ draft.length }}</span>
          </h2>
          <button type="button" class="btn sm primary" :disabled="sceneStore.saving" @click="save">
            <AppIcon name="save" :size="14" />
            {{ sceneStore.saving ? '保存中…' : dirty ? '保存资源配置 *' : '保存资源配置' }}
          </button>
        </div>
        <div class="panel-pad">
          <details class="scene-info">
            <summary>场景信息 · {{ sceneName || sceneStore.selectedId || '未命名' }}</summary>
            <div class="meta-grid">
              <label class="field">
                <span class="field-label">场景名称</span>
                <input v-model="sceneName" class="field-input" placeholder="如 Franka 工作台" />
              </label>
              <label class="field">
                <span class="field-label">默认会话 ID（可选）</span>
                <input
                  v-model="sessionId"
                  class="field-input"
                  placeholder="留空则由场景自动生成 scene.<id>"
                />
              </label>
            </div>
            <label class="field">
              <span class="field-label">描述</span>
              <input v-model="sceneDescription" class="field-input" placeholder="场景用途说明" />
            </label>
          </details>

          <div class="watch-workspace">
            <div class="watch-tabs">
              <div class="watch-tabs-head">
                <span class="field-label">watch 资源列表</span>
                <span class="tag">{{ draft.length }}</span>
              </div>
              <details v-if="unwatchedCandidates.length" class="candidate-box">
                <summary>推荐候选（{{ unwatchedCandidates.length }}）</summary>
                <div class="candidate-list">
                  <button
                    v-for="item in unwatchedCandidates.slice(0, 12)"
                    :key="item.prim_path"
                    type="button"
                    class="btn sm candidate-chip"
                    @click="
                      addResource(item.prim_path, item.name, item.suggested_type, item.suggested_id)
                    "
                  >
                    + {{ item.name }} · {{ item.suggested_type }}
                  </button>
                </div>
              </details>
              <div
                v-if="draft.length"
                class="watch-tab-list"
                role="tablist"
                aria-label="watch 资源列表"
                aria-orientation="vertical"
              >
                <button
                  v-for="resource in draft"
                  :key="resource.prim_path"
                  type="button"
                  role="tab"
                  class="watch-tab context-row"
                  :class="{ active: activeResource?.prim_path === resource.prim_path }"
                  :aria-selected="activeResource?.prim_path === resource.prim_path"
                  title="右键打开资源操作菜单"
                  @click="activePrimPath = resource.prim_path"
                  @contextmenu.prevent="openResourceMenu($event, resource)"
                >
                  <ResourceTypeIcon
                    :type-id="resource.type"
                    :size="17"
                    class="watch-tab-icon"
                  />
                  <strong>{{ resource.label || resource.id }}</strong>
                  <small>
                    {{ resource.id }} · {{ typeSpec(resource.type)?.label || resource.type }}
                  </small>
                  <code>{{ resource.prim_path }}</code>
                </button>
              </div>
              <div v-else class="empty-state sm">
                从左侧 Prim 树勾选对象，或从推荐候选添加 watch 资源。
              </div>
            </div>

            <div v-if="activeResource" class="watch-detail">
              <div class="detail-head">
                <span class="field-label">资源详情</span>
                <span class="field-hint">在左侧资源上点击鼠标右键可移除</span>
              </div>
              <div class="detail-fields">
                <label class="detail-field">
                  <span class="field-label">资源 id</span>
                  <input
                    v-model="activeResource.id"
                    class="field-input sm resource-id"
                    aria-label="资源 id"
                    placeholder="资源 id"
                  />
                </label>
                <label class="detail-field">
                  <span class="field-label">显示名称</span>
                  <input
                    v-model="activeResource.label"
                    class="field-input sm resource-label"
                    aria-label="资源标签"
                    placeholder="显示名称"
                  />
                </label>
                <label class="detail-field">
                  <span class="field-label type-label">
                    <ResourceTypeIcon :type-id="activeResource.type" :size="14" />
                    资源类型
                  </span>
                  <select
                    class="field-select sm resource-type"
                    :value="activeResource.type"
                    aria-label="资源类型"
                    @change="onTypeChange(activeResource, $event)"
                  >
                    <option
                      v-for="type in sceneStore.resourceTypes"
                      :key="type.id"
                      :value="type.id"
                    >
                      {{ type.label || type.id }}
                    </option>
                  </select>
                </label>
              </div>
              <div class="prim-path inline-code">{{ activeResource.prim_path }}</div>
              <div class="ops-block ops-readonly">
                <span class="field-label">
                  默认支持的原子操作
                  <em class="ops-count">{{ typeSpec(activeResource.type)?.ops.length ?? 0 }}</em>
                </span>
                <div class="ops-list">
                  <span
                    v-for="op in typeSpec(activeResource.type)?.ops ?? []"
                    :key="op.id"
                    class="op-chip"
                    :title="op.description"
                  >
                    {{ op.label || op.id }}
                    <small v-if="op.params.length" class="op-chip-params">{{ op.params.length }} 参数</small>
                  </span>
                </div>
                <p class="field-hint ops-hint">
                  无需勾选：该资源默认拥有所属类型的全部业务原子操作，指令编辑时可直接选用。
                </p>
              </div>
            </div>
            <div v-else class="watch-detail empty-state sm">请选择或添加一个 watch 资源。</div>
          </div>
        </div>
      </article>
    </div>

    <ContextMenu
      :visible="resourceMenu.visible"
      :x="resourceMenu.x"
      :y="resourceMenu.y"
      :items="resourceMenuItems"
      @select="onResourceSelect"
      @close="closeResourceMenu"
    />
  </section>
</template>

<style scoped>
.page {
  display: grid;
  gap: 14px;
}

.scene-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 14px;
  padding: 12px 14px;
}

.scene-picker {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
}

.scene-picker select {
  min-width: 260px;
}

.scene-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.file-input {
  display: none;
}

.scene-grid {
  display: grid;
  grid-template-columns: minmax(250px, 0.72fr) minmax(460px, 1.48fr);
  gap: 14px;
  align-items: start;
}

.prim-list {
  margin-top: 8px;
  max-height: 64vh;
  overflow: auto;
  display: grid;
  gap: 1px;
  align-content: start;
}

.prim-row {
  display: flex;
  align-items: center;
  gap: 5px;
  min-height: 22px;
  padding: 1px 6px;
  border-radius: 5px;
  font-size: 12px;
  line-height: 1.3;
}

.prim-row:hover {
  background: var(--surface-hover);
}

.prim-row.ancestor {
  opacity: 0.62;
}

.prim-toggle {
  display: grid;
  flex: none;
  place-items: center;
  width: 16px;
  height: 16px;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: var(--text-muted);
  cursor: pointer;
}

.prim-toggle:hover:not(:disabled) {
  background: var(--border-subtle);
  color: var(--text-strong);
}

.prim-toggle:disabled {
  cursor: default;
}

.prim-toggle-spacer {
  flex: none;
  width: 16px;
}

.chevron {
  transition: transform 0.12s ease;
}

.chevron.open {
  transform: rotate(90deg);
}

.prim-row input[type='checkbox'] {
  flex: none;
  width: 13px;
  height: 13px;
  margin: 0;
  cursor: pointer;
}

.prim-name {
  font-weight: 600;
  white-space: nowrap;
}

.prim-type {
  color: var(--text-muted);
  font-size: 11px;
  white-space: nowrap;
}

.scene-info {
  margin-bottom: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border-subtle);
  border-radius: 8px;
  background: var(--surface-subtle);
}

.scene-info summary {
  cursor: pointer;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
}

.scene-info[open] summary {
  margin-bottom: 10px;
}

.meta-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
  margin-bottom: 10px;
}

.field {
  display: grid;
  gap: 4px;
  margin-bottom: 10px;
}

.scene-info .field:last-child {
  margin-bottom: 0;
}

.watch-workspace {
  display: grid;
  grid-template-columns: minmax(170px, 220px) minmax(0, 1fr);
  gap: 12px;
  align-items: start;
}

.watch-tabs {
  display: grid;
  gap: 8px;
  min-width: 0;
}

.watch-tabs-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}

.candidate-box {
  padding: 6px 8px;
  border: 1px dashed var(--border-default);
  border-radius: 8px;
}

.candidate-box summary {
  cursor: pointer;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  font-weight: 600;
}

.candidate-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 8px;
}

.candidate-chip {
  font-size: var(--font-size-xs);
}

.watch-tab-list {
  display: grid;
  gap: 4px;
  max-height: 54vh;
  overflow: auto;
  align-content: start;
  padding-right: 2px;
}

.watch-tab {
  display: grid;
  gap: 2px;
  width: 100%;
  padding: 7px 9px;
  border: 1px solid var(--border-subtle);
  border-left: 3px solid transparent;
  border-radius: 7px;
  background: var(--surface-panel-2);
  color: var(--text-default);
  text-align: left;
  cursor: pointer;
  min-width: 0;
}

.watch-tab:hover {
  background: var(--surface-hover);
}

.watch-tab.active {
  border-color: var(--border-default);
  border-left-color: var(--accent-action);
  background: var(--surface-panel);
}

.watch-tab strong {
  overflow: hidden;
  color: var(--text-strong);
  font-size: var(--font-size-xs);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.watch-tab small {
  overflow: hidden;
  color: var(--text-muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.watch-tab code {
  overflow: hidden;
  color: var(--text-muted);
  font-size: 10px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.watch-detail {
  padding: 12px;
  border: 1px solid var(--border-default);
  border-radius: 8px;
  background: var(--surface-subtle);
  display: grid;
  gap: 10px;
  min-width: 0;
}

.detail-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.detail-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(130px, 1fr));
  gap: 8px 10px;
  align-items: end;
}

.detail-field {
  display: grid;
  gap: 4px;
  min-width: 0;
}

.detail-field .field-input,
.detail-field .field-select {
  width: 100%;
  min-width: 0;
}

.resource-id {
  font-weight: 600;
}

.prim-path {
  font-size: var(--font-size-xs);
  color: var(--text-muted);
  word-break: break-all;
}

.ops-block {
  display: grid;
  gap: 8px;
}

/* 全局 .field-label 为 grid，会把计数徽标拉伸成整行横条，这里改回行内排列 */
.ops-block > .field-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.ops-readonly {
  padding: 10px 12px;
  border: 1px dashed var(--border-default);
  border-radius: var(--radius-md);
  background: var(--surface-subtle);
}

.ops-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 999px;
  background: var(--accent-action);
  color: #fff;
  font-size: 10px;
  font-style: normal;
  font-weight: 700;
}

.ops-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.op-chip {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  border: 1px solid var(--border-default);
  border-radius: 999px;
  background: var(--surface-panel);
  color: var(--text-strong);
  font-size: var(--font-size-xs);
  font-weight: 600;
  line-height: 1.5;
  transition: border-color 0.15s ease, box-shadow 0.15s ease;
}

.op-chip:hover {
  border-color: var(--accent-action);
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent-action) 14%, transparent);
}

.op-chip-params {
  color: var(--text-muted);
  font-size: 10px;
  font-weight: 500;
}

.ops-hint {
  margin: 0;
}

.tag.mini {
  font-size: 10px;
  padding: 1px 5px;
}

.empty-state.sm {
  padding: 12px;
}

@media (max-width: 960px) {
  .scene-grid {
    grid-template-columns: 1fr;
  }
}

@media (max-width: 700px) {
  .watch-workspace {
    grid-template-columns: 1fr;
  }

  .watch-tab-list {
    max-height: 200px;
  }
}

.watch-tab.context-row {
  cursor: context-menu;
}

/* ── 图标与标题 / 标签对齐 ── */
.pick-label,
.title-with-icon,
.type-label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.title-with-icon > svg {
  flex: none;
  color: var(--accent-action);
}

.scene-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  text-align: center;
}

.scene-empty-icon {
  color: var(--accent-action);
  opacity: 0.85;
}

.watch-tab {
  position: relative;
  padding-left: 34px;
}

.watch-tab-icon {
  position: absolute;
  top: 9px;
  left: 9px;
}
</style>
