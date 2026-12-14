import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { NoteDigest, SourceFile } from './api'
import { asEvidence, chatTracking, clearChatTracking, decideEdit, getReceipt, getThread, submitChat, trackChat, watchChat } from './workbenchChatTransport'
import type { ChatInput, ChatTurn, GenerationIntent } from './workbenchChatTransport'
import type { FixedSource } from './readerModel'
import type { Evidence } from './discoveryTransport'
import { Status } from './ui'

const stages: Record<string,string> = {accepted:'已提交',resolving:'正在理解问题',searching:'正在检索选定资料',
  reading:'正在回读固定原页',answering:'正在根据证据回答',planning_edit:'正在选择修改步骤',
  reading_section:'正在读取目标小节',preparing_edit:'正在生成改动预览'}
const states: Record<string,string> = {partial:'部分有据，尚未核对完整',insufficient:'选定资料没有足够证据',
  needs_clarification:'请明确资料、问题或页码',unsupported:'暂不支持这个操作',
  no_matches:'没有找到匹配的资料或笔记。',
  forbidden:'这轮所用的资料已不可访问',interrupted:'本轮执行已中断，可发起新一轮',failed:'本轮未能完成'}
const issues: Record<string,string> = {CHAT_EDIT_CLARIFY:'还不能确定要改的单节或缺少有效证据，请说得更具体。',
  CHAT_CONTINUE_PERMISSION:'仅本人启用模型后可接着修改笔记。',
  CHAT_CONTINUE_SCOPE:'请清除目录、全库或多选范围，再指定一份原文。',
  CHAT_CONTINUE_UNSAVED:'上次生成还没有保存回执，请先在底栏检查任务。',
  CHAT_CONTINUE_PENDING:'请先确认或拒绝上一次修改预览。',
  CHAT_CONTINUE_MISSING:'本对话没有对应的已保存笔记。请打开目标笔记，从“更多”发起修改。',
  CHAT_CONTINUE_AMBIGUOUS:'本对话有多篇候选。请打开目标笔记，从“更多”发起修改。',
  NOTE_EXTERNAL_CHANGE:'磁盘上的笔记已变化，请重新核对内容。',
  select_generation_pdf:'请只加入一份已解析的 PDF，再发送“生成笔记”。',
  generation_owner_only:'只有资料库所有者可以发起笔记生成。',
  CHAT_EDIT_SECTION:'请指定一个不含子节、图片或复杂块的正文小节。',
  CHAT_EDIT_NO_CHANGE:'没有需要保存的改动。', CHAT_EDIT_BUDGET:'本轮已达到工具调用上限，没有修改笔记。',
  CHAT_EDIT_REPEAT:'工具动作重复，本轮已停止，没有修改笔记。',
  CHAT_EDIT_SOURCE:'请选择这份笔记对应的同版原文。',CHAT_EDIT_PATCH:'补丁未通过小节或引用校验，没有修改笔记。',
  NOTE_VERSION_CONFLICT:'笔记版本已变，请重新打开后再生成预览。',scope_empty:'这个范围没有可检索的资料。',
  WORKBENCH_SCOPE_CHANGED:'范围或索引已变化，请重新选择后重试。',
  WORKBENCH_INDEX_NOT_READY:'选定的资料还没完成索引。',CHAT_MODEL_UNAVAILABLE:'问答模型未启用或未获得外发许可。',
  VECTOR_INDEX_NOT_READY:'选定资料还没有可用的向量索引。请先建索引或取消云检索。',
  EMBEDDING_NOT_AUTHORIZED:'服务未允许查询向量外发。', EMBEDDING_NOT_CONFIGURED:'未配置向量服务。',
  ENHANCED_NOT_AUTHORIZED:'请先在服务端配置并允许问题规划和正文重排。',
  EVIDENCE_NOT_AUTHORIZED:'服务端尚未允许发送正文判断证据。',
  PLAN_NOT_CONFIGURED:'未配置问题规划服务。',RERANK_NOT_CONFIGURED:'未配置正文重排服务。',
  EVIDENCE_NOT_CONFIGURED:'未配置证据判断服务。',
  CHAT_MODEL_FAILED:'模型服务未完成请求，请稍后重试。',CHAT_MODEL_CONTRACT:'无法验证模型返回的格式。',
  CHAT_MODEL_TIMEOUT:'问答模型响应超时。',CHAT_MODEL_RATE_LIMITED:'问答模型暂时限流，请稍后重试。',
  CHAT_MODEL_INPUT_BUDGET:'本轮超出输入预算，请缩小范围。'}
