<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createNodeType,
  deleteNodeType,
  getNodeTypeGroup,
  listNodeTypes,
  putNodeTypeGroup,
  updateNodeType,
} from '@/api/integrations'
import type {
  NodeCategory,
  NodeRequestType,
  NodeType,
  NodeTypeGroup,
  NodeTypePayload,
  ResourceBinding,
  ResourceKind,
  RestMethod,
  Ros2CallType,
} from '@/api/integrations'
import ContextMenu from '@/components/common/ContextMenu.vue'
import type { ContextMenuItem } from '@/components/common/ContextMenu.vue'
import { confirmAction } from '@/composables/useConfirm'
import { useRowContextMenu } from '@/composables/useRowContextMenu'
import { useToastStore } from '@/stores/toast'
import { errorMessage } from '@/utils/errors'
import {
  BINDING_OPTIONS,
  CATEGORY_OPTIONS,
  REQUEST_TYPE_OPTIONS,
  RESOURCE_KIND_OPTIONS,
  REST_METHOD_OPTIONS,
  ROS2_CALL_TYPE_OPTIONS,
  categoryLabel,
  listToText,
  parseJsonObjectText,
  parseStringListText,
  resourceKindLabel,
} from '@/utils/integrationsForm'
import { stringify } from '@/utils/format'

const toast = useToastStore()

const items = ref<NodeType[]>([])
const group = ref<NodeTypeGroup | null>(null)
const loading = ref(false)
const errorText = ref('')
const keyword = ref('')

interface NodeFormState {
  uuid: string
  name: string
  display_name: string
  category: NodeCategory
  description: string
  request_type: NodeRequestType
  default_inputs: string
  default_outputs: string
  default_config: string
  allowed_robots: string
  resource_kind: ResourceKind | ''
  resource_binding: ResourceBinding
  endpoint_capability: string
  allowed_resources: string
  ros2_endpoint: string
  ros2_service_interface: string
  ros2_call_type: Ros2CallType
  rest_method: RestMethod
  rest_url: string
  rest_headers: string
  is_active: boolean
  source_kind: string | null
}

function emptyForm(): NodeFormState {
  return {
    uuid: '',
    name: '',
    display_name: '',
    category: 'general',
    description: '',
    request_type: 'restful',
    default_inputs: '{}',
    default_outputs: '{}',
    default_config: '{}',
    allowed_robots: '',
    resource_kind: '',
    resource_binding: 'fixed',
    endpoint_capability: '',
    allowed_resources: '',
    ros2_endpoint: '',
    ros2_service_interface: '',
    ros2_call_type: 'service',
    rest_method: 'POST',
    rest_url: '',
    rest_headers: '{}',
    is_active: true,
    source_kind: null,
  }
}

function formFromNode(item: NodeType): NodeFormState {
  return {
    uuid: item.uuid,
    name: item.name,
    display_name: item.display_name,
    category: item.category,
    description: item.description,
    request_type: item.request_type,
    default_inputs: stringify(item.default_inputs),
    default_outputs: stringify(item.default_outputs),
    default_config: stringify(item.default_config),
    allowed_robots: listToText(item.allowed_robots),
    resource_kind: item.resource_kind ?? '',
    resource_binding: item.resource_binding,
    endpoint_capability: item.endpoint_capability ?? '',
    allowed_resources: listToText(item.allowed_resources),
    ros2_endpoint: item.ros2_endpoint,
    ros2_service_interface: item.ros2_service_interface,
    ros2_call_type: item.ros2_call_type,
    rest_method: item.rest_method,
    rest_url: item.rest_url,
    rest_headers: stringify(item.rest_headers),
    is_active: item.is_active,
    source_kind: item.source_kind,
  }
}

