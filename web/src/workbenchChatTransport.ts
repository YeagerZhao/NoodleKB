import { ApiError, request } from './api'
import type { Evidence, Locator } from './discoveryTransport'
import type { FixedSource } from './readerModel'
import type { Plan } from './organization'

const base = '/v1/workbench/chat'
const key = 'noodle-workbench-chat-v1'
const recentKey = 'noodle-workbench-recent-v1'
const validId = (value: unknown): value is string => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,64}$/.test(value)
type Tracking = { thread?: string; pending?: string }
export type ChatInput = {
  thread_id: string | null; client_turn_id: string; text: string
  selected_sources: FixedSource[]; allow_generation_cloud: boolean
  allow_query_cloud?: boolean
  preset?: "fast"|"enhanced"
  allow_rerank_cloud?: boolean
  edit_target?: {note_id:string; revision_id:string}
  browse_scope?: {kind:'folder';folder:string} | {kind:'all'}
  current_folder?: string
  following_source?: boolean
  expected_plan_id?: string | null
}
export type ChatEvidence = FixedSource & {evidence_id: string; quote: string; locator?: Locator}
export type EditProposal = {digest:string; title:string; heading:string; before:string; after:string;
  expires_at:string; state:'pending'|'rejected'|'saved'; receipt?:{note_id:string;revision_id:string;version:number;operation_id?:string}}
export type GenerationIntent = {turn_id:string; key:string; source:FixedSource; label:string; job_id:string|null}
export type ChatTurn = {
  thread_id: string; turn_id: string; sequence: number; stage: string; status: string
  question: string | null; source_count?: number
  result: null | {
    retrieval?: {mode:"lexical"|"hybrid"|"fast"|"enhanced"|"overview"; reason?:string; complete?:boolean;
      status?:"matched"|"partial"|"no_results"}
    proposal?: EditProposal
    organization?: {action:string;message:string;plan_id?:string;plan?:Plan;position?:number}
    task?: {from_turn_id?:string; job_id?:string|null}
    trace?: {model_steps:number;model_sends:number;tool_limit:number;stop:string;scope?:string
      outer_steps?:number;outer_limit?:number;edit_limit?:number|null
      organization?:{model_steps:number;model_sends:number;usage:Record<string,number>|'unknown';seconds:number}
      tools:{action:string;remaining_before?:number;seconds?:number;result:string;selected_by?:'runtime'|'model'}[]}
    generation?: GenerationIntent
    matches?: Evidence[]
    reason?: string; paragraphs?: {text: string; evidence_ids: string[]}[]
    evidence?: ChatEvidence[]; page_only?: boolean; physical_page?: number; source?: FixedSource
    timing?: {total_seconds: number; stages: {stage:string; seconds:number}[]
      model_calls?: {task:string;seconds:number;usage:Record<string,number>|'unknown'}[]}
  }
}

export function chatTracking(): Tracking {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || '{}')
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
export function trackChat(value: Tracking) {
  try {
    if (!value.thread && !value.pending) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, JSON.stringify(value))
    if (validId(value.thread)) {
      const ids = [value.thread, ...recentChats().filter(id=>id!==value.thread)]
      sessionStorage.setItem(recentKey, JSON.stringify(ids.slice(0,8)))
    }
  } catch { /* private browser mode */ }
}
export function clearChatTracking() {
  try { sessionStorage.removeItem(key); sessionStorage.removeItem(recentKey) } catch { /* nothing local to clear */ }
}
export const asEvidence = ({quote, ...source}: ChatEvidence): Evidence => ({...source, text: quote})
const opts = (signal: AbortSignal) => ({signal: AbortSignal.any([signal, AbortSignal.timeout(10000)])})
export const submitChat = (body: ChatInput, signal: AbortSignal) => request<ChatTurn>(base + '/turns',
  {...opts(signal), method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
export const decideEdit = (id:string, digest:string, decision:'confirm'|'reject', signal:AbortSignal) =>
  request<ChatTurn>(base + '/turns/' + encodeURIComponent(id) + '/edit-decision',
    {...opts(signal), method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({digest,decision})})
export const getReceipt = (id: string, signal: AbortSignal) =>
  request<ChatTurn>(base + '/receipts/' + encodeURIComponent(id), opts(signal))
export const getThread = (id: string, signal: AbortSignal) =>
  request<{turns: ChatTurn[]}>(base + '/threads/' + encodeURIComponent(id), opts(signal))
const status = (id: string, signal: AbortSignal) =>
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
