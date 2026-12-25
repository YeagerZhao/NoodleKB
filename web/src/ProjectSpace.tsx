import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import { Icon } from './ui'
import type {SourceFile} from './api'
import type {Evidence} from './discoveryTransport'
import {projectsApi,failureText,type Project,type Thread} from './projectService'
import {pastedFolder} from './projectLocations'
import {ProjectRuns} from './ProjectRuns'
import {ProjectGraph} from './ProjectGraph'
import {ProjectFiles} from './ProjectFiles'
import {BatchGeneration} from './BatchGeneration'
import {HostActivity} from './HostActivity'

export type SpacePanel='create'|'runs'|'graph'|'files'|{sources:Evidence[];turn:string}
export type ProjectsState={
  list:Project[];current?:Project;error:string
  choose(project?:Project):void
  update(project:Project):void
}

export function ProjectThreads({project,thread,epoch,choose,disabled}:{
  project?:Project;thread?:string;epoch:number;choose(id:string):void;disabled:boolean
}) {
  const [rows,setRows]=useState<Thread[]>()
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    projectsApi.threads(project?.id,controller.signal).then(value=>{
      if(!controller.signal.aborted){setError('');setRows(value.threads)}
    }).catch(e=>{if(!controller.signal.aborted){setRows([]);setError(failureText(e))}})
    return ()=>controller.abort()
  },[project?.id,thread,epoch,retry])
  return <div className="project-threads">
    {error ? <p role="alert">{error} <button onClick={()=>setRetry(n=>n+1)}>重试</button></p>:
      !rows?.length&&<p>{rows?'暂无对话记录。':'正在读取对话…'}</p>}
    {rows?.map(item=><button type="button" title={item.title} disabled={disabled||thread===item.thread_id} key={item.thread_id}
      aria-current={thread===item.thread_id?'true':undefined} onClick={()=>choose(item.thread_id)}>
      <Icon name="chat" size={15}/><span>{item.title||'对话'}</span>
    </button>)}
  </div>
}

export function SpaceRail({projects,show,slot,library,signOut,restrictSession,cloud,collapse,disabled,open,refresh,hidden}:{
  projects:ProjectsState;show(panel:SpacePanel):void;slot(node:HTMLElement|null):void;library():void;signOut():void;cloud:boolean
  restrictSession():void;collapse():void;disabled:boolean;open(item:Evidence):void;refresh():void;hidden:boolean
}){
  const {current,list}=projects
  const nameCounts=new Map<string,number>()
  for(const project of list){
    const key=project.name.toLowerCase()
    nameCounts.set(key,(nameCounts.get(key)??0)+1)
  }
  return <nav hidden={hidden} className="space-rail" aria-label="项目列表" id="space-rail">
    <div className="wordmark"><span className="mark" aria-hidden="true">N</span>NoodleKB
      <button className="quiet-button" aria-label="收起项目栏" onClick={collapse}><Icon name="panel"/></button>
    </div>
    <button className="rail-shortcut" onClick={library} disabled={disabled}><Icon name="book"/>资料库</button>
    <div className="rail-heading">项目
      <button className="quiet-button" title="新建项目" aria-label="新建项目" onClick={()=>show('create')} disabled={disabled}><Icon name="plus"/></button>
    </div>
    {projects.error && <p role="alert" className="error">{projects.error}</p>}
    {list.length>0 ? <div className="rail-projects">
      {list.map(p=><button className="rail-shortcut" key={p.id} disabled={disabled}
        aria-current={p.id===current?.id?'true':undefined} title={p.path||p.prefix}
        onClick={()=>p.id===current?.id?collapse():projects.choose(p)}>
        <Icon name="folder"/><span>{p.name}
          {(nameCounts.get(p.name.toLowerCase())??0)>1&&<small>{p.path||p.prefix}</small>}
        </span>
      </button>)}
    </div> : <button className="rail-shortcut" disabled={disabled} onClick={()=>show('create')}><Icon name="folder"/>创建第一个项目</button>}
    <section className="space-history" ref={slot} aria-label="会话历史"/>
    <footer><HostActivity projectId={current?.id} open={open} refreshFiles={refresh}/>
      <div className="project-flex">{cloud ?
        <button type="button" className="quiet-button" disabled={disabled} onClick={restrictSession}>关闭模型授权</button>
        : <small>本人 · 仅本地</small>}
        <button type="button" className="quiet-button" title="退出登录" aria-label="退出登录" onClick={signOut}><Icon name="exit"/></button></div>
    </footer>
  </nav>
}

