import {useEffect,useRef,useState} from 'react'
import {api, ApiError, type Generation, type Kind, type Preview} from './api'
import {sameSource} from './readerModel'
import type {Evidence} from './discoveryTransport'
import {fileName} from './LibraryHome'
import {failureText} from './projectService'
import {DraftPreview,generationStages} from './GenerateBar'
import {generationActions} from './generationActions'

type Item = {source:Evidence;key:string;path:string;kind:Kind;preview?:Preview;job?:Generation;
  existing?:number;error?:string;uncertain?:boolean}
function batchItem(source:Evidence,turn:string):Item {
  const title=fileName(source.relative_path || source.file_id).replace(/\.pdf$/i,'')
  return {source,key:'batch:'+turn+':'+source.file_id,kind:'auto',path:'notes/'+title+'-学习笔记.md'}
}

function checkedJob(item:Item,job:Generation) {
  if(!sameSource(item.source,job.source)) throw new Error('任务对应的原文已变化，请核对来源。')
  return {...item,job,preview:undefined,error:undefined,uncertain:false}
}
const running=(job?:Generation)=>job && !['FAILED','COMPLETED','CANCELLED'].includes(job.state)
const saved=(job?:Generation)=>Boolean(job?.state==='COMPLETED' && job.result?.note_id && job.result.revision_id)
function jobLabel(job:Generation){
  if(saved(job))return job.diagnostics?.body==='partial' ? '笔记已保存，部分正文未完成' : '笔记已保存'
  if(generationActions(job).draft)return '草稿可读，尚未保存'
  if(job.state==='QUEUED')return '已受理，等待执行'
  if(job.state==='RUNNING'){
    const stage=job.stage||job.timing?.active
    return (stage&&generationStages[stage])||'正在生成'
  }
  if(job.state==='FAILED')return '生成失败'
  if(job.state==='CANCELLED')return '已取消'
  return '未确认正式保存'
}
const ready=(item:Item)=>!item.existing&&!item.job&&!item.error&&item.preview?.state==='PLANNED'&&item.preview.document_kind!=='book'&&!!item.path.trim()

async function inspect(item:Item,signal:AbortSignal):Promise<Item> {
  try {
    if(item.job)return checkedJob(item,await api.generation(item.job.job_id,signal))
    try {return checkedJob(item,await api.generationByKey(item.key,signal))}
    catch(e) {if(!(e instanceof ApiError && e.status===404))throw e}
    const existing=await api.sourceNotes(item.source,signal)
    if(existing.length)return {...item,existing:existing.length,error:undefined}
    const preview=await api.preview(item.source.file_id,item.kind,signal)
    if(!sameSource(item.source,preview.source))throw new Error('原文版本有变化，请重新选择。')
    return {...item,preview,error:undefined}
  } catch(e) {return {...item,preview:undefined,error:failureText(e)}}
}

