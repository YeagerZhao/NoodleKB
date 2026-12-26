import type { FixedSource } from './readerModel'
export type Session = { role: 'owner' | 'reader'; cloud?:boolean }
export type SourceFile = {
  file_id: string
  relative_path: string
  observed_revision_id: string | null
  status: string
  last_sync_at?:string
}
export type FixedRead = FixedSource & {text:string; page_count?:number}
export type SyncReport = {status:string;success:number;failed:number;pending:number;withdrawn:number;
  errors:{path:string;code:string}[]}
export type PrepareAction = 'parse'|'retry'|'index'|'embed'
export type Preparation = {revision_id:string;view_id:string|null;status:string;indexed:boolean;
  chunks:number;vectors:number;parser:boolean;embedding:boolean;query:boolean;enhanced:boolean;
  answer:boolean;generation:boolean;vision:boolean;
  parse:{job_id:string;status:string;allowed:boolean;error:string|null;retryable:boolean}|null}
export type NoteDigest = {note_id:string; revision_id:string; title:string}
export type SavedNote = NoteDigest & {
  source_stale?:boolean; pdf_outline?:Record<number,number[]>; assembly_manifest?:{source_pages?:number[]
    sections?:{title:string;atom_keys:string[]}[];atoms?:{atom_key:string;evidence_ids:string[]}[]}|null; relative_path:string; version:number; source_scope:Record<string, unknown>; markdown:string; source_file_id:string; source_revision_id:string; source_view_id:string
}
export type Kind = 'auto' | 'lecture' | 'paper'
export type Preview = {source:FixedSource; document_kind:Kind|'book'|null; state:string; preview_hash:string;
  page_count:number; outputs:{title:string; start_page:number; end_page:number}[]}
export type GenerationRequest = {source_file_id:string; relative_path:string; document_kind:Kind;
  chat_turn_id?:string; allow_text_cloud?:boolean;
  idempotency_key:string; preview_hash:string; allow_visual_cloud:boolean}
type BatchPdf = FixedSource & Pick<GenerationRequest, 'relative_path'|'document_kind'|'preview_hash'>
type BatchReceipt = {job:Generation} | {code:string; message:string}
export type Generation = {job_id:string; source:FixedSource; state:string; stage:string|null; error_code:string|null;
  result:{note_id?:string; revision_id?:string; save_state?:string; draft_available?:boolean}|null;
  diagnostics?:{body:string; save:string; feedback:string[]; reasons:{kind:string}[]};
  timing?:{active:string|null; stages:{key:string; seconds:number}[]};
  elapsed_seconds?:number|null;
  save_state?:string; atomic_progress?:{completed:number; total:number}}
