import { request } from './http'
import type {
  CommandCancelResult,
  CommandJob,
  CompileResponse,
  FramesInfo,
  HealthResponse,
  InstructionModel,
  LaunchMode,
  LiveSessionInfo,
  LogEventPage,
  OperationStatus,
  PreviewSettings,
  ProcessLogModel,
  ResourceTypesResponse,
  SceneConfigPayload,
  SceneDetail,
  SceneSummary,
  SessionConfig,
  StatusInfo,
  SystemInfo,
  TaskListResponse,
  TaskRun,
  TaskRunRequestPayload,
  WatchResource,
} from './types'

export const getHealth = () => request<HealthResponse>('/health')

export const getSystemInfo = () => request<SystemInfo>('/system/info')

export const getSessionStatus = (sessionId: string) =>
  request<StatusInfo>('/status', { query: { session_id: sessionId } })

export const startRuntime = (sessionId: string, launchMode?: LaunchMode) =>
  request<OperationStatus>('/runtime/start', {
    method: 'POST',
    body: { session_id: sessionId, ...(launchMode ? { launch_mode: launchMode } : {}) },
  })

export const reloadRuntime = (sessionId: string, launchMode?: LaunchMode) =>
  request<OperationStatus>('/runtime/reload', {
    method: 'POST',
    body: { session_id: sessionId, ...(launchMode ? { launch_mode: launchMode } : {}) },
  })

export const stopRuntime = (sessionId: string) =>
  request<OperationStatus>('/runtime/stop', { method: 'POST', body: { session_id: sessionId } })

/** 当前通过 Kit 心跳续租的在线会话（心跳租约过期会自动剔除）。 */
export const listLiveSessions = () => request<LiveSessionInfo[]>('/live/sessions')

/**
 * 世界控制：重置场景。
 * 后端把 command=reset 转为 world.reset 作业下发 Kit；Kit 侧通过 timeline stop→play
 * 并复位脚本态，使场景回到未执行前的初始状态（不重启进程、不重载 USD）。
 */
export const controlWorldReset = (sessionId: string, scene = '') =>
  request<OperationStatus>('/isaacsim/control_world', {
    method: 'POST',
    body: { session_id: sessionId, command: 'reset', ...(scene ? { scene } : {}) },
  })

export const getFramesInfo = (sessionId: string) =>
  request<FramesInfo>('/frames', { query: { session_id: sessionId } })

export const getPreviewSettings = (sessionId: string) =>
  request<PreviewSettings>('/preview', { query: { session_id: sessionId } })

export const putPreviewFps = (sessionId: string, fps: number) =>
  request<PreviewSettings>('/preview', {
    method: 'PUT',
    body: { session_id: sessionId, fps },
  })

export const getProcessLogs = (sessionId: string, lines = 300) =>
  request<ProcessLogModel>('/logs', { query: { session_id: sessionId, lines } })

export const getLogEvents = (query: Record<string, string | number | undefined>) =>
  request<LogEventPage>('/log-events', { query })

export const listCommandJobs = (sessionId: string, limit = 30) =>
  request<CommandJob[]>(`/sessions/${encodeURIComponent(sessionId)}/commands/jobs`, {
    query: { limit },
  })

export const cancelCommandJob = (jobId: string) =>
  request<CommandCancelResult>(`/commands/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
  })

export const listTasks = () => request<TaskListResponse>('/tasks')

export const runTask = (taskId: string, payload: TaskRunRequestPayload) =>
  request<TaskRun>(`/tasks/${encodeURIComponent(taskId)}/run`, {
    method: 'POST',
    body: payload,
  })

export const getTaskRun = (runId: string) =>
  request<TaskRun>(`/task-runs/${encodeURIComponent(runId)}`)

export const cancelTaskRun = (runId: string) =>
  request<TaskRun>(`/task-runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' })

// ---------------------------------------------------------------------------
// 场景 / watch 资源 / 原子操作 / 操作指令
// ---------------------------------------------------------------------------

export const listScenes = () => request<SceneSummary[]>('/scenes')

/** 上传本地 USD 场景文件到服务端 scenes 目录；同名冲突时 overwrite=true 覆盖。 */
export const uploadSceneUsd = (file: File, overwrite = false) =>
  request<SceneSummary>('/scenes/usd-upload', {
    method: 'POST',
    binaryBody: file,
    headers: { 'Content-Type': 'application/octet-stream' },
    query: { filename: file.name, overwrite },
  })

export const getScene = (sceneId: string) =>
  request<SceneDetail>(`/scenes/${encodeURIComponent(sceneId)}`)

export const saveScene = (sceneId: string, payload: SceneConfigPayload) =>
  request<SceneConfigPayload>(`/scenes/${encodeURIComponent(sceneId)}`, {
    method: 'PUT',
    body: payload,
  })

export const deleteScene = (sceneId: string) =>
  request<void>(`/scenes/${encodeURIComponent(sceneId)}`, { method: 'DELETE' })

export const exportSceneYaml = (sceneId: string) =>
  request<string>(`/scenes/${encodeURIComponent(sceneId)}/export`, { raw: true })

export const importSceneYaml = (sceneId: string, yaml: string) =>
  request<SceneConfigPayload>(`/scenes/${encodeURIComponent(sceneId)}/import`, {
    method: 'PUT',
    textBody: yaml,
  })

export const syncSceneSession = (sceneId: string) =>
  request<SessionConfig>(`/scenes/${encodeURIComponent(sceneId)}/session`, { method: 'POST' })

export const saveSceneResources = (
  sceneId: string,
  payload: {
    name?: string
    description?: string
    session_id?: string
    resources: WatchResource[]
  },
) =>
  request<SceneConfigPayload>(`/scenes/${encodeURIComponent(sceneId)}/resources`, {
    method: 'PUT',
    body: payload,
  })

export const saveSceneInstructions = (sceneId: string, instructions: InstructionModel[]) =>
  request<SceneConfigPayload>(`/scenes/${encodeURIComponent(sceneId)}/instructions`, {
    method: 'PUT',
    body: { instructions },
  })

export const getResourceTypes = () => request<ResourceTypesResponse>('/resource-types')

export const compileSceneInstruction = (
  sceneId: string,
  instructionId: string,
  instruction?: InstructionModel,
) =>
  request<CompileResponse>(
    `/scenes/${encodeURIComponent(sceneId)}/instructions/${encodeURIComponent(instructionId)}/compile`,
    { method: 'POST', body: instruction ? { instruction } : {} },
  )

export const runSceneInstruction = (
  sceneId: string,
  instructionId: string,
  payload: TaskRunRequestPayload = {},
) =>
  request<TaskRun>(
    `/scenes/${encodeURIComponent(sceneId)}/instructions/${encodeURIComponent(instructionId)}/run`,
    { method: 'POST', body: payload },
  )
