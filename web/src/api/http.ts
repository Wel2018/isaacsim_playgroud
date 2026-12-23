export const API_BASE = '/api/v1'

export class ApiError extends Error {
  status: number
  detail: unknown
  constructor(message: string, status: number, detail: unknown) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

export interface RequestOptions {
  method?: string
  body?: unknown
  textBody?: string
  binaryBody?: BodyInit
  query?: Record<string, string | number | boolean | null | undefined>
  headers?: Record<string, string>
  raw?: boolean
}

export interface ErrorDetailObject {
  code?: string
  message?: string
  errors?: Array<{ message?: string; code?: string; path?: string }>
  [key: string]: unknown
}

export function formatApiDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    const parts = detail.map((item) => {
      if (item && typeof item === 'object') {
        const rec = item as Record<string, unknown>
        const loc = Array.isArray(rec.loc) ? rec.loc.map(String).join('.') : ''
        const msg = typeof rec.msg === 'string' ? rec.msg : JSON.stringify(item)
        return loc ? `${loc}: ${msg}` : msg
      }
      return String(item)
    })
    return parts.join('；')
  }
  if (detail && typeof detail === 'object') {
    const rec = detail as ErrorDetailObject
    if (Array.isArray(rec.errors) && rec.errors.length > 0) {
      const head = typeof rec.message === 'string' ? rec.message : ''
      const errors = rec.errors
        .map((item) => item.message || item.code || '')
        .filter(Boolean)
        .join('；')
      return head ? `${head}（${errors}）` : errors
    }
    if (typeof rec.message === 'string') return rec.message
    if (typeof rec.code === 'string') return rec.code
    return JSON.stringify(detail)
  }
  return String(detail ?? '')
}

function buildUrl(path: string, query?: RequestOptions['query']): string {
  const url = new URL(API_BASE + path, window.location.origin)
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null || value === '') continue
      url.searchParams.set(key, String(value))
    }
  }
  return url.pathname + url.search
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, textBody, binaryBody, query, headers, raw = false } = options
  const init: RequestInit = {
    method,
    headers: {
      ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
      ...(textBody !== undefined ? { 'Content-Type': 'application/yaml' } : {}),
      ...headers,
    },
  }
  if (binaryBody !== undefined) init.body = binaryBody
  else if (textBody !== undefined) init.body = textBody
  else if (body !== undefined) init.body = JSON.stringify(body)
  const response = await fetch(buildUrl(path, query), init)
  if (!response.ok) {
    let detail: unknown = `${response.status} ${response.statusText}`
    const text = await response.text()
    if (text) {
      try {
        const parsed: unknown = JSON.parse(text)
        if (parsed && typeof parsed === 'object' && 'detail' in parsed) {
          detail = (parsed as { detail: unknown }).detail
        } else {
          detail = parsed
        }
      } catch {
        detail = text
      }
    }
    const message = formatApiDetail(detail) || `${response.status} ${response.statusText}`
    throw new ApiError(message, response.status, detail)
  }
  if (response.status === 204) return undefined as T
  if (raw) return (await response.text()) as T
  const text = await response.text()
  if (!text) return undefined as T
  return JSON.parse(text) as T
}
