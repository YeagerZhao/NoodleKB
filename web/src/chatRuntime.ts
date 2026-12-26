import type { ChatInput, ChatPreset, ChatTurn, LibraryEntry, RetrievalReceipt, TaskStatus, Termination, ToolStep, TraceGoal } from './workbenchChatTransport'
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
export function retrievalLabel({mode,status,complete,reason}:RetrievalReceipt, hasCitations=false, supplementCited=false) {
  if (mode==='overview') return '片段概述 · 只读 PDF 首页或 Markdown 开头。请按引用核对覆盖了哪些资料。'
  if (mode==='hybrid') return complete ? '混合检索：关键词和向量' : '混合检索：部分资料还没有向量索引'
  if (mode==='lexical') return reason==='rewritten_query_local' ? '本次追问使用本地关键词检索' : '向量不可用，本次使用本地关键词检索'
  const evidence={
    matched:mode==='fast' ? '命中相关片段' : '筛选结果支持各个问题',
    partial:supplementCited?'首次检索只覆盖部分问题，回答已引用补查的原文':'首次检索只覆盖部分问题',
    no_results:hasCitations ? '本次检索未命中 · 回答另有原文引用' : '本次检索未命中',
  }
  return [mode==='fast' ? 'Fast · 纯向量检索' : 'Enhanced · 双语混合检索与证据筛选',
    status && evidence[status],complete===false && '部分资料缺少向量索引'].filter(Boolean).join(' · ')
}

export const goalStates:Record<TraceGoal['status'],string> = {
  completed:'已完成',pending:'未执行',waiting:'等待确认或结果',partial:'部分完成',blocked:'受阻',
}
const terminationReasons:Record<Termination,string> = {
  completed:'本轮已完成',waiting:'等待确认或任务结果',partial:'仅完成部分请求',blocked:'暂时无法继续',
  clarification:'需要补充信息',budget_exhausted:'已达到本轮预算上限',no_progress:'未获得新信息，停止重复尝试',
}

type Trace = NonNullable<NonNullable<ChatTurn['result']>['trace']>
export function traceEnding({control,termination}:Trace, fallback:string) {
  const parts=control?.map(({action,selected_by})=>(selected_by==='model'?'模型':'程序')+
    {correct_step:'请求模型修正工具参数',reject_step:'停止执行不合规的工具调用',resume:'从保存回执恢复',rebind_saved:'按已保存版本重新接续',retain:'保留已有回答',clarify:'请求澄清',finish:'选择结束'}[action]) || []
  const reason=termination && terminationReasons[termination]
  if (!(termination==='clarification' && control?.at(-1)?.action==='clarify')) parts.push(reason || fallback)
  return parts.join(' · ')
}

// A search can miss while a page read still supplies evidence for the answer.
export function decisionResult({observation,mode,result}:ToolStep, fallback:string) {
  const {retrieval,citations,sources}=observation || {}
  const parts:string[]=[]
  if (retrieval) {
    const questions=retrieval.questions || []
    const hits={matched:'命中',partial:'部分命中',no_match:'未命中'}
    if (questions.length>1 || (questions.length===1 && mode!=='fast')) {
      parts.push(questions.map(q=>'子问 '+q.id+' '+hits[q.status]).join('，'))
    } else {
      parts.push({matched:mode==='enhanced'?'检索有据':'命中相关片段',partial:'检索部分命中',no_results:'检索未命中'}[retrieval.status])
    }
    const missed=questions.length ? questions.every(q=>q.status==='no_match') : retrieval.status==='no_results'
    if (missed && (citations || sources)) parts.push('原文回读有据')
    if (retrieval.index_complete===false) parts.push('索引不完整')
  }
  if (mode==='gap' && result==='no_matches') parts.push('未补充新证据')
  else if (!(result==='insufficient' && retrieval?.status==='no_results')) parts.push(fallback)
  const limits: Record<string,string> = {opening_only:'仅概览开头', index_incomplete:'索引不完整',
    evidence_budget:'证据超出上下文预算', retrieval_partial:'部分问题缺少证据',
    paragraph_filtered:'已过滤空段或无效引用', answer_partial:'回答仅覆盖部分内容'}
  for(const key of observation?.limitations || []) {
    if(limits[key] && !parts.includes(limits[key])) parts.push(limits[key])
  }
  if(observation?.supplement_cited!=null) parts.push(observation.supplement_cited?'已引用补读原文':'未引用补读原文')
  if (citations!=null) parts.push(citations+' 条依据')
  if (sources!=null) parts.push(sources+' 份来源')
  return parts.join(' · ')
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

// Only cancellation and automatic resume bind an explicit generation turn.
export function continuationInput(turn:ChatTurn, action:'cancel'|'auto', cloud:boolean):ChatInput|undefined {
  const intent=turn.result?.generation, task=turn.result?.continuation
  if (turn.status!=='generation_ready' || !intent || intent.turn_id!==turn.turn_id ||
      task?.state!=='waiting' || task.origin_turn_id!==turn.turn_id ||
      (action!=='cancel' && !(action==='auto' && cloud && task.auto))) return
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
// conversation. Don't choose between two possible jobs.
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

// In projects a validated reader is context. Only an explicit pin narrows search.
export function conversationScope(selected:FixedSource[],browse:ChatInput['browse_scope'],
    folder:string,following:boolean,edit?:FixedSource,projectReading?:FixedSource) {
  if (edit) return {selected_sources:[edit]}
  return {
    selected_sources:selected,
    browse_scope:browse,
    current_folder:folder || undefined,
    reading_source:!selected.length && !browse ? projectReading : undefined,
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
