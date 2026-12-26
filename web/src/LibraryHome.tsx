import { Fragment, useEffect, useId, useMemo, useState } from 'react'
import { api } from './api'
import type { NoteDigest, SourceFile } from './api'
import type { FixedSource } from './readerModel'
import { Icon, Status } from './ui'
import { PrepareSource } from './Preparation'

export const fileName=(path:string)=>path.split('/').at(-1)||path
export const isPdf=(file:SourceFile)=>/\.pdf$/i.test(file.relative_path)
export const canOpen=(file:SourceFile)=>Boolean(file.observed_revision_id &&
  (file.status==='READY'||file.status==='PARSED'))
type Dir={path:string;title:string;files:SourceFile[];children:Map<string,Dir>}
export function folderTree(files:SourceFile[]) {
  const root:Dir={path:'',title:'全部资料',files:[],children:new Map()}
  for (const file of files) {
    let dir=root
    for (const part of file.relative_path.split('/').slice(0,-1)) {
      if (!part) continue
      if (!dir.children.has(part)) dir.children.set(part,{path:dir.path?dir.path+'/'+part:part,title:part,files:[],children:new Map()})
      dir=dir.children.get(part)!
    }
    dir.files.push(file)
  }
  return root
}

export function FolderRail({shortcuts,files,current,expanded,partial,open,toggle,expandedRail,selected,read,recent=[],loadMore,busy}:{
  shortcuts?:React.ReactNode;selected:string;read(file:SourceFile):void
  expandedRail:boolean;recent?:SourceFile[];loadMore?():void;busy?:boolean
  files:SourceFile[];current:string;expanded:Set<string>;partial:boolean;open(path:string):void;toggle(path:string):void
}) {
  const [filter,setFilter]=useState('')
  const query=filter.trim().toLowerCase()
  const matches=useMemo(()=>query ? files.filter(file=>file.relative_path.toLowerCase().includes(query)) : files,[files,query])
  const root=useMemo(()=>folderTree(matches),[matches])
  function readAt(file:SourceFile) {
    open(file.relative_path.split('/').slice(0,-1).join('/'))
    read(file)
  }
  function branch(dir:Dir) {
    const children=[...dir.children.values()].sort((a,b)=>a.title.localeCompare(b.title,'zh-CN'))
    const documents=dir.files.slice().sort((a,b)=>a.relative_path.localeCompare(b.relative_path,'zh-CN'))
    return <ul>{children.map(child=>{
      const hasChildren=child.children.size>0 || child.files.length>0, isOpen=Boolean(query)||expanded.has(child.path)
      return <li key={child.path}>
        <div className="tree-entry">
          {hasChildren && !query ? <button type="button" className="tree-toggle"
            aria-expanded={isOpen} aria-label={(isOpen?'收起':'展开')+' '+child.title}
            onClick={()=>toggle(child.path)}><Icon name={isOpen?'down':'chevronRight'} size={15}/></button>:
            <span aria-hidden="true" className="tree-blank"/>}
          <button type="button" className="tree-folder" aria-current={current===child.path?'location':undefined}
            title={child.path} onClick={()=>{setFilter('');open(child.path)}}><Icon name="folder" size={15}/><span>{child.title}</span></button>
        </div>
        {hasChildren && isOpen && branch(child)}
      </li>
    })}{documents.map(file=><li key={file.file_id}><button className="tree-doc" type="button"
      title={file.relative_path} aria-current={file.file_id===selected?'page':undefined}
      onClick={()=>readAt(file)}><Icon name="file" size={15}/><span>{fileName(file.relative_path)}</span></button></li>)}</ul>
  }
  return <aside className="rail" aria-label="资料目录" hidden={!expandedRail}>
    {shortcuts}
    <label className="filter-files">
      <Icon name="search" size={16}/>
      <input id="library-filter" type="search" aria-label="筛选文件名或路径" placeholder="筛选文件名或路径" value={filter}
        onKeyDown={event=>{
          if (event.nativeEvent.isComposing || event.nativeEvent.keyCode===229) return
          if (event.key==='Enter' && query && matches.length===1) readAt(matches[0])
        }}
        onChange={event=>setFilter(event.currentTarget.value)}/>
    </label>
    <nav id="folder-rail-nav" className="folder-rail" aria-label="资料文件夹">
      <button type="button" className="rail-home" aria-current={!current?'location':undefined} onClick={()=>{setFilter('');open('')}}>
        <Icon name="book" size={16}/>全部资料 <small>{files.length}{partial?'+':''}</small></button>
      {query && <p role="status">已加载资料中匹配 {matches.length} 份{matches.length===1 && canOpen(matches[0])?' · 回车打开':''}</p>}
      {!query && recent.length>0 && <details className="rail-recent" open>
        <summary>最近阅读</summary>
        {recent.map(file=><button type="button" key={file.file_id} className="tree-doc" title={file.relative_path}
          aria-label={'最近阅读 '+file.relative_path} onClick={()=>readAt(file)}>
          <Icon name="file" size={15}/><span>{fileName(file.relative_path)}</span>
        </button>)}
      </details>}
      {branch(root)}
    </nav>
    {partial && <div className="rail-paging">
      <span>已加载 {files.length} 份</span>
      {loadMore && <button type="button" disabled={busy} onClick={loadMore}>{busy?'正在加载…':'加载更多'}</button>}
    </div>}
  </aside>
}

