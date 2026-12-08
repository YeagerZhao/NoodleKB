import { useEffect, useMemo, useRef, useState } from 'react'
import type { SourceFile, NoteDigest, FixedRead, SavedNote } from './api'
import { api, ApiError } from './api'
import { ArticlePane } from './ArticlePane'
import type { ArticleJump } from './ArticlePane'
import { PdfPane } from './PdfPane'
import { sameSource, uniqueBack } from './readerModel'
import type { Mapping, Link } from './readerModel'

type Heading = {id:string; line?:number; refs: Link[]}
export function Reader({file, local, close}: {
  file?: SourceFile; local?: {name:string; markdown:string}; close(): void
}) {
  const [source,setSource] = useState<FixedRead>()
  const [notes,setNotes] = useState<NoteDigest[]>([])
  const [note,setNote] = useState<SavedNote>()
  const [noteId,setNoteId] = useState('')
  const [failure,setFailure] = useState('')
  const [notice,setNotice] = useState('')
  const [headings,setHeadings] = useState<Heading[]>([])
  const [sourceHeadings,setSourceHeadings] = useState<Heading[]>([])
  const [pinned,setPinned] = useState<Mapping>({})
  const [sync,setSync] = useState(true)
  const [count,setCount] = useState(0)
  const [position,setPosition] = useState(1)
  const [noteHeading,setNoteHeading] = useState('')
  const [pdfJump,setPdfJump] = useState<{page:number; serial:number}>()
  const [sourceJump,setSourceJump] = useState<ArticleJump>()
  const [noteJump,setNoteJump] = useState<ArticleJump>()
  const sequence = useRef(0)
  const isPdf = Boolean(file?.relative_path.toLowerCase().endsWith('.pdf'))

  useEffect(() => {
    if (!file || !file.observed_revision_id) return
    const cancel = new AbortController()
    api.source(file.file_id, file.observed_revision_id, isPdf, cancel.signal).then(data => {
      if (cancel.signal.aborted) return
      setSource(data)
      return api.sourceNotes(data, cancel.signal).then(rows => { if (!cancel.signal.aborted) setNotes(rows) })
    }).catch(error => { if (!cancel.signal.aborted) setFailure(error instanceof ApiError ? error.message : '暂时无法打开资料。') })
    return () => cancel.abort()
  }, [file, isPdf])
  useEffect(() => {
    const target = notes.find(item => item.note_id === noteId)
    setNote(undefined); setHeadings([]); setPinned({}); setNoteHeading(''); setNotice(''); setNoteJump(undefined)
    if (!target || !source) return
    const cancel = new AbortController()
    api.savedNote(target, cancel.signal).then(result => {
      if (cancel.signal.aborted) return
      if (!sameSource(source,{file_id:result.source_file_id, revision_id:result.source_revision_id,
        view_id:result.source_view_id})) { setNotice('笔记和原文的修订不一致，无法对照。'); return }
      setNote(result)
    }).catch(error => { if (!cancel.signal.aborted) setNotice(error instanceof ApiError ? error.message : '暂时无法打开笔记。') })
    return () => cancel.abort()
  }, [noteId, notes, source])
  const picture = useMemo(() => note ? (asset: string) => api.noteImage(note, asset) : undefined, [note])
  function valid(value: number) {
    return isPdf ? value >= 1 && value <= count : sourceHeadings.some(h => h.line === value)
  }
  const mapping: Mapping = {}
  if (note && source) for (const heading of headings) {
    const candidates = [...new Set(heading.refs.filter(r => sameSource(source,r.scope) &&
      r.kind === (isPdf ? 'page' : 'line') && valid(r.value)).map(r => r.value))]
    if (pinned[heading.id] && valid(pinned[heading.id])) mapping[heading.id] = pinned[heading.id]
    else if (candidates.length === 1) mapping[heading.id] = candidates[0]
  }
  function toSource(value: number) {
    if (!valid(value)) return
    if (isPdf) setPdfJump({page:value,serial:++sequence.current})
    else setSourceJump({line:value,serial:++sequence.current})
  }
  function sourceMoved(value: number, manual: boolean) {
    setPosition(value)
    const matching = sync && manual && uniqueBack(mapping,value)
    if (matching) setNoteJump({id:matching,serial:++sequence.current})
  }
  function onReference(ref: Link) {
    if (!source || !sameSource(source,ref.scope) || ref.kind !== (isPdf ? 'page' : 'line') || !valid(ref.value)) {
      setNotice('此引用不属于屏幕上的固定版本，或没有可定位的位置。')
      return
    }
    setNotice('')
    toSource(ref.value)
  }
  const title = local?.name || file?.relative_path
  return <section className="reader" aria-label="阅读工作台">
    <header className="reader-top"><button onClick={close}>返回资料</button><h1>{title}</h1>
      {source && notes.length > 0 && <label>已保存笔记 <select value={noteId} onChange={e => setNoteId(e.target.value)}>
        <option value="">只看原文</option>
        {notes.map(n => <option key={n.note_id} value={n.note_id}>{n.title}</option>)}
      </select></label>}
      {note && <label><input type="checkbox" checked={sync} onChange={e => setSync(e.target.checked)} /> 同步滚动</label>}
    </header>
    {note && <div className="reader-status">
      <span>{Object.keys(mapping).length ? '同步位置：' + Object.keys(mapping).length + ' 处' : '尚无可信对应位置，可分别滚动。'}</span>
      <span>{isPdf ? '当前原文第 ' + position + ' 页' : '当前原文第 ' + position + ' 行'}</span>
      <button disabled={!noteHeading || !valid(position)} onClick={() => {
        setPinned(rows => ({...rows,[noteHeading]:position}))
        setNotice('已为本次阅读绑定当前小节与原文；切换笔记后不保留。')
      }}>绑定当前位置</button>
    </div>}
    {(notice || failure) && <p className={failure ? 'error' : 'reader-status'} role={failure ? 'alert' : 'status'}>{failure || notice}</p>}
    {local ? <ArticlePane label="本地 Markdown 正文" markdown={local.markdown} /> : !source ?
      (!failure && <p role="status">{file?.observed_revision_id ? '正在读取…' : '这份资料还没有可读修订。'}</p>) :
      <div className={'reader-panes' + (note ? ' compare' : '')}>
        {note && <ArticlePane key={note.revision_id} label="笔记正文" markdown={note.markdown} imageUrl={picture}
          jump={noteJump} onHeadings={setHeadings} onReference={onReference}
          onCurrent={(heading, manual) => {setNoteHeading(heading.id); if (sync && manual && mapping[heading.id]) toSource(mapping[heading.id])}} />}
        {isPdf ? <PdfPane key={source.revision_id} url={api.pdf(source)} jump={pdfJump} onCurrent={sourceMoved} onCount={setCount} />
          : <ArticlePane key={source.revision_id} label="Markdown 原文" markdown={source.text}
            showOutline={!note} jump={sourceJump} onHeadings={setSourceHeadings} onReference={onReference}
            onCurrent={(h, manual) => { if (h.line) sourceMoved(h.line,manual) }} />}
      </div>}
  </section>
}
