export type FixedSource = { file_id: string; revision_id: string; view_id: string }
export type SourcePosition = {kind: 'page' | 'line'; value: number}
export type Link = SourcePosition & {scope: FixedSource}
const ID = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
const REFERENCE = new RegExp('^noodlekb://sources/(' + ID + ')/revisions/(' + ID + ')/views/(' + ID + ')\\?(?:page=([1-9]\\d{0,9})|line_start=([1-9]\\d{0,9})&line_end=([1-9]\\d{0,9}))$')
export const MANAGED_IMAGE = /^\.noodle-assets\/[a-zA-Z0-9_-]{1,64}\/[a-f0-9]{64}\.(?:png|jpg|webp)$/
export function readRef(value: string): Link | undefined {
  const match = REFERENCE.exec(value)
  if (!match) return
  const number = Number(match[4] || match[5])
  if (number > 2147483647 || (match[6] && (Number(match[6]) < number || Number(match[6]) > 2147483647))) return
  return {scope: {file_id: match[1], revision_id: match[2], view_id: match[3]}, kind: match[4] ? 'page' : 'line', value: number}
}
export function sameSource(a: FixedSource, b: FixedSource) {
  return a.file_id === b.file_id && a.revision_id === b.revision_id && a.view_id === b.view_id
}
export type Mapping = Record<string, number>
export function uniqueBack(mapping: Mapping, position: number) {
  const matches = Object.entries(mapping).filter(([, value]) => value === position)
  return matches.length === 1 ? matches[0][0] : undefined
}
export function readingIndex(container: HTMLElement, entries: HTMLElement[]) {
  if (!entries.length) return undefined
  if (container.scrollTop > 0 && container.scrollTop + container.clientHeight >= container.scrollHeight - 2) return entries.at(-1)
  const top = container.getBoundingClientRect().top + 52
  let active = entries[0]
  for (const entry of entries) {
    if (entry.getBoundingClientRect().top > top) break
    active = entry
  }
  return active
}
export function jumpWithin(container: HTMLElement, target: HTMLElement, suppressed: {current: boolean}) {
  const computed = container.scrollTop + target.getBoundingClientRect().top - container.getBoundingClientRect().top - (target.hasAttribute('data-heading') ? 28 : 4)
  const y = Math.max(0, Math.min(computed, container.scrollHeight - container.clientHeight))
  if (Math.abs(container.scrollTop - y) >= 1) {
    suppressed.current = true
    container.scrollTop = y
  }
}
