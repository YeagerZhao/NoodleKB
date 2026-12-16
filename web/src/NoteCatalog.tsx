import { useEffect, useRef, useState } from 'react'
import { request } from './api'
import type { Evidence } from './discoveryTransport'
import './catalog.css'

type Atom = {atom_key:string; title?:string; section?:string; result_sha256:string; evidence_ids:string[]}
type Entry = Evidence & {
  note_id:string; note_revision_id:string; version:number; note_path:string; topics:string[]
  source_scope:Record<string,number>; visibility:string; body_origin:string|null
  generation?: {note_revision_id:string; revision_id:string; view_id:string; version:number; atoms:Atom[]}
}
type Result = {items:Entry[]; next_offset:number|null}
const origins:Record<string,string> = {USER_AUTHORED:'手写', USER_EDITED:'已编辑', INTERNAL_GENERATED:'生成'}
function range(scope:Record<string,number>) {
  return scope.page_start ? `第 ${scope.page_start}–${scope.page_end} 页` : `第 ${scope.line_start}–${scope.line_end} 行`
}

export function NoteCatalog({onClose,onOpen}:{onClose:()=>void;onOpen:(item:Evidence)=>void}) {
  const dialog=useRef<HTMLDialogElement>(null)
  const [query,setQuery]=useState(new URLSearchParams())
  const [page,setPage]=useState<Result>()
  const [error,setError]=useState('')
  useEffect(()=>{
    const el=dialog.current!
    el.showModal()
    return ()=>el.close()
  },[])
  useEffect(()=>{
    const controller=new AbortController()
    setError('')
    setPage(undefined)
    request<Result>('/v1/workbench/note-catalog?'+query,{signal:controller.signal}).then(result=>{
      if(!controller.signal.aborted)setPage(result)
    }).catch(err=>{if(!controller.signal.aborted)setError(err.message)})
    return ()=>controller.abort()
  },[query])
  function open(item:Entry, history=false) {
    onClose()
    const gen=history && item.generation
    onOpen(gen ? {...item, note_revision_id:gen.note_revision_id, revision_id:gen.revision_id, view_id:gen.view_id} : item)
  }
  function changePage(offset:number) {
    const next=new URLSearchParams(query)
    next.set('offset',String(offset))
    setQuery(next)
    dialog.current?.scrollTo(0,0)
  }
  const offset=Number(query.get('offset')||0)
  return <dialog ref={dialog} className="note-catalog" onCancel={onClose} aria-labelledby="catalog-title">
    <header><h2 id="catalog-title">来源笔记目录</h2>
      <button type="button" className="quiet-button" onClick={onClose}>关闭</button></header>
    <form onSubmit={event=>{
      event.preventDefault()
      const params=new URLSearchParams()
      new FormData(event.currentTarget).forEach((value,key)=>{if(String(value).trim())params.set(key,String(value).trim())})
      setQuery(params)
    }}>
      <input name="title" placeholder="笔记标题" aria-label="笔记标题" maxLength={256}/>
      <input name="topic" placeholder="完整主题名" aria-label="主题" maxLength={128}/>
      <select name="stale" aria-label="来源状态"><option value="">全部来源</option><option value="true">原文已更新</option><option value="false">原文未变</option></select>
      <select name="visibility" aria-label="导航范围"><option value="">全部范围</option><option value="SHARED">纳入导航</option><option value="PRIVATE">私有</option></select>
      <button type="submit" className="primary">筛选</button>
    </form>
    {error ? <p role="alert">{error}</p> : !page ? <p role="status">读取已保存的修订…</p> :
      !page.items.length && <p role="status">{page.next_offset!==null || offset?'这一页没有匹配项。':'没有匹配的来源笔记。'}</p>}
    {page?.items.map(item=><article key={item.note_id}>
      <button type="button" className="catalog-link" onClick={()=>open(item)}>{item.title} · v{item.version}</button>
      <p>{item.relative_path} · {range(item.source_scope)} · {origins[item.body_origin || ''] || '已保存'}
        {item.source_stale && <strong> · 原文已更新</strong>}</p>
      <small>{item.note_path}{item.topics.map(topic=>' · #'+topic)}</small>
      {item.generation && <details>
        <summary>{item.generation.note_revision_id===item.note_revision_id?'生成目录':'历史生成目录'} · v{item.generation.version} · {item.generation.atoms.length} 个知识点</summary>
        {item.generation.note_revision_id!==item.note_revision_id &&
          <button type="button" onClick={()=>open(item,true)}>回读当时的笔记和来源</button>}
        <ol>{item.generation.atoms.map(atom=><li key={atom.atom_key}>
          {atom.section && atom.section+' / '}{atom.title || atom.atom_key}
          <small>证据 {atom.evidence_ids.join('、') || '见正文'} · SHA-256 {atom.result_sha256}</small>
        </li>)}</ol>
      </details>}
    </article>)}
    {page && (offset>0 || page.next_offset!==null) && <footer>
      <button type="button" disabled={!offset} onClick={()=>changePage(Math.max(0,offset-20))}>上一页</button>
      第 {offset/20+1} 页
      <button type="button" disabled={page.next_offset===null} onClick={()=>changePage(page.next_offset!)}>下一页</button>
    </footer>}
  </dialog>
}
