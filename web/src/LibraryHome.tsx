import { ResizeHandle } from './ResizeHandle'
import { Fragment, useEffect, useMemo, useState } from 'react'
import { api } from './api'
import type { NoteDigest, SourceFile } from './api'
import type { FixedSource } from './readerModel'
import { Icon, Status } from './ui'
import { PrepareSource } from './Preparation'

export const fileName=(path:string)=>path.split('/').at(-1)||path
export const isPdf=(file:SourceFile)=>/\.pdf$/i.test(file.relative_path)
export const canOpen=(file:SourceFile)=>Boolean(file.observed_revision_id &&
  (file.status==='READY'||file.status==='PARSED'))
type Dir={path:string;title:string;children:Map<string,Dir>}
export function folderTree(files:SourceFile[]) {
  const root:Dir={path:'',title:'全部资料',children:new Map()}
  for (const file of files) {
    let dir=root
    for (const part of file.relative_path.split('/').slice(0,-1)) {
      if (!part) continue
      if (!dir.children.has(part)) dir.children.set(part,{path:dir.path?dir.path+'/'+part:part,title:part,children:new Map()})
      dir=dir.children.get(part)!
    }
  }
  return root
}

export function FolderRail({files,current,expanded,partial,open,toggle,expandedRail,toggleRail,width,resize}:{
  expandedRail:boolean;toggleRail():void;width:number;resize(value:number):void;
  files:SourceFile[];current:string;expanded:Set<string>;partial:boolean;open(path:string):void;toggle(path:string):void
}) {
  const root=useMemo(()=>folderTree(files),[files])
  function branch(dir:Dir) {
    const children=[...dir.children.values()].sort((a,b)=>a.title.localeCompare(b.title,'zh-CN'))
    if (!children.length) return null
    return <ul>{children.map(child=>{
      const hasChildren=child.children.size>0, isOpen=expanded.has(child.path)
      return <li key={child.path}>
        <div className="tree-entry">
          {hasChildren ? <button type="button" className="tree-toggle"
            aria-expanded={isOpen} aria-label={(isOpen?'收起':'展开')+' '+child.title}
            onClick={()=>toggle(child.path)}><span aria-hidden="true">{isOpen?'⌄':'›'}</span></button>:
            <span aria-hidden="true" className="tree-blank"/>}
          <button type="button" className="tree-folder" aria-current={current===child.path?'location':undefined}
            title={child.path} onClick={()=>open(child.path)}><Icon name="folder" size={15}/><span>{child.title}</span></button>
        </div>
        {hasChildren && isOpen && branch(child)}
      </li>
    })}</ul>
  }
  return <aside className="rail" aria-label="资料目录" data-open={expandedRail}>
    <button className="folder-rail-toggle" type="button" aria-label={expandedRail?'收起文件夹栏':'展开文件夹栏'} aria-controls="folder-rail-nav" aria-expanded={expandedRail}
      onClick={toggleRail}><Icon name="folder"/>文件夹<span aria-hidden="true">⌄</span></button>
    <ResizeHandle label="调整左侧文件夹栏宽度" value={width} min={176} max={350} onChange={resize}/>
    <nav id="folder-rail-nav" className="folder-rail" aria-label="资料文件夹">
      <button type="button" className="rail-home" aria-current={!current?'location':undefined} onClick={()=>open('')}>
        <Icon name="book" size={16}/>全部资料</button>
      {branch(root)}
    </nav>
    {expandedRail && partial && <p>显示已加载资料的目录。</p>}
  </aside>
}

const stateLabel:Record<string,string>={READY:'可阅读',PARSED:'已解析',OBSERVATION_FAILED:'无法读取',
  PENDING:'待处理',QUEUED:'待解析',FAILED:'处理失败',PARSING:'解析中',UNPARSED:'待解析',
  NEEDS_REVIEW:'待核对',RESERVING:'申请解析中',UPLOADING:'上传中',POLLING:'解析中'}
