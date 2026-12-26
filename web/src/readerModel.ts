import type { NoteDigest, SavedNote } from './api'
import type { Evidence } from './discoveryTransport'

export type FixedSource = { file_id: string; revision_id: string; view_id: string }
// A parsed heading may wrap literal punctuation in math delimiters.
export function noteLabel(title: string) {
  return title.replace(/\$\\([&%#_])\$/g, '$1')
}
export type SourcePosition = {kind: 'page' | 'line'; value: number}
export type Link = SourcePosition & {scope: FixedSource; lineEnd?:number}
const ID = '[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
const REFERENCE = new RegExp('^noodlekb://sources/(' + ID + ')/revisions/(' + ID + ')/views/(' + ID + ')\\?(?:page=([1-9]\\d{0,9})|line_start=([1-9]\\d{0,9})&line_end=([1-9]\\d{0,9}))$')
export const MANAGED_IMAGE = /^\.noodle-assets\/[a-zA-Z0-9_-]{1,64}\/[a-f0-9]{64}\.(?:png|jpg|webp)$/
export function readRef(value: string): Link | undefined {
  const match = REFERENCE.exec(value)
  if (!match || match[0] !== value) return
  const number = Number(match[4] || match[5])
  if (number > 2147483647 || (match[6] && (Number(match[6]) < number || Number(match[6]) > 2147483647))) return
  return {scope: {file_id: match[1], revision_id: match[2], view_id: match[3]}, kind: match[4] ? 'page' : 'line',
    value: number, ...(match[6] && {lineEnd:Number(match[6])})}
}

// A host can refer to an immutable result, never supply a path, body, or authority.
const NOTE_FRAGMENT = new RegExp('^#note=' + Array(5).fill('('+ID+')').join('/') + '$')
export async function readingTarget(hash:string, readNote:(item:NoteDigest)=>Promise<SavedNote>):Promise<Evidence | undefined> {
  if (hash.length > 1024) return
  if (hash.startsWith('#read=')) {
    let raw:string
    try { raw = decodeURIComponent(hash.slice(6)) } catch { return }
    const ref = readRef(raw)
    if (!ref) return
    return ref.kind==='page'
      ? {...ref.scope,kind:'PDF',locator:{page:ref.value}}
      : {...ref.scope,kind:'MARKDOWN',locator:{line_start:ref.value,line_end:ref.lineEnd}}
  }
  const match = NOTE_FRAGMENT.exec(hash)
  if (!match || match[0] !== hash) return
  const [,file_id,revision_id,view_id,note_id,note_revision_id] = match
  const note = await readNote({note_id,revision_id:note_revision_id,title:''})
  if (note.note_id !== note_id || note.revision_id !== note_revision_id || note.source_file_id !== file_id ||
    note.source_revision_id !== revision_id || note.source_view_id !== view_id || !note.source_scope) return
  // target=notes has no source_path or source_ref. Read the kind from the validated scope.
  const kind = note.source_scope.page_start ? 'PDF' : note.source_scope.line_start ? 'MARKDOWN' : undefined
  if (!kind) return
  return {file_id,revision_id,view_id,note_id,note_revision_id,kind,title:note.title}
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


export type Heading = {id:string; title:string; depth:number; line?:number; refs:Link[]}
export type PdfDirectory = {
  headings:Heading[]
  targets:Record<string,{page:number; chapter?:boolean}>
  active(page:number):string
}

export function pdfDirectory(headings:Heading[], pages:Record<string,number[]>):PdfDirectory | undefined {
  const targets:PdfDirectory['targets']={}
  const stack:Heading[]=[]
  for(const h of headings){
    while(stack.length && stack.at(-1)!.depth>=h.depth)stack.pop()
    const direct=pages[h.id]?.[0]
    // A chapter may span many pages. Its first cited page is a navigation
    // anchor only. A child without direct evidence is clearly labelled.
    if(direct){
      targets[h.id]={page:direct}
      for(const parent of stack)targets[parent.id]??={page:direct}
    }else {
      const chapter=[...stack].reverse().find(parent=>parent.depth>1&&pages[parent.id]?.length)
      if(chapter)targets[h.id]={page:pages[chapter.id][0],chapter:true}
    }
    stack.push(h)
  }
  if(!Object.keys(targets).length)return
  return {headings,targets,active(page){
    // Prefer an exact subsection. Tied siblings can only highlight the
    // enclosing chapter when it independently cites the page.
    const hits=headings.filter(h=>pages[h.id]?.includes(page))
    const deepest=Math.max(...hits.map(h=>h.depth))
    const candidates=hits.filter(h=>h.depth===deepest)
    if(candidates.length===1)return candidates[0].id
    const parents=hits.filter(h=>h.depth<deepest)
    return parents.length===1?parents[0].id:''
  }}
}
