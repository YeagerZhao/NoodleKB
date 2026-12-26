import { useEffect, useRef, useState } from 'react'
import { request } from './api'
import type { Evidence } from './discoveryTransport'
import { noteLabel } from './readerModel'
import { Icon } from './ui'
import './catalog.css'

type Props = {project?:string; onOpen:(item:Evidence)=>void; epoch:number}
type Entry = Evidence & {
  note_id:string; note_revision_id:string; version:number; note_path:string; topics:string[]; updated_at:string
  source_scope:Record<string,number>; body_origin:string|null
  generation?: {note_revision_id:string; revision_id:string; view_id:string; version:number;
    atoms:{title?:string; section?:string}[]}
}
type Result = {items:Entry[]; next_offset:number|null}
const pageSize=50
function range(scope:Record<string,number>) {
  const start=scope.page_start ?? scope.line_start
  const end=scope.page_end ?? scope.line_end
  return '第 '+start+(end && end!==start?'–'+end:'')+(scope.page_start?' 页':' 行')
}

function NoteRow({item,onOpen}:{item:Entry;onOpen:Props['onOpen']}) {
  const [expanded,setExpanded]=useState(false)
  const gen=item.generation
  const history=gen && gen.note_revision_id!==item.note_revision_id
  const sections=[...new Set(gen?.atoms.map(atom=>atom.section || atom.title).filter(Boolean))]
  const title=noteLabel(item.title || item.note_path.split('/').pop() || '未命名笔记')
  return <article className="catalog-row">
    <button className="catalog-link" type="button" onClick={()=>onOpen(item)} title={item.note_path}>
      <Icon name="note" size={19}/>
      <span className="catalog-copy">
        <span className="catalog-name">{title} <small>
          {new Date(item.updated_at).toLocaleString('zh-CN',{dateStyle:'short',timeStyle:'short'})}
        </small></span>
        <span className="catalog-source" title={item.relative_path}>
          <span>{item.relative_path?.split('/').pop()}</span>
          <span>{range(item.source_scope)}</span>
          {item.source_stale && <strong>原文已更新</strong>}
        </span>
        {!!item.topics.length && <span className="catalog-topics">{item.topics.map(topic=><span key={topic}>#{topic}</span>)}</span>}
      </span>
    </button>
    <div className="catalog-actions">
      {!history && !!sections.length && <button type="button" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>
        目录<Icon name="down" size={15}/></button>}
    </div>
    {expanded && !history && !!sections.length && <ol>{sections.map(section=><li key={section}>{section}</li>)}</ol>}
  </article>
}

export function NoteCatalog(props:Props) {
  return <CatalogList key={props.project} {...props}/>
}

function CatalogList({project,onOpen,epoch}:Props) {
  const list=useRef<HTMLDivElement>(null)
  const [filtersOpen,setFiltersOpen]=useState(false)
  const [query,setQuery]=useState(new URLSearchParams())
  const [offset,setOffset]=useState(0)
  const [page,setPage]=useState<Result>()
  const [error,setError]=useState('')
  const count=['topic','stale','visibility'].filter(name=>query.has(name)).length

  useEffect(()=>{
    setError('')
    setPage(undefined)
    list.current?.scrollTo(0,0)
  },[query,offset])

  useEffect(()=>{
    const controller=new AbortController()
    const filters=new URLSearchParams(query)
    filters.set('limit',String(pageSize))
    filters.set('offset',String(offset))
    if(project)filters.set('project_id',project)
    // Leave mounted rows in place during a same-project refresh.
    const timer=window.setTimeout(()=>{
      request<Result>('/v1/workbench/note-catalog?'+filters,{signal:controller.signal}).then(result=>{
        if(controller.signal.aborted)return
        setError('')
        setPage(result)
      }).catch(err=>{
        if(controller.signal.aborted)return
        setPage(undefined)
        setError(err.message)
      })
    },query.has('title') || query.has('topic') ? 220 : 0)
    return ()=>{window.clearTimeout(timer);controller.abort()}
  },[query,offset,project,epoch])

  return <div className="note-catalog" ref={list}>
    <div className="catalog-inner">
      <form role="search" onSubmit={event=>event.preventDefault()} onChange={event=>{
        const next=new URLSearchParams()
        new FormData(event.currentTarget).forEach((value,key)=>{if(String(value).trim())next.set(key,String(value).trim())})
        setOffset(0)
        setQuery(next)
      }}>
        <label className="catalog-search"><Icon name="search"/>
          <input type="search" name="title" placeholder="搜索笔记标题或文件名" aria-label="笔记标题" maxLength={256}/>
        </label>
        <button type="button" aria-expanded={filtersOpen} onClick={()=>setFiltersOpen(!filtersOpen)}>
          <Icon name="settings"/>筛选{count>0 && ' · '+count}
        </button>
        <div className="catalog-filters" hidden={!filtersOpen}>
          <input name="topic" placeholder="完整主题名" aria-label="主题" maxLength={128}/>
          <select name="stale" aria-label="来源状态"><option value="">全部来源</option><option value="true">原文已更新</option><option value="false">原文未变</option></select>
          <select name="visibility" aria-label="导航范围"><option value="">全部范围</option><option value="SHARED">纳入导航</option><option value="PRIVATE">私有</option></select>
        </div>
      </form>
      {error ? <p role="alert">{error} <button type="button" onClick={()=>setQuery(new URLSearchParams(query))}>重试</button></p>
        : !page ? <p role="status">正在读取笔记…</p>
        : !page.items.length && <p role="status">{page.next_offset!==null || offset?'这一页没有匹配项。':query.size?'暂无匹配的笔记。':'暂无已保存的笔记。'}</p>}
      {page?.items.map(item=><NoteRow key={item.note_id} item={item} onOpen={onOpen}/>)}
      {page && (offset>0 || page.next_offset!==null) && <footer>
        <button type="button" disabled={!offset} onClick={()=>setOffset(offset-pageSize)}>上一页</button>
        第 {offset/pageSize+1} 页
        <button type="button" disabled={page.next_offset===null} onClick={()=>setOffset(page.next_offset!)}>下一页</button>
      </footer>}
    </div>
  </div>
}
