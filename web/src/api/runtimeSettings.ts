import { request } from './http'

export type SettingType = 'text' | 'path' | 'path_list' | 'number' | 'boolean'
export type SettingSource = 'default' | 'env' | 'saved' | 'runtime'
export type PathCheckKind = 'path' | 'dir' | 'file' | 'isaac_root'

export interface RuntimePlatform {
  system: 'windows' | 'linux' | 'darwin' | string
  label: string
  is_windows: boolean
  is_linux: boolean
  path_sep: string
  default_isaac_root: string
}

export interface SettingGroup {
  key: string
  title: string
  description: string
}

export interface RuntimeSetting {
  key: string
  env: string
  group: string
  label: string
  help: string
  type: SettingType
  value: string | number | boolean | string[]
  default: string | number | boolean | string[]
  required: boolean
  restart_required: boolean
  check: PathCheckKind | null
  source: SettingSource
  saved: boolean
  min?: number | null
  max?: number | null
  step?: number | null
  integer?: boolean
}

export interface RuntimeSettingsResponse {
  platform: RuntimePlatform
  groups: SettingGroup[]
  settings: RuntimeSetting[]
  /** 服务端项目根目录，仅用于设置页路径脱敏，不应在界面直接展示。 */
  project_root: string
}

export interface PathMarker {
  name: string
  exists: boolean
}

export interface PathCheckResult {
  value: string
  expanded: string
  kind: PathCheckKind
  exists: boolean
  is_dir: boolean
  is_file: boolean
  markers: PathMarker[]
  message: string
}

export function getRuntimeSettings(): Promise<RuntimeSettingsResponse> {
  return request<RuntimeSettingsResponse>('/runtime-settings')
}

export function updateRuntimeSettings(
  values: Record<string, unknown>,
): Promise<RuntimeSettingsResponse> {
  return request<RuntimeSettingsResponse>('/runtime-settings', {
    method: 'PUT',
    body: { values },
  })
}

export function resetRuntimeSettings(keys?: string[]): Promise<RuntimeSettingsResponse> {
  return request<RuntimeSettingsResponse>('/runtime-settings/reset', {
    method: 'POST',
    body: { keys: keys ?? null },
  })
}

export function checkRuntimePath(
  value: string,
  kind: PathCheckKind = 'path',
): Promise<PathCheckResult> {
  return request<PathCheckResult>('/runtime-settings/check-path', {
    method: 'POST',
    body: { value, kind },
  })
}
