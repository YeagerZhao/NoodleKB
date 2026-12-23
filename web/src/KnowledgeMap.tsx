import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { request } from './api'
import type { Evidence } from './discoveryTransport'
import { Icon } from './ui'
import './knowledgeMap.css'

type Props = {
  owner:boolean; folder?:string; selectedId?:string|null; onOpen:(item:Evidence)=>void
}
export type MapNode = {
  id:string; kind:'source'|'note'|'topic'; title:string
  evidence?:Evidence; count?:number; unresolved?:number
}
type Edge = {
  origin:string; target:string; relation:'source'|'link'|'topic'
  source_revision_id?:string; source_view_id?:string
  source_scope?:{page_start?:number;page_end?:number;line_start?:number;line_end?:number}
}
type Choice = {file_id:string;revision_id:string;path:string;shared:boolean;notes:string[]}
export type Projection = {nodes:MapNode[]; edges:Edge[]; choices?:Choice[]}

const path = '/v1/workbench/navigation'
const names = {source:'当前原文',note:'笔记',topic:'主题'}
const labels = {
  source:['源自','来源笔记'],
  topic:['属于主题','相关笔记'],
  link:['引用','被引用'],
}

function MapNodeButton({node,open,focus}:{node:MapNode;open:Props['onOpen'];focus?:(id:string)=>void}) {
  const evidence = node.evidence
  return <div className={'km-node km-'+node.kind}>
    <button type="button" className="km-title" title={node.title}
      disabled={!evidence && !focus} onClick={()=>evidence ? open(evidence) : focus?.(node.id)}>
      <small>{names[node.kind]}{node.count ? ' · '+node.count+' 篇' : ''}
        {evidence?.source_stale && <strong>原文已更新</strong>}
        {evidence && <Icon name="upRight" size={14}/>}</small>
      <span>{node.title}</span>
    </button>
    {focus && evidence && <button type="button" className="km-focus" title="查看相邻节点"
      aria-label={'查看 '+node.title+' 的关联'} onClick={()=>focus(node.id)}><Icon name="chevronRight"/></button>}
  </div>
}

export function BoundSource({edge,note,open}:{edge:Edge;note:MapNode;open:Props['onOpen']}) {
  const scope=edge.source_scope
  if (!scope || !note.evidence || !edge.source_revision_id || !edge.source_view_id) return null
  const label=scope.page_start ? '第 '+scope.page_start+'–'+scope.page_end+' 页' :
    '第 '+scope.line_start+'–'+scope.line_end+' 行'
  const item:Evidence={
    file_id:note.evidence.file_id, kind:note.evidence.kind, relative_path:note.evidence.relative_path,
    revision_id:edge.source_revision_id, view_id:edge.source_view_id,
    locator:scope.page_start ? {page:scope.page_start} : {line_start:scope.line_start,line_end:scope.line_end},
  }
  return <button type="button" className="km-bound" onClick={()=>open(item)}>
    <Icon name="book" size={15}/>查看笔记依据{note.evidence.source_stale && '（旧版）'} · {label}</button>
}

function Neighborhood({graph,center,focus,open}:{graph:Projection;center:MapNode;
    focus:(id:string)=>void;open:Props['onOpen']}) {
  const [scale,setScale]=useState(100)
  const nodes=new Map(graph.nodes.map(node=>[node.id,node]))
  const links=graph.edges.filter(edge=>edge.origin===center.id || edge.target===center.id)
  return <>
    <div className="km-zoom">
      <span>点标题阅读，点 › 查看关联</span>
      <button type="button" aria-label="缩小导航图" disabled={scale<=75} onClick={()=>setScale(scale-25)}>−</button>
      <button type="button" aria-label="复位缩放" onClick={()=>setScale(100)}>{scale}%</button>
      <button type="button" aria-label="放大导航图" disabled={scale>=150} onClick={()=>setScale(scale+25)}>+</button>
    </div>
    <div className="km-viewport" key={center.id}>
      <div className="km-tree" style={{fontSize:scale+'%'}}>
        <div className="km-root">
          <MapNodeButton node={center} open={open}/>
          {!!center.unresolved && <p>{center.unresolved} 条双链未解析。目标可能重名、缺失或不可见。</p>}
        </div>
        {links.length ? <ul>{links.map(edge=>{
          const forward=edge.origin===center.id
          const child=nodes.get(forward?edge.target:edge.origin)!
          return <li key={edge.origin+'-'+edge.target}>
            <span className="km-relation">{labels[edge.relation][forward?0:1]}</span>
            <div>
              <MapNodeButton node={child} open={open} focus={focus}/>
              {edge.relation==='source' && <BoundSource edge={edge} note={forward?center:child} open={open}/>}
            </div>
          </li>
        })}</ul> : <p className="km-tip">当前没有可查看的关联。</p>}
      </div>
    </div>
  </>
}

