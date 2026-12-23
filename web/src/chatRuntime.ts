import type { ChatInput, ChatPreset, ChatTurn, LibraryEntry, RetrievalReceipt, TaskStatus } from './workbenchChatTransport'
import type { Evidence } from './discoveryTransport'
import type { FixedSource } from './readerModel'
import type { Generation } from './api'

export function chatRetrieval(enabled:boolean, preset:ChatPreset) {
  return {
    allow_query_cloud:enabled,
    preset:enabled ? preset : undefined,
    allow_rerank_cloud:enabled && (preset==='auto' || preset==='enhanced'),
  }
}

// A preference can change after sending. Describe the recorded search, not the current selection.
export function retrievalLabel({mode,status,complete,reason}:RetrievalReceipt, hasCitations=false) {
  if (mode==='overview') return '片段概述 · 只读 PDF 首页或 Markdown 开头。请按引用核对覆盖了哪些资料。'
  if (mode==='hybrid') return complete ? '混合检索：关键词和向量' : '混合检索：部分资料还没有向量索引'
  if (mode==='lexical') return reason==='rewritten_query_local' ? '本次追问使用本地关键词检索' : '向量不可用，本次使用本地关键词检索'
  const evidence={
    matched:mode==='fast' ? '命中相关片段' : '筛选结果支持各个问题',
    partial:'证据仅支持部分问题',
    no_results:hasCitations ? '本次检索未命中 · 回答另有原文引用' : '本次检索未命中',
  }
  return [mode==='fast' ? 'Fast · 纯向量检索' : 'Enhanced · 双语混合检索与证据筛选',
    status && evidence[status],complete===false && '部分资料缺少向量索引'].filter(Boolean).join(' · ')
}

// MinerU can return a table and plain text in one excerpt. Render as text only.
export function citationText(quote:string):string {
  if(!/<table\b/i.test(quote))return quote
  return quote.replace(/<\/t[dh]>\s*<t[dh]\b[^>]*>/gi,' | ')
    .replace(/<\/tr\s*>/gi,'\n')
    .replace(/<\/?(?:table|thead|tbody|tfoot|tr|th|td)\b[^>]*>/gi,'')
    .trim()
}

// Directory listings can contain files with no parsed view. Do not silently
// open the latest revision in place of the version that the tool returned.
export function entryLink(entry:LibraryEntry):Evidence|undefined {
  const {file_id,revision_id,view_id,kind,note_id,note_revision_id}=entry
  if (!file_id || !revision_id || !view_id || Boolean(note_id)!==Boolean(note_revision_id)) return
  return {...entry,file_id,revision_id,view_id,kind:kind==='PDF'||kind==='MARKDOWN'?kind:undefined}
}

export function statusNoteLink(status:TaskStatus):Evidence|undefined {
  if (status.state!=='saved' && status.state!=='receipt_pending') return
  const {source,note_id,revision_id}=status
  if (!source?.file_id || !source.revision_id || !source.view_id || !note_id || !revision_id) return
  return {...source,note_id,note_revision_id:revision_id}
}

// Button actions always target the original turn and fixed source, even when
// the reader or draft has since changed. A manual action gets its own nonce.
export function continuationInput(turn:ChatTurn, action:'continue'|'cancel'|'auto', cloud:boolean):ChatInput|undefined {
  const intent=turn.result?.generation, task=turn.result?.continuation
  if (turn.status!=='generation_ready' || !intent || intent.turn_id!==turn.turn_id ||
      task?.state!=='waiting' || task.origin_turn_id!==turn.turn_id ||
      (!cloud && action!=='cancel') || (action==='auto' && !task.auto)) return
  const {file_id,revision_id,view_id}=intent.source
  if (!file_id || !revision_id || !view_id) return
  return {
    thread_id:turn.thread_id,selected_sources:[{file_id,revision_id,view_id}],
    text:action==='cancel' ? '取消后续修改' : '继续',
    allow_generation_cloud:action!=='cancel' && cloud,
    ...(action==='auto' ? {resume_turn_id:turn.turn_id,client_turn_id:'resume-'+turn.turn_id}
      : {continuation_turn_id:turn.turn_id,client_turn_id:crypto.randomUUID()}),
  }
}