export type GenerationSummary = Pick<Generation,'job_id'|'state'|'source'|'timing'|'elapsed_seconds'> & {
  label:string; updated_at:string; note_id?:string|null; revision_id?:string|null; generation_state?:string
}
export type Revision = Omit<NoteDigest,'note_id'> & {version:number}
const generation = '/v1/note-generation'
const task = (id:string) => generation+'/'+encodeURIComponent(id)
const pollSignal = (signal:AbortSignal) => AbortSignal.any([signal,AbortSignal.timeout(10000)])
const sourceBase = (source: FixedSource) => '/v1/workbench/sources/' + encodeURIComponent(source.file_id)
const fixedParams = (source: FixedSource) => new URLSearchParams({revision_id:source.revision_id, view_id:source.view_id})
export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly code?: string) { super(message) }
}
function json(method:string, data:unknown):RequestInit {
  return {method, headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)}
}
export async function request<T>(path: string, options?: RequestInit, asText = false): Promise<T> {
  const response = await fetch(path, {...options, credentials: 'same-origin', cache: 'no-store'})
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}))
    throw new ApiError(response.status, payload.message || '连接工作台失败，请重试。', payload.error_code ?? payload.code)
  }
  return response.status === 204 ? undefined as T : asText ? response.text() as Promise<T> : response.json()
}
const sessionPath = '/v1/workbench/session'
export const api = {
  capabilities: (signal:AbortSignal) => request<{edit_saved_note:boolean}>('/v1/workbench/capabilities',{signal}),
  session: (signal?: AbortSignal) => request<Session>(sessionPath, {signal}),
  chooseModels: (cloud:boolean) => request<Session>(sessionPath + '/models', json('PUT', {cloud})),
  launch: (challenge:string, proof:string) =>
    request<Session>('/v1/workbench/launch', json('POST', {challenge, proof})),
  signIn: (credential: string) => request<Session>(sessionPath, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({credential}),
  }),
  signOut: () => request<void>(sessionPath, {method: 'DELETE'}),
  sync: () => request<SyncReport>('/v1/workbench/sync',{method:'POST'}),
  preparation: (id:string,signal:AbortSignal) =>
    request<Preparation>('/v1/workbench/sources/'+encodeURIComponent(id)+'/preparation',{signal}),
  prepare: (id:string, state:Preparation, action:PrepareAction) =>
    request<Preparation>('/v1/workbench/sources/'+encodeURIComponent(id)+'/preparation',
      json('POST',{action,revision_id:state.revision_id,view_id:state.view_id})),
  files: (offset: number, signal: AbortSignal, prefix?:string) => request<SourceFile[]>(
    '/v1/files?' + new URLSearchParams({limit: '50', offset: String(offset), ...(prefix?{prefix}:{})}), {signal}),
  source: (id:string, revision:string, pdf:boolean, signal:AbortSignal, view?:string) => request<FixedRead>(
    '/v1/files/' + encodeURIComponent(id) + '/read?' +
    new URLSearchParams({revision_id:revision,...(pdf?{page:'1'}:{}),...(view?{view_id:view}:{})}), {signal}),
  sourceLines: (source:FixedSource, start:number,end:number,signal:AbortSignal) => request<FixedRead>(
    '/v1/files/'+encodeURIComponent(source.file_id)+'/read?'+new URLSearchParams({
      revision_id:source.revision_id,view_id:source.view_id,line_start:String(start),line_end:String(end)
    }),{signal}),
  sourceNotes: (source:FixedSource, signal:AbortSignal) => request<NoteDigest[]>(
    sourceBase(source)+'/notes?'+fixedParams(source), {signal}),
  savedNote: (note:{note_id:string;revision_id?:string}, signal:AbortSignal) => request<SavedNote>(
    '/v1/notes/'+encodeURIComponent(note.note_id)+'?'+new URLSearchParams({
      ...(note.revision_id ? {revision_id:note.revision_id} : {}),include_outline:'true'}), {signal}),
  preview: (id:string, kind:Kind, signal:AbortSignal) => request<Preview>(generation+'/preview',
    {...json('POST',{source_file_id:id,document_kind:kind}),signal}),
  generate: (body:GenerationRequest) => request<Generation>(generation,{...json('POST',body),signal:AbortSignal.timeout(15000)}),
  generateBatch: (turn:string,items:BatchPdf[]) => request<{items:BatchReceipt[]}>(generation+'/batch',
    json('POST',{turn,items,allow_visual_cloud:true,allow_text_cloud:true})),
  generationByKey: (key:string, signal:AbortSignal) => request<Generation>(
    generation+'?'+new URLSearchParams({idempotency_key:key}),{signal:pollSignal(signal)}),
  generationHistory: (signal:AbortSignal,project?:string,offset=0,limit=12) => request<GenerationSummary[]>(
    '/v1/workbench/generation-history?'+new URLSearchParams({...(project?{project_id:project}:{}),
      offset:String(offset),limit:String(limit)}),{signal}),
  generation: (id:string, signal:AbortSignal) => request<Generation>(task(id),{signal:pollSignal(signal)}),
  resume: (id:string, restart?:string) => request<Generation>(
    task(id)+'/resume'+(restart ? '?restart_blocked='+encodeURIComponent(restart) : ''),{method:'POST'}),
  draft: (id:string) => request<string>(task(id)+'/draft',undefined,true),
  noteHistory: (source:FixedSource,id:string,offset:number,signal:AbortSignal) =>
    request<Revision[]>('/v1/workbench/notes/'+encodeURIComponent(id)+'/history?'+
      new URLSearchParams({revision_id:source.revision_id, view_id:source.view_id, offset:String(offset)}),{signal}),
  editNote: (note:SavedNote, markdown:string, key:string) => request<NoteDigest>(
    '/v1/notes/'+encodeURIComponent(note.note_id),json('PUT',{
      base_revision_id:note.revision_id,idempotency_key:key,relative_path:note.relative_path,
      title:note.title,markdown,source_file_id:note.source_file_id,source_revision_id:note.source_revision_id,
      source_view_id:note.source_view_id,source_scope:note.source_scope,
    })),
  pdf: (source:FixedSource) => sourceBase(source)+'/pdf-bytes?'+fixedParams(source),
  noteImage: (note:NoteDigest, asset:string) => '/v1/workbench/notes/'+encodeURIComponent(note.note_id)+
    '/revisions/'+encodeURIComponent(note.revision_id)+'/image?'+new URLSearchParams({asset}),

}
