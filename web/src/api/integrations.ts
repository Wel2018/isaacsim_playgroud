import type { ResourceOpItem } from './types'
import { request } from './http'

// ---------------------------------------------------------------------------
// 类型定义（与后端 domain/integrations/models.py 对齐）
// ---------------------------------------------------------------------------

export interface CommandFieldDoc {
  type: string
  label?: string
  description?: string
  unit?: string
  minimum?: number
  maximum?: number
  enum?: string[]
  default?: unknown
  [key: string]: unknown
}

export interface AtomicCommand {
  kind: string
  display_name: string
  /** YAML 权威目录中的中文短名（只读，不受网页编辑影响）。 */
  label?: string
  category: string
  description: string
  capabilities: string[]
  read_only: boolean
  animated: boolean
  control: boolean
  interrupt: boolean
  default_timeout_s: number
  required: string[]
  fields: Record<string, unknown>
  param_fields: Record<string, unknown>
  /** YAML + DB 合并后的字段中文文档（顶层字段）。 */
  field_docs?: Record<string, CommandFieldDoc>
  /** YAML + DB 合并后的参数字段中文文档。 */
  param_docs?: Record<string, CommandFieldDoc>
  is_active: boolean
  is_builtin: boolean
  sort_order: number
  updated_at: number
}

export interface AtomicCommandListResponse extends ListResponse<AtomicCommand> {
  flags_meta?: Record<string, { label: string; tag_type?: string; description: string }>
  category_meta?: Record<string, { label: string; description?: string }>
  /** L1 业务原子命令（资源类型 op 语义层），后端增量下发；旧后端可能缺省。 */
  resource_ops?: ResourceOpItem[]
}

export type NodeCategory =
  | 'general'
  | 'perception'
  | 'manipulation'
  | 'navigation'
  | 'motion'
  | 'control'
  | 'legacy'

export type NodeRequestType = 'ros2' | 'restful'
export type ResourceBinding = 'fixed' | 'required' | 'optional'
export type RestMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE'
export type Ros2CallType = 'service' | 'action' | 'topic' | 'topic_pub'
export type ResourceKind =
  | 'robot_arm'
  | 'agv'
  | 'eu_motor'
  | 'end_effector'
  | 'camera'
  | 'sensor'

export interface NodeType {
  uuid: string
  name: string
  display_name: string
  category: NodeCategory
  description: string
  request_type: NodeRequestType
  default_inputs: Record<string, unknown>
  default_outputs: Record<string, unknown>
  default_config: Record<string, unknown>
  allowed_robots: string[]
  resource_kind: ResourceKind | null
  resource_binding: ResourceBinding
  endpoint_capability: string | null
  allowed_resources: string[]
  ros2_endpoint: string
  ros2_service_interface: string
  ros2_call_type: Ros2CallType
  rest_method: RestMethod
  rest_url: string
  rest_headers: Record<string, unknown>
  is_active: boolean
  source_kind: string | null
  sort_order: number
  updated_at: number
}

/** 新建/编辑节点的表单载荷；uuid 仅新建时可带（空则后端生成）。 */
export interface NodeTypePayload {
  uuid?: string
  name: string
  display_name?: string
  category: NodeCategory
  description?: string
  request_type?: NodeRequestType
  default_inputs?: Record<string, unknown>
  default_outputs?: Record<string, unknown>
  default_config?: Record<string, unknown>
  allowed_robots?: string[]
  resource_kind?: ResourceKind | null
  resource_binding?: ResourceBinding
  endpoint_capability?: string | null
  allowed_resources?: string[]
  ros2_endpoint?: string
  ros2_service_interface?: string
  ros2_call_type?: Ros2CallType
  rest_method?: RestMethod
  rest_url?: string
  rest_headers?: Record<string, unknown>
  is_active?: boolean
  source_kind?: string | null
}

export interface NodeTypeGroup {
  name: string
  description: string
  is_pinned: boolean
  is_default: boolean
}

export interface RobotResource {
  uuid: string
  code: string
  display_name: string
  model: string
  description: string
  is_enabled: boolean
  endpoints: Record<string, string>
  sort_order: number
  updated_at: number
}

