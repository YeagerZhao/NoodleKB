import { useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { SourceFile } from './api'
import { search, streamAnswer } from './discoveryTransport'
import type { Answer, DiscoverRequest, Evidence, Scope, Tier } from './discoveryTransport'
import { Icon, Segmented } from './ui'
import './discovery.css'

type Mode = 'search' | 'ask'
type Selection = {scope:Scope; label:string}
type Run = {id:number; question:string; scope:string; mode:Mode; status:string; error?:string;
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
    <p className="scope-label">{working ? '正在核对选中文档版本…' : selection?.label || '先选一个范围。切换资料不会改变已发送的范围。'}</p>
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

export function Discovery({owner,hidden,close,source,folder,open}:{
  owner:boolean; hidden:boolean; close():void; source?:SourceFile;folder:string;open(item:Evidence):void
}) {
  const [mode,setMode]=useState<Mode>('search')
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
  const scroll=useRef<HTMLDivElement>(null)
  const closeButton=useRef<HTMLButtonElement>(null)
  const requestRef=useRef<AbortController|null>(null)
  const selectionRef=useRef<AbortController|null>(null)
  const sequence=useRef(0)
  const busy=history.some(item=>item.status && !item.answer && !item.results && !item.error)

  useEffect(()=>()=>{requestRef.current?.abort();selectionRef.current?.abort()},[])
  useEffect(()=>{if (!hidden) closeButton.current?.focus()},[hidden])
  const count=history.length
  useEffect(()=>{
    if (!hidden && scroll.current) scroll.current.scrollTop=scroll.current.scrollHeight
  },[count,hidden])
  useEffect(()=>{
    selectionRef.current?.abort()
    selectionRef.current=null
    setScopeBusy(false)
  },[source?.file_id,source?.observed_revision_id])

  function choose(next:Selection) {
    selectionRef.current?.abort();selectionRef.current=null
    setScopeBusy(false);setSelection(next);setPreflight('')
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
    } catch (err) {
      if (!abort.signal.aborted) {
        setSelection(undefined)
        setPreflight(err instanceof Error ? err.message : '无法确定当前文件版本。')
      }
    } finally {if(selectionRef.current===abort){selectionRef.current=null;setScopeBusy(false)}}
  }
  async function run() {
    const question=query.trim()
    if (!selection || !question || requestRef.current || scopeBusy || (mode==='ask' && !answerCloud)) return
    const effectiveTarget=mode==='ask' ? 'sources' : target
    const effectiveTier=effectiveTarget==='notes' ? 'local' : tier
    if (effectiveTier!=='local' && (!queryCloud || (effectiveTier==='enhanced' && !rerank))) return
    const body:DiscoverRequest={scope:selection.scope,query:question,tier:effectiveTier,target:effectiveTarget,
      allow_query_cloud:effectiveTier!=='local' && queryCloud,allow_rerank_cloud:effectiveTier==='enhanced' && rerank,
      ...(mode==='ask'?{allow_generation_cloud:answerCloud}:{})}
    const id=++sequence.current,abort=new AbortController()
    requestRef.current=abort;setPreflight('')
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
        if (!abort.signal.aborted) update({answer:result,status:''})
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
  return <aside className="discover" id="workbench-discovery" hidden={hidden} aria-label="检索与资料问答"
    onKeyDown={e=>{if(e.key==='Escape'){e.stopPropagation();close()}}}>
    <header className="discover-header">
      <div><h2>检索与问答</h2><p>在选定资料里查找，点出处回原文。</p></div>
      <button type="button" className="quiet-button" ref={closeButton} onClick={close} aria-label="收起检索与问答"><Icon name="close"/>收起</button>
    </header>
    <Segmented<Mode> className="discover-modes" label="查看方式" value={mode} onChange={setMode}
      options={owner?[{value:'search',label:'检索'},{value:'ask',label:'资料问答'}]:[{value:'search',label:'检索'}]}/>
    <div className="discover-thread" ref={scroll} aria-label="检索与问答结果" tabIndex={0}>
      {!history.length && <div className="discover-empty"><h3>从一个问题开始</h3>
        <p>查一个术语，或问某个结论在哪一页。这里不会使用未选中的资料。</p></div>}
      {history.map(item=><article key={item.id} className="discover-result">
        <div className="discover-question">{item.question}</div>
        <div className="discover-attribution">{item.mode==='ask'?'问答':'检索'} · {item.scope}</div>
        {item.status && <p className="discover-progress" role="status">{item.status}</p>}
        {item.error && <p className="error" role="alert">{item.error}</p>}
        {item.results && (item.results.length ? <ul className="search-results">{groupHits(item.results).map(({hit,count},i)=>
          <li key={i}><strong>{hit.title || fileLabel(hit)}</strong><small>{fileLabel(hit)}{count>1 ? ` · ${count} 处匹配同一位置` : ''}</small>
            {hit.text && <p>{hit.text}</p>}
            <EvidenceButton item={hit} onOpen={open} label={hit.note_id?'打开已保存笔记':undefined}/>
          </li>)}</ul> : <p>这个范围没有检索结果。可换个关键词，或主动调整范围。</p>)}
        {item.answer && <div className="answer">
          {item.answer.claims.map((claim,i)=><p key={i}>{claim.text}{claim.citation_ids.map(id=>{
            const hit=item.answer!.citations.find(c=>c.citation_id===id)
            return hit && <EvidenceButton key={id} item={hit} onOpen={open} label={'出处 '+id.slice(1)+' · '+position(hit)}/>
          })}</p>)}
          {!!item.answer.evidence_gaps.length && <div className="answer-gaps"><strong>{item.answer.claims.length?'证据还不能说明':'没有足够证据'}</strong>
            <ul>{item.answer.evidence_gaps.map((gap,i)=><li key={i}>{gap}</li>)}</ul></div>}
        </div>}
      </article>)}
    </div>
    <form className="discover-form" onSubmit={e=>{e.preventDefault();void run()}}>
      <ScopePicker selection={selection} source={source} folder={folder} working={scopeBusy} choose={choose} chooseSource={()=>void chooseSource()}/>
      {preflight && <p role="alert" className="error">{preflight}</p>}
      <div className="discover-options">
        {mode==='search' && <label>类型 <select value={target} onChange={e=>setTarget(e.target.value as typeof target)}>
          <option value="sources">原文</option><option value="notes">已保存笔记标题</option>
        </select></label>}
        {chooseTier && <label>方式 <select value={tier} onChange={e=>{
          setTier(e.target.value as Tier);setQueryCloud(false);setRerank(false)
        }}><option value="local">本地关键词</option>{owner&&<><option value="fast">快速 · 向量</option>
          <option value="enhanced">增强 · 双语混合</option></>}</select></label>}
      </div>
      {chooseTier && tier!=='local' && <label className="discover-consent"><input type="checkbox" checked={queryCloud}
        onChange={e=>setQueryCloud(e.target.checked)}/>
        {tier==='enhanced'?'允许查询发送给向量和翻译服务':'允许查询发送给向量服务'}</label>}
      {chooseTier && tier==='enhanced' && <label className="discover-consent"><input type="checkbox" checked={rerank}
        onChange={e=>setRerank(e.target.checked)}/>允许候选原文片段发送给重排服务</label>}
      {mode==='ask' && <label className="discover-consent"><input type="checkbox" checked={answerCloud}
        onChange={e=>setAnswerCloud(e.target.checked)}/>允许发送证据片段给问答模型</label>}
      <label className="discover-input">{mode==='ask'?'问题':'关键词'}
        <textarea rows={2} required value={query} onChange={e=>setQuery(e.target.value)} maxLength={512}
          placeholder={mode==='ask'?'例如：这份资料如何区分文档和版本？':'输入一个术语或短语'} /></label>
      <div className="discover-submit"><button type="submit" className="primary"
        disabled={busy || scopeBusy || !selection || !query.trim() || !allow}>{mode==='ask'?'开始问答':'查找资料'}</button>
        {busy && <button type="button" onClick={()=>requestRef.current?.abort()}>停止等待</button>}</div>
    </form>
  </aside>
}
