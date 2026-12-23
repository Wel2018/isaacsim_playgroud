<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import {
  atomicCommandsYamlDownloadUrl,
  exportConfigs,
  generateYaml,
  nodeTypesYamlDownloadUrl,
  previewDocument,
  resourceTypesYamlDownloadUrl,
  robotResourcesYamlDownloadUrl,
} from '@/api/integrations'
import type {
  AtomicPreviewRow,
  NodePreviewRow,
  PreviewDocument,
  PreviewTarget,
  ResourceOpPreviewRow,
} from '@/api/integrations'
import CodeBlock from '@/components/common/CodeBlock.vue'
import AppIcon from '@/components/common/AppIcon.vue'
import ResourceTypeIcon from '@/components/common/ResourceTypeIcon.vue'
import RobotResourcesPanel from '@/components/integrations/RobotResourcesPanel.vue'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'

const props = withDefaults(
  defineProps<{
    open: boolean
    initialTarget?: PreviewTarget
    /** 从原子命令行进入时，高亮并滚动到对应的投影节点。 */
    highlightKind?: string | null
  }>(),
  {
    initialTarget: 'node_types',
    highlightKind: null,
  },
)
const emit = defineEmits<{ (event: 'close'): void }>()

const toast = useToastStore()

interface TargetMeta {
  key: PreviewTarget
  label: string
  icon: string
  filename: string
  downloadUrl: string
  tableHint: string
}

const TARGET_META: TargetMeta[] = [
  {
    key: 'node_types',
    label: '节点类型',
    icon: 'grid',
    filename: 'node-types.isaacsim.yaml',
    downloadUrl: nodeTypesYamlDownloadUrl,
    tableHint: '节点类型按原子命令 1:1 投影生成（ISAACSIM_<域>_<动作>），参数与默认输入对齐，统一走 /api/v1/orchestrator/execute；无需手工新增节点。',
  },
  {
    key: 'robot_resources',
    label: '机器人资源',
    icon: 'robotArm',
    filename: 'robot-resources.isaacsim.yaml',
    downloadUrl: robotResourcesYamlDownloadUrl,
    tableHint: '可直接在下表搜索、新增、编辑、右键删除，或与场景同步；所有改动写库后自动重写 YAML。',
  },
  {
    key: 'atomic_commands',
    label: '原子命令',
    icon: 'cpu',
    filename: 'commands/atomic-commands.yaml',
    downloadUrl: atomicCommandsYamlDownloadUrl,
    tableHint: '数据库中的完整原子命令目录（含全部内置命令）；命令的编辑请回到「原子命令」页。',
  },
  {
    key: 'resource_types',
    label: '资源类型 / 业务原子命令',
    icon: 'layers',
    filename: 'scenes/resource-types.yaml',
    downloadUrl: resourceTypesYamlDownloadUrl,
    tableHint: 'L1 业务原子命令（资源类型 op）展平视图；每个 op 的 command 模板绑定一个 L2 原子命令。',
  },
]

const target = ref<PreviewTarget>(props.initialTarget)
const viewMode = ref<'table' | 'yaml'>('table')
const doc = ref<PreviewDocument | null>(null)
const loading = ref(false)
const errorText = ref('')
const writing = ref(false)
const exportingAll = ref(false)
const copied = ref(false)
const lastWritePaths = ref<string[]>([])

/** 请求序号：快速切换 target 时只接受最后一次响应。 */
let requestSeq = 0

const meta = computed<TargetMeta>(
  () => TARGET_META.find((item) => item.key === target.value) ?? TARGET_META[0]!,
)
const nodeRows = computed<NodePreviewRow[]>(() =>
  target.value === 'node_types' ? (doc.value?.items as NodePreviewRow[] | undefined) ?? [] : [],
)
const atomicRows = computed<AtomicPreviewRow[]>(() =>
  target.value === 'atomic_commands'
    ? (doc.value?.items as AtomicPreviewRow[] | undefined) ?? []
    : [],
)
const opRows = computed<ResourceOpPreviewRow[]>(() =>
  target.value === 'resource_types'
    ? (doc.value?.items as ResourceOpPreviewRow[] | undefined) ?? []
    : [],
)

watch(
  () => props.open,
  (open) => {
    if (!open) return
    viewMode.value = 'table'
    lastWritePaths.value = []
    doc.value = null
    const next = props.initialTarget
    if (target.value === next) {
      void load()
    } else {
      // target 变化会触发下面的 watcher 自动加载，避免重复请求。
      target.value = next
    }
  },
)

watch(target, () => {
  if (props.open) void load()
})