const stateLabel:Record<string,string>={READY:'可阅读',PARSED:'已解析',OBSERVATION_FAILED:'无法读取',
  PENDING:'待处理',QUEUED:'待解析',FAILED:'处理失败',PARSING:'解析中',UNPARSED:'待解析',
  NEEDS_REVIEW:'待核对',RESERVING:'申请解析中',UPLOADING:'上传中',POLLING:'解析中'}
type Preference={source:FixedSource;note:NoteDigest}
type NoteState={key:string;source?:FixedSource;notes?:NoteDigest[];error?:string}
function FileDetails({file,prepare,expanded}:{
  file:SourceFile; prepare?:()=>void; expanded:boolean
}) {
  const id=useId()
  const name=fileName(file.relative_path)
  return <>
    <button className="quiet-button file-more" type="button" popoverTarget={id}
      aria-label={'更多操作 '+name} title="更多操作">•••</button>
    <div className="file-popover" id={id} popover="auto">
      <strong>{file.relative_path}</strong>
      {file.last_sync_at && <small>最近同步　{new Date(file.last_sync_at).toLocaleString('zh-CN')}</small>}
      {file.observed_revision_id && <small>修订　{file.observed_revision_id.slice(0,8)}</small>}
      {prepare && <button type="button" popoverTarget={id} popoverTargetAction="hide"
        aria-label={'准备 '+name} aria-expanded={expanded} onClick={prepare}>
        <Icon name="settings" size={15}/>{expanded?'收起资料准备':'资料准备与索引'}
      </button>}
    </div>
  </>
}

