import {useEffect, useRef, useState} from 'react'
import {api, type Preparation, type SourceFile} from './api'
import {nextAction, parsing} from './Preparation'

function wait(signal:AbortSignal) {
  return new Promise<void>((resolve,reject)=>{
    function cancel(){ clearTimeout(timer);reject(signal.reason) }
    const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve()},2000)
    signal.addEventListener('abort',cancel,{once:true})
  })
}

type Progress=(message:string)=>void
type Source={file_id:string; revision_id:string;view_id?:string}

// Each step consumes a fresh server receipt. Never upgrade a stale selection to a different revision.
async function prepare(source:Source,signal:AbortSignal,progress?:Progress,warning?:Progress) {
  const id=source.file_id
  let view=source.view_id
  function check(state:Preparation) {
    signal.throwIfAborted()
    if(state.revision_id!==source.revision_id || (view&&state.view_id!==view))
      throw new Error('原文或解析版本已变化，请重新选择这份资料。')
    if(state.view_id)view=state.view_id
    return state
  }
  progress?.('检查原文和索引…')
  let state=check(await api.preparation(id,signal))
  if(!state.view_id){
    const action=nextAction(state,true)
    if(action==='parse'||action==='retry'){
      progress?.('正在提交 PDF 解析…')
      state=check(await api.prepare(id,state,action))
    }
    while(!state.view_id && parsing(state)){
      progress?.('正在解析 PDF，完成后自动建立索引…')
      await wait(signal)
      state=check(await api.preparation(id,signal))
    }
    if(!state.view_id)throw new Error(!state.parser?'尚未配置 PDF 解析服务。':
      state.parse?.status==='NEEDS_REVIEW'?'解析服务尚未确认接收，请从文件的更多操作核对进度。':
      '暂时无法读取正文，请检查资料状态。'+(state.parse?.error||''))
  }
  for(const step of ['index','embed'] as const){
    if(nextAction(state,true)!==step)continue
    progress?.(step==='index'?'正在建立原文索引…':'正在建立向量索引…')
    let next:Preparation
    try { next=await api.prepare(id,state,step) }
    catch(error){
      signal.throwIfAborted()
      if(!warning)throw error
      // Indexing is optional for writing. Recheck the pinned source before proceeding.
      state=check(await api.preparation(id,signal))
      warning('原文索引暂未完成，仍可生成笔记。稍后可对话要求建立索引。')
      return state
    }
    state=check(next)
  }
  if(!state.indexed||!state.chunks||state.vectors<state.chunks) {
    const message=!state.chunks?'暂无可索引的正文。':'向量索引未完成，请检查向量服务。'
    if(!warning)throw new Error(message)
    warning(message+'仍可生成笔记。')
  }
  return state
}

export async function prepareFile(file:SourceFile,signal:AbortSignal,progress?:Progress,warning:Progress=()=>{}):Promise<SourceFile> {
  if(!file.observed_revision_id)throw new Error('请先同步这份资料。')
  const result=await prepare({file_id:file.file_id,revision_id:file.observed_revision_id},signal,progress,warning)
  return {...file,status:result.status}
}

export function IndexAction({source}:{source:Source}){
  const [message,setMessage]=useState('')
  const [busy,setBusy]=useState(false)
  const [done,setDone]=useState(false)
  const ref=useRef<AbortController|null>(null)
  useEffect(()=>()=>ref.current?.abort(),[])
  async function run(){
    if(ref.current)return
    const request=new AbortController()
    ref.current=request
    setBusy(true)
    try{
      const info=await prepare(source,request.signal,setMessage)
      setMessage('原文索引已就绪 · '+info.vectors+' 段')
      setDone(true)
    } catch(error){if(!request.signal.aborted)setMessage(error instanceof Error?error.message:'请稍后重试。')}
    finally{ref.current=null;setBusy(false)}
  }
  return <div className="task-result">
    {message&&<p role="status">{message}</p>}
    {!done&&!busy&&<><p>按需解析原件，向已授权的向量服务发送正文切片。</p>
      <button type="button" onClick={run}>建立索引</button></>}
  </div>
}
