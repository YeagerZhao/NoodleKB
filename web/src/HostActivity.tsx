import {useEffect, useRef, useState} from 'react'
import {createPortal} from 'react-dom'
import {request} from './api'
import type {Evidence} from './discoveryTransport'
import './hostActivity.css'
import {McpAccess} from './McpAccess'

type Props = {projectId?:string;open?:(source:Evidence)=>void;refreshFiles:()=>void}
type HostTask = {
  id:string; client_id:string; kind:'files'|'vision'|'note'; state:string; updated_at:string
  path?:string; target?:string; error_code?:string; source?:Evidence
  saved_ref?:{note_id:string;revision_id:string}; issues?:string[]
  moved?:number; items?:{file_id:string;from_path:string;to_path:string;state:string;error_code?:string}[]
}
type Page = {items:HostTask[];has_more:boolean}
type Audit = {
  prepared_sha256:string; review_sha256:string; markdown:string
  figures:{id:string;page:number;alt:string;required:boolean}[]
}

const labels:Record<string,string> = {
  planned:'已预览', completed:'已归位', incomplete:'待继续核对', PLANNED:'未执行', PREPARED:'待核对',
  COMPLETED:'已完成', CONFLICT:'冲突', NEEDS_REVIEW:'需复核', QUEUED:'已受理', RUNNING:'处理中',
  FAILED:'失败', candidate_ready:'候选稿，尚未发布', review:'等待本人审图',
  blocked:'暂不能发布', ready:'待外部客户端发布', saved:'已保存',
}
const names={files:'文件整理',vision:'图页识别',note:'笔记生成'}
const figures=(id:string)=>'/v1/note-generation/host/'+encodeURIComponent(id)+'/figures'

function Review({task,back}:{task:HostTask;back:(note?:string)=>void}){
  const [view,setView]=useState<Audit>()
  const [choices,setChoices]=useState<Map<string,boolean>>(new Map())
  const [failed,setFailed]=useState('')
  const [busy,setBusy]=useState(false)
  const [loaded,setLoaded]=useState<Set<string>>(new Set())
  useEffect(()=>{
    const ctrl=new AbortController()
    request<Audit>(figures(task.id),{signal:ctrl.signal}).then(setView)
      .catch(e=>{if(!ctrl.signal.aborted)setFailed(e.message)})
    return ()=>ctrl.abort()
  },[task.id])
  async function submit(){
    if(!view||busy)return
    setBusy(true)
    try{
      const res=await request<{save_state:string}>(figures(task.id)+'/review',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({
          prepared_sha256:view.prepared_sha256,review_sha256:view.review_sha256,
          verdicts:view.figures.map(({id})=>({id,accepted:choices.get(id),reason:choices.get(id)?'':'本人审图未通过'}))
        })
      })
      back(res.save_state==='ready'?'审图完成。请在外部客户端继续原任务，重新取得交付摘要后发布。':'已提交。存在未通过的必要配图，请在外部客户端核对。')
    }catch(e){setFailed(e instanceof Error?e.message:'提交失败，请重新查询原任务。')}
    finally{setBusy(false)}
  }
  return <>
    <header><button onClick={()=>back()} disabled={busy}>返回任务</button><strong>本人复核配图</strong></header>
    <div className="host-body">
      <p>{task.path} · {task.client_id}</p>
      {!view&&!failed&&<p role="status">正在读取固定候选稿…</p>}
      {view&&<>
        <p>请核对图片、图注和放置位置。每份候选只能提交一次复核，必要配图未通过会阻止发布。</p>
        <details><summary>核对候选正文</summary><pre>{view.markdown}</pre></details>
        {view.figures.map(f=><fieldset key={f.id}>
          <legend>第 {f.page} 页 · {f.required?'必要':'可选'}配图</legend>
          <img src={figures(task.id)+'/'+encodeURIComponent(f.id)} alt={f.alt||'待核对配图'}
            onLoad={()=>setLoaded(prev=>new Set(prev).add(f.id))}
            onError={()=>setFailed('有配图加载失败，请返回任务后重新核对。')}/>
          <p>{f.alt}</p>
          {[true,false].map(ok=><label key={String(ok)}><input type="radio" name={f.id}
            checked={choices.get(f.id)===ok} disabled={busy||!loaded.has(f.id)}
            onChange={()=>setChoices(prev=>new Map(prev).set(f.id,ok))}/>{ok?'通过':'不通过'}</label>)}
        </fieldset>)}
      </>}
      {failed&&<p role="alert">{failed}</p>}
    </div>
    {view&&<footer><span>已核对 {choices.size} / {view.figures.length} 张</span>
      <button className="primary" disabled={busy||choices.size!==view.figures.length||!choices.size}
        onClick={()=>void submit()}>{busy?'正在提交…':'确认审图结果'}</button></footer>}
  </>
}