async function load(): Promise<void> {
  const seq = ++requestSeq
  loading.value = true
  errorText.value = ''
  try {
    const data = await previewDocument(target.value)
    if (seq !== requestSeq) return
    doc.value = data
    if (target.value === 'node_types' && props.highlightKind) {
      // 等表格行渲染后滚动到高亮节点。
      requestAnimationFrame(() => {
        document
          .querySelector(`[data-node-kind="${props.highlightKind}"]`)
          ?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      })
    }
  } catch (error) {
    if (seq === requestSeq) {
      doc.value = null
      errorText.value = errorMessage(error)
    }
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function inputSummary(row: NodePreviewRow): string {
  const inputs = row.default_inputs ?? {}
  const kind = typeof inputs.kind === 'string' ? inputs.kind : row.source_kind ?? ''
  const targetName = typeof inputs.target === 'string' ? inputs.target : ''
  return [kind, targetName].filter(Boolean).join('  ·  ')
}

async function copyYaml(): Promise<void> {
  if (!doc.value) return
  try {
    await navigator.clipboard.writeText(doc.value.yaml)
    copied.value = true
    window.setTimeout(() => (copied.value = false), 1500)
  } catch {
    toast.error('当前浏览器不允许自动复制，请手动选择 YAML 文本复制')
  }
}

async function writeCurrent(): Promise<void> {
  writing.value = true
  try {
    const resp = await generateYaml([target.value], true)
    lastWritePaths.value = resp.documents
      .map((item) => item.path)
      .filter((path): path is string => Boolean(path))
    toast.success(`已按数据库内容生成并写回 ${meta.value.filename}`)
    await load()
  } catch (error) {
    toast.error(`写回失败：${errorMessage(error)}`)
  } finally {
    writing.value = false
  }
}

async function exportAll(): Promise<void> {
  exportingAll.value = true
  try {
    const result = await exportConfigs()
    toast.success(`已全量导出 ${result.documents.length} 个文件到 configs/`)
    await load()
  } catch (error) {
    toast.error(`全量导出失败：${errorMessage(error)}`)
  } finally {
    exportingAll.value = false
  }
}
</script>

<template>
  <div v-if="open" class="modal-overlay" @click.self="emit('close')">
    <div class="modal-card wide xl preview-modal" role="dialog" aria-modal="true" aria-label="生成预览与导出">
      <div class="modal-head">
        <div>
          <h3>生成预览 · 导出 YAML</h3>
          <div class="modal-sub">
            <code class="inline-code">configs/</code> 下的 YAML 全部由数据库生成：节点类型按原子命令
            <strong>1:1 投影</strong>，机器人资源与资源类型 op 同步导出，可切换表格 / YAML 两种视图。
          </div>
        </div>
        <button type="button" class="modal-close" aria-label="关闭" @click="emit('close')">×</button>
      </div>

      <div class="modal-body">
        <!-- 目标切换 -->
        <div class="pv-targets" role="tablist" aria-label="生成目标">
          <button
            v-for="item in TARGET_META"
            :key="item.key"
            type="button"
            role="tab"
            :aria-selected="target === item.key"
            class="pv-target"
            :class="{ active: target === item.key }"
            @click="target = item.key"
          >
            <AppIcon :name="item.icon" :size="16" class="pv-target-icon" />
            <span class="pv-target-label">{{ item.label }}</span>
            <span class="pv-target-file cell-mono">{{ item.filename }}</span>
          </button>
        </div>

        <!-- 视图切换 + 操作 -->
        <div class="pv-toolbar">
          <div class="pv-switch" role="tablist" aria-label="预览视图">
            <button
              type="button"
              role="tab"
              :aria-selected="viewMode === 'table'"
              :class="{ active: viewMode === 'table' }"
              @click="viewMode = 'table'"
            >
              <AppIcon name="grid" :size="14" />
              表格视图
            </button>
            <button
              type="button"
              role="tab"
              :aria-selected="viewMode === 'yaml'"
              :class="{ active: viewMode === 'yaml' }"
              @click="viewMode = 'yaml'"
            >
              <AppIcon name="book" :size="14" />
              YAML 视图
            </button>
          </div>
          <div class="pv-tools">
            <button type="button" class="btn sm" :disabled="loading" @click="load">
              <AppIcon name="refresh" :size="14" />
              刷新
            </button>
            <button type="button" class="btn sm" :disabled="!doc" @click="copyYaml">
              <AppIcon :name="copied ? 'check' : 'copy'" :size="14" />
              {{ copied ? '已复制' : '复制 YAML' }}
            </button>
            <a class="btn sm ghost" :href="meta.downloadUrl" :download="meta.filename.split('/').pop()">
              <AppIcon name="download" :size="14" />
              下载
            </a>
            <button
              type="button"
              class="btn sm"
              :disabled="writing || loading || !doc"
              @click="writeCurrent"
            >
              <AppIcon name="save" :size="14" />
              {{ writing ? '写回中…' : '写回当前目标' }}
            </button>
            <button
              type="button"
              class="btn sm primary"
              :disabled="exportingAll"
              @click="exportAll"
            >
              <AppIcon name="layers" :size="14" />
              {{ exportingAll ? '导出中…' : '全量导出 configs' }}
            </button>
          </div>
        </div>

        <div v-if="lastWritePaths.length" class="write-info">
          <div v-for="path in lastWritePaths" :key="path">
            已写回：<code class="inline-code">{{ path }}</code>
          </div>
        </div>

        <div v-if="loading" class="empty-state">预览数据加载中…</div>
        <div v-else-if="errorText" class="empty-state">
          <span class="field-error">加载失败：{{ errorText }}</span>
          <button type="button" class="btn sm" @click="load">重试</button>
        </div>

        <template v-else-if="doc">
          <!-- 表格视图 -->
          <div v-if="viewMode === 'table'" class="pv-table-view">
            <!-- 机器人资源：内嵌完整管理面板（搜索 / 新增 / 右键 / 场景同步 / 定义） -->
            <RobotResourcesPanel v-if="target === 'robot_resources'" />

            <!-- 节点类型：1:1 投影只读表 -->
            <div v-else-if="target === 'node_types'" class="table-wrap pv-table-scroll">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>节点类型 name</th>
                    <th>中文名</th>
                    <th>分类</th>
                    <th>统一调用</th>
                    <th>默认输入摘要</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="row in nodeRows"
                    :key="row.uuid"
                    :data-node-kind="row.source_kind ?? ''"
                    :class="{
                      'pv-highlight': Boolean(props.highlightKind) && row.source_kind === props.highlightKind,
                    }"
                  >
                    <td>
                      <div class="cell-main cell-mono">{{ row.name }}</div>
                      <div class="cell-sub cell-mono">{{ row.source_kind }}</div>
                    </td>
                    <td>{{ row.display_name }}</td>
                    <td><span class="tag info">{{ row.category }}</span></td>
                    <td>
                      <span class="cell-mono pv-endpoint">{{ row.rest_method }} {{ row.rest_url }}</span>
                    </td>
                    <td class="cell-mono pv-inputs">{{ inputSummary(row) || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <!-- 原子命令只读简表 -->
            <div v-else-if="target === 'atomic_commands'" class="table-wrap pv-table-scroll">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>命令 kind</th>
                    <th>分类</th>
                    <th>能力标志</th>
                    <th>默认超时</th>
                    <th>状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in atomicRows" :key="row.kind">
                    <td>
                      <div class="cell-main cell-mono">{{ row.kind }}</div>
                      <div class="cell-sub">{{ row.label || row.display_name }}</div>
                    </td>
                    <td><span class="tag info">{{ row.category }}</span></td>
                    <td>
                      <div class="pv-flags">
                        <span v-if="row.animated" class="tag">动画</span>
                        <span v-if="row.read_only" class="tag info">只读</span>
                        <span v-if="row.control" class="tag">控制</span>
                        <span v-if="row.interrupt" class="tag bad">可中断</span>
                        <span v-if="!row.animated && !row.read_only && !row.control && !row.interrupt" class="cell-sub">
                          —
                        </span>
                      </div>
                    </td>
                    <td class="cell-mono">{{ row.default_timeout_s }} s</td>
                    <td>
                      <span class="tag" :class="row.is_active ? 'ok' : 'bad'">
                        {{ row.is_active ? '启用' : '停用' }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>

            <!-- 资源类型 op 展平表 -->
            <div v-else class="table-wrap pv-table-scroll">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>资源类型</th>
                    <th>业务原子命令 op</th>
                    <th>说明</th>
                    <th>目标原子命令</th>
                    <th>参数数</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="row in opRows" :key="`${row.resource_type}.${row.op}`">
                    <td>
                      <div class="cell-main rt-cell">
                        <ResourceTypeIcon :type-id="row.resource_type" :size="15" />
                        {{ row.resource_type_label }}
                      </div>
                      <div class="cell-sub cell-mono">{{ row.resource_type }}</div>
                    </td>
                    <td>
                      <div class="cell-main">{{ row.label }}</div>
                      <div class="cell-sub cell-mono">{{ row.op }}</div>
                    </td>
                    <td class="pv-desc">{{ row.description || '—' }}</td>
                    <td><span class="tag info cell-mono">{{ row.target_kind || '—' }}</span></td>
                    <td class="cell-mono">{{ row.params_count }}</td>
                  </tr>
                </tbody>
              </table>
            </div>

            <p class="panel-hint pv-table-hint">
              {{ meta.tableHint }}
              <template v-if="target === 'resource_types'">
                当前表格为 {{ doc.count }} 个业务原子命令（L1），YAML 中为 {{ doc.yaml_count }} 个资源类型。
              </template>
              <template v-else>共 {{ doc.count }} 条。</template>
            </p>
          </div>

          <!-- YAML 视图 -->
          <CodeBlock
            v-else
            :code="doc.yaml"
            language="yaml"
            :copyable="false"
            max-height="520px"
            title="YAML 预览"
          />

          <details class="import-guide">
            <summary>导入到任务编排系统的步骤与说明</summary>
            <ol>
              <li>节点类型与原子命令一一对应，下载 <code class="inline-code">node-types.isaacsim.yaml</code> 后在外部管理面板「导入导出」页按 UUID upsert 导入。</li>
              <li>机器人资源下载 <code class="inline-code">robot-resources.isaacsim.yaml</code> 保存资源定义；也可直接在本弹窗表格内与场景同步。</li>
              <li><code class="inline-code">commands/atomic-commands.yaml</code> 与 <code class="inline-code">scenes/resource-types.yaml</code> 是运行时目录的 DB 导出留档，供审查与离线比对。</li>
              <li>所有 UUID 由命令 kind 稳定派生，重复导出 / 导入不会产生重复条目。</li>
            </ol>
          </details>
        </template>
      </div>

      <div class="modal-foot">
        <span class="foot-hint">写回仅在首次覆盖已有文件时生成 .bak 备份；之后重新生成不会覆盖该备份。</span>
        <button type="button" class="btn" @click="emit('close')">关闭</button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-card.preview-modal {
  width: min(1180px, 96vw);
}

.pv-targets {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
}

.pv-target {
  display: grid;
  gap: 2px;
  padding: 9px 12px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  color: var(--text-muted);
  text-align: left;
  cursor: pointer;
  transition:
    border-color 0.15s ease,
    color 0.15s ease,
    background 0.15s ease;
}

.pv-target:hover {
  border-color: var(--accent-action);
  color: var(--text-strong);
}

.pv-target.active {
  border-color: var(--accent-action);
  color: var(--accent-action);
  background: color-mix(in srgb, var(--accent-action) 10%, transparent);
}

.pv-target-label {
  font-size: var(--font-size-sm);
  font-weight: 700;
}

.pv-target-file {
  font-size: var(--font-size-2xs);
  opacity: 0.8;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.pv-toolbar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  align-items: center;
  justify-content: space-between;
}

.pv-switch {
  display: inline-flex;
  padding: 2px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
}

.pv-switch button {
  padding: 5px 16px;
  border: 0;
  border-radius: calc(var(--radius-sm) - 1px);
  background: transparent;
  color: var(--text-muted);
  font-size: var(--font-size-xs);
  font-weight: 600;
  cursor: pointer;
}

.pv-switch button.active {
  background: var(--surface-panel);
  color: var(--accent-action);
  box-shadow: var(--shadow-sm, 0 1px 2px rgb(0 0 0 / 0.12));
}

.pv-tools {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

a.btn.ghost {
  text-decoration: none;
}

.write-info {
  display: grid;
  gap: 4px;
  padding: 8px 12px;
  border: 1px solid var(--border-default);
  border-radius: var(--radius-sm);
  background: var(--surface-subtle);
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.6;
}

.pv-table-view {
  display: grid;
  gap: 10px;
  min-height: 0;
}

.pv-table-scroll {
  max-height: 52vh;
  overflow: auto;
}

.pv-table-hint {
  margin: 0;
}

.pv-endpoint,
.pv-inputs {
  font-size: var(--font-size-2xs);
  color: var(--text-muted);
  overflow-wrap: anywhere;
}

.pv-desc {
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
  line-height: 1.6;
}

.pv-flags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.pv-highlight td {
  background: color-mix(in srgb, var(--accent-action) 14%, transparent);
}

@media (max-width: 900px) {
  .pv-targets {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .pv-targets {
    grid-template-columns: 1fr;
  }
}

/* 目标 tab：图标与标题同一行，文件名独占第二行 */
.pv-target {
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  column-gap: 8px;
}

.pv-target-icon {
  grid-column: 1;
  grid-row: 1;
}

.pv-target-label {
  grid-column: 2;
  grid-row: 1;
  min-width: 0;
}

.pv-target-file {
  grid-column: 1 / -1;
  grid-row: 2;
}

.rt-cell {
  display: flex;
  align-items: center;
  gap: 6px;
}

.rt-cell svg {
  flex: none;
  color: var(--accent-action);
}
</style>