function MapDialog({owner,folder,selectedId,onOpen,close}:Props & {close:()=>void}) {
  const modal=useRef<HTMLDialogElement>(null)
  const pending=useRef<AbortController|null>(null)
  const [graph,setGraph]=useState<Projection>()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [query,setQuery]=useState('')
  const [selected,select]=useState('')
  const manage=Boolean(graph?.choices)

  async function load(url=path, options?:RequestInit) {
    pending.current?.abort()
    const controller=new AbortController()
    pending.current=controller
    setBusy(true)
    setError('')
    try {
      const data=await request<Projection>(url,{...options,signal:controller.signal})
      if (controller.signal.aborted) return
      setGraph(data)
    } catch (e) {
      if (!controller.signal.aborted) {
        setGraph(undefined)
        setError(e instanceof Error ? e.message : '无法读取导航图，请重试。')
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  useEffect(()=>{
    modal.current?.showModal()
    void load()
    return ()=>pending.current?.abort()
  },[])

  function choose(choice:Choice) {
    void load(path+'/visibility',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({file_id:choice.file_id,revision_id:choice.revision_id,shared:!choice.shared})})
  }

  function focus(id:string) {
    setQuery('')
    select(id)
  }

  const matches=(s:string)=>s.toLowerCase().includes(query.trim().toLowerCase())
  const choices=graph?.choices?.filter(item=>matches(item.path) || item.notes.some(matches))
  const items=graph?.nodes.filter(node=>matches(node.title) || matches(node.evidence?.relative_path || '')) || []
  const local=items.filter(node=>!folder || node.evidence?.relative_path?.startsWith(folder+'/'))
  const center=items.find(node=>node.id===selected) ||
    local.find(node=>node.kind==='note' && node.evidence?.file_id===selectedId) ||
    local.find(node=>node.evidence?.file_id===selectedId) ||
    local.find(node=>node.kind==='note') || local[0] || items[0]

  return <dialog ref={modal} className="km" aria-labelledby="km-heading" onClose={close}>
    <header>
      <h2 id="km-heading">{manage?'管理共享范围':'知识导航'}</h2>
      {owner && !manage && <button type="button" disabled={busy}
        onClick={()=>void load(path+'/rebuild',{method:'POST'})}>重建导航</button>}
      {owner && <button type="button" disabled={busy} onClick={()=>{
        setQuery('')
        void load(manage ? path : path+'?manage=true')
      }}>{manage?'返回导航':'管理范围'}</button>}
      <button type="button" aria-label="关闭导航" onClick={()=>modal.current?.close()}><Icon name="close"/></button>
    </header>
    {busy && <p role="status">正在更新导航…</p>}
    {error && <p role="alert">{error} <button type="button" onClick={()=>void load()}>重新读取</button></p>}
    {!busy && graph && <>
      {choices && <p>加入共享图后，原件及其已保存和以后保存的来源笔记会进入导航。仅已获相应版本权限的读者可见。加入或移出均不改变阅读授权。</p>}
      {(manage || graph.nodes.length>0) && <div className="km-picker">
        <input type="search" aria-label="筛选导航" placeholder={manage?'查找原件或来源笔记':'查找原文、笔记或主题'}
          value={query} onChange={event=>setQuery(event.currentTarget.value)}/>
        {!manage && center && <select aria-label="选择中心节点" value={center.id}
          onChange={event=>focus(event.currentTarget.value)}>
          {items.map(item=><option key={item.id} value={item.id}>{names[item.kind]} · {item.title}
            {item.kind==='note' && ' / '+item.evidence?.relative_path}</option>)}
        </select>}
      </div>}
      {choices ? <div className="km-choices">
        {!choices.length && <p>{query ? '未找到匹配的原件。':'请先同步和解析原件。'}</p>}
        {choices.map(choice=><div key={choice.file_id}>
          <div>{choice.path}
            {!!choice.notes.length && <details><summary>{choice.notes.length} 篇来源笔记</summary>
              <ul>{choice.notes.map((title,index)=><li key={index}>{title}</li>)}</ul></details>}
          </div>
          <button type="button" onClick={()=>choose(choice)}>{choice.shared?'移出共享图':'加入共享图'}</button>
        </div>)}
      </div> : center ? <Neighborhood graph={graph} center={center} focus={focus}
          open={item=>{modal.current?.close();onOpen(item)}}/> :
        <p>{query ? '未找到匹配的节点。' : owner ? '共享图为空。请在「管理范围」里选择原件。' : '当前没有可查看的共享资料。'}</p>}
      {!manage && owner && <footer>在笔记开头的 YAML 里填写 <code>topics: [机器学习, RAG]</code>，在正文用 <code>[[笔记标题]]</code> 连接笔记。</footer>}
    </>}
  </dialog>
}

export function KnowledgeMap(props:Props) {
  const [open,setOpen]=useState(false)
  return <>
    <button type="button" className="quiet-button" aria-haspopup="dialog" onClick={()=>setOpen(true)}>知识导航</button>
    {open && createPortal(<MapDialog {...props} close={()=>setOpen(false)}/>,document.body)}
  </>
}
