import { useEffect, useMemo, useRef, useState } from 'react'
import type { SourceFile, NoteDigest, FixedRead, SavedNote, Revision } from './api'
import { api, ApiError } from './api'
import { ArticlePane } from './ArticlePane'
import type { ArticleJump, ArticleReference } from './ArticlePane'
import { PdfPane } from './PdfPane'
import { Icon, Segmented, Status } from './ui'
import type { Locator } from './discoveryTransport'
import { sameSource, uniqueBack } from './readerModel'
import type { Mapping, Link, FixedSource } from './readerModel'

type Heading = {id:string; line?:number; refs: Link[]}
export function Reader({file, local, close, preferred, owner, fixed, locator, onEditing, onOpenDiscovery, onProposeEdit}: {
  file?: SourceFile; local?: {name:string; markdown:string}; close(): void; owner?:boolean;
  preferred?:{source:FixedSource; note:NoteDigest}; fixed?:FixedSource; locator?:Locator; onEditing?(edit:boolean):void; onOpenDiscovery?():void;
  onProposeEdit?(note:NoteDigest, source:FixedSource):void
}) {
  const [source,setSource] = useState<FixedRead>()
  const [notes,setNotes] = useState<NoteDigest[]>([])
  const [note,setNote] = useState<SavedNote>()
  const [noteId,setNoteId] = useState(preferred?.note.note_id || '')
  const [revision,setRevision] = useState(preferred?.note.revision_id || '')
  const [query,setQuery] = useState('')
  const [canEdit,setCanEdit] = useState<boolean>()
  const [history,setHistory] = useState<Revision[]>([])
  const [historyOpen,setHistoryOpen] = useState(false)
  const [historyPage,setHistoryPage] = useState(0)
  const [moreHistory,setMoreHistory] = useState(false)
  const [reload,setReload] = useState(0)
  const [edit,setEdit] = useState<string>()
  const [saving,setSaving] = useState(false)
  const editAttempt = useRef<{markdown:string; key:string}|undefined>(undefined)
  const savingLock = useRef(false)
  const [failure,setFailure] = useState('')
  const [notice,setNotice] = useState('')
  const [lineRequest,setLineRequest] = useState<{start:number; end:number; serial:number}>()
  const [excerpt,setExcerpt] = useState<{start:number; end:number; text:string}>()
  const [mode,setMode] = useState<'note'|'source'|'compare'>(locator || !preferred ? 'source' : 'note')
  const [optionsOpen,setOptionsOpen] = useState(false)
  const [headings,setHeadings] = useState<Heading[]>([])
  const [sourceHeadings,setSourceHeadings] = useState<Heading[]>([])
  const [sync,setSync] = useState(true)
  const [manualMap,setManualMap]=useState<Mapping>({})
  const [activeHeading,setActiveHeading]=useState('')
  const [count,setCount] = useState(0)
  const [position,setPosition] = useState(1)
  const [pdfJump,setPdfJump] = useState<{page:number; serial:number}>()
  const [sourceJump,setSourceJump] = useState<ArticleJump>()
  const [noteJump,setNoteJump] = useState<ArticleJump>()
  const sequence = useRef(0)
  const isPdf = Boolean(file?.relative_path.toLowerCase().endsWith('.pdf'))

  useEffect(() => {
    if (!file || !file.observed_revision_id) return
    const cancel = new AbortController()
    const exact=fixed || preferred?.source
    api.source(file.file_id, file.observed_revision_id, isPdf, cancel.signal, exact?.view_id).then(data => {
      if (cancel.signal.aborted) return
      if (exact && !sameSource(data,exact)) throw new Error('无法打开这个出处的固定版本。')
      setSource(data)
      return api.sourceNotes(data, cancel.signal).then(rows => { if (!cancel.signal.aborted) setNotes(rows) })
    }).catch(error => { if (!cancel.signal.aborted) setFailure(error instanceof Error ? error.message : '暂时无法打开资料。') })
    return () => cancel.abort()
  }, [file, isPdf, preferred, reload, fixed])
  useEffect(() => {
    const current = notes.find(item => item.note_id === noteId)
    const target = current || (noteId === preferred?.note.note_id ? preferred.note : undefined)
    const selected = target && { ...target, revision_id: revision || target.revision_id }
    setNote(undefined); setHeadings([]); setNotice(''); setNoteJump(undefined); setManualMap({}); setActiveHeading('')
    if (!selected || !source) return
    const cancel = new AbortController()
    api.savedNote(selected, cancel.signal).then(result => {
      if (cancel.signal.aborted) return
      if (!sameSource(source,{file_id:result.source_file_id, revision_id:result.source_revision_id,
        view_id:result.source_view_id})) { setNotice('笔记和原文的修订不一致，无法对照。'); return }
      setNote(result)
    }).catch(error => { if (!cancel.signal.aborted) setNotice(error instanceof ApiError ? error.message : '暂时无法打开笔记。') })
    return () => cancel.abort()
  }, [noteId, notes, source, revision, preferred])
  useEffect(() => {
    if (!historyOpen || !noteId || !source) return
    const cancel = new AbortController()
    api.noteHistory(source,noteId,historyPage*50,cancel.signal).then(rows=>{
      if (cancel.signal.aborted) return
      setHistory(previous=>historyPage ? [...previous,...rows] : rows)
      setMoreHistory(rows.length===50)
    }).catch(err=>{if (!cancel.signal.aborted) setNotice(err instanceof Error ? err.message : '无法读取历史版本。')})
    return ()=>cancel.abort()
  }, [historyOpen,historyPage,source,noteId,reload])

  useEffect(() => {
    if (!owner || !file) return
    const cancel=new AbortController()
    api.capabilities(cancel.signal).then(value=>{
      if (!cancel.signal.aborted) setCanEdit(value.edit_saved_note)
    }).catch(()=>{ /* No confirmed capability: keep editing unavailable. */ })
    return ()=>cancel.abort()
  }, [owner,file])

  useEffect(()=>{
    if (!source || !locator) return
    if (isPdf && locator.page) {
      setPdfJump({page:locator.page,serial:++sequence.current})
    } else if (!isPdf && locator.line_start && locator.line_end) {
      setLineRequest({start:locator.line_start, end:locator.line_end, serial:++sequence.current})
    }
  },[source,locator,isPdf])
  useEffect(()=>{
    if (!source || !lineRequest) return
    const {start,end} = lineRequest
    const c = new AbortController()
    setExcerpt(undefined)
    api.sourceLines(source,start,end,c.signal).then(result=>{
      if (!c.signal.aborted && sameSource(source,result)) setExcerpt({start,end,text:result.text})
    }).catch(err=>{if (!c.signal.aborted) setNotice(err instanceof Error ? err.message : '无法读取出处行。')})
    return ()=>c.abort()
  },[source,lineRequest])
  useEffect(()=>{
    onEditing?.(edit!==undefined)
    return ()=>onEditing?.(false)
  },[edit!==undefined,onEditing])

  async function saveEdit() {
    if (!note || !edit?.trim() || savingLock.current || edit===note.markdown) return
    savingLock.current=true; setSaving(true); setNotice('')
    const prior=editAttempt.current
    const attempt=prior?.markdown===edit ? prior : {markdown:edit,key:crypto.randomUUID()}
    editAttempt.current=attempt
    try {
      const receipt=await api.editNote(note,edit,attempt.key)
      setEdit(undefined); editAttempt.current=undefined; setHistoryPage(0)
      setRevision(receipt.revision_id); setReload(n=>n+1)
    } catch(err) { setNotice(err instanceof ApiError ? err.message : '未收到保存回执，可用相同正文重试。') }
    finally { savingLock.current=false; setSaving(false) }
  }
  function selectNote(id:string) {
    setMode(id ? 'note' : 'source'); setNoteId(id);setRevision('');setHistoryOpen(false);setHistoryPage(0);setHistory([])
    setEdit(undefined);editAttempt.current=undefined
  }
  const picture = useMemo(() => note ? (asset: string) => api.noteImage(note, asset) : undefined, [note])
  function valid(value: number) {
    return isPdf ? value >= 1 && value <= count : sourceHeadings.some(h => h.line === value)
  }
  const mapping: Mapping = {}
  const byPosition = new Map<number, number>()
  if (note && source) for (const heading of headings) {
    const pinned=manualMap[heading.id]
    const candidates = typeof pinned==='number' && valid(pinned) ? [pinned] : [...new Set(heading.refs.filter(r => sameSource(source,r.scope) &&
      r.kind === (isPdf ? 'page' : 'line') && valid(r.value)).map(r => r.value))]
    for (const value of candidates) byPosition.set(value, (byPosition.get(value) || 0) + 1)
    if (candidates.length === 1) mapping[heading.id] = candidates[0]
  }
  for (const [id, value] of Object.entries(mapping)) if (byPosition.get(value) !== 1) delete mapping[id]
  function toSource(value: number) {
    if (!valid(value)) return
    if (isPdf) setPdfJump({page:value,serial:++sequence.current})
    else setSourceJump({line:value,serial:++sequence.current})
  }
  function sourceMoved(value: number, manual: boolean) {
    setPosition(value)
    const matching = sync && mode === 'compare' && manual && uniqueBack(mapping,value)
    if (matching) setNoteJump({id:matching,serial:++sequence.current})
  }
  function onReference(ref: ArticleReference) {
    if (!source || !sameSource(source,ref.scope) || ref.kind !== (isPdf ? 'page' : 'line') || (isPdf && !valid(ref.value))) {
      setNotice('此引用不属于屏幕上的固定版本，或没有可定位的位置。')
      return
    }
    setNotice('')
    if (mode !== 'compare') setMode('source')
    if (ref.kind === 'line') setLineRequest({start:ref.value, end:ref.lineEnd || ref.value, serial:++sequence.current})
    toSource(ref.value)
  }
  const title = local?.name || file?.relative_path
  const showNote = Boolean(note && mode !== 'source')
  const showSource = Boolean(source && (!note || mode !== 'note'))
  return <section className="reader" aria-label="阅读工作台">
    <header className="reader-top">
      <button className="reader-back" aria-label="返回资料" title="返回资料" disabled={saving || edit!==undefined} onClick={close}><Icon name="back" /></button>
      <h1 title={title}>{title}</h1>
      {note && <Segmented<'note'|'source'|'compare'> className="reader-mode" label="阅读视图" value={mode}
        onChange={setMode} options={[{value:'note',label:'笔记'},{value:'source',label:isPdf?'PDF':'原文'},{value:'compare',label:'对照'}]} />}
      {onOpenDiscovery && <button className="reader-open-discovery" aria-label="检索与问答" title="检索与问答"
        disabled={edit!==undefined || saving} onClick={()=>{setOptionsOpen(false);onOpenDiscovery()}}><Icon name="search"/></button>}
      <div className="reader-menu">
        <button aria-expanded={optionsOpen} aria-controls="reader-options" onClick={()=>setOptionsOpen(x=>!x)}>更多</button>
      </div>
    </header>
    {optionsOpen && <div className="reader-options" id="reader-options">
      {source && (notes.length > 0 || preferred) && <>
        {notes.length > 4 && <label>筛选同源笔记 <input value={query} onChange={e=>setQuery(e.target.value)} /></label>}
        <label>已保存笔记 <select value={noteId} disabled={edit!==undefined} onChange={e=>selectNote(e.target.value)}>
          <option value="">只看原文</option>
          {preferred && !notes.some(n=>n.note_id===preferred.note.note_id) &&
            <option value={preferred.note.note_id}>{note?.title || '刚保存的笔记'}</option>}
          {notes.filter(n=>n.note_id===noteId || n.title.toLowerCase().includes(query.trim().toLowerCase())).map(n=>
            <option key={n.note_id} value={n.note_id}>{n.title}</option>)}
        </select></label></>}
      {note && <>
      <label><input type="checkbox" checked={sync} onChange={e => setSync(e.target.checked)} /> 对照时同步已核对的位置</label>
      <span>{Object.keys(mapping).length ? '可同步 '+Object.keys(mapping).length+' 处' : '没有唯一对应位置，可分别滚动。'}</span>
      <span>{isPdf ? '原文第 '+position+' 页' : '原文第 '+position+' 行'}</span>
      {mode==='compare' && <button disabled={!activeHeading || !valid(position)} onClick={()=>{
        setManualMap(items=>({...items,[activeHeading]:position}))
      }} title="只在当前阅读会话生效">绑定当前小节</button>}
      {Object.keys(manualMap).length>0 && <button onClick={()=>setManualMap({})}>清除本次手动绑定</button>}
      <Status tone="success">已保存 · 第 {note.version} 版</Status>
      {isPdf && note.assembly_manifest?.source_pages?.some(valid) && <label>出处页
        <select value="" onChange={e=>{if (mode !== 'compare') setMode('source');toSource(Number(e.target.value))}}>
          <option value="">跳到原文</option>
          {[...new Set(note.assembly_manifest.source_pages)].filter(valid).map(page=>
            <option key={page} value={page}>原文第 {page} 页</option>)}
        </select></label>}
      <button disabled={edit!==undefined} aria-expanded={historyOpen} onClick={()=>setHistoryOpen(x=>!x)}>历史版本</button>
      {owner && canEdit===false && <span>当前环境仅支持阅读已保存笔记，不能覆盖编辑。</span>}
      {canEdit && notes.some(n=>n.note_id===note.note_id && n.revision_id===note.revision_id) &&
        edit===undefined && <button onClick={()=>{setHistoryOpen(false);setOptionsOpen(false);setEdit(note.markdown)}}>编辑 Markdown</button>}
      {canEdit && source && onProposeEdit && edit===undefined && notes.some(n=>n.note_id===note.note_id && n.revision_id===note.revision_id) &&
        <button onClick={()=>{setOptionsOpen(false);onProposeEdit(note, source)}}>让资料助手提议修改</button>}
      {historyOpen && <>
        <label>查看版本 <select value={note.revision_id} onChange={e=>setRevision(e.target.value)}>
          {!history.some(r=>r.revision_id===note.revision_id) && <option value={note.revision_id}>第 {note.version} 版</option>}
          {history.map(r=><option key={r.revision_id} value={r.revision_id}>第 {r.version} 版 · {r.title}</option>)}
        </select></label>
        {moreHistory && <button onClick={()=>{setMoreHistory(false);setHistoryPage(n=>n+1)}}>更多历史</button>}
      </>}
    </>}
    </div>}
    {edit!==undefined && <form className="note-edit" onSubmit={event=>{event.preventDefault();void saveEdit()}}>
      <label>编辑 Markdown 正文<textarea value={edit} onChange={e=>setEdit(e.target.value)} disabled={saving} rows={13}/></label>
      <button className="primary" disabled={saving || !edit.trim() || edit===note?.markdown}>保存新版本</button>
      <button type="button" disabled={saving} onClick={()=>{setEdit(undefined);editAttempt.current=undefined}}>不保存并退出编辑</button>
    </form>}
    {(notice || failure) && <p className={failure ? 'error' : 'reader-status'} role={failure ? 'alert' : 'status'}>{failure || notice}</p>}
    {note?.source_stale && showNote && <p className="reader-status" role="status">
      原文已有新版。此笔记仍对应保存时的原文版本，未自动修改。
    </p>}
    {excerpt && showSource && <details className="source-excerpt" open><summary>出处 · 第 {excerpt.start}–{excerpt.end} 行</summary>
      <pre>{excerpt.text}</pre></details>}
    {local ? <ArticlePane label="本地 Markdown 正文" markdown={local.markdown} /> : !source ?
      (!failure && <p role="status">{file?.observed_revision_id ? '正在读取…' : '这份资料还没有可读修订。'}</p>) :
      <div className={'reader-panes' + (note && mode === 'compare' ? ' compare' : '')}>
        {note && <ArticlePane hidden={!showNote} key={note.revision_id} label="笔记正文" markdown={note.markdown} imageUrl={picture}
          jump={noteJump} onHeadings={setHeadings} onReference={onReference}
          onCurrent={(heading, manual) => {
            setActiveHeading(heading.id)
            if (sync && mode === 'compare' && manual && mapping[heading.id]) toSource(mapping[heading.id])
          }} />}
        {isPdf ? <PdfPane hidden={!showSource} showOutline={!showNote} key={source.view_id} url={api.pdf(source)} jump={pdfJump} onCurrent={sourceMoved} onCount={setCount} />
          : <ArticlePane hidden={!showSource} showOutline={!showNote} key={source.view_id} label="Markdown 原文" markdown={source.text}
            jump={sourceJump} onHeadings={setSourceHeadings} onReference={onReference}
            onCurrent={(h, manual) => { if (h.line) sourceMoved(h.line,manual) }} />}
      </div>}
  </section>
}
