import {useEffect,useEffectEvent,useRef,useState} from 'react'
import { Icon, Status } from './ui'
import { ApiError } from './api'
import {failureText, projectsApi, type Project, type ProjectRun} from './projectService'
import {projectLocation} from './projectLocations'

const states:Record<string,string>={running:'执行中',completed:'已结束',partial:'部分完成',interrupted:'已中断',failed:'失败'}
const stages:Record<string,string>={queued:'排队',scan:'扫描目录',parse:'解析',organize:'整理',index:'建立索引',finished:'完成'}
const disposition:Record<string,string>={moved:'已归位',unchanged:'原位',pending:'待确认',unresolved:'未确定',skipped:'跳过'}

type Props={project:Project;cloud:boolean;refresh():void}

export function ProjectReport({project,cloud,refresh,initial,compact=false}:{initial:ProjectRun;compact?:boolean}&Props) {
  const [run,setRun]=useState(initial)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [reconnect,setReconnect]=useState(0)
  const resumeKey=useRef<string|undefined>(undefined)
  const changed=useEffectEvent(refresh)
  useEffect(()=>{
    if(run.state!=='running') return
    const controller=new AbortController()
    const {signal}=controller
    let timer:number
    const update=async()=>{
      try {
        const next=await projectsApi.report(project.id,run.id,signal)
        if(signal.aborted)return
        setRun(next);setError('')
        if(next.state==='running') timer=window.setTimeout(update,2000)
        else changed()
      } catch (e) {
        if(!signal.aborted)setError(failureText(e))
      }
    }
    void update()
    return ()=>{controller.abort();clearTimeout(timer)}
  },[project.id,run.id,run.state,reconnect])
  async function resume() {
    if(busy)return
    setBusy(true)
    resumeKey.current??=crypto.randomUUID()
    try {
      const next=await projectsApi.prepare(project.id,{request_id:resumeKey.current,action:'resume',run_id:run.id,allow_cloud:cloud})
      setRun(next);resumeKey.current=undefined;setError('')
      if(next.state!=='running')refresh()
    } catch(e) {setError(failureText(e))}
    finally {setBusy(false)}
  }
  if(run.project_id!==project.id)return null
  const {summary:s}=run
  const preview=run.action==='preview'
  const working=run.state==='running'
  const unresolved=run.items.filter(row=>row.organization==='pending'||row.organization==='unresolved').length
  const timings=['scan','parse','organize','index'].flatMap(key=>{
    const seconds=run.stage_seconds?.[key]
    return seconds==null?[]:[stages[key]+' '+seconds.toFixed(1)+' 秒']
  })
  return <section className="project-report" aria-label="项目处理报告">
    <div className="project-flex"><strong>{preview?'盘点目录':'资料准备'}</strong>
      <Status tone={working?'active':run.state==='completed'?'success':'warning'}>
        {states[run.state]||run.state}{working&&run.stage?' · '+(stages[run.stage]||run.stage):''}
      </Status>
      <small title={run.id}>任务 {run.id.slice(0,8)}</small>
    </div>
    <p role="status">{s.total} 份资料{preview ? ' · 仅按文件名盘点，未读取正文或移动原件' :
      <>，已解析 {s.parsed}，已归位 {s.moved}，归属未定 {unresolved}，本地可搜 {s.indexed}，向量就绪 {s.ready}，待处理 {s.pending}</>}</p>
    {timings.length>0&&<p><small>阶段累计用时　{timings.join(' · ')}</small></p>}
    {!!run.unsupported&&<p>另有 {run.unsupported} 份不支持的文件，保留原样。</p>}
    {!!run.withdrawn?.length&&<details><summary>已撤回 {run.withdrawn.length} 个旧路径</summary>
      {run.withdrawn.map(row=><p key={row.file_id}>{row.relative_path}</p>)}</details>}
    {run.errors.map((err,i)=><p className="error" key={i}>{err.relative_path&&err.relative_path+' · '}{err.message || err.code}</p>)}
    {run.items.length>0 && <details open={compact?undefined:true}>
      <summary>逐份查看 · {project.name}</summary>
      <ul className="project-inventory">
        {run.items.map((item,i)=><li key={item.path+i}>
          <div>{item.from_path && item.from_path!==item.path && <small>{projectLocation(project,item.from_path)} → </small>}{projectLocation(project,item.path)}</div>
          {!preview && <small>{disposition[item.organization]||item.organization} · {item.parse==='parsed'?'已解析':'待解析'}
            {' · '}{item.indexed?'切片 '+item.chunks+'，向量 '+item.vectors:'待建本地索引'}</small>}
          {item.suggestion&&<small>建议目录 · {projectLocation(project,item.suggestion)}</small>}
          {item.reason&&<small>{item.reason}</small>}
          {(item.code||item.message) && <small className="project-warning"> {item.message||item.code}</small>}
        </li>)}
      </ul>
    </details>}
    {error && <p role="alert" className="error">{error}</p>}
    {error && working && <button type="button" onClick={()=>setReconnect(i=>i+1)}>重新连接此任务</button>}
    {!preview && ['partial','interrupted'].includes(run.state) &&
      <button type="button" disabled={busy} onClick={()=>void resume()}>{busy?'正在接续…':'继续未完成项'}</button>}
  </section>
}