export function BatchGeneration({sources,turn,open,changed,cloud}:{
  sources:Evidence[];turn:string;open(item:Evidence):void;changed():void;cloud:boolean
}) {
  const [items,setItems]=useState(()=>sources.map(source=>batchItem(source,turn)))
  const [busy,setBusy]=useState(true)
  const [draft,setDraft]=useState<{label:string;markdown:string}>()
  const [update,setUpdate]=useState(0)
  const active=useRef(new AbortController())
  const savedCount=items.filter(row=>saved(row.job)).length
  useEffect(()=>{if(savedCount)changed()},[savedCount])
  // The preview is read-only. Reopening this panel never submits paid work.
  useEffect(()=>{
    const controller=new AbortController()
    active.current=controller
    const {signal}=controller
    async function check(){
      setBusy(true)
      for(const row of items){
        const result=await inspect(row,signal)
        if(signal.aborted)return
        replace(result)
      }
      setBusy(false)
    }
    void check()
    return ()=>controller.abort()
  },[turn,update])
  useEffect(()=>{
    if(busy || !items.some(row=>running(row.job)&&!row.error))return
    const controller=new AbortController()
    const timer=window.setTimeout(async()=>{
      const fresh=await Promise.all(items.map(row=>running(row.job)&&!row.error ? inspect(row,controller.signal) : row))
      if(!controller.signal.aborted)setItems(fresh)
    },3500)
    return ()=>{clearTimeout(timer);controller.abort()}
  },[busy,items])
  function replace(item:Item) {setItems(current=>current.map(row=>row.key===item.key?item:row))}
  async function choose(row:Item,kind:Kind) {
    setBusy(true)
    const next=await inspect({...row,kind,preview:undefined},active.current.signal)
    if(!active.current.signal.aborted){replace(next);setBusy(false)}
  }
  const targets=items.filter(ready)
  const missing=items.filter(row=>!row.job&&!row.existing&&!ready(row)).length
  const collision=new Set(targets.map(item=>item.path.trim().toLowerCase())).size!==targets.length
  async function submit(){
    if(!cloud||busy||collision)return
    setBusy(true)
    const {signal}=active.current
    for(const row of targets) {
      if(signal.aborted)return
      const observed=await inspect(row,signal)
      if(signal.aborted)return
      if(!ready(observed)||observed.preview?.preview_hash!==row.preview?.preview_hash){
        replace(observed)
        continue
      }
      try{
        const job=await api.generate({source_file_id:row.source.file_id,document_kind:row.kind,preview_hash:row.preview!.preview_hash,
          idempotency_key:row.key,relative_path:row.path.trim(),allow_visual_cloud:true,allow_text_cloud:true})
        replace(checkedJob(row,job))
      }catch(e){
        const uncertain=!(e instanceof ApiError && e.status>=400&&e.status<500)
        replace({...row,error:uncertain?'未取得回执，请重新核对。':failureText(e),uncertain})
        if(uncertain || (e instanceof ApiError && [401,403].includes(e.status)))break
      }
    }
    if(!signal.aborted)setBusy(false)
  }
  async function resume(row:Item){
    if(!row.job||!generationActions(row.job).resume||busy||!cloud)return
    setBusy(true)
    try {replace(checkedJob(row,await api.resume(row.job.job_id)))}
    catch(e){replace({...row,error:failureText(e)})}
    finally{setBusy(false)}
  }
  async function readDraft(row:Item,label:string){
    if(!row.job||!generationActions(row.job).draft||busy||row.error)return
    const {signal}=active.current
    setBusy(true)
    try {
      const markdown=await api.draft(row.job.job_id)
      if(!signal.aborted)setDraft({label,markdown})
    }catch(e){
      if(!signal.aborted)replace({...row,error:failureText(e)})
    }finally{if(!signal.aborted)setBusy(false)}
  }
  if(draft)return <DraftPreview {...draft} close={()=>setDraft(undefined)}/>
  return <section className="batch-notes">
    <p>选择了 {items.length} 份 PDF。已有来源笔记的将跳过。新任务可向已授权服务发送正文和必要页图，完成后保存为独立笔记。</p>
    <ul>{items.map(row=>{
      const {job,source}=row
      const label=fileName(source.relative_path||source.file_id)
      return <li key={row.key}>
        <strong>{label}</strong>
        {row.existing ? <p>原版本已有 {row.existing} 篇笔记，跳过生成。</p> : job ? <>
          <p role="status">{jobLabel(job)}
            {job.elapsed_seconds!=null && ' · '+job.elapsed_seconds.toFixed(1)+' 秒'}　任务 {job.job_id.slice(0,8)}</p>
          {!!job.timing?.stages.length && <small>{job.timing.stages.map(s=>(generationStages[s.key]||s.key)+' '+s.seconds.toFixed(1)+' 秒').join(' · ')}</small>}
          {saved(job)&&<button type="button" onClick={()=>open({...source,note_id:job.result!.note_id,note_revision_id:job.result!.revision_id})}>打开已保存笔记</button>}
          {generationActions(job).draft && <>
            {job.diagnostics?.feedback.map((line,i)=><small key={i}>{line}</small>)}
            <button type="button" disabled={busy||!!row.error} onClick={()=>void readDraft(row,label)}>查看未保存草稿</button>
          </>}
          {generationActions(job).resume && <button type="button" disabled={busy||!cloud} onClick={()=>void resume(row)}>继续此任务</button>}
        </> : <div className="batch-config">
          <select aria-label={label+'文档类型'} disabled={busy||row.uncertain} value={row.kind} onChange={e=>void choose(row,e.target.value as Kind)}>
            <option value="auto">自动判断</option><option value="lecture">课件</option><option value="paper">论文</option>
          </select>
          <input aria-label={label+'保存路径'} disabled={busy||row.uncertain} value={row.path} onChange={e=>replace({...row,path:e.target.value})}/>
          {row.preview&&<small>{row.preview.page_count} 页 · {ready(row)?'待确认':row.preview.document_kind==='book'?'书籍请单独生成':'请核对路径并选择课件或论文'}</small>}
        </div>}
        {row.error && <p role="alert" className="error">{row.error}</p>}
      </li>
    })}</ul>
    {collision && <p role="alert" className="error">保存路径重复，请分别指定不同的路径。</p>}
    {!busy&&missing>0&&<p role="status">尚有 {missing} 份未通过核对，本次不提交这些资料。</p>}
    <div className="project-flex"><button type="button" disabled={busy} onClick={()=>setUpdate(v=>v+1)}>{busy?'正在核对…':'重新核对'}</button>
      {targets.length>0 && <button type="button" className="primary" disabled={busy||!cloud||collision} onClick={()=>void submit()}>确认生成 {targets.length} 份</button>}
      <span>已保存 {savedCount} 份</span></div>
  </section>
}