function ProjectCreate({projects,close}:{projects:ProjectsState;close():void}){
  const [directory,setDirectory]=useState('')
  const [error,setError]=useState('')
  const [pending,setPending]=useState<'pick'|'open'>()
  const mounted=useRef(false)
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false}},[])
  async function browse(){
    setPending('pick');setError('')
    try{
      const {path}=await projectsApi.pickFolder()
      if(path)setDirectory(path)
    }catch(e){setError(failureText(e))}
    finally{setPending(undefined)}
  }
  async function openFolder(){
    if(pending||!directory.trim())return
    setPending('open');setError('')
    try{
      const project=await projectsApi.open(directory.trim())
      if(!mounted.current)return
      close()
      projects.choose(project)
    }catch(e){setError(failureText(e));setPending(undefined)}
  }
  return <form className="project-create" onSubmit={e=>{e.preventDefault();void openFolder()}}>
    <div>
      <label htmlFor="project-directory">文件夹路径</label>
      <div className="project-picker">
        <input id="project-directory" autoFocus required disabled={!!pending} value={directory} autoComplete="off"
          spellCheck={false} aria-describedby="project-hint" placeholder="选择文件夹或粘贴完整路径"
          onChange={e=>{setDirectory(pastedFolder(e.target.value));setError('')}}/>
        <button type="button" disabled={!!pending} onClick={()=>void browse()}>
          <Icon name="folder"/>{pending==='pick'?'选择中…':'浏览…'}
        </button>
      </div>
      <p className="project-hint" id="project-hint">已有文件夹会直接打开。路径不存在时会自动创建文件夹。</p>
    </div>
    {error&&<p className="error" role="alert">{error}</p>}
    <div className="project-flex project-create-actions">
      <button type="button" disabled={pending==='open'} onClick={close}>取消</button>
      <button type="submit" className="primary" disabled={!!pending||!directory.trim()}>
        {pending==='open'?'正在打开…':'打开文件夹'}</button>
    </div>
  </form>
}

function ProjectLocation({project,update}:{project:Project;update(next:Project):void}){
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  async function setMoves(enabled:boolean){
    setBusy(true);setError('')
    try{update(await projectsApi.permissions(project.id,enabled))}
    catch(e){setError(failureText(e))}
    finally{setBusy(false)}
  }
  return <div className="project-location">
    <p className="project-path"><Icon name="folder"/><strong>{project.path||project.prefix}</strong></p>
    <label><input type="checkbox" checked={!!project.allow_moves} disabled={busy}
      onChange={e=>void setMoves(e.target.checked)}/> 允许整理和移出原件</label>
    {error&&<p role="alert" className="error">{error}</p>}
  </div>
}

function Modal({children,title,wide,hidden,close}:{children:ReactNode;title:string;wide:boolean;hidden:boolean;close():void}){
  const ref=useRef<HTMLDialogElement>(null)
  const returning=useRef(false)
  useLayoutEffect(()=>{
    const dialog=ref.current!
    if(hidden){returning.current=true;return}
    dialog.showModal()
    if(returning.current)dialog.querySelector<HTMLButtonElement>('.constellation-window [aria-current=true]')?.focus()
    return ()=>dialog.close()
  },[hidden])
  return <dialog className={'project-dialog'+(wide?' is-wide':'')} ref={ref} aria-label={title}
    onCancel={e=>{e.preventDefault();close()}}>
    <header><h2>{title}</h2><button type="button" className="quiet-button" aria-label="关闭窗口" onClick={close}><Icon name="close"/></button></header>
    <div className="project-body">{children}</div>
  </dialog>
}

export function SpaceDialog({panel,projects,close,hidden,open,files,cloud,refresh,epoch,show,read,more,busy,loadMore,notesChanged}:{
  panel:SpacePanel;projects:ProjectsState;close():void;hidden:boolean;open(item:Evidence):void
  files:SourceFile[];cloud:boolean;refresh():void;epoch:number;show(p:SpacePanel):void;read(file:SourceFile):void
  more:boolean;busy:boolean;loadMore():void;notesChanged():void
}){
  const project=projects.current
  const title=typeof panel==='object'?'批量生成笔记':({create:'新建项目',runs:'资料准备',files:'项目文件',graph:'项目图谱'})[panel]
  return <Modal title={title+(project&&panel!=='create'?' · '+project.name:'')} hidden={hidden} close={close} wide={panel==='graph'}>
    {panel==='create'&&<ProjectCreate projects={projects} close={close}/>}
    {project&&(panel==='runs'||panel==='files')&&<ProjectLocation project={project} update={projects.update}/>}
    {project&&panel==='runs'&&<ProjectRuns project={project} cloud={cloud} refresh={refresh}/>}
    {project&&panel==='files'&&<ProjectFiles project={project} cloud={cloud} refresh={refresh} read={read} files={files}
      more={more} busy={busy} loadMore={loadMore} batch={sources=>show({sources,turn:'manual:'+project.id+':'+crypto.randomUUID()})}/>}
    {project&&panel==='graph'&&<ProjectGraph key={project.id} project={project} cloud={cloud} open={open} epoch={epoch}/>}
    {typeof panel==='object'&&<BatchGeneration key={panel.turn} sources={panel.sources} turn={panel.turn} open={open} changed={notesChanged} cloud={cloud}/>}
  </Modal>
}
