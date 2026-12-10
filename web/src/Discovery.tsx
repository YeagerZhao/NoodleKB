import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { SourceFile } from './api'
import { search, streamAnswer } from './discoveryTransport'
import type { Answer, DiscoverRequest, Evidence, Scope, Tier } from './discoveryTransport'
import { Icon, Segmented, Status } from './ui'
import { AgentChat } from './AgentChat'
import { chatTracking } from './workbenchChatTransport'
import type { FixedSource } from './readerModel'
import './discovery.css'

type Mode = 'search' | 'ask' | 'agent'
type LegacyMode = Exclude<Mode,'agent'>
type Selection = {scope:Scope; label:string}
type Run = {id:number; question:string; scope:string; mode:LegacyMode; status:string; error?:string;
  results?:Evidence[]; answer?:Answer}

const stageText={searching:'正在检索选定的资料',reading:'正在回读固定证据',generating:'正在整理答案',verifying:'正在核对引用'}
const position=(e:Evidence)=>e.locator?.page ? '第 '+e.locator.page+' 页'
  : e.locator?.line_start ? '第 '+e.locator.line_start+' 行' : '打开笔记'
const fileLabel=(e:Evidence)=>e.relative_path || e.title || '原文'

function ScopePicker({selection,source,folder,working,choose,chooseSource}:{
  selection?:Selection; source?:SourceFile; folder:string; working:boolean
  choose(next:Selection):void; chooseSource():void
}) {
  return <fieldset className="scope-picker">
    <legend>检索范围</legend>
    <div className="scope-actions">
      <button type="button" disabled={!source?.observed_revision_id || working} aria-pressed={selection?.scope.kind==='source' &&
        selection.scope.file_id===source?.file_id} onClick={chooseSource}>当前资料</button>
      <button type="button" disabled={!folder} aria-pressed={selection?.scope.kind==='folder' && selection.scope.folder===folder}
        onClick={()=>choose({scope:{kind:'folder',folder},label:'文件夹 / '+folder})}>当前文件夹</button>
      <button type="button" aria-pressed={selection?.scope.kind==='all'}
        onClick={()=>choose({scope:{kind:'all'},label:'全库 · 仅有权访问的资料'})}>全库</button>
    </div>
    <p className="scope-label">{working ? '正在核对选中文档版本…' : '换资料不会改变已发送的问题范围。'}</p>
  </fieldset>
}

function groupHits(results:Evidence[]) {
  const groups=new Map<string,{hit:Evidence; count:number}>()
  for (const hit of results) {
    const key=hit.note_id ? hit.note_id + ':' + hit.note_revision_id :
      [hit.file_id,hit.revision_id,hit.view_id,hit.locator?.page,hit.locator?.line_start,
        hit.locator?.line_end].join(':')
    const first=groups.get(key)
    if(first)first.count++
    else groups.set(key,{hit,count:1})
  }
  return [...groups.values()]
}

function EvidenceButton({item,onOpen,label}:{
  item:Evidence; onOpen(item:Evidence):void; label?:string
}) {
  return <button className="evidence-link" type="button" onClick={()=>onOpen(item)}
    title={fileLabel(item)}>{label || position(item)}</button>
}

function AnswerBody({answer,open,inspect}:{answer:Answer;open(item:Evidence):void;inspect():void}) {
  return <div className="answer">
    {answer.claims.map((claim,i)=><p key={i}>{claim.text}{claim.citation_ids.map(id=>{
      const hit=answer.citations.find(c=>c.citation_id===id)
      return hit && <EvidenceButton key={id} item={hit} onOpen={open} label={'出处 '+id.slice(1)+' · '+position(hit)}/>
    })}</p>)}
    {!!answer.evidence_gaps.length && <div className="answer-gaps">
      <strong>{answer.claims.length?'仍有待核实的地方':'没有足够证据'}</strong>
      <ul>{answer.evidence_gaps.map((gap,i)=><li key={i}>{gap}</li>)}</ul>
    </div>}
    {answer.citations.length>0 && <details className="answer-sources" onToggle={e=>{if(e.currentTarget.open)inspect()}}>
      <summary>全部出处 <span>{answer.citations.length}</span></summary>
      <ul>{answer.citations.map((item,i)=><li key={item.citation_id || i}>
        <span>{fileLabel(item)}</span><EvidenceButton item={item} onOpen={open}/>
      </li>)}</ul>
    </details>}
  </div>
}

