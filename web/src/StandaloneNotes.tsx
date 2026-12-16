import {useEffect, useRef, useState} from 'react'
import {api, request} from './api'
import ChatMarkdown from './ChatMarkdown'
import {Icon, Segmented} from './ui'
import './standaloneNotes.css'

const records = '/v1/workbench/standalone-notes'
type Identity = {note_id:string; revision_id:string; relative_path:string; version:number}
type Entry = Identity & {title:string; note_kind:'STANDALONE'}
type Page = {results:Entry[]; has_more:boolean}
type RecordNote = Entry & {markdown:string}
type Receipt = Identity & {state:'COMPLETED'}
const filename = (title:string) => Array.from(title.trim().replace(/[<>:"/\\|?*\u0000-\u001f]/g,'_')).slice(0,110).join('')
const reason = (error:unknown) => error instanceof Error ? error.message : '操作失败，请重试。'

export function StandaloneNotes({onClose,draft}:{onClose:()=>void;draft:{title:string;markdown:string}}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useRef<HTMLInputElement>(null)
  const attempt = useRef<{body:string; key:string} | null>(null)
  const [canEdit, setCanEdit] = useState<boolean>()
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState({q:'', offset:0, historyOf:''})
  const [page, setPage] = useState<Page>()
  const [listError, setListError] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState<RecordNote>()
  const [historical, setHistorical] = useState(false)
  const [title, setTitle] = useState(draft.title)
  const [markdown, setMarkdown] = useState(draft.markdown)
  const [mode, setMode] = useState<'write'|'preview'>('write')
  const dirty = title !== (saved?.title ?? '') || markdown !== (saved?.markdown ?? '')
  const readOnly = historical || (!!saved && !canEdit)
  const path = saved?.relative_path || 'notes/records/' + (filename(title) || '标题') + '.md'
  const allowDiscard = () => !busy && (!dirty || window.confirm('放弃这篇笔记中尚未保存的修改？'))

  useEffect(() => {
    const element = dialog.current!
    const controller = new AbortController()
    element.showModal()
    api.capabilities(controller.signal).then(data => setCanEdit(data.edit_saved_note)).catch(() => {
      if (!controller.signal.aborted) setCanEdit(false)
    })
    return () => { controller.abort(); element.close() }
  }, [])
  useEffect(() => {
    if (!dirty) return
    function warn(event:BeforeUnloadEvent) { event.preventDefault(); event.returnValue = true }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams({offset:String(filter.offset)})
    if (filter.historyOf) params.set('history_of', filter.historyOf)
    else if (filter.q) params.set('q', filter.q)
    setPage(undefined)
    setListError('')
    request<Page>(records+'?'+params,{signal:controller.signal}).then(value=>{
      if (!controller.signal.aborted) setPage(value)
    }).catch(e => { if (!controller.signal.aborted) setListError(reason(e)) })
    return () => controller.abort()
  }, [filter])

  function show(entry?:RecordNote, history=false) {
    setSaved(entry)
    setHistorical(history)
    setTitle(entry?.title || '')
    setMarkdown(entry?.markdown || '')
    setMode(entry ? 'preview' : 'write')
    setError('')
    attempt.current = null
  }

  function resetList() {
    setSearch('')
    setFilter({q:'',offset:0,historyOf:''})
  }

  async function open(id:string, revision?:string) {
    if (!allowDiscard()) return
    setBusy(true)
    setError('')
    try {
      const url = '/v1/notes/'+encodeURIComponent(id)+(revision ? '?revision_id='+encodeURIComponent(revision) : '')
      const note = await request<RecordNote>(url,{signal:AbortSignal.timeout(15000)})
      if (note.note_kind !== 'STANDALONE') throw new Error('请从原文阅读页打开来源笔记。')
      show(note, !!revision)
      if (!revision && filter.historyOf) resetList()
    } catch (e) { setError(reason(e)) }
    finally { setBusy(false) }
  }

  async function save() {
    if (busy || !dirty || readOnly || !title.trim() || !markdown.trim()) return
    const fields = {title:title.trim(), markdown, relative_path:path, ...(saved && {base_revision_id:saved.revision_id})}
    const body = JSON.stringify(fields)
    if (attempt.current?.body !== body) attempt.current = {body, key:crypto.randomUUID()}
    setBusy(true)
    setError('')
    try {
      const result = await request<Receipt>(records+(saved ? '/'+encodeURIComponent(saved.note_id) : ''),{
        method:saved ? 'PUT' : 'POST', headers:{'Content-Type':'application/json'}, signal:AbortSignal.timeout(20000),
        body:JSON.stringify({...fields,idempotency_key:attempt.current.key}),
      })
      if (result.state !== 'COMPLETED') throw new Error('保存尚未完成，请用相同内容重试。')
      show({...result, title:fields.title, markdown, note_kind:'STANDALONE'})
      resetList()
    } catch (e) { setError(reason(e)) }
    finally { setBusy(false) }
  }

  function close() { if (allowDiscard()) onClose() }
  return <dialog ref={dialog} className="personal-notes" aria-labelledby="personal-heading"
    onKeyDown={event=>{
      if ((event.ctrlKey || event.metaKey) && !event.nativeEvent.isComposing && event.key.toLowerCase()==='s') {
        event.preventDefault()
        void save()
      }
    }}
    onCancel={event=>{ event.preventDefault(); close() }}>
    <div className="personal-top">
      <h2 id="personal-heading">独立笔记</h2>
      <small>仅本人可见</small>
      <button disabled={busy} onClick={close} aria-label="关闭独立笔记"><Icon name="close"/></button>
    </div>
    <div className="personal-body">
      <div className="personal-index">
        {filter.historyOf ? <button onClick={resetList}><Icon name="back"/>返回全部笔记</button> :
          <form onSubmit={event=>{ event.preventDefault(); setFilter({q:search.trim(),offset:0,historyOf:''}) }}>
            <input type="search" aria-label="搜索独立笔记" placeholder="搜索标题或正文" maxLength={512}
              value={search} onChange={e=>{setSearch(e.target.value); if (!e.target.value) resetList()}}/>
            <button aria-label="搜索"><Icon name="search"/></button>
          </form>}
        <div className="personal-actions">
          <strong>{filter.historyOf ? '历史版本' : filter.q ? '搜索结果' : '最近保存'}</strong>
          <button disabled={busy} onClick={()=>{
            if (allowDiscard()) { show(); resetList(); requestAnimationFrame(()=>heading.current?.focus()) }
          }}>新建</button>
        </div>
        <div className="personal-list" aria-label="独立笔记列表">
          {listError ? <div role="alert">{listError}<button onClick={()=>setFilter({...filter})}>重试</button></div> :
            !page ? '加载中…' : !page.results.length ? (filter.q ? '没有匹配的笔记。' : '还没有笔记。') :
            page.results.map(row=><button key={row.revision_id} disabled={busy}
              aria-current={row.revision_id===saved?.revision_id} title={row.relative_path}
              onClick={()=>open(row.note_id, filter.historyOf ? row.revision_id : undefined)}>
              <span>{row.title}</span><small>v{row.version}</small>
            </button>)}
        </div>
        {!!(filter.offset || page?.has_more) && <div className="personal-actions">
          <button disabled={!filter.offset} onClick={()=>setFilter({...filter,offset:filter.offset-30})}>上一页</button>
          <button disabled={!page?.has_more} onClick={()=>setFilter({...filter,offset:filter.offset+30})}>下一页</button>
        </div>}
      </div>
      <div className="personal-editor">
        <div className="personal-actions">
          <input className="personal-title" ref={heading} aria-label="独立笔记标题" placeholder="标题"
            maxLength={256} disabled={busy} readOnly={readOnly || mode==='preview'} value={title}
            onChange={e=>setTitle(e.target.value)}/>
          {!readOnly && <Segmented<'write'|'preview'> label="笔记显示模式" value={mode} onChange={setMode}
            options={[{value:'write',label:'编辑'},{value:'preview',label:'预览'}]}/>}
        </div>
        {mode==='write' ? <textarea aria-label="独立笔记正文" value={markdown} disabled={busy}
          placeholder="记录一次实践、一个想法，或写下今天的复盘。支持 Markdown。"
          onChange={e=>setMarkdown(e.target.value)}/> :
          <div className="personal-preview" key={saved?.revision_id} tabIndex={0}>
            <ChatMarkdown text={markdown || '还没有正文。'}/>
          </div>}
        {error && <div role="alert">{error}</div>}
        <small className="personal-path" title={path}>{path}</small>
        <div className="personal-actions">
          <span role="status">{busy ? '处理中…' : historical ? '历史版本 v'+saved?.version :
            dirty ? '尚未保存' : saved ? '已保存 v'+saved.version : '新笔记'}</span>
          {saved && !filter.historyOf && <button disabled={busy} onClick={()=>setFilter({q:'',historyOf:saved.note_id,offset:0})}>历史版本</button>}
          {historical && saved ? <button disabled={busy} onClick={()=>open(saved.note_id)}>打开最新版</button> :
            readOnly ? <small>当前环境只支持新建和阅读</small> :
            <button className="primary" disabled={busy || !dirty || !title.trim() || !markdown.trim()}
              onClick={save}>保存</button>}
        </div>
      </div>
    </div>
  </dialog>
}
