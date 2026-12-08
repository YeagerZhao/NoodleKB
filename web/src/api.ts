import type { FixedSource } from './readerModel'
export type Session = { role: 'owner' | 'reader' }
export type SourceFile = {
  file_id: string
  relative_path: string
  observed_revision_id: string | null
  status: string
}
export type FixedRead = FixedSource & {text:string; page_count?:number}
export type NoteDigest = {note_id:string; revision_id:string; title:string}
export type SavedNote = NoteDigest & {
  markdown:string; source_file_id:string; source_revision_id:string; source_view_id:string
}
const sourceBase = (source: FixedSource) => '/v1/workbench/sources/' + encodeURIComponent(source.file_id)
const fixedParams = (source: FixedSource) => new URLSearchParams({revision_id:source.revision_id, view_id:source.view_id})
export class ApiError extends Error {
  constructor(readonly status: number, message: string) { super(message) }
}
async function request<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, {...options, credentials: 'same-origin', cache: 'no-store'})
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new ApiError(response.status, payload.message || '连接工作台失败，请重试。')
  }
  return response.status === 204 ? undefined as T : response.json()
}
const sessionPath = '/v1/workbench/session'
export const api = {
  session: () => request<Session>(sessionPath),
  signIn: (credential: string) => request<Session>(sessionPath, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({credential}),
  }),
  signOut: () => request<void>(sessionPath, {method: 'DELETE'}),
  files: (offset: number, signal: AbortSignal) => request<SourceFile[]>(
    '/v1/files?' + new URLSearchParams({limit: '50', offset: String(offset)}), {signal}),
  source: (id:string, revision:string, pdf:boolean, signal:AbortSignal) => request<FixedRead>(
    '/v1/files/' + encodeURIComponent(id) + '/read?' +
    new URLSearchParams(pdf ? {revision_id:revision,page:'1'}:{revision_id:revision}), {signal}),
  sourceNotes: (source:FixedSource, signal:AbortSignal) => request<NoteDigest[]>(
    sourceBase(source)+'/notes?'+fixedParams(source), {signal}),
  savedNote: (note:NoteDigest, signal:AbortSignal) => request<SavedNote>(
    '/v1/notes/'+encodeURIComponent(note.note_id)+'?'+new URLSearchParams({revision_id:note.revision_id}), {signal}),
  pdf: (source:FixedSource) => sourceBase(source)+'/pdf-bytes?'+fixedParams(source),
  noteImage: (note:NoteDigest, asset:string) => '/v1/workbench/notes/'+encodeURIComponent(note.note_id)+
    '/revisions/'+encodeURIComponent(note.revision_id)+'/image?'+new URLSearchParams({asset}),

}
