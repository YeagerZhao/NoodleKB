import {useEffect,useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import { Icon } from './ui'
import type {SourceFile} from './api'
import type {Evidence} from './discoveryTransport'
import {projectsApi,failureText,type Project,type Thread} from './projectService'
import {ProjectRuns} from './ProjectRuns'
import {ProjectGraph} from './ProjectGraph'
import {ProjectFiles} from './ProjectFiles'
import {BatchGeneration} from './BatchGeneration'
import {HostActivity} from './HostActivity'

export type SpacePanel='create'|'runs'|'graph'|'files'|{sources:Evidence[];turn:string}
export type ProjectsState={
  list:Project[];current?:Project;choose(project?:Project):void;error:string
}

export function ProjectThreads({project,thread,epoch,choose,disabled}:{
  project:Project;thread?:string;epoch:number;choose(id:string):void;disabled:boolean
}) {
  const [rows,setRows]=useState<Thread[]>()
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    projectsApi.threads(project.id,controller.signal).then(value=>{
      if(!controller.signal.aborted){setError('');setRows(value.threads)}
    }).catch(e=>{if(!controller.signal.aborted){setRows([]);setError(failureText(e))}})
    return ()=>controller.abort()
  },[project.id,thread,epoch,retry])
  return <div className="project-threads">
    {error ? <p role="alert">{error} <button onClick={()=>setRetry(n=>n+1)}>重试</button></p>:
      !rows?.length&&<p>{rows?'还没有项目对话':'正在读取对话…'}</p>}
    {rows?.map(item=><button type="button" title={item.title} disabled={disabled||thread===item.thread_id} key={item.thread_id}
      aria-current={thread===item.thread_id?'true':undefined} onClick={()=>choose(item.thread_id)}>
      <Icon name="chat" size={15}/><span>{item.title||'项目对话'}</span>
    </button>)}
  </div>
}

export function SpaceRail({projects,show,slot,library,signOut,cloud,collapse,disabled,open}:{
  projects:ProjectsState;show(panel:SpacePanel):void;slot(node:HTMLElement|null):void;library():void;signOut():void;cloud:boolean
  collapse():void;disabled:boolean;open(item:Evidence):void
}){
  const {current,list}=projects
  const workspaces=Array.from(new Set(list.map(item=>item.workspace)))
  const workspace=current?.workspace||workspaces[0]||''
  return <nav className="space-rail" aria-label="工作区与项目" id="space-rail">
    <div className="wordmark"><span className="mark" aria-hidden="true">N</span>NoodleKB
      <button className="quiet-button" aria-label="收起项目栏" onClick={collapse}><Icon name="panel"/></button>
    </div>
    <button className="rail-shortcut" onClick={library} disabled={disabled}><Icon name="book"/>资料库</button>
    <div className="rail-heading">工作区
      <button className="quiet-button" title="新建项目" aria-label="新建项目" onClick={()=>show('create')} disabled={disabled}><Icon name="plus"/></button>
    </div>
    {projects.error && <p role="alert" className="error">{projects.error}</p>}
    {list.length>0 ? <>
      <select aria-label="选择工作区" disabled={disabled} value={workspace}
        onChange={e=>projects.choose(list.find(p=>p.workspace===e.target.value))}>
        {workspaces.map(name=><option key={name}>{name}</option>)}
      </select>
      <div className="workspace-projects">
        {list.filter(p=>p.workspace===workspace).map(p=><button className="rail-shortcut" key={p.id} disabled={disabled}
          aria-current={p.id===current?.id?'true':undefined} title={p.prefix} onClick={()=>p.id===current?.id?collapse():projects.choose(p)}>
          <Icon name="folder"/><span>{p.name}</span>
        </button>)}
      </div>
    </> : <button className="rail-shortcut" disabled={disabled} onClick={()=>show('create')}><Icon name="folder"/>创建第一个项目</button>}
    <section className="space-history" ref={slot} aria-label="会话历史"/>
    <footer><HostActivity projectId={current?.id} open={open}/>
      <div className="project-flex"><small>本人 · {cloud?'模型已授权':'仅本地'}</small>
        <button type="button" className="quiet-button" title="退出登录" aria-label="退出登录" onClick={signOut}><Icon name="exit"/></button></div>
    </footer>
  </nav>
}

function ProjectCreate({projects}:{projects:ProjectsState}){
  const [workspace,setWorkspace]=useState(projects.current?.workspace||projects.list[0]?.workspace||'学习')
  const [name,setName]=useState('')
  const [bind,setBind]=useState(false)
  const [prefix,setPrefix]=useState('sources/')
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const mounted=useRef(true)
  useEffect(()=>()=>{mounted.current=false},[])
  async function create(){
    if(busy)return
    setBusy(true);setError('')
    try{
      const project=await projectsApi.create({workspace:workspace.trim(),name:name.trim(),prefix:bind?prefix.trim():undefined})
      if(mounted.current)projects.choose(project)
    }catch(e){setError(failureText(e))}
    finally{setBusy(false)}
  }
  return <form className="project-create" onSubmit={e=>{e.preventDefault();void create()}}>
    <label>工作区<input required list="project-workspaces" value={workspace} onChange={e=>setWorkspace(e.target.value)} placeholder="选择或输入新工作区"/></label>
    <datalist id="project-workspaces">{Array.from(new Set(projects.list.map(p=>p.workspace))).map(w=><option key={w}>{w}</option>)}</datalist>
    <label>项目名<input required value={name} onChange={e=>setName(e.target.value)} placeholder="例如，机器学习"/></label>
    <label><input type="checkbox" checked={bind} onChange={e=>setBind(e.target.checked)}/> 绑定资料库中的已有目录</label>
    {bind ? <label>资料库内的相对路径<input required value={prefix} onChange={e=>setPrefix(e.target.value)}/></label>
      : <p>项目目录将建在 <strong>sources/{workspace.trim()}/{name.trim()||'项目名'}</strong></p>}
    <p>创建后可随时盘点、整理和建索引。工作区共用本机资料库。</p>
    {error&&<p className="error" role="alert">{error}</p>}
    <button type="submit" className="primary" disabled={busy||!workspace.trim()||!name.trim()||bind&&!prefix.trim()}>{busy?'正在创建…':'创建并进入'}</button>
  </form>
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
    {panel==='create'&&<ProjectCreate projects={projects}/>}
    {project&&panel==='runs'&&<ProjectRuns project={project} cloud={cloud} refresh={refresh}/>}
    {project&&panel==='files'&&<ProjectFiles project={project} cloud={cloud} refresh={refresh} read={read} files={files}
      more={more} busy={busy} loadMore={loadMore} batch={sources=>show({sources,turn:'manual:'+project.id+':'+crypto.randomUUID()})}/>}
    {project&&panel==='graph'&&<ProjectGraph key={project.id} project={project} cloud={cloud} open={open} epoch={epoch}/>}
    {typeof panel==='object'&&<BatchGeneration key={panel.turn} sources={panel.sources} turn={panel.turn} open={open} changed={notesChanged} cloud={cloud}/>}
  </Modal>
}