type Preference={source:FixedSource;note:NoteDigest}
type NoteState={key:string;source?:FixedSource;notes?:NoteDigest[];error?:string}
export function LibraryRows({files,folders,selected,owner,busy,select,openFolder,openFile,generate,showPath,cloud,updateStatus}:{
  cloud:boolean;updateStatus(id:string,status:string):void
  files:SourceFile[];folders:string[];showPath:boolean;selected:string;owner:boolean;busy:boolean;select(id:string):void;
  openFolder(name:string):void;openFile(file:SourceFile,preference?:Preference):void;generate(file:SourceFile):void
}) {
  const [expanded,setExpanded]=useState('')
  const [preparing,setPreparing]=useState('')
  const [noteState,setNoteState]=useState<NoteState>()
  const file=files.find(item=>item.file_id===expanded)
  const revision=file?.observed_revision_id, pdf=file && isPdf(file)
  const key=file&&revision ? file.file_id+':'+revision : ''
  useEffect(()=>{
    if(!expanded || !revision || !key) return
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
  },[expanded,revision,pdf,key])
  function toggle(file:SourceFile) {
    select(file.file_id)
    setNoteState(undefined)
    setExpanded(previous=>previous===file.file_id?'':file.file_id)
  }
  if (!folders.length && !files.length) return null
  return <table className="library-table" aria-busy={busy}>
    <thead><tr><th scope="col">资料名称</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
    <tbody>
      {folders.map(name=><tr key={'folder:'+name}>
        <th scope="row"><button type="button" className="library-name" onClick={()=>openFolder(name)}>
          <span className="library-type"><Icon name="folder" size={17}/></span><span>{name}</span>
        </button></th>
        <td><span className="table-folder-label">文件夹</span></td>
        <td><button type="button" className="quiet-button" aria-label={'打开文件夹 '+name} onClick={()=>openFolder(name)}>
          <Icon name="arrow" size={15}/>打开</button></td>
      </tr>)}
      {files.map(row=>{
        const name=fileName(row.relative_path), readable=canOpen(row), open=row.file_id===expanded
        return <Fragment key={row.file_id}>
          <tr className={selected===row.file_id?'library-selected':undefined}>
            <th scope="row"><button type="button" className="library-name" aria-pressed={selected===row.file_id}
              title={row.relative_path} onClick={()=>select(row.file_id)}>
              <span aria-hidden="true" className="library-type">{isPdf(row)?'PDF':'MD'}</span>
              <span>{name}{showPath && row.relative_path.includes('/') && <small>{row.relative_path.split('/').slice(0,-1).join('/')}</small>}{selected===row.file_id && row.observed_revision_id &&
                <small>修订 {row.observed_revision_id.slice(0,8)}</small>}</span>
            </button></th>
            <td><Status tone={readable?'success':/FAILED|NEEDS_REVIEW/.test(row.status)?'warning':'plain'}>
              {stateLabel[row.status]||row.status}</Status></td>
            <td><div className="library-actions">
              {readable && <button type="button" className="quiet-button" aria-label={'阅读 '+name}
                onClick={()=>openFile(row)}><Icon name="book" size={15}/>阅读</button>}
              {readable && <button type="button" className="quiet-button" aria-label={'关联笔记 '+name}
                aria-expanded={open} onClick={()=>toggle(row)}>笔记</button>}
              {owner && readable && isPdf(row) && <button type="button" className="quiet-button"
                aria-label={'生成笔记 '+name} onClick={()=>generate(row)}><Icon name="spark" size={15}/>生成</button>}
              {owner && row.observed_revision_id && row.status!=='OBSERVATION_FAILED' &&
                <button type="button" className="quiet-button" aria-label={'准备 '+name}
                  aria-expanded={preparing===row.file_id} onClick={()=>setPreparing(preparing===row.file_id?'':row.file_id)}>准备</button>}
              {!readable && !owner && <span className="table-folder-label">暂不可读</span>}
            </div></td>
          </tr>
          {owner && preparing===row.file_id && <tr className="library-notes"><td colSpan={3}>
            <PrepareSource key={row.observed_revision_id} file={row} cloud={cloud} pdf={isPdf(row)}
              update={status=>{if (status!==row.status) updateStatus(row.file_id,status)}}/>
          </td></tr>}
          {open && readable && <tr className="library-notes"><td colSpan={3}>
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