export interface RobotResourcePayload {
  uuid?: string
  code: string
  display_name: string
  model: string
  description?: string
  is_enabled?: boolean
  endpoints?: Record<string, string>
}

export interface RobotDefinition {
  name: string
  description: string
  definition_uuid: string | null
  servers: Record<string, unknown>
  models: Record<string, unknown>
}

/** 生成预览 / 导出的四类目标；节点类型由原子命令 1:1 投影。 */
export type PreviewTarget =
  | 'node_types'
  | 'robot_resources'
  | 'atomic_commands'
  | 'resource_types'

export interface GeneratedDocument {
  target: PreviewTarget
  filename: string
  count: number
  yaml: string
  path: string | null
  backup_path: string | null
}

export interface GenerateResponse {
  documents: GeneratedDocument[]
}

/** GET /integrations/preview/{target}：表格行 + YAML 双视图数据。 */
export interface PreviewDocument {
  target: PreviewTarget
  filename: string
  /** 表格行数（resource_types 展平为 op 行，可能大于 yaml_count）。 */
  count: number
  /** YAML 文档内的条目数。 */
  yaml_count: number
  /** 表格行（各 target 形状不同，使用处按 target 收窄）。 */
  items: unknown[]
  yaml: string
  /** robot_resources 目标附带的 servers/models 文档定义。 */
  definition?: RobotDefinition
  /** node_types 目标附带的节点分组元数据。 */
  group?: NodeTypeGroup
}

export interface ExportConfigsResult {
  documents: Array<{
    target: PreviewTarget | 'scene_seed'
    filename: string
    path: string | null
    count: number
  }>
}

/** node_types 预览表格行：原子命令 1:1 投影（NodeType 已含 source_kind 溯源字段）。 */
export type NodePreviewRow = NodeType

/** atomic_commands 预览表格行（后端 enriched 命令行）。 */
export type AtomicPreviewRow = AtomicCommand

/** resource_types 预览表格行：按资源类型 op 展平。 */
export interface ResourceOpPreviewRow {
  resource_type: string
  resource_type_label: string
  op: string
  label: string
  description: string
  target_kind: string
  params_count: number
}

export interface ListResponse<T> {
  items: T[]
  total: number
}

// ---------------------------------------------------------------------------
// 原子命令
// ---------------------------------------------------------------------------

export const listAtomicCommands = (category?: string) =>
  request<AtomicCommandListResponse>('/atomic-commands', {
    query: category ? { category } : undefined,
  })

export interface CommandUpdatePayload
  extends Partial<Pick<AtomicCommand, 'display_name' | 'label' | 'category' | 'description' | 'default_timeout_s' | 'required' | 'fields' | 'param_fields' | 'is_active'>> {
  /** 保存后把字段默认值回填到引用步骤缺失的参数。 */
  backfill_step_defaults?: boolean
}

export const updateAtomicCommand = (kind: string, patch: CommandUpdatePayload) =>
  request<AtomicCommand & { backfill?: BackfillResult }>(
    `/atomic-commands/${encodeURIComponent(kind)}`,
    { method: 'PATCH', body: patch },
  )

/** 新增底层原子命令（L2）载荷；kind 创建后不可修改。 */
export interface CommandCreatePayload {
  kind: string
  display_name?: string
  category?: string
  description?: string
  default_timeout_s?: number
  required?: string[]
  fields?: Record<string, unknown>
  param_fields?: Record<string, unknown>
  is_active?: boolean
}

export const createAtomicCommand = (payload: CommandCreatePayload) =>
  request<AtomicCommand>('/atomic-commands', { method: 'POST', body: payload })

/** 一个已保存指令步骤对某命令/操作的引用描述（后端 references.py 下发）。 */
export interface StepReference {
  scene_id: string
  scene_name: string
  instruction_id: string
  instruction_name: string
  step_id: string
  step_name: string
  resource: string
  op: string
  /** direct=步骤直选 L2 kind；l1=经 L1 业务原子命令间接引用。 */
  via: 'direct' | 'l1' | string
  resolved_kind?: string
}