export function LibraryRows({generating,active,files,folders,selected,owner,busy,select,openFolder,openFile,generate,showPath,cloud,updateStatus,notesEpoch,allowPreview,preview,previewBusy}:{
  allowPreview(name:string):boolean;preview(name:string):void;previewBusy:boolean
  notesEpoch:number
  cloud:boolean;updateStatus(id:string,status:string,revision?:string):void
  active:boolean;files:SourceFile[];folders:string[];showPath:boolean;selected:string;owner:boolean;busy:boolean;select(id:string):void;
  generating:boolean;openFolder(name:string):void;openFile(file:SourceFile,preference?:Preference):void;generate(file:SourceFile):void
}) {
  const [expanded,setExpanded]=useState('')
  const [preparing,setPreparing]=useState('')
  const [noteState,setNoteState]=useState<NoteState>()
  const file=files.find(item=>item.file_id===expanded)
  const revision=file?.observed_revision_id, pdf=file && isPdf(file)
  const key=file&&revision ? file.file_id+':'+revision+':'+notesEpoch : ''
  useEffect(()=>{
    if(!active || !expanded || !revision || !key) return
    setNoteState(undefined)
    const c=new AbortController()
    api.source(expanded,revision,Boolean(pdf),c.signal).then(async source=>{
      if (source.file_id!==expanded || source.revision_id!==revision || !source.view_id) {
        throw new Error('资料版本已变化，请重新加载资料。')
      }
      const notes=await api.sourceNotes(source,c.signal)
      if (!c.signal.aborted) setNoteState({key,source,notes})
    }).catch(error=>{
      if (!c.signal.aborted) setNoteState({key,error:error instanceof Error?error.message:'无法读取关联笔记。'})
    })
    return ()=>c.abort()
  },[active,expanded,revision,pdf,key])
  function toggleNotes(file:SourceFile) {
    setPreparing('')
    select(file.file_id)
    setNoteState(undefined)
    setExpanded(previous=>previous===file.file_id?'':file.file_id)
  }
  function togglePreparation(file:SourceFile) {
    setExpanded('')
    setPreparing(value=>value===file.file_id?'':file.file_id)
  }
  if (!folders.length && !files.length) return null
  return <table className="library-table" aria-busy={busy}>
    <thead><tr><th scope="col">资料名称</th><th scope="col">状态</th><th className="sync-time" scope="col">最近同步</th><th scope="col">操作</th></tr></thead>
    <tbody>
      {folders.map(name=><tr key={'folder:'+name} className="library-entry folder-row">
        <th scope="row"><button type="button" className="library-name" onClick={()=>openFolder(name)}>
          <span className="library-type"><Icon name="folder" size={17}/></span><span>{name}</span>
        </button></th>
        <td><span className="table-folder-label">文件夹</span></td>
        <td className="sync-time">—</td>
        <td>{allowPreview(name) ? <button type="button" className="quiet-button" aria-label={'预览整理 '+name}
          disabled={previewBusy} onClick={()=>preview(name)}>预览整理</button> :
          <Icon name="chevronRight" className="folder-enter" size={16}/>}</td>
      </tr>)}
      {files.map(row=>{
        const name=fileName(row.relative_path), readable=canOpen(row), open=row.file_id===expanded
        const preparable=owner && Boolean(row.observed_revision_id) && row.status!=='OBSERVATION_FAILED'
        const preparingRow=preparing===row.file_id
        return <Fragment key={row.file_id}>
          <tr className={selected===row.file_id?'library-entry library-selected':'library-entry'}>
            <th scope="row"><button type="button" className="library-name" aria-current={selected===row.file_id?'true':undefined}
              disabled={!readable && !preparable} title={row.relative_path}
              onClick={()=>readable ? openFile(row) : togglePreparation(row)}>
              <span aria-hidden="true" className="library-type" data-pdf={isPdf(row)}>{isPdf(row)?'PDF':'MD'}</span>
              <span>{name}{showPath && row.relative_path.includes('/') && <small>{row.relative_path.split('/').slice(0,-1).join('/')}</small>}</span>
            </button></th>
            <td><Status tone={readable?'success':/FAILED|NEEDS_REVIEW/.test(row.status)?'warning':'plain'}>
              {stateLabel[row.status]||row.status}</Status></td>
            <td className="sync-time">{row.last_sync_at ? <time dateTime={row.last_sync_at}>{new Date(row.last_sync_at).toLocaleDateString('zh-CN')}</time> : '—'}</td>
            <td><div className="library-actions">
              {readable && <button type="button" className="quiet-button" title="查看关联笔记" aria-label={'关联笔记 '+name}
                aria-expanded={open} onClick={()=>toggleNotes(row)}><Icon name="note" size={15}/>笔记</button>}
              {preparable && cloud && isPdf(row) && <button type="button" className="quiet-button"
                disabled={generating} title="生成笔记，按需解析并建立向量索引" aria-label={'生成笔记 '+name} onClick={()=>generate(row)}><Icon name="spark" size={15}/>生成笔记</button>}
              {!readable && preparable && (!isPdf(row)||!cloud) && <button type="button" className="quiet-button" aria-label={'准备 '+name}
                aria-expanded={preparingRow} onClick={()=>togglePreparation(row)}>准备</button>}
              <FileDetails file={row} expanded={preparingRow}
                prepare={preparable && (readable||cloud) ? ()=>togglePreparation(row) : undefined}/>
            </div></td>
          </tr>
          {preparable && preparingRow && <tr className="library-notes"><td colSpan={4}>
            <PrepareSource key={row.observed_revision_id} file={row} cloud={cloud} pdf={isPdf(row)}
              close={()=>setPreparing('')} update={(status,submitted)=>{
                if (submitted || status!==row.status) updateStatus(row.file_id,status,row.observed_revision_id ?? undefined)
              }}/>
          </td></tr>}
          {open && readable && <tr className="library-notes"><td colSpan={4}>
            {noteState?.key!==key ? <p role="status">正在读取关联笔记…</p>:
              noteState?.error ? <p className="error" role="alert">{noteState.error}</p>:
              noteState?.notes?.length ? <ul aria-label={'关联笔记 '+name}>{noteState.notes.map(note=>
                <li key={note.note_id}><button type="button" className="quiet-button" onClick={()=>{
                  if(noteState.source) openFile(row,{source:noteState.source,note})
                }}><Icon name="file" size={15}/>{note.title||'未命名笔记'}</button></li>)}</ul>:
              <p>此版本还没有已保存的关联笔记。</p>}
          </td></tr>}
        </Fragment>
      })}
    </tbody>
  </table>
}
