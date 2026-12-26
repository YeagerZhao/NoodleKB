import {useEffect,useRef,useState} from 'react'
import {api,type SourceFile} from './api'
import {failureText, projectsApi,type Project,type ProjectRun,type Removed} from './projectService'
import {folderPath,projectLocation} from './projectLocations'
import {fileName,canOpen,isPdf} from './LibraryHome'
import {Icon} from './ui'
import {prepareFile} from './PrepareSource'
import {ProjectReport} from './ProjectRuns'
import type {Evidence} from './discoveryTransport'

function encode(file:File) {
  return new Promise<string>((resolve,reject)=>{
    const reader=new FileReader()
    reader.onerror=()=>reject(new Error('读取文件失败。'))
    reader.onload=()=>resolve(String(reader.result).split(',')[1])
    reader.readAsDataURL(file)
  })
}

export function ProjectFiles({project,files,cloud,refresh,read,batch,more,busy,loadMore}:{
  project:Project;files:SourceFile[];cloud:boolean;refresh():void;read(file:SourceFile):void
  batch(items:Evidence[]):void;more:boolean;busy:boolean;loadMore():void
}) {
  const [filter,setFilter]=useState('')
  const [checked,setChecked]=useState<Set<string>>(new Set())
  const [removed,setRemoved]=useState<Removed[]>([])
  const [pending,setPending]=useState<Removed&{digest:string;notes:number}>()
  const [run,setRun]=useState<ProjectRun>()
  const [message,setMessage]=useState('')
  const [error,setError]=useState('')
  const [working,setWorking]=useState(false)
  const [file,setFile]=useState<File>()
  const [useCloud,setUseCloud]=useState(cloud)
  const uploader=useRef<HTMLInputElement>(null)
  const active=useRef(new AbortController())
  const retry=useRef<{action:string;key:string}|undefined>(undefined)
  const idle=!working&&!busy
  const selected=files.filter(f=>checked.has(f.file_id))
  const visible=files.filter(f=>f.relative_path.toLowerCase().includes(filter.trim().toLowerCase()))
  function refreshList(){
    const {signal}=active.current
    projectsApi.removed(project.id,signal).then(data=>setRemoved(data.removed)).catch(e=>{
      if(!signal.aborted)setError(failureText(e))
    })
  }
  useEffect(()=>{
    active.current=new AbortController()
    refreshList()
    return ()=>active.current.abort()
  },[project.id])
  async function handle(fn:()=>Promise<void>){
    if(!idle)return
    setError('');setMessage('');setWorking(true)
    try {await fn()}catch(e){setError(failureText(e))}
    finally{setWorking(false)}
  }
  async function generate(){
    const docs=[]
    const {signal}=active.current
    for(const f of selected){
      await prepareFile(f,signal,status=>setMessage(fileName(f.relative_path)+' · '+status),setError)
      const state=await api.preparation(f.file_id,signal)
      if(!state.view_id || state.revision_id!==f.observed_revision_id)throw new Error('所选资料已变化，请刷新后重试。')
      docs.push({file_id:f.file_id,revision_id:state.revision_id,view_id:state.view_id,relative_path:f.relative_path,kind:'PDF' as const})
    }
    signal.throwIfAborted()
    refresh()
    batch(docs)
  }
  function change(action:'remove'|'restore'|'import',target?:Removed,confirm=false){
    void handle(async()=>{
      const name=action+':'+(target?.file_id||file?.name)+':'+confirm
      if(retry.current?.action!==name)retry.current={action:name,key:crypto.randomUUID()}
      const request_id=retry.current.key
      const result=await projectsApi.change(project.id,action==='import'
        ? {request_id,action,filename:file!.name,content_base64:await encode(file!),allow_cloud:useCloud}
        : {request_id,action,file_id:target!.file_id,revision_id:target!.revision_id,allow_cloud:false,
           ...(action==='remove'?{confirm,preview_digest:confirm?pending?.digest:undefined}:{})})
      retry.current=undefined
      if(result.state==='preview'){
        if(!result.digest||!target)throw new Error('无法确认移除范围。')
        setPending({...target,path:result.path,digest:result.digest,notes:result.notes||0})
        return
      }
      if(result.state!=='completed')throw new Error('操作状态待核对，请刷新清单。')
      setPending(undefined);setFile(undefined);setChecked(new Set())
      setRun(result.run)
      setMessage(({import:'已导入',restore:'已恢复',remove:'已移出项目'})[action]+' '+projectLocation(project,result.path))
      refreshList();refresh()
    })
  }
  return <>
    <div className="file-tools project-flex">
      <input type="search" aria-label="筛选项目文件" value={filter} placeholder="搜索文件名或目录" onChange={e=>setFilter(e.target.value)}/>
      <input hidden ref={uploader} type="file" accept=".pdf,.md" onChange={e=>{
        const chosen=e.target.files?.[0];e.target.value=''
        if(!chosen)return
        if(chosen.size>32*1024*1024||!chosen.size||!(/\.(pdf|md)$/i).test(chosen.name)){
          setError('请选择不超过 32 MiB 的非空 PDF 或 Markdown 文件。');return
        }
        retry.current=undefined;setError('');setFile(chosen)
      }}/>
      <button disabled={!idle||!!pending} onClick={()=>uploader.current?.click()}><Icon name="plus"/>添加文件</button>
      {cloud && <button disabled={!idle||!selected.length||!!pending||!!file} className="primary" onClick={()=>void handle(generate)}>生成笔记{selected.length?'（'+selected.length+'）':''}</button>}
    </div>
    {selected.length>0 && cloud && <small>将按需解析所选 PDF 并建立原文索引，使用已授权的服务。</small>}
    {file && <section className="project-options">
      <strong>添加 {file.name}</strong>
      <p>导入至 {folderPath(project.path||project.prefix,'待整理')}，未占用的路径才会写入。</p>
      {cloud&&<label><input type="checkbox" checked={useCloud} disabled={working} onChange={e=>{retry.current=undefined;setUseCloud(e.target.checked)}}/> 允许解析 PDF 并将标题和正文切片发给向量服务</label>}
      <div className="project-flex"><button disabled={!idle} onClick={()=>change('import')} className="primary">确认添加</button>
        <button disabled={working} onClick={()=>setFile(undefined)}>取消</button></div>
    </section>}
    {pending&&<section className="project-options">
      <strong>移出 {projectLocation(project,pending.path)}？</strong>
      <p>关联 {pending.notes} 篇笔记。移出后，原件及关联笔记不再出现在当前项目的检索和图谱中。可以恢复，历史版本保留。</p>
      <div className="project-flex"><button disabled={!idle||!project.allow_moves} onClick={()=>change('remove',pending,true)} className="primary">确认移出</button>
        <button disabled={working} onClick={()=>setPending(undefined)}>取消</button></div>
    </section>}
    {working && <p role="status">正在处理，请不要重复提交。</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {message && <p role="status">{message}</p>}
    {run && <ProjectReport key={run.id} project={project} cloud={cloud} refresh={refresh} initial={run} compact/>}
    {!visible.length && <p>{busy?'正在读取…':filter?'没有匹配的资料。':'这里还没有登记的文件。添加文件，或从「资料准备」同步已有目录。'}</p>}
    <ul className="project-files">
      {visible.map(row=>{
        const path=row.relative_path.slice(project.prefix.length+1)
        const readable=canOpen(row)
        return <li key={row.file_id}>
          {cloud&&<input type="checkbox" aria-label={'选择 '+path} checked={checked.has(row.file_id)}
            disabled={!idle||!row.observed_revision_id||row.status==='OBSERVATION_FAILED'||!isPdf(row)||(!checked.has(row.file_id)&&checked.size>=20)}
            onChange={e=>{
              const next=new Set(checked)
              if(e.target.checked)next.add(row.file_id)
              else next.delete(row.file_id)
              setChecked(next)
            }}/>}
          <button type="button" className="file-open" disabled={!readable||working} title={projectLocation(project,row.relative_path)} onClick={()=>read(row)}>
            <Icon name="file"/><span>{fileName(path)}<small>{path.includes('/')?path.slice(0,path.lastIndexOf('/')):'项目根目录'}{!readable && ' · 待准备'}</small></span>
          </button>
          <button className="quiet-button" disabled={!idle||!project.allow_moves||!row.observed_revision_id||!!pending||!!file}
            title={project.allow_moves?undefined:'请先在上方开启整理和移出权限'}
            onClick={()=>change('remove',{path:row.relative_path,file_id:row.file_id,revision_id:row.observed_revision_id!})}>移出</button>
        </li>
      })}
    </ul>
    {more && <button disabled={!idle} onClick={loadMore}>加载更多</button>}
    {removed.length>0&&<details><summary>已移出的资料（{removed.length}）</summary><ul className="project-files">
      {removed.map(row=><li key={row.file_id}><span>{projectLocation(project,row.path)}</span><button disabled={!idle||!!pending||!!file} onClick={()=>change('restore',row)}>恢复</button></li>)}
    </ul></details>}
  </>
}