// Never poll unsubmitted settings, a query result, or a task in another
// conversation. If two jobs could be intended, use the explicit buttons.
export function autoOrigin(thread:string|undefined,turns:ChatTurn[],receipts:Record<string,string>) {
  if (!thread || turns.some(turn=>turn.status==='running' || turn.result?.proposal?.state==='pending')) return
  const ready=turns.filter(turn=>turn.thread_id===thread && turn.status==='generation_ready' &&
    turn.result?.continuation?.state==='waiting' && turn.result.continuation.auto &&
    turn.result.continuation.origin_turn_id===turn.turn_id && turn.result.generation?.turn_id===turn.turn_id &&
    (turn.result.generation.job_id || receipts[turn.turn_id]))
  return ready.length===1 ? ready[0] : undefined
}

export function resumeReadiness(job:Generation, jobId:string, source:FixedSource) {
  if (job.job_id!==jobId || job.source.file_id!==source.file_id || job.source.revision_id!==source.revision_id ||
    job.source.view_id!==source.view_id) return 'stopped'
  if (job.state==='COMPLETED' && job.result?.note_id && job.result.revision_id) return 'saved'
  return job.state==='QUEUED' || job.state==='RUNNING' ? 'waiting' : 'stopped'
}

// Only the current file already validated by the reader may follow navigation.
export function conversationScope(selected:FixedSource[],browse:ChatInput['browse_scope'],
    folder:string,following:boolean,edit?:FixedSource) {
  if (edit) return {selected_sources:[edit]}
  return {
    selected_sources:selected,
    browse_scope:browse,
    current_folder:folder || undefined,
    following_source:following && selected.length===1 && !browse ? true : undefined,
  }
}

// Several turns may refer to one plan. Only the last has live controls.
export function lastPlanTurn(turns:ChatTurn[], id?:string) {
  for (let i=turns.length-1;i>=0;i--) {
    if (turns[i].status==='running' || turns[i].status==='forbidden') continue
    const result=turns[i].result?.organization
    const planId=result?.plan_id ?? result?.plan?.plan_id
    if (planId && (!id || planId===id)) return turns[i]
  }
}

// Same as GET /threads: keep the last 50 and the older turns whose
// controls are still needed. Retire them as soon as they are resolved.
export function upsertChatTurn(turns:ChatTurn[], turn:ChatTurn) {
  const items=turns.filter(item=>item.thread_id===turn.thread_id)
  const task=turn.result?.continuation
  if (task && task.origin_turn_id!==turn.turn_id) {
    const origin=items.findIndex(item=>item.turn_id===task.origin_turn_id)
    if (origin>=0 && items[origin].result?.continuation) {
      const initial=items[origin]
      items[origin]={...initial,result:{...initial.result,continuation:task}}
    }
  }
  const index=items.findIndex(item=>item.turn_id===turn.turn_id)
  if (index<0) items.push(turn)
  else items[index]=turn
  if (items.length<=50) return items
  const latest=lastPlanTurn(items)
  return items.filter((item,i)=>i>=items.length-50 || item===latest ||
    item.status==='edit_preview' && item.result?.proposal?.state==='pending' ||
    item.status==='generation_ready' && item.result?.continuation?.state==='waiting')
}

// An explicit null also guards the first plan in this tab. The ID is only
// a precondition, never an instruction to select a plan from another tab.
export function expectedPlanId(thread:string|undefined, latest:ChatTurn|undefined) {
  if (!thread || latest?.thread_id!==thread) return null
  const receipt=latest.result?.organization
  return receipt?.plan_id ?? receipt?.plan?.plan_id ?? null
}
