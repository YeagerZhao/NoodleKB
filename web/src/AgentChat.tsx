import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { SourceFile } from './api'
import { asEvidence, chatTracking, clearChatTracking, getReceipt, getThread, submitChat, trackChat, watchChat } from './workbenchChatTransport'
import type { ChatInput, ChatTurn } from './workbenchChatTransport'
import type { FixedSource } from './readerModel'
import type { Evidence } from './discoveryTransport'
import { Status } from './ui'

const stages: Record<string,string> = {accepted:'已提交',resolving:'正在理解问题',searching:'正在检索选定资料',
  reading:'正在回读固定原页',answering:'正在根据证据回答'}
const states: Record<string,string> = {partial:'部分有据，尚未核对完整',insufficient:'选定资料没有足够证据',
  needs_clarification:'请明确资料、问题或页码',unsupported:'本轮只支持检索、阅读和问答',
  forbidden:'这轮所用的资料已不可访问',interrupted:'本轮执行已中断，可发起新一轮',failed:'本轮未能完成'}
const issues: Record<string,string> = {CHAT_MODEL_UNAVAILABLE:'问答模型未启用或未获得外发许可。',
  CHAT_MODEL_FAILED:'模型服务未完成请求，请稍后重试。',CHAT_MODEL_CONTRACT:'无法验证模型返回的格式。',
  CHAT_MODEL_TIMEOUT:'问答模型响应超时。',CHAT_MODEL_RATE_LIMITED:'问答模型暂时限流，请稍后重试。',
  CHAT_MODEL_INPUT_BUDGET:'本轮超出输入预算，请缩小范围。'}
type Selected = { ref: FixedSource; label: string }
const errorText = (error:unknown) => error instanceof ApiError ? error.message : '连接中断。恢复只找回本轮，不会自动重新发送。'

function Reply({turn,open}:{turn:ChatTurn;open(e:Evidence):void}) {
  const value = turn.result
  const evidence = value?.evidence || []
  const location = (e:Evidence) => e.locator?.page ? '第 '+e.locator.page+' 页' : e.locator?.line_start ?
    '第 '+e.locator.line_start+' 行' : '打开原文'
  return <article className="discover-result" aria-label="一轮资料对话">
    <header className="discover-turn-head"><div className="discover-question">{turn.question ?? '这轮内容不可见'}</div>
      {turn.source_count !== undefined && <div className="discover-attribution">{turn.source_count} 份固定资料</div>}
    </header>
    <div className="discover-reply">
      {turn.status === 'running' && <Status tone="active">{stages[turn.stage] || '等待结果'}</Status>}
      {states[turn.status] && <p role="status">{issues[value?.reason || ''] || states[turn.status]}</p>}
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
      {value?.timing && <details className="answer-sources"><summary>总耗时 {value.timing.total_seconds.toFixed(2)} 秒</summary>
        <ul>{value.timing.stages.map((step,i)=><li key={i}>{stages[step.stage] || step.stage} · {step.seconds.toFixed(2)} 秒</li>)}</ul>
      </details>}
    </div>
  </article>
}

export function AgentChat({source, fixed, open}:{source?:SourceFile;fixed?:FixedSource;open(item:Evidence):void}) {
  const [turns,setTurns]=useState<ChatTurn[]>([])
  const [scope,setScope]=useState<Selected[]>([])
  const [query,setQuery]=useState('')
  const [cloud,setCloud]=useState(false)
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
      setScope(items=>[...items.filter(item=>item.ref.file_id!==file_id),{
        ref:{file_id,revision_id,view_id},label:source.relative_path}])
    } catch (failure) { if (!controller.signal.aborted) setError(errorText(failure)) }
    finally {if(selectOp.current===controller){selectOp.current=null;setSelecting(false)}}
  }
  const disabled=busy || selecting || !scope.length || !query.trim() || Boolean(tracking.current.pending)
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
      setQuery(value=>value.trim()===input.text?'':value)
      await watchChat(turn,signal,show)
    })
  }
  function newThread() {
    if (busy) return
    clearChatTracking();save();retry.current=null;setError('');setTurns([])
  }

  return <>
    <div className="discover-thread-area">
      <div className="discover-thread" role="log" aria-label="资料对话" tabIndex={0} ref={list}
        onScroll={event=>{const el=event.currentTarget;pinned.current=el.scrollHeight-el.scrollTop-el.clientHeight<48}}>
        {!turns.length && <div className="discover-empty"><h3>问这几份资料</h3>
          <p>打开原文后，把它加入本轮范围。回答会附上可点回的出处。</p></div>}
        {turns.map(turn=><Reply key={turn.turn_id} turn={turn} open={open}/>)}
      </div>
    </div>
    <form className="discover-form" ref={form} onSubmit={event=>{
      event.preventDefault(); if(disabled)return
      pinned.current=true
      void send({thread_id:tracking.current.thread ?? null,client_turn_id:crypto.randomUUID(),
        text:query.trim(),selected_sources:scope.map(item=>item.ref),allow_generation_cloud:cloud})
    }}>
      <fieldset className="scope-picker"><legend>本轮资料</legend>
        <div className="scope-actions"><button type="button" disabled={!source?.observed_revision_id||selecting||busy||scope.length>=20}
          onClick={()=>void addCurrent()}>{selecting?'正在核对版本…':'加入当前资料'}</button>
          <button type="button" disabled={busy||!canReconnect} onClick={newThread}>新对话</button></div>
        {!!scope.length && <ul className="agent-scope-list">{scope.map(item=><li key={item.ref.file_id}>
          <span title={item.label}>{item.label}</span><button type="button" aria-label={'移除 '+item.label} disabled={busy}
            onClick={()=>setScope(items=>items.filter(other=>other!==item))}>移除</button></li>)}</ul>}
      </fieldset>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="discover-composer">
        <textarea aria-label="对话问题" rows={2} maxLength={512} value={query} onChange={event=>setQuery(event.target.value)}
          placeholder="基于选定资料提问…" onKeyDown={event=>{
            if (event.key==='Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode!==229) {
              event.preventDefault();if(!disabled)form.current?.requestSubmit()
            }
          }}/>
        <div className="discover-submit"><label className="discover-consent"><input type="checkbox" checked={cloud}
          onChange={event=>setCloud(event.target.checked)}/>允许将问题、相关历史和必要证据发送给问答模型</label>
          <button type="submit" className="primary" disabled={disabled}>发送</button>
        </div>
      </div>
      <div className="scope-actions">
        {busy ? <button type="button" onClick={()=>op.current?.abort()}>停止等待</button> :
          canReconnect && <button type="button" onClick={()=>void operate(restore)}>重新连接</button>}
        {!busy && error && retry.current && cloud && <button type="button" onClick={()=>{
          if(retry.current)void send(retry.current)
        }}>按原请求找回或重试</button>}
      </div>
    </form>
  </>
}
