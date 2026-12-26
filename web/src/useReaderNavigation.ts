import { useCallback, useEffect, useRef, useState } from 'react'
import type { SourceFile, NoteDigest } from './api'
import type { FixedSource } from './readerModel'
import type { Locator } from './discoveryTransport'

type Edition = { source: FixedSource; note: NoteDigest; section?: {line?:number;title:string} }
type Page = {
  file: SourceFile
  preferred?: Edition & {openCurrent?:boolean}
  fixed?: FixedSource
  mode?: 'source'|'note'|'compare'
  locator?: Locator
  local?: never
} | {
  local: {name:string; markdown:string}
  file?: never
  preferred?: never
  mode?: never
  fixed?: never
  locator?: never
}
type Entry = { page?: Page; search?: boolean }

// History contains only an opaque session marker and an index. No document or
// question enters the URL, browser history state, or persistent storage.
export function useReaderNavigation(editing:boolean) {
  const [session] = useState(()=>crypto.randomUUID())
  const pages = useRef<Entry[]>([{}])
  const current = useRef(0)
  const [page,setPage] = useState<Page>()
  const [readSource,setReadSource]=useState<FixedSource|null>()
  const [homeSearch,setHomeSearch] = useState(false)
  const [recent,setRecent] = useState<string[]>([])
  const positions = useRef(new Map<string,number>())
  const [editTarget,setEditTarget] = useState<Edition>()
  const [readingNote,setReadingNote]=useState<Edition>()
  const [openFailure,setOpenFailure] = useState('')
  // A confirmation response may arrive after manual editing has started.
  const editingNow=useRef(editing)
  editingNow.current=editing

  const show = useCallback((entry:Entry)=>{
    setReadSource(undefined)
    setEditTarget(undefined)
    setReadingNote(undefined)
    setOpenFailure('')
    setHomeSearch(Boolean(entry.search))
    setPage(entry.page)
    const id = entry.page?.file?.file_id
    if (id) setRecent(ids=>[id, ...ids.filter(key=>key!==id)].slice(0,5))
  },[])

  useEffect(()=>{
    history.replaceState({session,index:0},'')
  },[session])

  useEffect(()=>{
    function pop(event:PopStateEvent) {
      const next = event.state?.session===session ? event.state.index : 0
      if (next===current.current) return
      if (editing) {
        history.go(current.current-next)
        setOpenFailure('请先保存笔记或退出编辑。')
        return
      }
      current.current = pages.current[next] ? next : 0
      show(pages.current[current.current])
    }
    window.addEventListener('popstate',pop)
    return ()=>window.removeEventListener('popstate',pop)
  },[editing,session,show])

  function visit(next:Page, fromSearch=false) {
    if (editing) { setOpenFailure('请先保存笔记或退出编辑。'); return }
    const index=current.current+1
    pages.current[current.current].search=fromSearch
    pages.current.splice(index, pages.current.length, {page:next})
    history.pushState({session,index},'')
    current.current=index
    show(pages.current[index])
  }

  // Remember the actual version chosen in the reader, including manual saves.
  // Do not remount the active reader while the user selects another edition.
  const onNoteChange=useCallback((note?:NoteDigest,source?:FixedSource,mode?:'source'|'note'|'compare',section?:Edition['section'])=>{
    const entry=pages.current[current.current]
    const active=entry.page
    if (!active?.file || !source || active.file.file_id!==source.file_id ||
        active.file.observed_revision_id!==source.revision_id) return
    const fixed={file_id:source.file_id, revision_id:source.revision_id, view_id:source.view_id}
    const preferred=note ? {source:fixed, note:{note_id:note.note_id,revision_id:note.revision_id,title:note.title}} : undefined
    entry.page={file:active.file, fixed, preferred,mode,locator:active.locator}
    setReadingNote(preferred && mode!=='source' ? {...preferred,section} : undefined)
    setEditTarget(old=>old?.note.note_id===note?.note_id && old?.note.revision_id===note?.revision_id ? old : undefined)
  },[])

  function onSaved(note:NoteDigest) {
    const entry=pages.current[current.current]
    const active=entry.page
    if (editingNow.current || !active?.preferred || active.preferred.note.note_id!==note.note_id) return
    const source=active.preferred.source
    entry.page={file:active.file, fixed:source, preferred:{source,note}}
    show(entry)
  }

  return {page,visit,readSource,setReadSource,homeSearch,setHomeSearch,recent,positions:positions.current,entryIndex:current.current,
    readingNote,editTarget,setEditTarget,onNoteChange,onSaved,openFailure,setOpenFailure,
    backLabel:pages.current[current.current-1]?.search ? '返回搜索结果' : current.current>1 ? '返回上次阅读' : '返回资料'}
}
