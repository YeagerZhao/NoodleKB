import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { KeyboardEvent } from 'react'
import { api, ApiError } from './api'
import type { SourceFile } from './api'
import { search } from './discoveryTransport'
import type { DiscoverRequest, Evidence, Scope, Tier } from './discoveryTransport'
import { canOpen, isPdf } from './LibraryHome'
import type { FixedSource } from './readerModel'
import { Icon, Segmented } from './ui'
import './discovery.css'
import './search.css'

type Target = DiscoverRequest['target']
type SearchOptions = {query:string; scopeKey:string; target:Target; tier:Tier}
type Run = SearchOptions & {label:string; results:Evidence[]; epoch:number}
type SearchRange = {key:string; label:string} & (
  {file:SourceFile; fixed?:FixedSource} | {scope:Scope}
)

const position=(e:Evidence)=>e.locator?.page ? '第 '+e.locator.page+' 页'
  : e.locator?.line_start ? '第 '+e.locator.line_start+' 行' : e.note_id ? '已保存笔记' : '原文'

function fileRange(file:SourceFile,fixed?:FixedSource):SearchRange {
  return {key:[file.file_id,file.observed_revision_id,fixed?.view_id].join(':'),label:file.relative_path,file,fixed}
}

async function resolveScope(range:SearchRange,signal:AbortSignal):Promise<Scope> {
  if ('scope' in range) return range.scope
  const {file,fixed}=range
  if (!file.observed_revision_id) throw new Error('请重新选择已解析的资料。')
  const {file_id,revision_id,view_id}=fixed ?? await api.source(file.file_id,file.observed_revision_id,isPdf(file),signal)
  if (file_id!==file.file_id || revision_id!==file.observed_revision_id || !view_id) {
    throw new Error('资料版本已变化，请重新选择范围。')
  }
  return {kind:'source',file_id,revision_id,view_id}
}