type Selected = { ref: FixedSource; label: string }
const labels: Record<string,string> = {read_note_section:'读笔记小节',read_source_page:'读原页',
  search_sources:'查原文',propose_note_edit:'提议修改',clarify:'追问',unknown:'未知动作',
  read:'已读取',edit_preview:'已生成预览',no_evidence:'无证据'}
const errorText = (error:unknown) => error instanceof ApiError ? error.message : '连接中断。恢复只找回本轮，不会自动重新发送。'

function Reply({turn,open,decide,blocked,generate,receipt}:{turn:ChatTurn;open(e:Evidence):void;
  decide(action:'confirm'|'reject'):void;blocked:boolean;generate(intent:GenerationIntent):void;receipt?:string}) {
  const value = turn.result
  const intent=value?.generation
  const jobId=intent?.job_id || receipt || null
  const evidence = value?.evidence || []
  const proposal = value?.proposal
  const location = (e:Evidence) => e.locator?.page ? '第 '+e.locator.page+' 页' : e.locator?.line_start ?
    '第 '+e.locator.line_start+' 行' : '打开原文'
  return <article className="discover-result" aria-label="一轮资料对话">
    <header className="discover-turn-head"><div className="discover-question">{turn.question ?? '这轮内容不可见'}</div>
      {turn.source_count !== undefined && <div className="discover-attribution">{turn.source_count} 份固定资料</div>}
    </header>
    <div className="discover-reply">
      {turn.status === 'running' && <Status tone="active">{stages[turn.stage] || '等待结果'}</Status>}
      {states[turn.status] && <p role="status">{issues[value?.reason || ''] || states[turn.status]}</p>}
      {intent && <div>
        <p>{intent.label}</p>
        <p role="status">{jobId ? '任务已受理。进度、草稿和保存结果见任务详情。' : '请在底栏确认预览和保存路径。'}</p>
        <button type="button" disabled={blocked} onClick={()=>generate({...intent,job_id:jobId})}>
          {jobId?'查看生成任务':'查看生成设置'}</button>
      </div>}
      {!!value?.matches?.length && <ul className="agent-matches" aria-label="查找结果">
        {value.matches.map((item,i)=><li key={item.note_revision_id || item.view_id+'-'+i}>
          <button type="button" className="evidence-link" onClick={()=>open(item)}>
            {item.title || item.relative_path || '查看命中'}{item.locator?.page ? ' · '+location(item) : ''}
          </button>
          {item.source_stale && <span className="discover-hint">原文已有新版</span>}
          {item.text && <p>{item.text}</p>}
        </li>)}
      </ul>}
      {proposal && <section aria-label="小节修改预览" className="answer-sources">
        <strong>{proposal.title} · {proposal.heading}</strong>
        <p role="status">{proposal.state==='saved' ? '已保存第 '+proposal.receipt?.version+' 版' :
          proposal.state==='rejected' ? '已拒绝，未改原稿' : '待确认，尚未保存'}</p>
        {proposal.state==='pending' && <>
          <p>原小节</p><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{proposal.before}</pre>
          <p>建议替换为</p><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{proposal.after}</pre>
          <div className="scope-actions">
            <button type="button" disabled={blocked} onClick={()=>decide('confirm')}>确认保存这一节</button>
            <button type="button" disabled={blocked} onClick={()=>decide('reject')}>不采纳</button>
          </div>
        </>}
        {proposal.receipt && evidence[0] && <button type="button" className="evidence-link" onClick={()=>{
          const ref=evidence[0]
          open({file_id:ref.file_id,revision_id:ref.revision_id,view_id:ref.view_id,title:proposal.title,
            note_id:proposal.receipt!.note_id,note_revision_id:proposal.receipt!.revision_id})
        }}>打开已保存笔记</button>}
      </section>}
      {value?.paragraphs?.map((item,i)=><p key={i}>{item.text}{item.evidence_ids.map(id=>{
        const found = evidence.find(e=>e.evidence_id===id)
        if (!found) return null
        const ref = asEvidence(found)
        return <button type="button" className="evidence-link" key={id} onClick={()=>open(ref)}
          title={found.quote}>出处 {evidence.indexOf(found)+1} · {location(ref)}</button>
      })}</p>)}
      {value?.page_only && value.source && <button type="button" className="evidence-link" onClick={()=>open({
          ...value.source!, locator:{page:value.physical_page}})}>打开第 {value.physical_page} 页</button>}
      {evidence.length > 0 && !value?.page_only && <details className="answer-sources"><summary>查看证据片段</summary>
        <ul>{evidence.map((item,i)=><li key={item.evidence_id}><button type="button" className="evidence-link"
          onClick={()=>open(asEvidence(item))}>出处 {i+1} · {location(asEvidence(item))}</button><span>{item.quote}</span></li>)}</ul>
      </details>}
      {value?.trace && <details className="answer-sources"><summary>本轮执行记录</summary>
        <p>工具上限 {value.trace.tool_limit} 步 · 模型调用 {value.trace.model_steps} 次 · 实际发送 {value.trace.model_sends} 次</p>
        <ol>{value.trace.tools.map((tool,i)=><li key={i}>{tool.selected_by==='runtime'?'程序定位':'模型选择'} · {labels[tool.action]} · {labels[tool.result] || issues[tool.result] || tool.result}
          （执行前剩 {tool.remaining_before} 步）</li>)}</ol>
        <p>结束原因 · {labels[value.trace.stop] || issues[value.trace.stop] || value.trace.stop}</p>
        <div style={{overflowWrap:'anywhere'}}>本轮 {turn.turn_id}
          {value.task?.from_turn_id && <div>接续自 {value.task.from_turn_id}</div>}
          {value.task?.job_id && <div>生成任务 {value.task.job_id}</div>}
          {proposal?.receipt?.operation_id && <div>保存操作 {proposal.receipt.operation_id}</div>}
        </div>
      </details>}
      {value?.retrieval && <p className="discover-hint">{value.retrieval.mode==='fast' || value.retrieval.mode==='enhanced'
        ? (value.retrieval.mode==='fast' ? 'Fast · 纯向量检索' : 'Enhanced · 双语混合检索与证据筛选')
          + (value.retrieval.complete===false ? ' · 部分资料缺少向量索引' : '')
          + (value.retrieval.status==='partial' ? ' · 证据仅支持部分问题' : '')
        : value.retrieval.mode==='hybrid'
        ? (value.retrieval.complete ? '混合检索：关键词和向量' : '混合检索：部分资料还没有向量索引')
        : value.retrieval.reason==='rewritten_query_local' ? '本次追问使用本地关键词检索'
        : '向量不可用，本次使用本地关键词检索'}</p>}
      {value?.timing && <details className="answer-sources"><summary>总耗时 {value.timing.total_seconds.toFixed(2)} 秒</summary>
        <ul>{value.timing.stages.map((step,i)=><li key={i}>{stages[step.stage] || step.stage} · {step.seconds.toFixed(2)} 秒</li>)}</ul>
      </details>}
    </div>
  </article>
}

