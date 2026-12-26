import { PageJump } from './ReadingTools'
import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react'
import type { SourceFile, NoteDigest, FixedRead, SavedNote, Revision } from './api'
import { api, ApiError } from './api'
import { OutlineControls } from './OutlineControls'
import { ArticlePane } from './ArticlePane'
import type { ArticleJump, ArticleReference } from './ArticlePane'
import { Icon, Segmented } from './ui'
import type { Locator } from './discoveryTransport'
import { noteLabel, pdfDirectory, sameSource, uniqueBack } from './readerModel'
import type { Mapping, Heading, FixedSource } from './readerModel'

const PdfPane = lazy(() => import('./PdfPane').then(module => ({default:module.PdfPane})))
type ReadingMode = 'note'|'source'|'compare'
export function Reader({onSource, initialMode, positions, backLabel, cloud, onNoteChange, onNotesChanged, leftOpen, setLeftOpen, file, local, close, preferred, owner, fixed, locator, onEditing, onOpenDiscovery, onProposeEdit}: {
  onNotesChanged():void
  initialMode?:ReadingMode; positions?:Map<string,number>; cloud?:boolean; backLabel:string
  onSource?(source:FixedSource|null):void
  onNoteChange?(note?:NoteDigest,source?:FixedSource,mode?:ReadingMode,section?:Heading):void
  leftOpen:boolean; setLeftOpen(open:boolean):void
  file?: SourceFile; local?: {name:string; markdown:string}; close(): void; owner?:boolean;
  preferred?:{source:FixedSource; note:NoteDigest; openCurrent?:boolean}; fixed?:FixedSource; locator?:Locator; onEditing?(edit:boolean):void; onOpenDiscovery?():void;
  onProposeEdit?(note:NoteDigest, source:FixedSource, section?:Heading):void
}) {
  const [source,setSource] = useState<FixedRead>()
  const [notes,setNotes] = useState<NoteDigest[]>([])
  const [note,setNote] = useState<SavedNote>()
  const [noteId,setNoteId] = useState(preferred?.note.note_id || '')
  const [revision,setRevision] = useState(preferred?.openCurrent ? '' : preferred?.note.revision_id || '')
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
  const [savedRevision,setSavedRevision] = useState('')
  const [finding,setFinding] = useState(false)
  const editForm = useRef<HTMLFormElement>(null)
  const dirty = edit!==undefined && edit!==note?.markdown
  const [lineRequest,setLineRequest] = useState<{start:number; end:number; serial:number}>()
  const [excerpt,setExcerpt] = useState<{start:number; end:number; text:string}>()
  const [mode,setMode] = useState<ReadingMode>(initialMode ?? (preferred && (!locator || locator.note_line) ? 'note' : 'source'))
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
  const sourceKey=source && [source.file_id,source.revision_id,source.view_id,
    locator?.page,locator?.line_start,locator?.line_end].join(':')

  useEffect(() => {
    if (!file || !file.observed_revision_id) return
    const cancel = new AbortController()
    const exact=fixed || preferred?.source
    api.source(file.file_id, file.observed_revision_id, isPdf, cancel.signal, exact?.view_id).then(data => {
      if (cancel.signal.aborted) return
      if (exact && !sameSource(data,exact)) throw new Error('无法打开这个出处的固定版本。')
      if (data.file_id!==file.file_id || data.revision_id!==file.observed_revision_id || !data.view_id)
        throw new Error('资料修订已变化，请返回资料库重新打开。')
      if (locator?.page && (!data.page_count || locator.page > data.page_count))
        throw new Error('该链接的物理页码不在这份 PDF 中。')
      if (locator?.line_start && data.page_count)
        throw new Error('该链接使用行号，PDF 必须指定物理页码。')
      setSource(data)
      onSource?.({file_id:data.file_id, revision_id:data.revision_id, view_id:data.view_id})
      return api.sourceNotes(data, cancel.signal).then(rows => { if (!cancel.signal.aborted) {
        setNotes(rows)
        if (!preferred && rows.length===1) setNoteId(current=>current || rows[0].note_id)
      } }).catch(error=>{
        if (!cancel.signal.aborted) setFailure(error instanceof Error ? error.message : '暂时无法读取关联笔记。')
      })
    }).catch(error => {
      if (!cancel.signal.aborted) {
        onSource?.(null)
        setFailure(error instanceof Error ? error.message : '暂时无法打开资料。')
      }
    })
    return () => cancel.abort()
  }, [file, isPdf, preferred, reload, fixed,onSource, locator])
  useEffect(() => {
    setNote(undefined); setHeadings([]); setNotice(''); setNoteJump(undefined); setManualMap({}); setActiveHeading('')
    if (!noteId || !source) return
    const cancel = new AbortController()
    // Only citations and explicitly chosen history pin a revision. The saved
    // note ID stays stable even if this source has several independent notes.
    api.savedNote({note_id:noteId,revision_id:revision}, cancel.signal).then(result => {
      if (cancel.signal.aborted) return
      if (!sameSource(source,{file_id:result.source_file_id, revision_id:result.source_revision_id,
        view_id:result.source_view_id})) { setNotice('笔记和原文的修订不一致，无法对照。'); return }
      setNote(result)
      if (locator?.note_line && !initialMode && preferred?.note.note_id===result.note_id &&
          preferred.note.revision_id===result.revision_id) {
        setNoteJump({line:locator.note_line,serial:++sequence.current})
      }
    }).catch(error => { if (!cancel.signal.aborted) setNotice(error instanceof ApiError ? error.message : '暂时无法打开笔记。') })
    return () => cancel.abort()
  }, [noteId, source, revision, preferred, locator, initialMode])
  const reportNote=useRef(onNoteChange)
  reportNote.current=onNoteChange
  useEffect(()=>{
    if (!source || noteId!==(note?.note_id || '') || (revision && note?.revision_id!==revision)) return
    const {file_id, revision_id, view_id}=source
    reportNote.current?.(note && {note_id:note.note_id,revision_id:note.revision_id,title:note.title},
      {file_id,revision_id,view_id},mode,mode==='source' ? undefined : headings.find(h=>h.id===activeHeading))
  },[mode,activeHeading,headings,revision,noteId,note?.note_id,note?.revision_id,source?.file_id,source?.revision_id,source?.view_id])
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
    if (initialMode && sourceKey && positions?.has(sourceKey)) return
    if (isPdf && locator.page) {
      setPdfJump({page:locator.page,serial:++sequence.current})
    } else if (!isPdf && locator.line_start && locator.line_end) {
      const serial=++sequence.current
      setLineRequest({start:locator.line_start, end:locator.line_end, serial})
      setSourceJump({line:locator.line_start,serial})
    }
  },[source,locator,isPdf,initialMode,sourceKey,positions])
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

  useEffect(()=>{
    if (!dirty && !saving) return
    function warn(event:BeforeUnloadEvent) {
      event.preventDefault()
      event.returnValue=true
    }
    window.addEventListener('beforeunload',warn)
    return ()=>window.removeEventListener('beforeunload',warn)
  },[dirty,saving])
  useEffect(()=>{
    if(edit===undefined)return
    function shortcut(event:KeyboardEvent) {
      if((event.ctrlKey || event.metaKey) && event.key.toLowerCase()==='s') {
        event.preventDefault()
        editForm.current?.requestSubmit()
      }
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[edit!==undefined])
  function leaveEdit() {
    if (savingLock.current || (dirty && !window.confirm('放弃本次未保存的修改？'))) return false
    setEdit(undefined); editAttempt.current=undefined
    return true
  }
  async function saveEdit() {
    if (!note || !edit?.trim() || savingLock.current || edit===note.markdown) return
    savingLock.current=true; setSaving(true); setNotice('')
    const prior=editAttempt.current
    const attempt=prior?.markdown===edit ? prior : {markdown:edit,key:crypto.randomUUID()}
    editAttempt.current=attempt
    try {
      const receipt=await api.editNote(note,edit,attempt.key)
      onNotesChanged()
      setEdit(undefined); editAttempt.current=undefined; setHistoryPage(0)
      setMode('note');setRevision(receipt.revision_id); setSavedRevision(receipt.revision_id)
      setNotes(rows=>rows.map(row=>row.note_id===receipt.note_id ? receipt : row))
      setReload(n=>n+1)
    } catch(err) { setNotice(err instanceof ApiError ? err.message : '未收到保存回执，可用相同正文重试。') }
    finally { savingLock.current=false; setSaving(false) }
  }
  function selectNote(id:string) {
    setFinding(false);setSavedRevision('')
    setMode(id ? 'note' : 'source'); setNoteId(id);setRevision('');setHistoryOpen(false);setHistoryPage(0);setHistory([])
    setEdit(undefined);editAttempt.current=undefined
  }
  const picture = useMemo(() => note ? (asset: string) => api.noteImage(note, asset) : undefined, [note])
  function valid(value: number) {
    return isPdf ? value >= 1 && value <= count : sourceHeadings.some(h => h.line === value)
  }
  // Generated reading editions can omit inline source links. Only accept a
  // unique title and a single physical page in this revision's manifest.
  const manifest=note?.assembly_manifest
  function manifestPage(heading:Heading) {
    if (!isPdf || heading.refs.length || !manifest?.sections || !manifest.atoms) return []
    const sections=manifest.sections.filter(section=>section.title===heading.title)
    if (sections.length!==1 || headings.filter(h=>h.title===heading.title).length!==1) return []
    const pages=new Set<number>()
    for(const key of sections[0].atom_keys || []) {
      const ids=manifest.atoms.find(atom=>atom.atom_key===key)?.evidence_ids
      if(!ids?.length)return []
      for(const id of ids) {
        const page=Number(/^p(\d+)-b\d+$/.exec(id)?.[1])
        if(!valid(page))return []
        pages.add(page)
      }
    }
    return [...pages]
  }
  const mapping: Mapping = {}
  const pdfPages: Record<string,number[]> = {}
  const byPosition = new Map<number, number>()
  if (note && source) for (const heading of headings) {
    const pinned=manualMap[heading.id]
    const candidates = typeof pinned==='number' && valid(pinned) ? [pinned] : !heading.refs.length ? manifestPage(heading) : [...new Set(heading.refs.filter(r => sameSource(source,r.scope) &&
      r.kind === (isPdf ? 'page' : 'line') && valid(r.value)).map(r => r.value))]
    if(isPdf){
      const verified=heading.line&&note.pdf_outline?.[heading.line]
      pdfPages[heading.id]=pinned||heading.refs.length||!verified?candidates:verified.filter(valid)
    }
    for (const value of candidates) byPosition.set(value, (byPosition.get(value) || 0) + 1)
    if (candidates.length === 1) mapping[heading.id] = candidates[0]
  }
  const directory=isPdf&&note ? pdfDirectory(headings,pdfPages) : undefined
  if(directory){
    // The chapter and its subsection often share a page. Use the same
    // unambiguous subsection as the PDF outline for two-way scrolling.
    for(const [id,pages] of Object.entries(pdfPages)){
      if(pages.length===1 && directory.active(pages[0])===id) mapping[id]=pages[0]
      else delete mapping[id]
    }
  }else for (const [id, value] of Object.entries(mapping)) if (byPosition.get(value) !== 1) delete mapping[id]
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
    if (ref.kind === 'line') {
      const serial=++sequence.current
      setLineRequest({start:ref.value,end:ref.lineEnd||ref.value,serial})
      setSourceJump({line:ref.value,serial})
    } else toSource(ref.value)
  }
  const title = local?.name || file?.relative_path
  const showNote = Boolean(note && mode !== 'source')
  const showSource = Boolean(source && (!note || mode !== 'note'))
  const current=notes.find(item=>item.note_id===note?.note_id)
  const historical=note && current && current.revision_id!==note.revision_id
  const textSearch=Boolean(local || showNote || (source && !isPdf))
  const findProps={finding, closeFind:()=>setFinding(false)}
  const matched=Boolean(activeHeading && mapping[activeHeading]===position)
  const hasMapping=Object.keys(mapping).length>0
  return <section className="reader" aria-label="阅读工作台">
    <header className="reader-top">
      <button className="reader-back" aria-label={backLabel} title={backLabel} disabled={saving} onClick={()=>{if(leaveEdit())close()}}><Icon name="back" /></button>
      {(local || source) && <OutlineControls id="reader-outline" open={leftOpen} onToggle={()=>setLeftOpen(!leftOpen)}
        label={isPdf && !showNote&&!directory?'页码':'目录'}/>}
      <h1 title={showNote && note?.title ? noteLabel(note.title)+' · '+title : title}>{showNote && note?.title ? noteLabel(note.title) : title?.split('/').at(-1)}</h1>
      {showNote && note && (historical || savedRevision===note.revision_id) && <span className={'version-label'+(historical?' historical':'')} role="status">
        {historical ? <>历史版本 · 第 {note.version} 版 <button type="button" onClick={()=>setRevision('')}>回到最新版</button></> : '已保存'}
      </span>}
      {notes.length>1 && <button type="button" className="choose-note" aria-expanded={optionsOpen}
        onClick={()=>setOptionsOpen(value=>!value)}>{note?'切换笔记':'选择笔记'}<Icon name="down" size={13}/></button>}
      {note && <Segmented<'note'|'source'|'compare'> className="reader-mode" label="阅读视图" value={mode}
        onChange={next=>{
          // The start of a multi-page section is useful for opening a PDF,
          // but is not a one-to-one scroll binding.
          const anchor=directory?.targets[activeHeading]
          if(mode==='note' && anchor && (next==='source'||(next==='compare'&&sync)))toSource(anchor.page)
          setMode(next)
          setFinding(false)
        }} options={[{value:'note',label:'笔记'},{value:'source',label:isPdf?'PDF':'原文'},{value:'compare',label:'对照'}]} />}
      {showSource && isPdf && count>0 && <PageJump current={position} count={count} jump={page=>{
        toSource(page);sourceMoved(page,true)
      }}/>}
      {textSearch && <button className="find-toggle" title="查找正文" aria-label="查找正文" aria-expanded={finding}
        onClick={()=>{setFinding(!finding);setOptionsOpen(false)}}><Icon name="search"/></button>}
      {note && mode==='compare' && <button className="sync-toggle" aria-pressed={hasMapping&&sync}
        title={!hasMapping?'打开更多，绑定当前小节':!sync?'启用同步':matched?'已匹配当前位置，点击关闭同步':'仅在有唯一对应的位置同步'}
        onClick={()=>hasMapping ? setSync(value=>!value) : setOptionsOpen(true)}>
        <Icon name="sync" size={14}/>{!hasMapping?'未绑定':!sync?'独立':matched?'同步':'部分同步'}</button>}
      {onOpenDiscovery && <button className="reader-open-discovery" aria-label="展开资料助手" title="展开资料助手" aria-expanded={false} aria-controls="workbench-discovery"
        disabled={edit!==undefined || saving} onClick={()=>{setOptionsOpen(false);onOpenDiscovery()}}><Icon name="rightPanel"/><span>资料助手</span></button>}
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
      <span>{Object.keys(mapping).length ? '可同步 '+Object.keys(mapping).length+' 处' : '没有唯一对应位置，可分别滚动。'}</span>
      <span>{isPdf ? '原文第 '+position+' 页' : '原文第 '+position+' 行'}</span>
      {mode==='compare' && <button disabled={!activeHeading || !valid(position)} onClick={()=>{
        setManualMap(items=>({...items,[activeHeading]:position}))
      }} title="只在当前阅读会话生效">绑定当前小节</button>}
      {Object.keys(manualMap).length>0 && <button onClick={()=>setManualMap({})}>清除本次手动绑定</button>}
      {isPdf && note.assembly_manifest?.source_pages?.some(valid) && <label>出处页
        <select value="" onChange={e=>{if (mode !== 'compare') setMode('source');toSource(Number(e.target.value))}}>
          <option value="">跳到原文</option>
          {[...new Set(note.assembly_manifest.source_pages)].filter(valid).map(page=>
            <option key={page} value={page}>原文第 {page} 页</option>)}
        </select></label>}
      <button disabled={edit!==undefined} aria-expanded={historyOpen} onClick={()=>setHistoryOpen(x=>!x)}>历史版本</button>
      {owner && canEdit===false && <span>当前环境仅支持阅读已保存笔记，不能覆盖编辑。</span>}
      {canEdit && notes.some(n=>n.note_id===note.note_id && n.revision_id===note.revision_id) &&
        edit===undefined && <button onClick={()=>{setHistoryOpen(false);setOptionsOpen(false);setSavedRevision('');setEdit(note.markdown)}}>编辑 Markdown</button>}
      {cloud && canEdit && source && onProposeEdit && edit===undefined && notes.some(n=>n.note_id===note.note_id && n.revision_id===note.revision_id) &&
        <button onClick={()=>{setOptionsOpen(false);onProposeEdit(note, source, showNote ? headings.find(h=>h.id===activeHeading) : undefined)}}>让资料助手提议修改</button>}
      {historyOpen && <>
        <label>查看版本 <select value={note.revision_id} onChange={e=>setRevision(e.target.value)}>
          {!history.some(r=>r.revision_id===note.revision_id) && <option value={note.revision_id}>第 {note.version} 版</option>}
          {history.map(r=><option key={r.revision_id} value={r.revision_id}>第 {r.version} 版 · {r.title}</option>)}
        </select></label>
        {moreHistory && <button onClick={()=>{setMoreHistory(false);setHistoryPage(n=>n+1)}}>更多历史</button>}
      </>}
    </>}
    </div>}
    {edit!==undefined && <form ref={editForm} className="note-edit" onSubmit={event=>{event.preventDefault();void saveEdit()}}>
      <label>编辑 Markdown 正文 · {note?.title}<textarea autoFocus value={edit} onChange={e=>setEdit(e.target.value)} disabled={saving} rows={13}/></label>
      <button className="primary" disabled={saving || !edit.trim() || edit===note?.markdown} title="Ctrl+S 或 ⌘S">{saving?'保存中…':'保存'}</button>
      <button type="button" disabled={saving} onClick={leaveEdit}>不保存并退出编辑</button>
      <span role="status">{dirty && !saving?'有未保存的修改 · Ctrl+S 保存':''}</span>
    </form>}
    {(notice || failure) && <p className={failure ? 'error' : 'reader-status'} role={failure ? 'alert' : 'status'}>{failure || notice}</p>}
    {note?.source_stale && showNote && <p className="reader-status" role="status">
      原文已有新版。此笔记仍对应保存时的原文版本，未自动修改。
    </p>}
    {excerpt && showSource && <details className="source-excerpt" open><summary>出处 · 第 {excerpt.start}–{excerpt.end} 行</summary>
      <pre>{excerpt.text}</pre></details>}
    {local ? <ArticlePane {...findProps} navOpen={leftOpen} setNavOpen={setLeftOpen} label="本地 Markdown 正文" markdown={local.markdown} /> : !source ?
      (!failure && <p role="status">{file?.observed_revision_id ? '正在读取…' : '这份资料还没有可读修订。'}</p>) :
      <div className={'reader-panes' + (note && mode === 'compare' ? ' compare' : '')}>
        {note && <ArticlePane {...findProps} finding={finding&&showNote} positions={positions} positionKey={'note:'+note.note_id+':'+note.revision_id} navOpen={leftOpen} setNavOpen={setLeftOpen} hidden={!showNote} key={note.revision_id} label="笔记正文" markdown={note.markdown} imageUrl={picture}
          jump={noteJump} onHeadings={setHeadings} onReference={onReference}
          onCurrent={(heading, manual) => {
            setActiveHeading(heading.id)
            if (sync && mode === 'compare' && manual && mapping[heading.id]) toSource(mapping[heading.id])
          }} />}
        {isPdf ? <Suspense fallback={showSource && <p role="status">正在打开 PDF…</p>}>
          <PdfPane directory={directory} positions={positions} positionKey={sourceKey} navOpen={leftOpen} setNavOpen={setLeftOpen} hidden={!showSource} showOutline={!showNote} key={source.view_id} url={api.pdf(source)} jump={pdfJump} onCurrent={sourceMoved} onCount={setCount} />
        </Suspense>
          : <ArticlePane {...findProps} finding={finding && !showNote} positions={positions} positionKey={sourceKey} navOpen={leftOpen} setNavOpen={setLeftOpen} hidden={!showSource} showOutline={!showNote} key={source.view_id} label="Markdown 原文" markdown={source.text}
            jump={sourceJump} onHeadings={setSourceHeadings} onReference={onReference}
            onCurrent={(h, manual) => { if (h.line) sourceMoved(h.line,manual) }} />}
      </div>}
  </section>
}