function HostDialog({projectId,open,close,access}:Props&{close:()=>void;access:()=>void}){
  const dialog=useRef<HTMLDialogElement>(null)
  const [page,setPage]=useState<Page>()
  const [offset,setOffset]=useState(0)
  const [review,setReview]=useState<HostTask>()
  const [refresh,setRefresh]=useState(0)
  const [error,setError]=useState('')
  const [report,setReport]=useState('')
  useEffect(()=>{dialog.current?.showModal()},[])
  useEffect(()=>{
    const controller=new AbortController()
    const params=new URLSearchParams({offset:String(offset)})
    if(projectId)params.set('project_id',projectId)
    setPage(undefined); setError('')
    request<Page>('/v1/workbench/host-activity?'+params,{signal:controller.signal})
      .then(result=>{if(!controller.signal.aborted)setPage(result)})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message)})
    return ()=>controller.abort()
  },[projectId,offset,refresh])
  function read(task:HostTask){
    if(!task.saved_ref||!open||!task.source)return
    close()
    open({...task.source,kind:'PDF',relative_path:task.path,note_id:task.saved_ref.note_id,
      note_revision_id:task.saved_ref.revision_id,openCurrent:true})
  }
  return <dialog className="host-dialog" aria-label="外部任务" ref={dialog} onClose={close}>
    {review?<Review task={review} back={msg=>{setReport(msg||'');setReview(undefined);setRefresh(v=>v+1)}}/>:<>
      <header>
        <h2>外部任务</h2>
        <button onClick={access}>外部授权</button>
        <button onClick={()=>{setRefresh(v=>v+1);setReport('')}}>刷新</button>
        <button onClick={close}>关闭</button>
      </header>
      <div className="host-body">
        <p>{projectId?'当前项目':'全部项目'} · 来自外部客户端的实际操作和回执</p>
        {report&&<p role="status">{report}</p>}
        {error?<p role="alert">{error}</p>:!page?<p role="status">正在读取任务…</p>:
          !page.items.length?<p>暂无外部任务。</p>:page.items.map(task=><article key={task.id}>
            <div><strong>{task.client_id} · {names[task.kind]}</strong>
              <span>{labels[task.state]||task.state}</span></div>
            <p>{task.kind==='files'?'实际归位 '+task.moved+' / '+task.items?.length+' 份':task.path}</p>
            {task.error_code&&<p>{task.error_code}</p>}
            {task.issues?.length?<p>待核对 · {task.issues.join('、')}</p>:null}
            {task.state==='review'&&<button onClick={()=>setReview(task)}>核对配图</button>}
            {task.saved_ref&&open&&<button onClick={()=>read(task)}>打开笔记</button>}
            {task.state==='ready'&&<p>请让原客户端使用同一任务和目标重新获取交付摘要，再提交发布。</p>}
            <details><summary>查看回执 · {new Date(task.updated_at).toLocaleString()}</summary>
              <p>任务 {task.id}</p>
              {task.target&&<p>目标 {task.target}</p>}
              {task.saved_ref&&<p>笔记 {task.saved_ref.note_id} · 修订 {task.saved_ref.revision_id}</p>}
              {task.items?.map(i=><p key={i.file_id}>{labels[i.state]||i.state} · {i.from_path} → {i.to_path} {i.error_code}</p>)}
            </details>
          </article>)}
      </div>
      {(offset>0||page?.has_more)&&<footer><button onClick={()=>setOffset(v=>v-20)} disabled={!offset}>上一页</button>
        <button onClick={()=>setOffset(v=>v+20)} disabled={!page?.has_more}>下一页</button></footer>}
    </>}
  </dialog>
}

export function HostActivity(props:Props){
  const [visible,setVisible]=useState<'tasks'|'access'>()
  return <>
    <div className="host-links">
      <button onClick={()=>setVisible('tasks')}>外部任务</button>
      <button onClick={()=>setVisible('access')}>外部授权</button>
    </div>
    {visible==='tasks'&&createPortal(<HostDialog key={props.projectId} {...props}
      access={()=>setVisible('access')} close={()=>setVisible(undefined)}/>,document.body)}
    {visible==='access'&&createPortal(<McpAccess tasks={()=>setVisible('tasks')} close={()=>setVisible(undefined)}
      refreshFiles={props.refreshFiles}/>,document.body)}
  </>
}