function formFromPayload(payload: NodeTypePayload): NodeFormState {
  const base = emptyForm()
  return {
    ...base,
    uuid: payload.uuid ?? '',
    name: payload.name,
    display_name: payload.display_name ?? '',
    category: payload.category,
    description: payload.description ?? '',
    request_type: payload.request_type ?? base.request_type,
    default_inputs: stringify(payload.default_inputs ?? {}),
    default_outputs: stringify(payload.default_outputs ?? {}),
    default_config: stringify(payload.default_config ?? {}),
    allowed_robots: listToText(payload.allowed_robots),
    resource_kind: payload.resource_kind ?? '',
    resource_binding: payload.resource_binding ?? base.resource_binding,
    endpoint_capability: payload.endpoint_capability ?? '',
    allowed_resources: listToText(payload.allowed_resources),
    ros2_endpoint: payload.ros2_endpoint ?? '',
    ros2_service_interface: payload.ros2_service_interface ?? '',
    ros2_call_type: payload.ros2_call_type ?? base.ros2_call_type,
    rest_method: payload.rest_method ?? base.rest_method,
    rest_url: payload.rest_url ?? '',
    rest_headers: stringify(payload.rest_headers ?? {}),
    is_active: payload.is_active ?? true,
    source_kind: payload.source_kind ?? null,
  }
}

const filtered = computed<NodeType[]>(() => {
  const kw = keyword.value.trim().toLowerCase()
  if (!kw) return items.value
  return items.value.filter((item) =>
    [
      item.name,
      item.display_name,
      item.uuid,
      item.rest_url,
      item.ros2_endpoint,
      item.endpoint_capability ?? '',
      item.source_kind ?? '',
    ].some((field) => field.toLowerCase().includes(kw)),
  )
})

async function load(): Promise<void> {
  loading.value = true
  errorText.value = ''
  try {
    const [nodeResp, groupResp] = await Promise.all([listNodeTypes(), getNodeTypeGroup()])
    items.value = nodeResp.items
    group.value = groupResp
  } catch (error) {
    errorText.value = errorMessage(error)
  } finally {
    loading.value = false
  }
}

onMounted(() => {
  void load()
})

// ---- 新增 / 编辑 ----------------------------------------------------------

const editOpen = ref(false)
const saving = ref(false)
const editingUuid = ref<string | null>(null)
const form = reactive<NodeFormState>(emptyForm())

function resetForm(next: NodeFormState): void {
  Object.assign(form, next)
}

/** 打开新增弹窗；可传入由原子命令生成的预填草稿。 */
function openCreate(preset?: NodeTypePayload): void {
  editingUuid.value = null
  resetForm(preset ? formFromPayload(preset) : emptyForm())
  editOpen.value = true
}

function openEdit(item: NodeType): void {
  editingUuid.value = item.uuid
  resetForm(formFromNode(item))
  editOpen.value = true
}

function closeEdit(): void {
  if (saving.value) return
  editOpen.value = false
}

function buildPayload(): NodeTypePayload {
  return {
    name: form.name.trim(),
    display_name: form.display_name.trim(),
    category: form.category,
    description: form.description.trim(),
    request_type: form.request_type,
    default_inputs: parseJsonObjectText(form.default_inputs, '默认输入 default_inputs'),
    default_outputs: parseJsonObjectText(form.default_outputs, '默认输出 default_outputs'),
    default_config: parseJsonObjectText(form.default_config, '默认配置 default_config'),
    allowed_robots: parseStringListText(form.allowed_robots),
    resource_kind: form.resource_kind === '' ? null : form.resource_kind,
    resource_binding: form.resource_binding,
    endpoint_capability: form.endpoint_capability.trim() || null,
    allowed_resources: parseStringListText(form.allowed_resources),
    ros2_endpoint: form.ros2_endpoint.trim(),
    ros2_service_interface: form.ros2_service_interface.trim(),
    ros2_call_type: form.ros2_call_type,
    rest_method: form.rest_method,
    rest_url: form.rest_url.trim(),
    rest_headers: parseJsonObjectText(form.rest_headers, 'REST 请求头 rest_headers'),
    is_active: form.is_active,
    source_kind: form.source_kind,
  }
}