function Turn({item,open,inspect}:{item:Run;open(item:Evidence):void;inspect():void}) {
  return <article className="discover-result" aria-label={item.mode==='ask'?'一轮问答':'一轮检索'}>
    <header className="discover-turn-head">
      <div className="discover-question">{item.question}</div>
      <div className="discover-attribution"><Icon name="folder" size={13}/>{item.scope}</div>
    </header>
    <div className="discover-reply">
      <div className="discover-reply-label"><Icon name={item.mode==='ask'?'book':'search'} size={16}/>
        {item.mode==='ask'?'资料回答':'检索结果'}</div>
      {item.status && <div className="discover-progress" role="status"><Status tone="active">{item.status}</Status></div>}
      {item.error && <p className="error" role="alert">{item.error}</p>}
      {item.results && (item.results.length ? <ul className="search-results">{groupHits(item.results).map(({hit,count},i)=>
        <li key={i}><strong>{hit.title || fileLabel(hit)}</strong>
          <small>{fileLabel(hit)}{count>1 ? ' · '+count+' 处匹配' : ''}</small>
          {hit.text && <p>{hit.text}</p>}
          <EvidenceButton item={hit} onOpen={open} label={hit.note_id?'打开已保存笔记':undefined}/>
        </li>)}</ul> : <p>这个范围没有检索结果。可换个关键词，或调整范围。</p>)}
      {item.answer && <AnswerBody answer={item.answer} open={open} inspect={inspect}/>}
    </div>
  </article>
}

