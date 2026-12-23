<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createRobotResource,
  deleteRobotResource,
  getRobotDefinition,
  listRobotResources,
  listSceneOptions,
  previewRobotResourceSync,
  putRobotDefinition,
  syncRobotResourcesFromScene,
  updateRobotResource,
} from '@/api/integrations'
import type {
  RobotDefinition,
  RobotResource,
  RobotResourceSyncPreview,
  SceneOption,
} from '@/api/integrations'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import { confirmAction } from '@/composables/useConfirm'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import { stringify } from '@/utils/format'
import { parseJsonObjectText, parseStringMapText } from '@/utils/integrationsForm'

const toast = useToastStore()

const items = ref<RobotResource[]>([])
const definition = ref<RobotDefinition | null>(null)
const loading = ref(false)
const errorText = ref('')
const keyword = ref('')

const filtered = computed<RobotResource[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return items.value
  return items.value.filter((item) =>
    [item.code, item.display_name, item.model, item.uuid, item.description].some((field) =>
      field.toLowerCase().includes(kw),
    ),
  )
})

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    const [resourceResp, defResp] = await Promise.all([
      listRobotResources(),
      getRobotDefinition(),
    ])
    items.value = resourceResp.items
    definition.value = defResp
  } catch (error) {
    errorText.value = errorMessage(error)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

// ---- 资源实例新增 / 编辑 ---------------------------------------------------

interface ResourceFormState {
  uuid: string
  code: string
  display_name: string
  model: string
  description: string
  is_enabled: boolean
  endpoints: string
}

function emptyResourceForm(): ResourceFormState {
  return {
    uuid: '',
    code: '',
    display_name: '',
    model: '',
    description: '',
    is_enabled: true,
    endpoints: '{}',
  }
}

const editOpen = ref(false)
const saving = ref(false)
const editingUuid = ref<string | null>(null)
const form = reactive<ResourceFormState>(emptyResourceForm())

function openCreate(): void {
  editingUuid.value = null
  Object.assign(form, emptyResourceForm())
  if (definition.value && Object.keys(definition.value.models).length === 1) {
    form.model = Object.keys(definition.value.models)[0] ?? ''
  }
  editOpen.value = true
}

function openEdit(item: RobotResource): void {
  editingUuid.value = item.uuid
  Object.assign(form, {
    uuid: item.uuid,
    code: item.code,
    display_name: item.display_name,
    model: item.model,
    description: item.description,
    is_enabled: item.is_enabled,
    endpoints: stringify(item.endpoints),
  })
  editOpen.value = true
}

function closeEdit(): void {
  if (saving.value) return
  editOpen.value = false
}

async function saveResource(): Promise<void> {
  if (!form.code.trim() || !form.display_name.trim() || !form.model.trim()) {
    toast.error('code、显示名称、型号均为必填')
    return
  }
  let endpoints: Record<string, string>
  try {
    endpoints = parseStringMapText(form.endpoints, '端点 endpoints')
  } catch (error) {
    toast.error(errorMessage(error))
    return
  }
  saving.value = true
  try {
    if (editingUuid.value) {
      await updateRobotResource(editingUuid.value, {
        code: form.code.trim(),
        display_name: form.display_name.trim(),
        model: form.model.trim(),
        description: form.description.trim(),
        is_enabled: form.is_enabled,
        endpoints,
      })
      toast.success(`资源已更新：${form.code}`)
    } else {
      await createRobotResource({
        uuid: form.uuid.trim() || undefined,
        code: form.code.trim(),
        display_name: form.display_name.trim(),
        model: form.model.trim(),
        description: form.description.trim(),
        is_enabled: form.is_enabled,
        endpoints,
      })
      toast.success(`资源已创建：${form.code}`)
    }
    editOpen.value = false
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    saving.value = false
  }
}

async function removeResource(item: RobotResource): Promise<void> {
  const ok = await confirmAction({
    title: '删除机器人资源',
    message: `确定删除资源「${item.display_name}（${item.code}）」？`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  try {
    await deleteRobotResource(item.uuid)
    toast.success(`已删除 ${item.code}`)
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  }
}

// ---- 行右键菜单（编辑 / 删除） ----------------------------------------------

const { menu, open: openMenu, close: closeMenu, onSelect } = useRowContextMenu<RobotResource>()

const menuItems = computed<ContextMenuItem[]>(() => [
  { key: 'edit', label: '编辑' },
  { key: 'delete', label: '删除', danger: true, dividerBefore: true },
])

const onMenuSelect = onSelect((key, row) => {
  if (key === 'edit') openEdit(row)
  else if (key === 'delete') void removeResource(row)
})

// ---- 场景 -> 机器人资源联动 -------------------------------------------------

const syncOpen = ref(false)
const syncLoading = ref(false)
const syncApplying = ref(false)
const sceneOptions = ref<SceneOption[]>([])
const selectedSceneId = ref('')
const onExtra = ref<'disable' | 'delete' | 'keep'>('disable')
const updateMatched = ref(true)
const syncPreview = ref<RobotResourceSyncPreview | null>(null)

const syncStatusMeta: Record<string, { label: string; cls: string; hint: string }> = {
  create: { label: '将新建', cls: 'ok', hint: '场景里存在、集成中心缺失的机械臂' },
  matched: { label: '已匹配', cls: 'info', hint: '两边 code 一致；可选择是否用场景名称刷新显示名' },
  extra: { label: '多余', cls: 'bad', hint: '集成中心存在、但当前场景没有的机械臂，可停用/删除/保留' },
}

async function openSync(): Promise<void> {
  syncOpen.value = true
  syncPreview.value = null
  try {
    const resp = await listSceneOptions()
    sceneOptions.value = resp.items
    if (!selectedSceneId.value && resp.items.length > 0) {
      selectedSceneId.value = resp.items[0]!.id
    }
    await runPreview()
  } catch (error) {
    toast.error(errorMessage(error))
  }
}

function closeSync(): void {
  if (syncApplying.value) return
  syncOpen.value = false
}

async function runPreview(): Promise<void> {
  syncLoading.value = true
  try {
    syncPreview.value = await previewRobotResourceSync(selectedSceneId.value || undefined)
  } catch (error) {
    syncPreview.value = null
    toast.error(errorMessage(error))
  } finally {
    syncLoading.value = false
  }
}

async function applySync(): Promise<void> {
  syncApplying.value = true
  try {
    const result = await syncRobotResourcesFromScene({
      scene_id: selectedSceneId.value || undefined,
      on_extra: onExtra.value,
      update_matched: updateMatched.value,
    })
    syncPreview.value = result
    const applied = result.applied
    if (applied) {
      const parts = [
        applied.created ? `新建 ${applied.created}` : '',
        applied.updated ? `改名 ${applied.updated}` : '',
        applied.disabled ? `停用 ${applied.disabled}` : '',
        applied.deleted ? `删除 ${applied.deleted}` : '',
      ].filter(Boolean)
      toast.success(parts.length ? `同步完成：${parts.join('，')}` : '同步完成，无变更')
    }
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    syncApplying.value = false
  }
}

// ---- servers / models 文档定义 ---------------------------------------------

const defOpen = ref(false)
const defSaving = ref(false)

interface DefinitionFormState {
  name: string
  description: string
  definition_uuid: string
  servers: string
  models: string
}

const defForm = reactive<DefinitionFormState>({
  name: '',
  description: '',
  definition_uuid: '',
  servers: '{}',
  models: '{}',
})

function openDefinition(): void {
  if (definition.value) {
    defForm.name = definition.value.name
    defForm.description = definition.value.description
    defForm.definition_uuid = definition.value.definition_uuid ?? ''
    defForm.servers = stringify(definition.value.servers)
    defForm.models = stringify(definition.value.models)
  }
  defOpen.value = true
}

function closeDefinition(): void {
  if (defSaving.value) return
  defOpen.value = false
}

async function saveDefinition(): Promise<void> {
  let servers: Record<string, unknown>
  let models: Record<string, unknown>
  try {
    servers = parseJsonObjectText(defForm.servers, 'servers')
    models = parseJsonObjectText(defForm.models, 'models')
  } catch (error) {
    toast.error(errorMessage(error))
    return
  }
  defSaving.value = true
  try {
    const saved = await putRobotDefinition({
      name: defForm.name.trim(),
      description: defForm.description.trim(),
      definition_uuid: defForm.definition_uuid.trim() || null,
      servers,
      models,
    })
    definition.value = saved
    toast.success('型号与端点定义已保存并通过交叉引用校验')
    defOpen.value = false
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    defSaving.value = false
  }
}

/** 供模板展示：端点键值对数组。 */
function endpointEntries(item: RobotResource): Array<[string, string]> {
  return Object.entries(item.endpoints)
}
</script>

<template>
  <div class="robot-resources-panel">
    <div class="filter-bar">
      <input
        v-model="keyword"
        class="field-input search-input"
        type="search"
        placeholder="搜索资源 code / 名称 / 型号 / UUID…"
        aria-label="过滤机器人资源"
      />
      <button type="button" class="btn" :disabled="loading" @click="load">刷新</button>
      <button type="button" class="btn" @click="openSync">与场景同步</button>
      <button type="button" class="btn" @click="openDefinition">型号与端点定义</button>
      <button type="button" class="btn primary" @click="openCreate">+ 新增资源</button>
    </div>

    <div v-if="loading" class="empty-state">机器人资源加载中…</div>
    <div v-else-if="errorText" class="empty-state">
      <span class="field-error">加载失败：{{ errorText }}</span>
      <button type="button" class="btn sm" @click="load">重试</button>
    </div>
    <div v-else-if="filtered.length === 0" class="empty-state">
      {{ keyword ? '没有匹配的资源。' : '暂无机器人资源，点击「新增资源」创建。' }}
    </div>
    <div v-else class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="col-name">资源</th>
            <th>型号 model</th>
            <th>逻辑端点</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="item in filtered"
            :key="item.uuid"
            class="context-row"
            title="右键打开操作菜单"
            @contextmenu.prevent="openMenu($event, item)"
          >
            <td class="col-name">
              <div class="cell-main">
                <span>{{ item.display_name }}</span>
                <span class="tag info cell-mono">{{ item.code }}</span>
              </div>
              <div v-if="item.description" class="cell-sub">{{ item.description }}</div>
              <div class="cell-sub cell-mono">{{ item.uuid }}</div>
            </td>
            <td><span class="cell-mono">{{ item.model }}</span></td>
            <td>
              <div v-if="endpointEntries(item).length === 0" class="cell-sub">—</div>
              <div v-for="[name, target] in endpointEntries(item)" :key="name" class="endpoint-row">
                <span class="endpoint-name">{{ name }}</span>
                <span class="cell-mono endpoint-target">{{ target }}</span>
              </div>
            </td>
            <td>
              <span class="tag" :class="item.is_enabled ? 'ok' : 'bad'">
                {{ item.is_enabled ? '启用' : '停用' }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新增 / 编辑资源 -->
    <div v-if="editOpen" class="modal-overlay" @click.self="closeEdit">
      <div class="modal-card wide" role="dialog" aria-modal="true" aria-label="机器人资源编辑">
        <div class="modal-head">
          <div>
            <h3>{{ editingUuid ? '编辑机器人资源' : '新增机器人资源' }}</h3>
            <div class="modal-sub">资源条目对应外部 YAML 的 resources 紧凑结构（7 个固定字段）。</div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeEdit">×</button>
        </div>
        <div class="modal-body">
          <div class="form-grid">
            <label class="field-label">
              资源 code<span class="req">*</span>
              <input v-model="form.code" class="field-input code" placeholder="如 arm_l" />
            </label>
            <label class="field-label">
              显示名称 display_name<span class="req">*</span>
              <input v-model="form.display_name" class="field-input" placeholder="如 左臂仿真" />
            </label>
            <label class="field-label">
              型号 model<span class="req">*</span>
              <input
                v-model="form.model"
                class="field-input code"
                list="robot-model-list"
                placeholder="如 franka-sim"
              />
              <datalist id="robot-model-list">
                <option
                  v-for="name in Object.keys(definition?.models ?? {})"
                  :key="name"
                  :value="name"
                />
              </datalist>
            </label>
            <label class="check-row">
              <input v-model="form.is_enabled" type="checkbox" />
              启用资源（is_enabled）
            </label>
            <label class="field-label span-2">
              描述 description
              <textarea v-model="form.description" class="field-textarea" rows="2" />
            </label>
            <label class="field-label span-2">
              UUID{{ editingUuid ? '（稳定标识，不可修改）' : '（留空自动生成）' }}
              <input
                v-model="form.uuid"
                class="field-input code"
                :disabled="Boolean(editingUuid)"
                placeholder="00000000-0000-0000-0000-000000000000"
              />
            </label>
            <label class="field-label span-2">
              逻辑端点 endpoints（JSON 对象：逻辑名 → 路径/端点字符串）
              <textarea v-model="form.endpoints" class="field-textarea code" rows="5" />
              <span class="field-hint">
                示例：{ "command": "/api/v1/runtime/command", "gripper": "/api/v1/runtime/command" }
              </span>
            </label>
          </div>
        </div>
        <div class="modal-foot">
          <button type="button" class="btn" :disabled="saving" @click="closeEdit">取消</button>
          <button type="button" class="btn primary" :disabled="saving" @click="saveResource">
            {{ saving ? '保存中…' : '保存资源' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 场景 -> 机器人资源联动 -->
    <div v-if="syncOpen" class="modal-overlay" @click.self="closeSync">
      <div class="modal-card wide" role="dialog" aria-modal="true" aria-label="与场景同步机器人资源">
        <div class="modal-head">
          <div>
            <h3>与场景同步机器人资源</h3>
            <div class="modal-sub">
              以场景中标记为 <span class="cell-mono">robot_arm</span> 的资源为准对账集成中心：
              补齐缺失机械臂、对齐显示名，并处理场景中已不存在的多余机械臂资源。
            </div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeSync">×</button>
        </div>
        <div class="modal-body">
          <div class="sync-controls">
            <label class="field-label">
              目标场景
              <select
                v-model="selectedSceneId"
                class="field-select"
                :disabled="syncLoading || syncApplying"
                @change="runPreview"
              >
                <option v-for="scene in sceneOptions" :key="scene.id" :value="scene.id">
                  {{ scene.name }}（{{ scene.id }}）· {{ scene.configured ? `已配置 ${scene.resources_count} 个资源` : '未配置' }}
                </option>
              </select>
            </label>
            <label class="field-label">
              多余资源处理
              <select v-model="onExtra" class="field-select" :disabled="syncApplying">
                <option value="disable">停用（默认，可恢复）</option>
                <option value="delete">删除（不可恢复）</option>
                <option value="keep">保留不动</option>
              </select>
            </label>
            <label class="check-row">
              <input v-model="updateMatched" type="checkbox" :disabled="syncApplying" />
              用场景名称刷新已匹配资源的显示名
            </label>
          </div>

          <div v-if="syncLoading" class="empty-state">差异计算中…</div>
          <template v-else-if="syncPreview">
            <div class="sync-summary">
              <span class="tag ok">将新建 {{ syncPreview.create_count }}</span>
              <span class="tag info">已匹配 {{ syncPreview.matched_count }}</span>
              <span class="tag bad">多余 {{ syncPreview.extra_count }}</span>
              <span class="cell-sub">
                场景：{{ syncPreview.scene_name }}（{{ syncPreview.scene_id }}）；
                新建资源默认型号 {{ syncPreview.default_model }}
              </span>
            </div>
            <div class="table-wrap">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>对账状态</th>
                    <th>code</th>
                    <th>名称 / Prim</th>
                    <th>当前状态</th>
                  </tr>
                </thead>
                <tbody>
                  <tr v-for="item in syncPreview.items" :key="`${item.status}-${item.code}`">
                    <td>
                      <span class="tag" :class="syncStatusMeta[item.status]?.cls">
                        {{ syncStatusMeta[item.status]?.label || item.status }}
                      </span>
                      <div class="cell-sub">{{ syncStatusMeta[item.status]?.hint }}</div>
                    </td>
                    <td class="cell-mono">{{ item.code }}</td>
                    <td>
                      <div class="cell-main">{{ item.display_name }}</div>
                      <div v-if="item.prim_path" class="cell-sub cell-mono">{{ item.prim_path }}</div>
                      <div
                        v-if="item.status === 'matched' && item.current_display_name && item.current_display_name !== item.display_name"
                        class="cell-sub"
                      >
                        当前显示名：{{ item.current_display_name }}
                      </div>
                    </td>
                    <td>
                      <span v-if="item.is_enabled === null" class="cell-sub">集成中心不存在</span>
                      <span v-else class="tag" :class="item.is_enabled ? 'ok' : 'bad'">
                        {{ item.is_enabled ? '启用中' : '已停用' }}
                      </span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div v-if="syncPreview.applied" class="sync-result">
              上次应用结果：新建 {{ syncPreview.applied.created }} ·
              改名 {{ syncPreview.applied.updated }} ·
              停用 {{ syncPreview.applied.disabled }} ·
              删除 {{ syncPreview.applied.deleted }}
            </div>
          </template>
        </div>
        <div class="modal-foot">
          <button type="button" class="btn" :disabled="syncApplying" @click="closeSync">关闭</button>
          <button
            type="button"
            class="btn primary"
            :disabled="syncLoading || syncApplying || !syncPreview"
            @click="applySync"
          >
            {{ syncApplying ? '同步中…' : '按预览应用同步' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 型号与端点定义 -->
    <div v-if="defOpen" class="modal-overlay" @click.self="closeDefinition">
      <div class="modal-card wide xl" role="dialog" aria-modal="true" aria-label="型号与端点定义">
        <div class="modal-head">
          <div>
            <h3>型号与端点定义（servers / models）</h3>
            <div class="modal-sub">
              文档级元数据与服务器、型号端点/能力定义；保存时校验能力引用的端点必须已在
              model.endpoints 声明。
            </div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeDefinition">
            ×
          </button>
        </div>
        <div class="modal-body">
          <div class="form-grid">
            <label class="field-label">
              文档名称 name
              <input v-model="defForm.name" class="field-input" placeholder="如 Isaac Sim 仿真设备" />
            </label>
            <label class="field-label">
              文档 UUID definition_uuid（可空）
              <input v-model="defForm.definition_uuid" class="field-input code" />
            </label>
            <label class="field-label span-2">
              文档描述 description
              <textarea v-model="defForm.description" class="field-textarea" rows="2" />
            </label>
            <label class="field-label span-2">
              servers（JSON 对象：服务器名 → ip/port）
              <textarea v-model="defForm.servers" class="field-textarea code" rows="5" />
            </label>
            <label class="field-label span-2">
              models（JSON 对象：型号 → kind/endpoints/capabilities）
              <textarea v-model="defForm.models" class="field-textarea code" rows="14" />
            </label>
          </div>
        </div>
        <div class="modal-foot">
          <span class="foot-hint">该文档对应 robot-resources YAML 顶层的 servers 与 models。</span>
          <button type="button" class="btn" :disabled="defSaving" @click="closeDefinition">
            取消
          </button>
          <button type="button" class="btn primary" :disabled="defSaving" @click="saveDefinition">
            {{ defSaving ? '校验保存中…' : '保存定义' }}
          </button>
        </div>
      </div>
    </div>

    <ContextMenu
      :visible="menu.visible"
      :x="menu.x"
      :y="menu.y"
      :items="menuItems"
      @select="onMenuSelect"
      @close="closeMenu"
    />
  </div>
</template>

<style scoped>
.sync-controls {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  align-items: end;
  margin-bottom: 12px;
}

.sync-controls .check-row {
  padding-bottom: 8px;
}

.sync-summary {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 10px;
}

.sync-result {
  margin-top: 10px;
  color: var(--text-muted);
  font-size: var(--font-size-2xs);
}

.endpoint-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: baseline;
}

.endpoint-name {
  padding: 0 6px;
  border-radius: 4px;
  background: var(--surface-subtle);
  color: var(--text-strong);
  font-size: var(--font-size-2xs);
  font-weight: 700;
}

.endpoint-target {
  color: var(--text-muted);
}

.context-row {
  cursor: context-menu;
}
</style>
