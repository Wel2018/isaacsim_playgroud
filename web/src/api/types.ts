export interface HealthResponse {
  status: string
  schema: string
  service?: string
}

export interface SystemInfo {
  service_name: string
  service_version: string
  python_version: string
  platform: string
  isaacsim_version: string | null
  isaacsim_root: string
}

export interface SnapshotResponse {
  status: string
  schema?: string
  [key: string]: unknown
}

export interface SessionListItem {
  id: string
  name: string
  launch_mode: string
  robots: number
  objects: number
  cameras: number
  commands: number
  live: boolean
}

export interface SessionCommandModel {
  id: string
  kind: string
  target?: string
  position?: number[]
  orientation?: number[]
  height?: number
  duration?: number
  value?: number
  description?: string
  params?: Record<string, unknown>
  timeout_s?: number | null
}

export interface SessionConfig {
  schema?: string
  format?: string
  id: string
  name?: string
  engine?: string
  launch_mode?: string
  scene?: Record<string, unknown>
  robots?: Array<Record<string, unknown>>
  objects?: Array<Record<string, unknown>>
  cameras?: Array<Record<string, unknown>>
  commands?: SessionCommandModel[]
  endpoints?: Record<string, string>
  [key: string]: unknown
}

export interface LiveSessionInfo {
  session_id: string
  pid?: number | null
  host?: string
  mode?: string
  started_at?: number
  last_seen?: number
  age_seconds?: number
  live?: boolean
  managed?: boolean
  cameras?: string[]
  session_name?: string
  phase?: string
}

export interface StatusInfo {
  session_id: string
  playgroud_online: boolean
  running: boolean
  phase: string
  pid?: number | null
  launch_mode?: string
  message?: string
  live?: boolean
  managed?: boolean
}

export type LaunchMode = 'gui' | 'headless'

export interface RuntimeStartRequest {
  session_id: string
  generated_dir?: string
  launch_mode?: LaunchMode | null
}

export interface OperationStatus {
  session_id: string
  running: boolean
  pid?: number | null
  phase: string
  message?: string
  job_id?: string
}

export interface LiveSessionInfo {
  session_id: string
  pid?: number | null
  host?: string
  mode?: string
  started_at?: number
  last_seen?: number
  age_seconds?: number
  live?: boolean
  managed?: boolean
  cameras?: string[]
  session_name?: string
  phase?: string
}

export interface AssetInfo {
  id: string
  kind: string
  usd?: string
  prim_path?: string
  position?: number[]
  orientation?: number[]
  capabilities?: string[]
  metadata_json?: string
  loaded?: boolean | null
  prim_type?: string
  runtime_message?: string
  reported_at?: number | null
}

export interface BrowseTreeNode {
  name: string
  path: string
  is_dir: boolean
  usd_count: number
  children: BrowseTreeNode[]
  truncated?: boolean
}

export interface BrowseTreeResponse {
  roots: string[]
  nodes: BrowseTreeNode[]
  max_depth: number
  truncated?: boolean
}

export interface UsdPrimNode {
  path: string
  name?: string
  type?: string
  children: UsdPrimNode[]
}

export interface UsdTreeResponse {
  path: string
  root: UsdPrimNode
  prim_count: number
  truncated: boolean
}

export interface WebrtcInfo {
  enabled: boolean
  port: number
  public_host?: string
  mode?: string
  paths: Record<string, string>
  error?: string
}

export interface PreviewSettings {
  session_id: string
  fps: number
  min_fps: number
  max_fps: number
  default_fps: number
}

export interface FramesInfo {
  session_id: string
  cameras: string[]
  webrtc: WebrtcInfo
  preview: PreviewSettings
}

export interface ProcessLogModel {
  session_id: string
  path: string
  lines: string[]
  truncated?: boolean
  message?: string
}

export interface CommandFieldDef {
  type: string
  /** 中文字段名（YAML 权威目录下发）。 */
  label?: string
  description?: string
  /** 计量单位（仅展示）：m / s / rad / rad/s / px / FPS。 */
  unit?: string
  minimum?: number
  maximum?: number
  enum?: string[]
  default?: unknown
}

/** 调度标志（animated/read_only/control/interrupt）的中文展示元数据。 */
export interface CommandFlagMeta {
  label: string
  tag_type?: 'info' | 'warn' | 'bad' | string
  description: string
}