export function ProjectRuns({project,cloud,refresh}:Props) {
  const [history,setHistory]=useState<ProjectRun[]>()
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [organize,setOrganize]=useState(false)
  const canOrganize=cloud&&!!project.allow_moves
  useEffect(()=>{if(!canOrganize)setOrganize(false)},[canOrganize])
  const pending=useRef<Parameters<typeof projectsApi.prepare>[1] | undefined>(undefined)
  useEffect(()=>{
    const controller=new AbortController()
    projectsApi.runs(project.id,controller.signal).then(data=>setHistory(data.runs)).catch(e=>{
      if(!controller.signal.aborted) setError(failureText(e))
    })
    return ()=>controller.abort()
  },[project.id])
  async function submit(action:'preview'|'prepare'){
    if(busy)return
    setBusy(true);setError('')
    pending.current??={request_id:crypto.randomUUID(),action,allow_cloud:action==='prepare'&&cloud,organize:action==='prepare'&&canOrganize&&organize}
    try {
      const next=await projectsApi.prepare(project.id,pending.current)
      pending.current=undefined
      setHistory(items=>[next,...(items||[]).filter(old=>old.id!==next.id)])
      if(next.state!=='running')refresh()
    } catch(e){
      if(e instanceof ApiError&&e.status>=400&&e.status<500)pending.current=undefined
      setError(failureText(e))
    }
    finally{setBusy(false)}
  }
  return <>
    <section className="project-options">
      <p>仅盘点会列出文件名，不上传或移动原件。</p>
      <label><input type="checkbox" checked={canOrganize&&organize} disabled={!canOrganize||busy||!!pending.current} onChange={e=>setOrganize(e.target.checked)}/> 按内容分类，并将确认归属的原件移动到项目内</label>
      {!project.allow_moves&&cloud&&<p>要按内容分类，请先在上方开启整理权限。</p>}
      <p>{cloud?'开始准备后，PDF 可发送给解析服务，正文切片与标题可用于向量化，分类时可发送必要摘录。':'当前仅限本地处理。PDF 解析与向量化需启用模型。'}</p>
      <div className="project-flex">
        {pending.current ? <button disabled={busy} onClick={()=>void submit(pending.current!.action==='preview'?'preview':'prepare')}>{busy?'正在提交…':'按原请求重试'}</button> : <>
          <button disabled={busy} onClick={()=>void submit('preview')}>仅盘点</button>
          <button className="primary" disabled={busy} onClick={()=>void submit('prepare')}><Icon name="sync"/>开始准备</button>
        </>}
      </div>
    </section>
    {error && <p className="error" role="alert">{error}</p>}
    {history?.map((run,i)=><ProjectReport key={run.id} initial={run} project={project} cloud={cloud} refresh={refresh} compact={i>0}/>)}
  </>
}