export interface CommandL1OpReference {
  resource_type: string
  op: string
  label: string
}

export interface CommandReferences {
  kind: string
  l1_ops: CommandL1OpReference[]
  l1_op_count: number
  steps: StepReference[]
  step_count: number
}

export interface OpReferences {
  resource_type: string
  op: string
  steps: StepReference[]
  step_count: number
}

export interface BackfillResult {
  steps: number
  fields: string[]
}

export interface DeleteCommandResult {
  deleted: string
  deleted_steps?: number
  deleted_ops?: string[]
  cleaned_scenes?: string[]
}

export interface DeleteOpResult {
  deleted: string
  cleaned_scenes: string[]
  deleted_steps?: number
}

export const getAtomicCommandReferences = (kind: string) =>
  request<CommandReferences>(`/atomic-commands/${encodeURIComponent(kind)}/references`)

export const deleteAtomicCommand = (
  kind: string,
  options: { cascadeSteps?: boolean; cascadeOps?: boolean } = {},
) =>
  request<DeleteCommandResult>(`/atomic-commands/${encodeURIComponent(kind)}`, {
    method: 'DELETE',
    query: {
      cascade_steps: options.cascadeSteps ?? false,
      cascade_ops: options.cascadeOps ?? false,
    },
  })

/** L1 业务原子命令（资源类型 op）编辑载荷；id 与所属资源类型为稳定身份，不可改。 */
export interface ResourceOpPayload {
  label?: string
  description?: string
  params?: Array<Record<string, unknown>>
  command?: Record<string, unknown>
  /** 保存后把参数默认值回填到使用该操作的已保存步骤。 */
  backfill_step_defaults?: boolean
}

export const updateResourceOp = (typeId: string, opId: string, patch: ResourceOpPayload) =>
  request<ResourceOpItem & { backfill?: BackfillResult }>(
    `/resource-types/${encodeURIComponent(typeId)}/ops/${encodeURIComponent(opId)}`,
    { method: 'PATCH', body: patch },
  )

/** 新增业务原子命令（L1 op）载荷；id 在所属资源类型内创建后不可修改。 */
export interface ResourceOpCreatePayload {
  id: string
  label?: string
  description?: string
  params?: Array<Record<string, unknown>>
  command?: Record<string, unknown>
}

export const createResourceOp = (typeId: string, payload: ResourceOpCreatePayload) =>
  request<ResourceOpItem>(
    `/resource-types/${encodeURIComponent(typeId)}/ops`,
    { method: 'POST', body: payload },
  )

export const getResourceOpReferences = (typeId: string, opId: string) =>
  request<OpReferences>(
    `/resource-types/${encodeURIComponent(typeId)}/ops/${encodeURIComponent(opId)}/references`,
  )

export const deleteResourceOp = (
  typeId: string,
  opId: string,
  options: { cascadeSteps?: boolean } = {},
) =>
  request<DeleteOpResult>(
    `/resource-types/${encodeURIComponent(typeId)}/ops/${encodeURIComponent(opId)}`,
    {
      method: 'DELETE',
      query: { cascade_steps: options.cascadeSteps ?? false },
    },
  )

export const syncBuiltinCommands = () =>
  request<{ inserted: number; total: number }>('/atomic-commands/sync-builtin', { method: 'POST' })

export const getCommandNodeTemplate = (kind: string) =>
  request<NodeTypePayload>(`/atomic-commands/${encodeURIComponent(kind)}/node-template`)

// ---------------------------------------------------------------------------
// 节点类型
// ---------------------------------------------------------------------------

export const listNodeTypes = () => request<ListResponse<NodeType>>('/node-types')

export const createNodeType = (payload: NodeTypePayload) =>
  request<NodeType>('/node-types', { method: 'POST', body: payload })

export const updateNodeType = (uuid: string, payload: Partial<NodeTypePayload>) =>
  request<NodeType>(`/node-types/${encodeURIComponent(uuid)}`, { method: 'PUT', body: payload })

export const deleteNodeType = (uuid: string) =>
  request<void>(`/node-types/${encodeURIComponent(uuid)}`, { method: 'DELETE' })

