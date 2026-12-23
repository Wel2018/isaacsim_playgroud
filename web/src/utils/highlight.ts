/**
 * 文本分段高亮工具：
 * - highlightParts / escapeRegExp：供 SearchableSelect 等做关键字命中分段；
 * - highlightJson：轻量 JSON 语法高亮，供 JsonEditor 高亮层使用。
 */

export interface HighlightPart {
  text: string
  match: boolean
}

/** 把字符串中的正则元字符转义为字面量。 */
export function escapeRegExp(input: string): string {
  return input.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/** 按 query（字面量、大小写不敏感）把 text 切成命中/非命中片段。 */
export function highlightParts(text: string, query: string): HighlightPart[] {
  if (!text) return []
  const keyword = query.trim()
  if (!keyword) return [{ text, match: false }]
  const pattern = new RegExp(`(${escapeRegExp(keyword)})`, 'gi')
  return text
    .split(pattern)
    .filter((part) => part.length > 0)
    .map((part) => ({ text: part, match: part.toLowerCase() === keyword.toLowerCase() }))
}

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

interface JsonTokenRule {
  name: string
  source: string
}

const JSON_RULES: JsonTokenRule[] = [
  { name: 'key', source: '"(?:[^"\\\\]|\\\\.)*"(?=\\s*:)' },
  { name: 'string', source: '"(?:[^"\\\\]|\\\\.)*"' },
  { name: 'number', source: '-?\\d+(?:\\.\\d+)?(?:[eE][+-]?\\d+)?' },
  { name: 'literal', source: '\\b(?:true|false|null)\\b' },
]

const JSON_PATTERN = new RegExp(
  JSON_RULES.map((rule) => `(?<${rule.name}>${rule.source})`).join('|'),
  'gm',
)

export function highlightJson(code: string): string {
  if (!code) return ''
  let out = ''
  let lastIndex = 0
  let match: RegExpExecArray | null
  JSON_PATTERN.lastIndex = 0
  while ((match = JSON_PATTERN.exec(code)) !== null) {
    if (match.index > lastIndex) out += escapeHtml(code.slice(lastIndex, match.index))
    const groupName = JSON_RULES.find((rule) => match?.groups?.[rule.name] !== undefined)?.name ?? ''
    out += `<span class="je-tok je-tok-${groupName}">${escapeHtml(match[0])}</span>`
    lastIndex = match.index + match[0].length
    if (match[0] === '') JSON_PATTERN.lastIndex += 1
  }
  if (lastIndex < code.length) out += escapeHtml(code.slice(lastIndex))
  return out
}

/** 校验 JSON 文本；空文本视为「中性」（null），不报错。 */
export function validateJson(text: string): { valid: boolean; message: string } | null {
  if (!text.trim()) return null
  try {
    JSON.parse(text)
    return { valid: true, message: 'JSON 合法' }
  } catch (err) {
    return { valid: false, message: err instanceof Error ? err.message : 'JSON 语法错误' }
  }
}