export interface CommandCatalogItem {
  kind: string
  /** 中文短名（YAML label；DB 覆盖后另见 display_name）。 */
  label?: string
  /** 集成中心 DB 中可编辑的展示名（/commands/catalog 叠加后存在）。 */
  display_name?: string
  category: string
  description: string
  capabilities: string[]
  read_only: boolean
  animated: boolean
  control: boolean
  interrupt: boolean
  default_timeout_s: number
  required: string[]
  fields: Record<string, CommandFieldDef>
  params: Record<string, CommandFieldDef>
  is_active?: boolean
}

export interface CommandCatalogPayload {
  schema: string
  source?: string
  kinds: string[]
  commands: CommandCatalogItem[]
  flags_meta?: Record<string, CommandFlagMeta>
  category_meta?: Record<string, { label: string; description?: string }>
  field_docs?: Record<string, CommandFieldDef>
}

export interface CommandJob {
  job_id: string
  session_id: string
  command_id: string
  kind: string
  target: string
  status: string
  queue_position?: number | null
  command: Record<string, unknown>
  source?: Record<string, unknown>
  delivery?: string
  submitted_at: number
  dispatched_at?: number | null
  started_at?: number | null
  finished_at?: number | null
  timeout_s: number
  progress: number
  message: string
  result?: Record<string, unknown> | null
  error?: Record<string, unknown> | null
  attempts?: number
}

export interface CommandJobList {
  session_id: string
  items: CommandJob[]
  active_job_id?: string | null
}

export interface CommandCancelResult {
  job_id: string
  status: string
  message: string
}

export interface LibraryEntry {
  id: string
  valid: boolean
  errors: Array<{ code?: string; message?: string }>
  kind?: string
  command?: Record<string, unknown>
}

export interface CommandLibraryView {
  session_id: string
  commands: LibraryEntry[]
}

export interface InputSpec {
  type?: string
  default?: unknown
  min?: number | null
  max?: number | null
  enum?: unknown[] | null
  description?: string
  required?: boolean
}

export interface TaskSummary {
  id: string
  name: string
  description: string
  tags: string[]
  version: number | string
  session: string
  inputs: Record<string, InputSpec>
  file: string
  valid: boolean
  errors: Array<Record<string, unknown>>
  warnings: Array<Record<string, unknown>>
}

export interface TaskListResponse {
  directory: string
  tasks: TaskSummary[]
}

export interface PlanNode {
  id: string
  name?: string
  type?: string
  kind?: string
  target?: string
  ref?: string
  source?: string
  with?: Record<string, unknown>
  when?: string | boolean | null
  timeout_s?: number | null
  on_failure?: string | Record<string, unknown>
  retry?: Record<string, unknown>
  delay_s?: number
  children?: PlanNode[]
  [key: string]: unknown
}

export interface ValidationIssue {
  path?: string
  code?: string
  message?: string
}

export interface TaskDetail {
  task: TaskSummary
  yaml: string
  definition: Record<string, unknown> | null
  plan: PlanNode[]
  errors: ValidationIssue[]
  warnings: ValidationIssue[]
  inputs: Record<string, unknown>
}

export interface TaskValidateResponse {
  valid: boolean
  errors: ValidationIssue[]
  warnings: ValidationIssue[]
  inputs: Record<string, unknown>
  plan: PlanNode[]
}

export interface TaskStepState {
  id: string
  name?: string
  type?: string
  kind?: string
  ref?: string
  status: string
  command_job_id?: string | null
  started_at?: number | null
  finished_at?: number | null
  attempts?: number
  result?: Record<string, unknown> | null
  error?: Record<string, unknown> | null
  children?: string[]
}

export interface TaskRun {
  run_id: string
  task_id: string
  task_name: string
  session_id: string
  inputs: Record<string, unknown>
  status: string
  created_at: number
  started_at?: number | null
  finished_at?: number | null
  current_step_id?: string | null
  progress: number
  steps: TaskStepState[]
  verify_results: Array<Record<string, unknown>>
  artifacts: Array<Record<string, unknown>>
  outputs: Record<string, unknown>
  error?: Record<string, unknown> | null
  source?: Record<string, unknown>
  plan?: PlanNode[] | null
}

export interface LogEvent {
  ts: string
  epoch_ms: number
  level: string
  source: string
  session_id?: string | null
  job_id?: string | null
  task_run_id?: string | null
  step_id?: string | null
  logger?: string
  event?: string
  message?: string
  data?: Record<string, unknown>
  repeat_count?: number
}