export const getNodeTypeGroup = () => request<NodeTypeGroup>('/node-types/group')

export const putNodeTypeGroup = (group: NodeTypeGroup) =>
  request<NodeTypeGroup>('/node-types/group', { method: 'PUT', body: group })

// ---------------------------------------------------------------------------
// 机器人资源
// ---------------------------------------------------------------------------

export const listRobotResources = () =>
  request<ListResponse<RobotResource>>('/robot-resources')

export const createRobotResource = (payload: RobotResourcePayload) =>
  request<RobotResource>('/robot-resources', { method: 'POST', body: payload })

export const updateRobotResource = (uuid: string, payload: Partial<RobotResourcePayload>) =>
  request<RobotResource>(`/robot-resources/${encodeURIComponent(uuid)}`, {
    method: 'PUT',
    body: payload,
  })

export const deleteRobotResource = (uuid: string) =>
  request<void>(`/robot-resources/${encodeURIComponent(uuid)}`, { method: 'DELETE' })

// ---- 场景 -> 机器人资源联动 ------------------------------------------------

export interface SceneOption {
  id: string
  name: string
  configured: boolean
  resources_count: number
  session_id?: string
}

export interface RobotResourceSyncItem {
  status: 'create' | 'matched' | 'extra'
  code: string
  display_name: string
  prim_path: string
  uuid: string | null
  is_enabled: boolean | null
  current_display_name?: string
  model?: string
}

export interface RobotResourceSyncPreview {
  scene_id: string
  scene_name: string
  default_model: string
  items: RobotResourceSyncItem[]
  create_count: number
  matched_count: number
  extra_count: number
  applied?: {
    created: number
    updated: number
    disabled: number
    deleted: number
    on_extra: 'disable' | 'delete' | 'keep'
  }
}

export const listSceneOptions = () =>
  request<{ items: SceneOption[] }>('/robot-resources/scene-options')

export const previewRobotResourceSync = (sceneId?: string) =>
  request<RobotResourceSyncPreview>('/robot-resources/sync-preview', {
    query: sceneId ? { scene_id: sceneId } : undefined,
  })

export const syncRobotResourcesFromScene = (payload: {
  scene_id?: string
  on_extra: 'disable' | 'delete' | 'keep'
  update_matched?: boolean
  model?: string
}) =>
  request<RobotResourceSyncPreview>('/robot-resources/sync-from-scene', {
    method: 'POST',
    body: payload,
  })

export const getRobotDefinition = () => request<RobotDefinition>('/robot-resource-definition')

export const putRobotDefinition = (definition: RobotDefinition) =>
  request<RobotDefinition>('/robot-resource-definition', {
    method: 'PUT',
    body: definition,
  })

// ---------------------------------------------------------------------------
// YAML 生成
// ---------------------------------------------------------------------------

export const ALL_PREVIEW_TARGETS: PreviewTarget[] = [
  'node_types',
  'robot_resources',
  'atomic_commands',
  'resource_types',
]

export const generateYaml = (targets?: PreviewTarget[], write = true) =>
  request<GenerateResponse>('/integrations/generate', {
    method: 'POST',
    body: { targets: targets ?? ALL_PREVIEW_TARGETS, write },
  })

/** 生成预览弹窗数据（表格行 + YAML 双视图，不写盘）。 */
export const previewDocument = (target: PreviewTarget) =>
  request<PreviewDocument>(`/integrations/preview/${target}`)

/** 手动全量导出：四类 DB 文档 + 场景种子镜像写入 configs。 */
export const exportConfigs = () =>
  request<ExportConfigsResult>('/integrations/export-configs', { method: 'POST' })

export const nodeTypesYamlDownloadUrl = '/api/v1/integrations/node-types.yaml'
export const robotResourcesYamlDownloadUrl = '/api/v1/integrations/robot-resources.yaml'
export const atomicCommandsYamlDownloadUrl = '/api/v1/integrations/atomic-commands.yaml'
export const resourceTypesYamlDownloadUrl = '/api/v1/integrations/resource-types.yaml'
