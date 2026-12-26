import {useEffect,useEffectEvent,useRef,useState} from 'react'
import { Icon, Status } from './ui'
import { ApiError } from './api'
import {failureText, projectsApi, type Project, type ProjectPlan, type ProjectRun, type RunItem} from './projectService'

const states:Record<string,string>={running:'执行中',completed:'已结束',partial:'部分完成',interrupted:'已中断',failed:'失败'}
const stages:Record<string,string>={queued:'排队',scan:'扫描目录',parse:'解析',organize:'整理',index:'建立索引',finished:'完成'}
const disposition:Record<string,string>={moved:'已归位',unchanged:'原位',pending:'待确认',unresolved:'未确定',skipped:'跳过'}

type Props={project:Project;cloud:boolean;refresh():void}

const filename=(path:string)=>path.split('/').at(-1)!
const relative=(project:Project,path:string)=>path.startsWith(project.prefix+'/')?path.slice(project.prefix.length+1):path

export function ProjectPlanPreview({plan}:{plan:ProjectPlan}) {
  const groups=new Map<string|undefined,ProjectPlan['items']>()
  const names=new Set<string>(),duplicates=new Set<string>()
  for(const item of plan.items){
    const name=filename(item.path)
    if(names.has(name))duplicates.add(name)
    names.add(name)
    if(!groups.has(item.folder))groups.set(item.folder,[])
    groups.get(item.folder)!.push(item)
  }
  const kept=groups.get(undefined)
  groups.delete(undefined)
  const count=groups.size
  if(kept)groups.set(undefined,kept)
  const confirm=plan.phase==='confirm'
  return <section className="project-plan" aria-label={confirm?'待确认的整理计划':'分类建议'}>
    <p>{count ? `${confirm?'待确认':'建议'}将 ${plan.items.length-(kept?.length||0)} 份资料归入 ${count} 个目录` : '本次没有可归位的资料'}
      {kept&&count>0&&`，另有 ${kept.length} 份保留原位`}。{confirm?'确认后只处理下列资料并建立索引，不包含新增文件。':'本次只看方案，未移动原件或改动索引。'}</p>
    {plan.notices.map((notice,i)=><div className="project-warning" key={i}>{notice}</div>)}
    <dl className="project-destinations">
      {[...groups].map(([folder,items])=><div key={folder||''}>
        <dt><Icon name={folder?'folder':'file'} size={16}/><span>{folder||'保留原位'}</span><small>{items.length} 份</small></dt>
        <dd>{items.map(item=>{
          const name=filename(item.path)
          return <details key={item.path}>
            <summary title={item.path}>{duplicates.has(name)?item.path:name}</summary>
            <div className="project-rationale">{item.path!==name&&<div>原位置　{item.path}</div>}{item.reason}</div>
          </details>
        })}</dd>
      </div>)}
    </dl>
    {plan.inventory&&<details className="project-inventory-note"><summary>查看原始盘点说明</summary><p>{plan.inventory}</p></details>}
  </section>
}

function pendingReason(item:RunItem,organize:boolean) {
  if(item.message||item.code)return item.message||item.code
  if(item.parse!=='parsed')return '尚未解析'
  if(organize&&['unresolved','pending'].includes(item.organization))return '归属待确认'
  if(!item.indexed||!item.chunks)return '尚未建立本地索引'
  if(item.vectors!==item.chunks)return '向量索引未就绪'
}

