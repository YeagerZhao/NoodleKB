import { ApiError, request } from './api'
import type { Evidence, Locator } from './discoveryTransport'
import type { FixedSource } from './readerModel'
import type { Plan } from './organization'
import type { ProjectRun } from './projectService'

const base = '/v1/workbench/chat'
const key = 'noodle-workbench-chat-v1'
const recentKey = 'noodle-workbench-recent-v1'
const validId = (value: unknown): value is string => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(value)
type Tracking = { thread?: string; pending?: string }
export type ChatPreset = 'auto'|'fast'|'enhanced'
export type RetrievalReceipt = {
  mode:'lexical'|'hybrid'|'fast'|'enhanced'|'overview'
  reason?:string; complete?:boolean; status?:'matched'|'partial'|'no_results'
}
export type ChatInput = {
  project_id?:string
  thread_id: string | null; client_turn_id: string; text: string
  selected_sources: FixedSource[]; allow_generation_cloud: boolean
  allow_query_cloud?: boolean
  preset?: ChatPreset
  allow_rerank_cloud?: boolean
  edit_target?: {note_id:string; revision_id:string; section_line?:number}
  reading_source?: FixedSource
  reading_note?: {note_id:string; revision_id:string; section_line?:number}
  browse_scope?: {kind:'folder';folder:string} | {kind:'all'}
  current_folder?: string
  following_source?: boolean
  expected_plan_id?: string | null
  continuation_turn_id?: string
  resume_turn_id?: string
}
export type ChatEvidence = Evidence & {evidence_id:string; quote:string}
export type EditDecision = 'confirm'|'reject'|'recover'
export type EditProposal = {digest:string; title:string; heading:string; before:string; after:string;
  expires_at:string; state:'pending'|'rejected'|'saved'; receipt?:{note_id:string;revision_id:string;version:number;operation_id?:string}}
export type GenerationIntent = {turn_id:string; key:string; source:FixedSource; label:string; job_id:string|null}
export type Continuation = {state:'waiting'|'running'|'preview'|'cancelled'|'blocked';origin_turn_id:string;number:number;auto:boolean}
export type TaskStatus = {kind:'generation'|'edit'|'continuation';state:string;message:string;origin_turn_id:string
  job_id?:string;note_id?:string;revision_id?:string;version?:number;source?:FixedSource;stage?:string}
export type LibraryEntry = {file_id:string;relative_path:string;kind:string;revision_id?:string|null;view_id?:string|null
  title?:string;note_id?:string;note_revision_id?:string}