async function save(): Promise<void> {
  if (!form.name.trim()) {
    toast.error('节点名称 name 不能为空')
    return
  }
  let payload: NodeTypePayload
  try {
    payload = buildPayload()
  } catch (error) {
    toast.error(errorMessage(error))
    return
  }
  saving.value = true
  try {
    if (editingUuid.value) {
      await updateNodeType(editingUuid.value, payload)
      toast.success(`节点类型已更新：${payload.name}`)
    } else {
      if (form.uuid.trim()) payload.uuid = form.uuid.trim().toLowerCase()
      await createNodeType(payload)
      toast.success(`节点类型已创建：${payload.name}`)
    }
    editOpen.value = false
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    saving.value = false
  }
}

async function remove(item: NodeType): Promise<void> {
  const ok = await confirmAction({
    title: '删除节点类型',
    message: `确定删除节点「${item.display_name || item.name}」？删除后重新导入 YAML 前，外部管理器中该节点仍保留。`,
    confirmText: '删除',
    danger: true,
  })
  if (!ok) return
  try {
    await deleteNodeType(item.uuid)
    toast.success(`已删除 ${item.name}`)
    await load()
  } catch (error) {
    toast.error(errorMessage(error))
  }
}

// ---- 行右键菜单（编辑 / 删除） ----------------------------------------------

const { menu, open: openMenu, close: closeMenu, onSelect } = useRowContextMenu<NodeType>()

const menuItems = computed<ContextMenuItem[]>(() => [
  { key: 'edit', label: '编辑' },
  { key: 'delete', label: '删除', danger: true, dividerBefore: true },
])

const onMenuSelect = onSelect((key, row) => {
  if (key === 'edit') openEdit(row)
  else if (key === 'delete') void remove(row)
})

// ---- 分组设置 -------------------------------------------------------------

const groupOpen = ref(false)
const groupSaving = ref(false)
const groupForm = reactive<NodeTypeGroup>({
  name: '',
  description: '',
  is_pinned: false,
  is_default: false,
})

function openGroup(): void {
  if (group.value) Object.assign(groupForm, group.value)
  groupOpen.value = true
}

async function saveGroup(): Promise<void> {
  if (!groupForm.name.trim()) {
    toast.error('分组名称不能为空')
    return
  }
  groupSaving.value = true
  try {
    const saved = await putNodeTypeGroup({ ...groupForm, name: groupForm.name.trim() })
    group.value = saved
    toast.success('分组设置已保存')
    groupOpen.value = false
  } catch (error) {
    toast.error(errorMessage(error))
  } finally {
    groupSaving.value = false
  }
}

// ---- 表格摘要 -------------------------------------------------------------

function accessSummary(item: NodeType): string {
  if (item.request_type === 'ros2') {
    const parts = [item.ros2_call_type, item.ros2_endpoint].filter(Boolean)
    return parts.join(' · ') || 'ROS2（未配置端点）'
  }
  return `${item.rest_method} ${item.rest_url || '（未配置 URL）'}`
}

defineExpose({ openCreate })
</script>

