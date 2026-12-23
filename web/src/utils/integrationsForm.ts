import type {
  NodeCategory,
  NodeRequestType,
  ResourceBinding,
  ResourceKind,
  RestMethod,
  Ros2CallType,
} from '@/api/integrations'

export interface EnumOption<T extends string> {
  value: T
  label: string
}

export const CATEGORY_OPTIONS: Array<EnumOption<NodeCategory>> = [
  { value: 'general', label: '通用 general' },
  { value: 'perception', label: '感知 perception' },
  { value: 'manipulation', label: '操作 manipulation' },
  { value: 'navigation', label: '导航 navigation' },
  { value: 'motion', label: '运动 motion' },
  { value: 'control', label: '控制 control' },
  { value: 'legacy', label: '兼容 legacy' },
]

export const REQUEST_TYPE_OPTIONS: Array<EnumOption<NodeRequestType>> = [
  { value: 'restful', label: 'RESTful HTTP' },
  { value: 'ros2', label: 'ROS2 服务/话题' },
]

export const BINDING_OPTIONS: Array<EnumOption<ResourceBinding>> = [
  { value: 'fixed', label: '固定 fixed' },
  { value: 'required', label: '必绑 required' },
  { value: 'optional', label: '可选 optional' },
]

export const RESOURCE_KIND_OPTIONS: Array<EnumOption<ResourceKind>> = [
  { value: 'robot_arm', label: '机械臂 robot_arm' },
  { value: 'agv', label: 'AGV 小车 agv' },
  { value: 'eu_motor', label: 'EU 电机 eu_motor' },
  { value: 'end_effector', label: '末端执行器 end_effector' },
  { value: 'camera', label: '相机 camera' },
  { value: 'sensor', label: '传感器 sensor' },
]

export const REST_METHOD_OPTIONS: Array<EnumOption<RestMethod>> = [
  { value: 'GET', label: 'GET' },
  { value: 'POST', label: 'POST' },
  { value: 'PUT', label: 'PUT' },
  { value: 'PATCH', label: 'PATCH' },
  { value: 'DELETE', label: 'DELETE' },
]

export const ROS2_CALL_TYPE_OPTIONS: Array<EnumOption<Ros2CallType>> = [
  { value: 'service', label: '服务 service' },
  { value: 'action', label: '动作 action' },
  { value: 'topic', label: '订阅 topic' },
  { value: 'topic_pub', label: '发布 topic_pub' },
]

export function categoryLabel(value: string): string {
  return CATEGORY_OPTIONS.find((item) => item.value === value)?.label ?? value
}

export function resourceKindLabel(value: string | null | undefined): string {
  if (!value) return '不绑定'
  return RESOURCE_KIND_OPTIONS.find((item) => item.value === value)?.label ?? value
}

/** 解析 JSON 对象文本；空文本视为 {}，非法 JSON 抛出带字段中文名的错误。 */
export function parseJsonObjectText(text: string, fieldLabel: string): Record<string, unknown> {
  const trimmed = text.trim()
  if (!trimmed) return {}
  let parsed: unknown
  try {
    parsed = JSON.parse(trimmed)
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    throw new Error(`${fieldLabel} 不是合法 JSON：${reason}`)
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    throw new Error(`${fieldLabel} 必须是 JSON 对象（{ ... }）`)
  }
  return parsed as Record<string, unknown>
}

/** 解析「每行一个 / 逗号分隔」的字符串列表文本。 */
export function parseStringListText(text: string): string[] {
  return text
    .split(/[\n,，;；]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

export function listToText(values: Array<string> | null | undefined): string {
  return Array.isArray(values) ? values.join('\n') : ''
}

/** 解析端点映射文本：逻辑名 -> 字符串。 */
export function parseStringMapText(text: string, fieldLabel: string): Record<string, string> {
  const obj = parseJsonObjectText(text, fieldLabel)
  const result: Record<string, string> = {}
  for (const [key, value] of Object.entries(obj)) {
    if (typeof value !== 'string') {
      throw new Error(`${fieldLabel} 中「${key}」的值必须是字符串`)
    }
    result[key] = value
  }
  return result
}