export type ToolStep = {
  action:string;remaining_before?:number;seconds?:number;result:string;selected_by?:'runtime'|'model'
  mode?:string;then?:'search_knowledge'|'overview'|'notes'|'finish';choices?:number;page?:number;question_id?:number
  observation?:{count?:number;has_more?:boolean;moved?:number;citations?:number;sources?:number
    limitations?:string[];supplement_cited?:boolean
    retrieval?:{status:'matched'|'partial'|'no_results';index_complete:boolean
      questions?:{id:number;status:'matched'|'partial'|'no_match'}[]}}
}
export type TraceGoal = {action:string;status:'completed'|'pending'|'waiting'|'partial'|'blocked'}
export type Termination = 'completed'|'waiting'|'partial'|'blocked'|'clarification'|'budget_exhausted'|'no_progress'
export type ChatTurn = {
  thread_id: string; turn_id: string; sequence: number; stage: string; status: string
  question: string | null; source_count?: number; resumable?:boolean
  result: null | {
    project_plan?:import('./projectService').ProjectPlan;project_run?:ProjectRun;project_message?:string;batch_sources?:Evidence[];saved_notes?:Evidence[]
    batch_active?:boolean;batch_accepted?:number
    prepare_sources?:{file_id:string;revision_id:string;relative_path:string;view_id?:string}[]
    project_proposal?:{project_id:string;action:"prepare"|"resume";organize:boolean;allow_cloud:boolean}
    manage_project_files?:boolean;after_project?:"batch"
    retrieval?: RetrievalReceipt
    limitations?:string[];supplement_cited?:boolean
    proposal?: EditProposal
    organization?: {action:string;message:string;plan_id?:string;plan?:Plan;position?:number}
    task?: {from_turn_id?:string; job_id?:string|null}
    task_status?: TaskStatus
    continuation?: Continuation
    items?: {entries:LibraryEntry[];prefix?:string;total?:number;has_more?:boolean}
    note_content?: FixedSource & {note_id:string;note_revision_id:string;title:string;text:string;version?:number
      truncated?:boolean;locator?:Locator}
    trace?: {model_steps:number;model_sends:number;tool_limit:number;stop:string;scope?:string
      outer_steps?:number;outer_limit?:number;edit_limit?:number|null
      goals?:TraceGoal[];termination?:Termination
      organization?:{model_steps:number;model_sends:number;usage:Record<string,number>|'unknown';seconds:number}
      decisions?:ToolStep[];tools:ToolStep[];control?:{action:'finish'|'clarify'|'retain'|'resume'|'rebind_saved'|'correct_step'|'reject_step';reason?:string;selected_by:'model'|'runtime'}[]}
    generation?: GenerationIntent
    index?: {source:FixedSource;label:string}
    preparation?: {action:'generate'|'index';source:Pick<FixedSource,'file_id'|'revision_id'>;label:string}
    matches?: Evidence[]
    reason?: string; paragraphs?: {text: string; evidence_ids: string[]}[]
    evidence?: ChatEvidence[]; page_only?: boolean; physical_page?: number; source?: FixedSource
    timing?: {total_seconds: number; stages: {stage:string; seconds:number}[]
      model_calls?: {task:string;seconds:number;usage:Record<string,number>|'unknown'}[]}
  }
}

const chatKey=(project?:string)=>project ? key+':'+project : key
export function chatTracking(project?:string): Tracking {
  try {
    const saved = JSON.parse(sessionStorage.getItem(chatKey(project)) || '{}')
    return { thread: validId(saved.thread) ? saved.thread : undefined,
      pending: validId(saved.pending) ? saved.pending : undefined }
  } catch { return {} }
}
// Only opaque IDs survive a reload. Titles come from the authorized history endpoint.
export function recentChats():string[] {
  try {
    const ids:unknown = JSON.parse(sessionStorage.getItem(recentKey) || '[]')
    return Array.isArray(ids) ? ids.filter(validId).slice(0,8) : []
  } catch { return [] }
}
export function trackChat(value: Tracking,project?:string) {
  try {
    if (!value.thread && !value.pending) sessionStorage.removeItem(chatKey(project))
    else sessionStorage.setItem(chatKey(project), JSON.stringify(value))
    if (!project && validId(value.thread)) {
      const ids = [value.thread, ...recentChats().filter(id=>id!==value.thread)]
      sessionStorage.setItem(recentKey, JSON.stringify(ids.slice(0,8)))
    }
  } catch { /* private browser mode */ }
}
// Restore pins only in their own thread. Never persist filenames or partial scopes.
export function rememberChatSources(thread:string,selected:FixedSource[]){
  try{
    const storageKey=key+':scope:'+thread
    if(!selected.length)sessionStorage.removeItem(storageKey)
    else sessionStorage.setItem(storageKey,JSON.stringify(selected.map(({file_id,revision_id,view_id})=>({file_id,revision_id,view_id}))))
  }catch{ /* The tab can still use the active selection. */ }
}
export function pinnedChatSources(thread:string):FixedSource[]{
  try{
    const ids=JSON.parse(sessionStorage.getItem(key+':scope:'+thread)||'[]')
    if(Array.isArray(ids) && ids.length<=20 && ids.every(r=>validId(r?.file_id)&&validId(r?.revision_id)&&validId(r?.view_id))){
      return ids.map(({file_id,revision_id,view_id}:FixedSource)=>({file_id,revision_id,view_id}))
    }
  }catch{ /* Ignore malformed storage. */ }
  return []
}