export function AgentChat({source, fixed, folder, owner, cloud, open, editTarget, clearEdit, editing, generate, receipts}:{
  cloud:boolean
  generate(intent:GenerationIntent):void;receipts:Record<string,string>
  source?:SourceFile;fixed?:FixedSource;folder:string;owner:boolean;open(item:Evidence):void;
  editTarget?:{note:NoteDigest;source:FixedSource};clearEdit():void;editing:boolean
}) {
  const [turns,setTurns]=useState<ChatTurn[]>([])
  const [scope,setScope]=useState<Selected[]>([])
  const [browse,setBrowse]=useState<ChatInput['browse_scope']>()
  const [query,setQuery]=useState('')
  const [tier,setTier]=useState<'fast'|'enhanced'>('fast')
  const queryCloud=cloud && !editTarget
  const [busy,setBusy]=useState(false)
  const [selecting,setSelecting]=useState(false)
  const [error,setError]=useState('')
  const op=useRef<AbortController|null>(null)
  const selectOp=useRef<AbortController|null>(null)
  const retry=useRef<ChatInput|null>(null)
  const tracking=useRef(chatTracking())
  const list=useRef<HTMLDivElement|null>(null)
  const pinned=useRef(true)
  const form=useRef<HTMLFormElement|null>(null)
  const [canReconnect,setCanReconnect]=useState(Boolean(tracking.current.pending || tracking.current.thread))

  function save(thread?:string,pending?:string) {
    tracking.current={thread,pending}; trackChat(tracking.current);setCanReconnect(Boolean(thread||pending))
  }
  function show(turn:ChatTurn) {
    setTurns(items=>items.some(item=>item.turn_id===turn.turn_id)
      ? items.map(item=>item.turn_id===turn.turn_id?turn:item) : [...items.slice(-49),turn])
  }
  async function operate(task:(signal:AbortSignal)=>Promise<void>) {
    if (op.current) return
    const controller=new AbortController(); op.current=controller;setBusy(true);setError('')
    try { await task(controller.signal) }
    catch (failure) {
      if (!controller.signal.aborted) {
        if (failure instanceof ApiError && [401,403].includes(failure.status)) setTurns([])
        setError(errorText(failure))
      }
    } finally { if (op.current===controller) {op.current=null;setBusy(false)} }
  }
  async function restore(signal:AbortSignal) {
    const {pending,thread}=tracking.current
    let current:ChatTurn|undefined
    if (pending) {
      try { current=await getReceipt(pending,signal) }
      catch (failure) {
        if (!(failure instanceof ApiError && failure.status===404)) throw failure
        // Never replay a POST implicitly after refresh; the original may still arrive.
        setError('还没找到上一次发送的回执。可以重新连接；请不要另发同一个问题。')
      }
    }
    signal.throwIfAborted()
    const threadId=current?.thread_id || thread
    if (threadId) {
      const history=await getThread(threadId,signal)
      signal.throwIfAborted();setTurns(history.turns)
      current=current ? history.turns.find(turn=>turn.turn_id===current?.turn_id) || current :
        pending ? undefined : history.turns.find(turn=>turn.status==='running')
    }
    if (current) {
      save(current.thread_id);retry.current=null
      setQuery(value=>value.trim()===current?.question?'':value)
      await watchChat(current,signal,show)
    }
  }
  useEffect(()=>{
    void operate(restore)
    return ()=>{op.current?.abort();op.current=null;selectOp.current?.abort()}
    // Restore by opaque IDs only on entry to this pane.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[])
  useEffect(()=>{if(pinned.current && list.current)list.current.scrollTop=list.current.scrollHeight},[turns,busy])
  useEffect(()=>{selectOp.current?.abort();selectOp.current=null;setSelecting(false)},
    [source?.file_id,source?.observed_revision_id,fixed?.view_id])

  async function addCurrent() {
    if (!source?.observed_revision_id || selectOp.current) return
    const controller=new AbortController();selectOp.current=controller;setSelecting(true);setError('')
    try {
      const read=await api.source(source.file_id,source.observed_revision_id,
        source.relative_path.toLowerCase().endsWith('.pdf'),controller.signal,fixed?.view_id)
      controller.signal.throwIfAborted()
      const {file_id,revision_id,view_id}=read
      setBrowse(undefined)
      setScope(items=>[...items.filter(item=>item.ref.file_id!==file_id),{
        ref:{file_id,revision_id,view_id},label:source.relative_path}])
    } catch (failure) { if (!controller.signal.aborted) setError(errorText(failure)) }
    finally {if(selectOp.current===controller){selectOp.current=null;setSelecting(false)}}
  }
  const canContinue=owner && cloud && !editing && !browse && scope.length<=1 && turns.some(turn=>
    turn.result?.proposal?.state==='saved' || turn.result?.generation?.job_id || receipts[turn.turn_id])
  const disabled=busy || selecting || (editTarget ? editing || !cloud : !scope.length && !browse && !canContinue) || !query.trim() || Boolean(tracking.current.pending)
  async function send(input:ChatInput) {
    await operate(async signal=>{
      retry.current=input
      save(input.thread_id || undefined,input.client_turn_id)
      const turn=await submitChat(input,signal).catch(failure=>{
        if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
          retry.current=null;save(input.thread_id || undefined)
        }
        throw failure
      })
      signal.throwIfAborted()
      retry.current=null;save(turn.thread_id);show(turn)
      if (input.edit_target) clearEdit()
      setQuery(value=>value.trim()===input.text?'':value)
      const final=await watchChat(turn,signal,show)
      if (final.result?.generation && owner && !editing) generate(final.result.generation)
    })
  }
  function newThread() {
    if (busy) return
    clearChatTracking();save();retry.current=null;setError('');setTurns([]);clearEdit()
  }

  return <>
    <div className="discover-thread-area">
      <div className="discover-thread" role="log" aria-label="资料对话" tabIndex={0} ref={list}
        onScroll={event=>{const el=event.currentTarget;pinned.current=el.scrollHeight-el.scrollTop-el.clientHeight<48}}>
        {!turns.length && <div className="discover-empty"><h3>查找或提问</h3>
          <p>先选资料范围。查找会列出命中，问答会附上出处。</p>
          {owner && <p>加入一份 PDF，发送“生成笔记”，再到底栏确认。</p>}</div>}
        {turns.map(turn=><Reply key={turn.turn_id} turn={turn} open={open} blocked={busy || editing || !owner}
          generate={generate} receipt={receipts[turn.turn_id]}
          decide={decision=>void operate(async signal=>{
            const proposal=turn.result?.proposal
            if (proposal) show(await decideEdit(turn.turn_id,proposal.digest,decision,signal))
          })}/>)}
      </div>
    </div>
    <form className="discover-form" ref={form} onSubmit={event=>{
      event.preventDefault(); if(disabled)return
      pinned.current=true
      void send({thread_id:tracking.current.thread ?? null,client_turn_id:crypto.randomUUID(),
        text:query.trim(),selected_sources:editTarget ? [editTarget.source] : scope.map(item=>item.ref),
        browse_scope:editTarget ? undefined : browse,allow_generation_cloud:cloud,
        allow_query_cloud:queryCloud,
        preset:queryCloud ? tier : undefined,
        allow_rerank_cloud:queryCloud && tier==='enhanced',
        edit_target:editTarget ? {note_id:editTarget.note.note_id,revision_id:editTarget.note.revision_id} : undefined})
    }}>
      {editTarget && <p className="discover-hint">本轮拟修改：{editTarget.note.title}。只使用同版原文，保存前会让你看差异。
        {' '}<button type="button" disabled={busy} onClick={clearEdit}>取消修改任务</button></p>}
      {!editTarget && <fieldset className="scope-picker"><legend>本轮资料</legend>
        <div className="scope-actions"><button type="button" disabled={!source?.observed_revision_id||selecting||busy||scope.length>=20}
          onClick={()=>void addCurrent()}>{selecting?'正在核对版本…':'加入当前资料'}</button>
          {folder && <button type="button" disabled={busy || selecting}
            onClick={()=>{setScope([]);setBrowse({kind:'folder',folder})}}>在当前文件夹中查</button>}
          <button type="button" disabled={busy || selecting}
            onClick={()=>{setScope([]);setBrowse({kind:'all'})}}>选择全库</button>
          <button type="button" disabled={busy||!canReconnect} onClick={newThread}>新对话</button></div>
        {browse && <p className="discover-hint">范围：{browse.kind==='all'?'全库':browse.folder}
          {' '}<button type="button" disabled={busy} onClick={()=>setBrowse(undefined)}>清除范围</button></p>}
        {!!scope.length && <ul className="agent-scope-list">{scope.map(item=><li key={item.ref.file_id}>
          <span title={item.label}>{item.label}</span><button type="button" aria-label={'移除 '+item.label} disabled={busy}
            onClick={()=>setScope(items=>items.filter(other=>other!==item))}>移除</button></li>)}</ul>}
        {canContinue && <p className="discover-hint">保存后可说“把刚才那篇的第二节改短”。按正文二级标题计数，确认后才写入。{!scope.length && '其他问题请先选资料。'}</p>}
      </fieldset>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="discover-composer">
        <textarea aria-label="对话问题" rows={2} maxLength={512} value={query} onChange={event=>setQuery(event.target.value)}
          placeholder="例如：找 RBF 核的笔记，或解释它的作用…" onKeyDown={event=>{
            if (event.key==='Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode!==229) {
              event.preventDefault();if(!disabled)form.current?.requestSubmit()
            }
          }}/>
        <div className="discover-submit">
          {cloud && !editTarget && <label className="discover-consent">取证方式
            <select value={tier} disabled={busy} onChange={e=>setTier(e.target.value as typeof tier)}>
              <option value="fast">Fast · 向量</option>
              <option value="enhanced">Enhanced · 双语混合</option>
            </select></label>}
          {!cloud && <span className="discover-hint">仅本地查找与阅读，未启用云模型</span>}
          <button type="submit" className="primary" disabled={disabled}>发送</button>
        </div>
      </div>
      <div className="scope-actions">
        {busy ? <button type="button" onClick={()=>op.current?.abort()}>停止等待</button> :
          canReconnect && <button type="button" onClick={()=>void operate(restore)}>重新连接</button>}
        {!busy && error && retry.current && (!retry.current.allow_generation_cloud || cloud) && <button type="button" onClick={()=>{
          if(retry.current)void send(retry.current)
        }}>按原请求找回或重试</button>}
      </div>
    </form>
  </>
}