export interface LogEventPage {
  items: LogEvent[]
  total: number
  next_cursor?: string | null
}

export interface TaskRunRequestPayload {
  session_id?: string | null
  inputs?: Record<string, unknown>
  dry_run?: boolean
  wait?: boolean
  timeout?: number | null
}

export interface TaskRetryPayload {
  from_step?: string | null
  wait?: boolean
  timeout?: number | null
}

export interface CommandSubmitPayload {
  command_id?: string | null
  command?: Record<string, unknown> | null
  overrides?: Record<string, unknown>
  timeout_s?: number | null
  idempotency_key?: string | null
  source?: Record<string, unknown>
  wait_ms?: number
}

export interface ParamSpec {
  id: string
  label?: string
  description?: string
  type: 'number' | 'string' | 'bool' | 'enum' | 'resource'
  unit?: string
  default?: unknown
  min?: number | null
  max?: number | null
  enum?: unknown[]
  resource_type?: string | null
  required?: boolean
}

export interface AtomicOpSpec {
  id: string
  label?: string
  description?: string
  params: ParamSpec[]
  command: Record<string, unknown>
}

export interface ResourceTypeSpec {
  id: string
  label?: string
  description?: string
  match?: { prim_name_patterns?: string[]; prim_types?: string[] }
  ops: AtomicOpSpec[]
}

export interface ResourceTypesResponse {
  schema: string
  description?: string
  warning?: string | null
  types: ResourceTypeSpec[]
}

/** 业务原子命令（L1 resource op）的参数描述，随 /atomic-commands 的 resource_ops 下发。 */
export interface ResourceOpParam {
  id: string
  label?: string
  type: string
  required?: boolean
  default?: unknown
  min?: number
  max?: number
  unit?: string
  enum?: string[]
  description?: string
}

/** L1 业务原子命令：资源类型语义层操作，编译时映射到 target_kind 对应的 L2 原子命令。 */
export interface ResourceOpItem {
  layer: 'L1'
  resource_type: string
  resource_type_label: string
  op: string
  label: string
  description?: string
  params: ResourceOpParam[]
  command: Record<string, unknown>
  target_kind: string
}

export interface WatchResource {
  id: string
  prim_path: string
  type: string
  label?: string
  ops: string[]
  position_hint?: number[] | null
}

export interface InstructionStep {
  id: string
  name?: string
  resource: string
  op: string
  params: Record<string, unknown>
  duration?: number | null
  timeout_s?: number | null
  retry?: { max_attempts?: number; backoff_s?: number } | null
}

export interface InstructionModel {
  id: string
  name?: string
  description?: string
  steps: InstructionStep[]
}

export interface SceneConfigPayload {
  schema?: string
  id?: string
  name?: string
  description?: string
  usd?: string
  session_id?: string
  resources: WatchResource[]
  instructions: InstructionModel[]
}

export interface SceneSummary {
  id: string
  name: string
  description: string
  usd: string
  configured: boolean
  resources_count: number
  instructions_count: number
  session_id: string
  size: number
  updated_at: number
}

export interface Candidate {
  prim_path: string
  name: string
  type: string
  suggested_type: string
  confidence: number
  suggested_id: string
  watched: boolean
  resource_id: string
}

export interface SceneDetail extends SceneConfigPayload {
  id: string
  usd: string
  usd_path: string
  configured: boolean
  tree: UsdPrimNode | null
  tree_error: string | null
  prim_count: number
  truncated: boolean
  candidates: Candidate[]
  resource_types: ResourceTypesResponse
}

export interface CompileResponse {
  valid: boolean
  errors: ValidationIssue[]
  warnings: ValidationIssue[]
  task_id: string
  yaml: string
  commands: Array<Record<string, unknown>>
  plan: PlanNode[]
  inputs: Record<string, unknown>
  session_id: string
}

export interface WsEnvelope {
  type?: string
  topic?: string
  session_id?: string
  request_id?: string
  status?: string
  message?: string
  job_id?: string
  command_id?: string
  command?: string
  data?: Record<string, unknown>
  payload?: Record<string, unknown>
  [key: string]: unknown
}

export interface WsAck {
  type?: string
  request_id?: string
  status?: string
  message?: string
  job_id?: string
  command_id?: string
  command?: string
}