export function clearChatTracking() {
  try {
    for(const k of Object.keys(sessionStorage)) {
      if(k===key || k.startsWith(key+':') || k===recentKey) sessionStorage.removeItem(k)
    }
  } catch { /* nothing local to clear */ }
}
export const asEvidence = ({quote, ...source}: ChatEvidence): Evidence => ({...source, text: quote})
const opts = (signal: AbortSignal) => ({signal: AbortSignal.any([signal, AbortSignal.timeout(10000)])})
export const submitChat = (body: ChatInput, signal: AbortSignal) => request<ChatTurn>(base + '/turns',
  {...opts(signal), method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
export const resumeAgent = (id:string, action:'resume'|'continue-project'|'confirm-project', signal:AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(id) + '/' + action, {...opts(signal), method:'POST'})
export const classifyForTurn = (turn:string,body:FixedSource & {plan_id:string;request_id:string},signal:AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(turn) + '/classification',
    {signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
export const prepareGenerationSource = (turnId:string, viewId:string, signal:AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(turnId) + '/generation-source',
    {...opts(signal), method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({view_id:viewId})})
export const decideEdit = (id:string, digest:string, decision:EditDecision, signal:AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(id) + '/edit-decision',
    {...opts(signal), method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({digest,decision})})
export const getReceipt = (id: string, signal: AbortSignal) =>
  request<ChatTurn>(base + '/receipts/' + encodeURIComponent(id), opts(signal))
export const getThread = (id: string, signal: AbortSignal) =>
  request<{turns: ChatTurn[]}>(base + '/threads/' + encodeURIComponent(id), opts(signal))
export const status = (id: string, signal: AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(id), opts(signal))

function stageStream(id: string, after: number, signal: AbortSignal, update: (seq:number, label:string)=>void) {
  return new Promise<void>(resolve => {
    signal.throwIfAborted()
    const stream = new EventSource(base+'/turns/'+encodeURIComponent(id)+'/events?after='+after)
    const timer = window.setTimeout(close, 30000)
    function close() {
      stream.close(); window.clearTimeout(timer)
      signal.removeEventListener('abort', close); resolve()
    }
    stream.addEventListener('stage', (event: MessageEvent<string>) => {
      try {
        const data = JSON.parse(event.data)
        if (data.turn_id === id && Number.isSafeInteger(data.sequence) && typeof data.stage === 'string') {
          update(data.sequence, data.stage)
          if (!['accepted','resolving','searching','reading','answering','planning_edit','reading_section','preparing_edit',
                'organizing','checking_plan','selecting_sources'].includes(data.stage)) close()
        }
      } catch { /* status GET is authoritative */ }
    })
    stream.onerror = close
    signal.addEventListener('abort', close, {once:true})
  })
}

export async function watchChat(turn: ChatTurn, signal: AbortSignal, show:(turn:ChatTurn)=>void) {
  let current = turn
  // SSE can end normally every 25s; reconnect with the cursor, never re-POST.
  for (let attempts = 0; current.status === 'running' && attempts < 8; attempts++) {
    signal.throwIfAborted()
    const before = performance.now()
    await stageStream(current.turn_id, current.sequence, signal, (sequence, stage) => {
      if (sequence > current.sequence) { current = {...current, sequence, stage}; show(current) }
    })
    signal.throwIfAborted()
    current = await status(turn.turn_id, signal); show(current)
    if (current.status === 'running' && performance.now() - before < 500) {
      await new Promise<void>(resolve=>window.setTimeout(resolve,600))
    }
  }
  if (current.status === 'running') throw new ApiError(0,'暂时无法继续等待。可以重新连接同一轮。')
  return current
}
