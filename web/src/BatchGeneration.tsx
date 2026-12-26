import {useEffect,useRef,useState} from 'react'
import {api, ApiError, type Generation, type Kind, type Preview} from './api'
import {sameSource} from './readerModel'
import type {Evidence} from './discoveryTransport'
import {fileName} from './LibraryHome'
import {failureText} from './projectService'
import {DraftPreview,generationStages} from './GenerateBar'
import {generationActions} from './generationActions'

type Item = {source:BatchSource;key:string;path:string;kind:Kind;preview?:Preview;job?:Generation;
  existing?:number;error?:string;uncertain?:boolean;excluded?:boolean}
type BatchSource=Evidence & {confirmed_kind?:Kind;confirmed_path?:string;generation_intent?:'missing'|'new';prior_note?:string}
function batchItem(source:BatchSource,turn:string):Item {
  const title=fileName(source.relative_path || source.file_id).replace(/\.pdf$/i,'')
  const suffix=source.generation_intent==='new'||source.prior_note ? '-'+turn.slice(0,8) : ''
  return {source,key:'batch:'+turn+':'+source.file_id,kind:source.confirmed_kind??'auto',
    path:source.confirmed_path??('notes/'+title+'-学习笔记'+suffix+'.md')}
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
    // A linked chapter is not a whole-PDF note. For explicit project requests
    // the server checks coverage again under the source lock on submission.
    if(!item.source.generation_intent){
      const existing=await api.sourceNotes(item.source,signal)
      if(existing.length)return {...item,existing:existing.length,error:undefined}
    }
    const preview=await api.preview(item.source.file_id,item.kind,signal)
    if(!sameSource(item.source,preview.source))throw new Error('原文版本有变化，请重新选择。')
    return {...item,preview,error:undefined,uncertain:false}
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
  const intent=items[0]?.source.generation_intent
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
  const targets=items.filter(row=>!row.excluded&&ready(row))
  const missing=items.filter(row=>!row.job&&!row.existing&&!ready(row)).length
  const collision=new Set(targets.map(item=>item.path.trim().toLowerCase())).size!==targets.length
  async function submit(){
    if(!cloud||busy||collision)return
    setBusy(true)
    const {signal}=active.current
    try {
      const result=await api.generateBatch(turn,targets.map(({source,kind,preview,path})=>({
        file_id:source.file_id,revision_id:source.revision_id,view_id:source.view_id,
        document_kind:kind,preview_hash:preview!.preview_hash,relative_path:path.trim(),
      })))
      if(signal.aborted)return
      const rows=targets.map((row,i)=>{
        const receipt=result.items[i]
        return 'job' in receipt ? checkedJob(row,receipt.job) : {...row,error:receipt.message}
      })
      rows.forEach(replace)
      if(!turn.startsWith('manual:')){
        const submitted=new Set(targets.map(item=>item.key))
        setItems(list=>list.filter(row=>row.job||submitted.has(row.key)))
      }
    } catch(e) {
      if(signal.aborted)return
      const message=e instanceof ApiError ? failureText(e) : '未取得完整回执。'
      for(const row of targets)replace({...row,error:message+' 请重新核对任务记录。',uncertain:true})
    } finally {
      if(!signal.aborted)setBusy(false)
    }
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
    {targets.length>0 && <p>{intent==='new'?'另存新笔记，保留原稿。':
      intent==='missing'?'仅补缺少整篇笔记的资料。':'已有笔记的资料会跳过。'}会使用已授权的模型处理正文和必要页图。</p>}
    <ul>{items.map(row=>{
      const {job,source}=row
      const label=fileName(source.relative_path||source.file_id)
      return <li key={row.key}>
        {items.length>1&&ready(row)?<label><input type="checkbox" checked={!row.excluded} disabled={busy}
          onChange={e=>replace({...row,excluded:!e.currentTarget.checked})}/> <strong>{label}</strong></label>:<strong>{label}</strong>}
        {source.prior_note&&!job&&<small>已有{source.prior_note}</small>}
        {row.existing ? <p>原版本已有 {row.existing} 篇笔记，跳过生成。</p> : job ? <>
          <p role="status">{jobLabel(job)}
            {job.elapsed_seconds!=null && ' · '+job.elapsed_seconds.toFixed(1)+' 秒'}</p>
          {!!job.timing?.stages.length && <small>{job.timing.stages.map(s=>(generationStages[s.key]||s.key)+' '+s.seconds.toFixed(1)+' 秒').join(' · ')}</small>}
          {saved(job)&&<button type="button" onClick={()=>open({...source,note_id:job.result!.note_id,note_revision_id:job.result!.revision_id,openCurrent:true})}>打开笔记</button>}
          {generationActions(job).draft && <>
            <button type="button" disabled={busy||!!row.error} onClick={()=>void readDraft(row,label)}>查看未保存草稿</button>
          </>}
          {generationActions(job).resume && <button type="button" disabled={busy||!cloud} onClick={()=>void resume(row)}>继续此任务</button>}
        </> : <div className="batch-config">
          <select aria-label={label+'文档类型'} disabled={busy||row.uncertain} value={row.kind} onChange={e=>void choose(row,e.target.value as Kind)}>
            <option value="auto">自动判断</option><option value="lecture">课件</option><option value="paper">论文</option>
          </select>
          <input aria-label={label+'保存路径'} disabled={busy||row.uncertain} value={row.path} onChange={e=>replace({...row,path:e.target.value})}/>
          {row.preview&&<small>{row.preview.page_count} 页 · {row.excluded?'本次不提交':ready(row)?'待确认':row.preview.document_kind==='book'?'书籍请单独生成':'请核对路径并选择课件或论文'}</small>}
        </div>}
        {row.error && <p role="alert" className="error">{row.error}</p>}
      </li>
    })}</ul>
    {collision && <p role="alert" className="error">保存路径重复，请分别指定不同的路径。</p>}
    {!busy&&missing>0&&<p role="status">尚有 {missing} 份未通过核对，本次不提交这些资料。</p>}
    <div className="project-flex">
      {busy&&<span role="status">正在核对…</span>}
      {items.some(row=>row.error || row.uncertain)&&<button type="button" disabled={busy} onClick={()=>setUpdate(v=>v+1)}>重新核对</button>}
      {targets.length>0 && <button type="button" className="primary" disabled={busy||!cloud||collision} onClick={()=>void submit()}>确认生成 {targets.length} 份</button>}
      {items.length>1 && savedCount>0 && <span>已保存 {savedCount} 份</span>}</div>
  </section>
}