function ProjectOutcome({run,project}:{run:ProjectRun;project:Project}) {
  const {summary:s}=run
  const folders=new Map<string,number>()
  let kept=0
  for(const item of run.items){
    if(item.organization==='unchanged')kept++
    if(item.organization!=='moved')continue
    const path=relative(project,item.path)
    const folder=path.includes('/')?path.slice(0,path.lastIndexOf('/')):'项目根目录'
    folders.set(folder,(folders.get(folder)||0)+1)
  }
  const destinations=[...folders].slice(0,3).map(([name,n])=>`「${name}」${n} 份`).join('、')
  const pending=run.items.filter(item=>pendingReason(item,run.organize))
  return <div role="status" className="project-outcome">
    {!!s.total&&run.organize&&<div>
      {folders.size ? `已将 ${s.moved} 份资料归入 ${folders.size} 个目录，${destinations}${folders.size>3?' 等':''}` : '本次未移动原件'}
      {!!kept&&`，${kept} 份保留原位`}。
    </div>}
    {s.total ? <div>{s.indexed===s.total&&s.ready===s.total ?
      `${s.total} 份资料均可本地搜索，向量索引已就绪。` :
      `本批 ${s.total} 份资料中，${s.indexed} 份可本地搜索，${s.ready} 份向量索引已就绪。`}</div> :
      <div>{run.state==='completed'?'本次未发现可处理的资料。':'尚未核实资料清单。'}</div>}
    {!!s.pending&&<div className="project-warning">还有 {s.pending} 份待处理。{pending.slice(0,2).map(item=>
      <div key={item.path}>{filename(item.path)} · {pendingReason(item,run.organize)}</div>)}
      {pending.length>2&&'其余项目请查看明细。'}</div>}
  </div>
}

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
  const timings=['scan','parse','organize','index'].flatMap(key=>{
    const seconds=run.stage_seconds?.[key]
    return seconds==null?[]:[stages[key]+' '+seconds.toFixed(1)+' 秒']
  })
  return <section className="project-report" aria-label="项目处理报告">
    <div className="project-flex"><strong>{preview?'文件清单':run.organize?'整理与索引':'资料索引'}</strong>
      <Status tone={working?'active':run.state==='completed'?'success':'warning'}>
        {states[run.state]||run.state}{working&&run.stage?' · '+(stages[run.stage]||run.stage):''}
      </Status>
    </div>
    {preview||working ? <p role="status">{s.total} 份资料{preview ? ' · 只查看了文件名' :
      <>，{s.indexed} 份可本地搜索{!!s.moved&&'，已归位 '+s.moved+' 份'}</>}</p> :
      <ProjectOutcome run={run} project={project}/>}
    {!!run.unsupported&&<p>另有 {run.unsupported} 份不支持的文件，保留原样。</p>}
    {!!run.withdrawn?.length&&<details><summary>已撤回 {run.withdrawn.length} 个旧路径</summary>
      {run.withdrawn.map(row=><p key={row.file_id}>{row.relative_path}</p>)}</details>}
    {run.errors.map((err,i)=><p className="error" key={i}>{err.relative_path&&err.relative_path+' · '}{err.message || err.code}</p>)}
    {run.items.length>0 && <details open={compact?undefined:true}>
      <summary>{preview?'查看文件':'查看明细'}</summary>
      {!preview&&<p><small>已解析 {s.parsed} · 本地可搜 {s.indexed} · 向量就绪 {s.ready}</small></p>}
      {timings.length>0&&<p><small>{timings.join(' · ')}</small></p>}
      <ul className="project-inventory">
        {run.items.map((item,i)=><li key={item.path+i}>
          <div>{relative(project,item.path)}</div>
          {!preview && <small>{run.organize && (working&&item.organization==='pending'?'待整理':disposition[item.organization]||item.organization)+' · '}{item.parse==='parsed'?'已解析':'待解析'}
            {' · '}{item.indexed?'切片 '+item.chunks+'，向量 '+item.vectors:'待建本地索引'}</small>}
          {item.suggestion&&<small>建议目录 · {relative(project,item.suggestion)}</small>}
          {(item.reason||item.from_path)&&<details><summary>{item.from_path?'原位置与依据':'查看依据'}</summary>
            {item.from_path&&<small>{relative(project,item.from_path)}</small>}
            {item.reason&&<small>{item.reason}</small>}
          </details>}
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