export function Discovery({owner,hidden,close,source,fixed,folder,open}:{
  owner:boolean; hidden:boolean; close():void; source?:SourceFile;fixed?:FixedSource;folder:string;open(item:Evidence):void
}) {
  const [mode,setMode]=useState<Mode>(()=>owner?(chatTracking().thread || chatTracking().pending?'agent':'ask'):'search')
  const [selection,setSelection]=useState<Selection>()
  const [tier,setTier]=useState<Tier>('local')
  const [target,setTarget]=useState<'sources'|'notes'>('sources')
  const [query,setQuery]=useState('')
  const [queryCloud,setQueryCloud]=useState(false)
  const [rerank,setRerank]=useState(false)
  const [answerCloud,setAnswerCloud]=useState(false)
  const [scopeBusy,setScopeBusy]=useState(false)
  const [preflight,setPreflight]=useState('')
  const [history,setHistory]=useState<Run[]>([])
  const [pinned,setPinned]=useState(true)
  const pinnedRef=useRef(true)
  const scroll=useRef<HTMLDivElement>(null)
  const scopeDetails=useRef<HTMLDetailsElement>(null)
  const form=useRef<HTMLFormElement>(null)
  const closeButton=useRef<HTMLButtonElement>(null)
  const requestRef=useRef<AbortController|null>(null)
  const selectionRef=useRef<AbortController|null>(null)
  const sequence=useRef(0)
  const busy=history.some(item=>item.status && !item.answer && !item.results && !item.error)

  useEffect(()=>()=>{requestRef.current?.abort();selectionRef.current?.abort()},[])
  useEffect(()=>{if (!hidden) closeButton.current?.focus()},[hidden])
  function followLatest() {
    pinnedRef.current=true;setPinned(true)
    if(scroll.current)scroll.current.scrollTop=scroll.current.scrollHeight
  }
  useLayoutEffect(()=>{
    if(!hidden && pinnedRef.current && scroll.current)scroll.current.scrollTop=scroll.current.scrollHeight
  },[history,hidden])
  function rememberScroll() {
    const el=scroll.current
    if(!el)return
    const next=el.scrollHeight-el.clientHeight-el.scrollTop<=48
    pinnedRef.current=next;setPinned(next)
  }
  useEffect(()=>{
    selectionRef.current?.abort()
    selectionRef.current=null
    setScopeBusy(false)
  },[source?.file_id,source?.observed_revision_id])

  function choose(next:Selection) {
    selectionRef.current?.abort();selectionRef.current=null
    setScopeBusy(false);setSelection(next);setPreflight('')
    if(scopeDetails.current)scopeDetails.current.open=false
  }
  async function chooseSource() {
    if (!source?.observed_revision_id) return
    selectionRef.current?.abort()
    const abort=new AbortController(); selectionRef.current=abort
    setPreflight('');setScopeBusy(true)
    try {
      const value=await api.source(source.file_id,source.observed_revision_id,
        source.relative_path.toLowerCase().endsWith('.pdf'),abort.signal)
      if (abort.signal.aborted || selectionRef.current!==abort) return
      setSelection({label:'原文 / '+source.relative_path,
        scope:{kind:'source',file_id:value.file_id,revision_id:value.revision_id,view_id:value.view_id}})
      if(scopeDetails.current)scopeDetails.current.open=false
    } catch (err) {
      if (!abort.signal.aborted) {
        setSelection(undefined)
        setPreflight(err instanceof Error ? err.message : '无法确定当前文件版本。')
      }
    } finally {if(selectionRef.current===abort){selectionRef.current=null;setScopeBusy(false)}}
  }
  async function run() {
    const question=query.trim()
    if (mode==='agent' || !selection || !question || requestRef.current || scopeBusy || (mode==='ask' && !answerCloud)) return
    const effectiveTarget=mode==='ask' ? 'sources' : target
    const effectiveTier=effectiveTarget==='notes' ? 'local' : tier
    if (effectiveTier!=='local' && (!queryCloud || (effectiveTier==='enhanced' && !rerank))) return
    const body:DiscoverRequest={scope:selection.scope,query:question,tier:effectiveTier,target:effectiveTarget,
      allow_query_cloud:effectiveTier!=='local' && queryCloud,allow_rerank_cloud:effectiveTier==='enhanced' && rerank,
      ...(mode==='ask'?{allow_generation_cloud:answerCloud}:{})}
    const id=++sequence.current,abort=new AbortController()
    requestRef.current=abort;setPreflight('');followLatest()
    setHistory(items=>[...items.slice(-15),{id,question,scope:selection.label,mode,status:'连接资料服务…'}])
    const update=(patch:Partial<Run>)=>setHistory(items=>items.map(entry=>entry.id===id?{...entry,...patch}:entry))
    try {
      if (mode==='search') {
        const found=await search(body,abort.signal)
        if (!abort.signal.aborted) update({results:found.results,status:''})
      } else {
        const result=await streamAnswer(body,abort.signal,stage=>{
          if(!abort.signal.aborted) update({status:stageText[stage]})
        })
        if (!abort.signal.aborted) {
          update({answer:result,status:''})
          setQuery(current=>current.trim()===question?'':current)
        }
      }
    } catch (err) {
      update({status:'',error:abort.signal.aborted ? '已停止等待；服务端可能仍在完成本次请求。' :
        err instanceof ApiError ? err.message : '连接中断或服务未返回完整响应。未自动重发。'})
      if (err instanceof ApiError && err.code==='WORKBENCH_SCOPE_CHANGED') {
        // Don't invalidate a different scope selected while this request ran.
        setSelection(active=>active===selection?undefined:active)
      }
    } finally {if(requestRef.current===abort)requestRef.current=null}
  }
  const chooseTier=mode==='ask' || target==='sources'
  const allow=(!chooseTier || tier==='local' || (queryCloud && (tier!=='enhanced' || rerank))) &&
    (mode!=='ask' || answerCloud)
  const disabled=busy || scopeBusy || !selection || !query.trim() || !allow
  return <aside className="discover" id="workbench-discovery" hidden={hidden} aria-label="检索与资料问答"
    onKeyDown={e=>{if(e.key==='Escape'){e.stopPropagation();close()}}}>
    <header className="discover-header">
      <div className="discover-heading"><span className="discover-mark"><Icon name="book" size={19}/></span>
        <div><h2>资料助手</h2><p>只使用你选定的资料</p></div>
      </div>
      <button type="button" className="quiet-button discover-close" ref={closeButton} onClick={close}
        title="收起检索与问答" aria-label="收起检索与问答"><Icon name="close"/></button>
      <Segmented<Mode> className="discover-modes" label="查看方式" value={mode} onChange={setMode}
        options={owner?[{value:'ask',label:'资料问答'},{value:'agent',label:'多轮问答'},{value:'search',label:'检索'}]:[{value:'search',label:'检索'}]}/>
    </header>
    {mode==='agent' ? <AgentChat source={source} fixed={fixed} open={open}/> : <>
    <div className="discover-thread-area">
      <div className="discover-thread" ref={scroll} role="log" aria-label="检索与问答结果" tabIndex={0}
        onScroll={rememberScroll}>
        {!history.length && <div className="discover-empty"><Icon name={mode==='ask'?'chat':'search'} size={22}/>
          <h3>{mode==='ask'?'问手头这份资料':'找一段原文'}</h3>
          <p>{mode==='ask'?'问一个具体问题。答案旁会列出能跳回去的出处。':'可以查原文关键词，也可以按标题找已保存的笔记。'}</p>
          {!selection && <button type="button" onClick={()=>{if(scopeDetails.current)scopeDetails.current.open=true}}>
            选择范围</button>}
        </div>}
        {history.map(item=><Turn key={item.id} item={item} open={open} inspect={()=>{pinnedRef.current=false;setPinned(false)}}/>)}
      </div>
      {!pinned && history.length>0 && <button type="button" className="discover-latest" onClick={followLatest}>回到最新结果</button>}
    </div>
    <form ref={form} className="discover-form" onSubmit={e=>{e.preventDefault();void run()}}>
      <div className="discover-form-tools">
        <details className="discover-option" ref={scopeDetails}>
          <summary aria-label="检索范围"><Icon name="folder" size={15}/>
            <span title={selection?.label}>{selection?.label || '选择范围'}</span><span aria-hidden="true">⌄</span>
          </summary>
          <ScopePicker selection={selection} source={source} folder={folder} working={scopeBusy} choose={choose}
            chooseSource={()=>void chooseSource()}/>
        </details>
        <details className="discover-option discover-tier">
          <summary aria-label="检索设置"><Icon name="search" size={14}/>
            {mode==='search' && target==='notes'?'笔记标题':tier==='local'?'本地词法':tier==='fast'?'快速向量':'增强检索'}
            <span aria-hidden="true">⌄</span>
          </summary>
          <div className="discover-options">
            {mode==='search' && <label>类型 <select value={target} onChange={e=>setTarget(e.target.value as typeof target)}>
              <option value="sources">原文</option><option value="notes">已保存笔记标题</option>
            </select></label>}
            {chooseTier && <label>方式 <select value={tier} onChange={e=>{
              setTier(e.target.value as Tier);setQueryCloud(false);setRerank(false)
            }}><option value="local">本地关键词</option>{owner&&<><option value="fast">快速 · 向量</option>
              <option value="enhanced">增强 · 双语混合</option></>}</select></label>}
          </div>
        </details>
      </div>
      {preflight && <p role="alert" className="error">{preflight}</p>}
      {chooseTier && tier!=='local' && <label className="discover-consent"><input type="checkbox" checked={queryCloud}
        onChange={e=>setQueryCloud(e.target.checked)}/>
        {tier==='enhanced'?'允许查询发送给向量和翻译服务':'允许查询发送给向量服务'}</label>}
      {chooseTier && tier==='enhanced' && <label className="discover-consent"><input type="checkbox" checked={rerank}
        onChange={e=>setRerank(e.target.checked)}/>允许候选原文片段发送给重排服务</label>}
      <div className="discover-composer">
        <textarea aria-label={mode==='ask'?'问题':'关键词'} rows={2} required
          value={query} onChange={e=>setQuery(e.target.value)} maxLength={512}
          placeholder={mode==='ask'?'问这份资料里的一个问题…':'输入术语、短语或笔记标题'}
          onKeyDown={e=>{
            if (e.key==='Enter' && !e.shiftKey && !e.nativeEvent.isComposing && e.nativeEvent.keyCode!==229) {
              e.preventDefault()
              if(!disabled)form.current?.requestSubmit()
            }
          }} />
        <div className="discover-submit">
          {mode==='ask' ? <label className="discover-consent">
            <input type="checkbox" checked={answerCloud} onChange={e=>setAnswerCloud(e.target.checked)}/>
            允许发送证据片段给问答模型
          </label> : <span className="discover-hint">Enter 查找</span>}
          <button type="submit" className="primary" disabled={disabled}>{mode==='ask'?'开始问答':'查找资料'}</button>
          {busy && <button type="button" onClick={()=>requestRef.current?.abort()}>停止等待</button>}
        </div>
      </div>
    </form>
    </>}
  </aside>
}