export function Discovery({cloud,hidden,close,source,fixed,folder,files,open,notesEpoch,sourcesEpoch,project}:{
  project?:string
  notesEpoch:number; sourcesEpoch:number
  cloud:boolean; hidden:boolean; close():void; source?:SourceFile; fixed?:FixedSource;
  folder:string; files:SourceFile[]; open(item:Evidence):void
}) {
  const [query,setQuery]=useState('')
  const [scopeKey,setScopeKey]=useState(project ? 'folder:'+folder : 'all')
  const [target,setTarget]=useState<Target>('sources')
  const [tier,setTier]=useState<Tier>('local')
  const [history,setHistory]=useState<Run[]>([])
  const [active,setActive]=useState(0)
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const dialog=useRef<HTMLDialogElement>(null)
  const input=useRef<HTMLInputElement>(null)
  const list=useRef<HTMLDivElement>(null)
  const request=useRef<AbortController|null>(null)
  const current=source && canOpen(source) ? fileRange(source,fixed) : undefined
  const ranges:SearchRange[]=project ? [] : [{key:'all',label:'全库',scope:{kind:'all'}}]
  if (folder) ranges.push({key:'folder:'+folder,label:project ? '项目 · '+project : '当前文件夹 · '+folder,scope:{kind:'folder',folder}})
  if (current) ranges.push({...current,label:'当前资料 · '+current.label})
  const documents=files.filter(canOpen).map(file=>fileRange(file)).filter(item=>item.key!==current?.key)
  const range=ranges.find(item=>item.key===scopeKey) ?? documents.find(item=>item.key===scopeKey)
  const effectiveTier=target==='notes' ? 'local' : tier
  const question=query.trim()
  const index=history.findIndex(item=>item.query===question && item.scopeKey===scopeKey &&
    item.target===target && item.tier===effectiveTier)
  // Keep recent queries, but never let Enter open old hits after a save or sync.
  // A request finishing after the change still carries the epoch it started in.
  const epoch=target==='notes' ? notesEpoch : sourcesEpoch
  const stale=index!==-1 && history[index].epoch!==epoch
  const result=range && !busy && !error && !stale ? history[index] : undefined
  const hits=result?.results ?? []
  const disabled=busy || !question || !range || (effectiveTier!=='local' && !cloud)

  useLayoutEffect(()=>{
    const modal=dialog.current
    if (!modal || hidden) return
    modal.showModal()
    input.current?.focus()
    input.current?.select()
    return ()=>modal.close()
  },[hidden])
  useEffect(()=>()=>request.current?.abort(),[])
  useEffect(()=>{
    if (!hidden) list.current?.children[active]?.scrollIntoView({block:'nearest'})
  },[active,result,hidden])

  function resetCursor() {
    setError('')
    setActive(0)
    if (list.current) list.current.scrollTop=0
  }
  function restore(run:Run) {
    setQuery(run.query)
    setScopeKey(run.scopeKey)
    setTier(run.tier)
    setTarget(run.target)
    resetCursor()
    input.current?.focus()
  }
  async function run() {
    if (disabled || request.current || !range) return
    const controller=new AbortController()
    request.current=controller
    resetCursor()
    setBusy(true)
    try {
      const scope=await resolveScope(range,controller.signal)
      controller.signal.throwIfAborted()
      const response=await search({scope,query:question,tier:effectiveTier,target,
        allow_query_cloud:effectiveTier!=='local' && cloud,allow_rerank_cloud:effectiveTier==='enhanced' && cloud},controller.signal)
      controller.signal.throwIfAborted()
      const next:Run={query:question,scopeKey,target,tier:effectiveTier,label:range.label,results:response.results,epoch}
      setHistory(items=>[next,...items.filter((_,i)=>i!==index)].slice(0,16))
      input.current?.focus()
    } catch (failure) {
      setError(controller.signal.aborted ? '已停止等待，服务端可能仍在完成本次请求。' :
        failure instanceof ApiError ? failure.message : failure instanceof TypeError || failure instanceof DOMException ?
        '连接中断或超时，请稍后重试。' : failure instanceof Error ? failure.message : '检索失败，请稍后重试。')
    } finally {
      request.current=null
      setBusy(false)
    }
  }
  function onKey(event:KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing || event.nativeEvent.keyCode===229) return
    if (event.key==='Enter') {
      event.preventDefault()
      if (hits[active]) open(hits[active])
      else void run()
    } else if (hits.length && (event.key==='ArrowDown' || event.key==='ArrowUp')) {
      event.preventDefault()
      setActive((active+(event.key==='ArrowDown'?1:-1)+hits.length)%hits.length)
    }
  }
  return <dialog id="workbench-home-search" ref={dialog} className="library-search" aria-label="搜索资料"
    onCancel={event=>{event.preventDefault();close()}}
    onClick={event=>{
      if (event.target!==event.currentTarget) return
      const rect=event.currentTarget.getBoundingClientRect()
      if (event.clientX<rect.left || event.clientX>rect.right || event.clientY<rect.top || event.clientY>rect.bottom) close()
    }}>
    <div className="search-layout">
      <div className="search-keywords">
        <Icon name="search" size={20}/>
        <input ref={input} aria-label="关键词" role="combobox" aria-autocomplete="none"
          aria-controls="search-results" aria-expanded={hits.length>0}
          aria-activedescendant={hits[active]?'search-hit-'+active:undefined}
          placeholder={target==='notes'?'搜索笔记标题或正文':'搜索原文内容'} value={query} maxLength={512}
          readOnly={busy} onChange={event=>{setQuery(event.currentTarget.value);resetCursor()}} onKeyDown={onKey}/>
        {busy ? <button onClick={()=>request.current?.abort()}>停止等待</button> :
          <button className="primary" disabled={disabled} onClick={()=>void run()}>{result?'重新搜索':'搜索'}</button>}
        <button className="quiet-button" aria-label="关闭搜索" title="关闭搜索 (Esc)" onClick={close}><Icon name="close"/></button>
      </div>
      <div className="search-controls">
        <Segmented<Target> label="搜索类型" value={target} onChange={value=>{if(!busy){setTarget(value);resetCursor()}}}
          options={[{value:'sources',label:'原文',disabled:busy},{value:'notes',label:'已保存笔记',disabled:busy}]}/>
        <select aria-label="检索范围" value={scopeKey} title={range?.label} disabled={busy}
          onChange={event=>{setScopeKey(event.currentTarget.value);resetCursor()}}>
          {!range && <option value={scopeKey} disabled>请重选范围</option>}
          {ranges.map(option=><option key={option.key} value={option.key}>{option.label}</option>)}
          {documents.length>0 && <optgroup label="已加载的可读资料">
            {documents.map(item=><option key={item.key} value={item.key}>{item.label}</option>)}
          </optgroup>}
        </select>
        {target==='sources' && <select aria-label="检索方式" value={tier} disabled={busy}
          onChange={event=>{setTier(event.currentTarget.value as Tier);resetCursor()}}>
          <option value="local">本地关键词</option>
          {cloud && <><option value="fast">Fast · 向量</option><option value="enhanced">Enhanced · 双语混合</option></>}
        </select>}
      </div>
      <div className="search-summary">
        <span role="status">{busy?'正在检索…':result ? result.results.length+' 条结果 · '+result.label :
          !range?'资料已变化，请重新选择范围。':stale?'内容已更新，按回车重新搜索。':effectiveTier==='local'?'本地检索':'使用已授权模型检索'}</span>
        {history.length>0 && <select aria-label="最近搜索" disabled={busy} value="" onChange={event=>restore(history[Number(event.currentTarget.value)])}>
          <option value="" disabled>最近搜索</option>
          {history.map((run,i)=><option key={i} value={i}>{run.query} · {run.target==='sources'?'原文':'笔记'} · {run.label}</option>)}
        </select>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {result && !hits.length && <p className="search-empty">没有找到匹配内容，请换一个关键词或检索范围。</p>}
      <div id="search-results" ref={list} className="search-hits" role="listbox" aria-label="检索结果" hidden={!hits.length}>
        {hits.map((hit,i)=><button key={i} id={'search-hit-'+i} role="option" tabIndex={-1}
          aria-selected={active===i} onClick={()=>{setActive(i);open(hit)}}>
          <span className="search-hit-title"><strong>{hit.title || hit.relative_path || '原文'}</strong>
            <span>{position(hit)}</span></span>
          {hit.relative_path && hit.title && hit.title!==hit.relative_path && <small>{hit.relative_path}</small>}
          {hit.source_stale && <small>原文已有新版</small>}
          {hit.text && <span className="search-hit-text">{hit.text}</span>}
        </button>)}
      </div>
      <footer>{hits.length?'↑ ↓ 选择　Enter 打开':'Enter 搜索'}　Esc 关闭</footer>
    </div>
  </dialog>
}