<template>
  <div class="node-types-panel">
    <div class="filter-bar">
      <input
        v-model="keyword"
        class="field-input search-input"
        type="search"
        placeholder="搜索名称 / UUID / REST 路径 / 能力…"
        aria-label="过滤节点类型"
      />
      <button type="button" class="btn" @click="openGroup">分组设置</button>
      <button type="button" class="btn" :disabled="loading" @click="load">刷新</button>
      <button type="button" class="btn primary" @click="openCreate()">+ 新增节点类型</button>
    </div>

    <div v-if="loading" class="empty-state">节点类型加载中…</div>
    <div v-else-if="errorText" class="empty-state">
      <span class="field-error">加载失败：{{ errorText }}</span>
      <button type="button" class="btn sm" @click="load">重试</button>
    </div>
    <div v-else-if="filtered.length === 0" class="empty-state">
      {{ keyword ? '没有匹配的节点类型。' : '暂无节点类型，点击右上角「新增节点类型」或从原子命令生成草稿。' }}
    </div>
    <div v-else class="table-wrap">
      <table class="data-table">
        <thead>
          <tr>
            <th class="col-name">节点</th>
            <th>分类</th>
            <th>接入方式</th>
            <th>资源绑定</th>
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
                <span>{{ item.display_name || item.name }}</span>
                <span v-if="item.source_kind" class="tag info">{{ item.source_kind }}</span>
              </div>
              <div class="cell-sub cell-mono">{{ item.name }}</div>
              <div class="cell-sub cell-mono">{{ item.uuid }}</div>
            </td>
            <td>
              <span class="tag">{{ categoryLabel(item.category) }}</span>
            </td>
            <td>
              <span class="cell-mono">{{ accessSummary(item) }}</span>
            </td>
            <td>
              <div>{{ resourceKindLabel(item.resource_kind) }}</div>
              <div class="cell-sub">{{ item.resource_binding }}</div>
              <div v-if="item.endpoint_capability" class="cell-sub cell-mono">
                {{ item.endpoint_capability }}
              </div>
            </td>
            <td>
              <span class="tag" :class="item.is_active ? 'ok' : 'bad'">
                {{ item.is_active ? '启用' : '停用' }}
              </span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 新增 / 编辑节点类型 -->
    <div v-if="editOpen" class="modal-overlay" @click.self="closeEdit">
      <div class="modal-card wide xl" role="dialog" aria-modal="true" aria-label="节点类型编辑">
        <div class="modal-head">
          <div>
            <h3>{{ editingUuid ? '编辑节点类型' : '新增节点类型' }}</h3>
            <div class="modal-sub">
              字段与外部 ros2-arm-task-manager 导入 Zod Schema 对齐；UUID 稳定，重复导入按 UUID 更新。
            </div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="closeEdit">×</button>
        </div>

        <div class="modal-body">
          <div class="form-section-title">基本信息</div>
          <div class="form-grid">
            <label class="field-label">
              节点名称 name<span class="req">*</span>
              <input v-model="form.name" class="field-input code" placeholder="如 ISAACSIM_PICK" />
            </label>
            <label class="field-label">
              显示名称 display_name
              <input v-model="form.display_name" class="field-input" placeholder="如 抓取方块" />
            </label>
            <label class="field-label">
              分类 category
              <select v-model="form.category" class="field-select">
                <option v-for="opt in CATEGORY_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label">
              接入类型 request_type
              <select v-model="form.request_type" class="field-select">
                <option v-for="opt in REQUEST_TYPE_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label span-2">
              描述 description
              <textarea
                v-model="form.description"
                class="field-textarea"
                rows="2"
                placeholder="节点用途说明"
              />
            </label>
            <label class="field-label">
              UUID{{ editingUuid ? '（稳定标识，不可修改）' : '（留空自动生成规范 UUID）' }}
              <input
                v-model="form.uuid"
                class="field-input code"
                :disabled="Boolean(editingUuid)"
                placeholder="00000000-0000-0000-0000-000000000000"
              />
            </label>
            <label class="check-row">
              <input v-model="form.is_active" type="checkbox" />
              启用该节点类型（is_active）
            </label>
            <div v-if="form.source_kind" class="field-label span-2">
              来源原子命令 source_kind
              <input :value="form.source_kind" class="field-input code" disabled />
            </div>
          </div>

          <div class="form-section-title">接入配置</div>
          <div v-if="form.request_type === 'restful'" class="form-grid">
            <label class="field-label">
              HTTP 方法 rest_method
              <select v-model="form.rest_method" class="field-select">
                <option v-for="opt in REST_METHOD_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label">
              REST 地址 rest_url
              <input
                v-model="form.rest_url"
                class="field-input code"
                placeholder="/api/v1/orchestrator/execute"
              />
            </label>
            <label class="field-label span-2">
              请求头 rest_headers（JSON 对象）
              <textarea v-model="form.rest_headers" class="field-textarea code" rows="3" />
            </label>
          </div>
          <div v-else class="form-grid">
            <label class="field-label">
              ROS2 调用类型 ros2_call_type
              <select v-model="form.ros2_call_type" class="field-select">
                <option v-for="opt in ROS2_CALL_TYPE_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label">
              ROS2 端点 ros2_endpoint
              <input
                v-model="form.ros2_endpoint"
                class="field-input code"
                placeholder="/pick_and_place"
              />
            </label>
            <label class="field-label span-2">
              服务接口 ros2_service_interface
              <input
                v-model="form.ros2_service_interface"
                class="field-input code"
                placeholder="custom_interfaces/srv/Pick"
              />
            </label>
          </div>

          <div class="form-section-title">资源绑定</div>
          <div class="form-grid">
            <label class="field-label">
              资源类型 resource_kind
              <select v-model="form.resource_kind" class="field-select">
                <option value="">不绑定（null）</option>
                <option v-for="opt in RESOURCE_KIND_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label">
              绑定方式 resource_binding
              <select v-model="form.resource_binding" class="field-select">
                <option v-for="opt in BINDING_OPTIONS" :key="opt.value" :value="opt.value">
                  {{ opt.label }}
                </option>
              </select>
            </label>
            <label class="field-label span-2">
              能力端点 endpoint_capability
              <input
                v-model="form.endpoint_capability"
                class="field-input code"
                placeholder="如 arm.gripper；不绑定留空"
              />
            </label>
            <label class="field-label">
              允许的机器人 allowed_robots（每行一个）
              <textarea v-model="form.allowed_robots" class="field-textarea code" rows="3" />
            </label>
            <label class="field-label">
              允许的资源 allowed_resources（每行一个）
              <textarea v-model="form.allowed_resources" class="field-textarea code" rows="3" />
            </label>
          </div>

          <div class="form-section-title">默认数据（JSON）</div>
          <div class="form-grid">
            <label class="field-label span-2">
              默认输入 default_inputs
              <textarea v-model="form.default_inputs" class="field-textarea code" rows="6" />
            </label>
            <label class="field-label span-2">
              默认输出 default_outputs
              <textarea v-model="form.default_outputs" class="field-textarea code" rows="5" />
            </label>
            <label class="field-label span-2">
              默认配置 default_config
              <textarea v-model="form.default_config" class="field-textarea code" rows="4" />
            </label>
          </div>
        </div>

        <div class="modal-foot">
          <span class="foot-hint">保存入库后，需在「生成 / 导入 YAML」中重新生成文件。</span>
          <button type="button" class="btn" :disabled="saving" @click="closeEdit">取消</button>
          <button type="button" class="btn primary" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存节点类型' }}
          </button>
        </div>
      </div>
    </div>

    <!-- 分组设置 -->
    <div v-if="groupOpen" class="modal-overlay" @click.self="groupOpen = false">
      <div class="modal-card" role="dialog" aria-modal="true" aria-label="分组设置">
        <div class="modal-head">
          <div>
            <h3>节点分组设置</h3>
            <div class="modal-sub">对应 node-types YAML 顶层 group 字段。</div>
          </div>
          <button type="button" class="modal-close" aria-label="关闭" @click="groupOpen = false">
            ×
          </button>
        </div>
        <div class="modal-body">
          <label class="field-label">
            分组名称 name<span class="req">*</span>
            <input v-model="groupForm.name" class="field-input" placeholder="如 Isaac Sim 抓放" />
          </label>
          <label class="field-label">
            分组描述 description
            <textarea v-model="groupForm.description" class="field-textarea" rows="3" />
          </label>
          <label class="check-row">
            <input v-model="groupForm.is_pinned" type="checkbox" />
            置顶分组（is_pinned）
          </label>
          <label class="check-row">
            <input v-model="groupForm.is_default" type="checkbox" />
            设为默认分组（is_default）
          </label>
        </div>
        <div class="modal-actions">
          <button type="button" class="btn" :disabled="groupSaving" @click="groupOpen = false">
            取消
          </button>
          <button type="button" class="btn primary" :disabled="groupSaving" @click="saveGroup">
            {{ groupSaving ? '保存中…' : '保存分组' }}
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
.context-row {
  cursor: context-menu;
}
</style>
