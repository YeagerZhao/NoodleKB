import { useEffect, useRef, useState } from 'react'
import { Icon } from './ui'
import { api, ApiError } from './api'
import type { Preparation, PrepareAction, SourceFile, SyncReport } from './api'

function problem(error:unknown) {
  return error instanceof ApiError ? error.message+(error.code?'（'+error.code+'）':'')
    : '连接中断，操作结果未知。请先刷新状态，避免重复提交。'
}

export function SyncLibrary({busy,refresh}:{busy:boolean;refresh():Promise<void>}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [running,setRunning]=useState(false)
  const [report,setReport]=useState<SyncReport>()
  const [error,setError]=useState('')
  async function sync() {
    setRunning(true)
    setError('')
    try { setReport(await api.sync()) }
    catch (e) { setError(problem(e)) }
    finally { await refresh();setRunning(false) }
  }
  return <>
    <button className="sync-open" disabled={busy||running} onClick={()=>{
      setReport(undefined);setError('');dialog.current?.showModal()
    }}><Icon name="sync" size={16}/>{running?'正在同步…':'同步目录'}</button>
    <dialog ref={dialog} className="sync-dialog" aria-label="同步资料目录"
      onCancel={e=>{if(running)e.preventDefault()}}>
      <h2>同步资料目录</h2>
      {!report && !error && <p>扫描配置的整个资料目录及子目录，登记 Markdown 和 PDF 的新增与变更，核对移动和缺失文件。缺失的资料可能会从列表撤回。点击生成笔记时会按需解析和建索引。</p>}
      {report && <div role="status">
        <strong>{report.status==='completed'&&!report.pending&&!report.failed?'同步完成':'部分资料需要检查'}</strong>
        <p>已处理 {report.success} 份 · 撤回 {report.withdrawn} 份 · 待确认 {report.pending} 份 · 失败 {report.failed} 份</p>
        {report.errors.map(item=><p key={item.path}>{item.path} · {item.code}</p>)}
        <p>新 PDF 可以直接生成笔记，或请右侧助手整理收件箱。</p>
      </div>}
      {error && <p className="error" role="alert">{error}</p>}
      <div className="prepare-actions">
        <button disabled={running} onClick={()=>dialog.current?.close()}>{report||error?'关闭':'取消'}</button>
        {!report && !error && <button className="primary" disabled={running}
          onClick={()=>void sync()}>{running?'正在同步…':'开始同步'}</button>}
      </div>
    </dialog>
  </>
}

export function parsing(state:Preparation) {
  const job=state.parse
  return job?.allowed && ['QUEUED','RESERVING','UPLOADING','POLLING'].includes(job.status) && state.parser
}

export function nextAction(state:Preparation|undefined,cloud:boolean):PrepareAction|undefined {
  if (!state) return
  if (!state.view_id) {
    if (!cloud || !state.parser || !state.parse) return
    if (state.parse.retryable) return 'retry'
    if (state.parse.status==='QUEUED' && !state.parse.allowed) return 'parse'
    return
  }
  if (!state.indexed) return 'index'
  if (cloud && state.embedding && state.chunks>state.vectors) return 'embed'
}

export function PrepareSource({file,cloud,pdf,update,close}:{
  file:SourceFile;cloud:boolean;pdf:boolean;update(status:string,submitted?:boolean):void;close():void
}) {
  const [state,setState]=useState<Preparation>()
  const [error,setError]=useState('')
  const [pending,setPending]=useState(false)
  const [refresh,setRefresh]=useState(0)
  const notify=useRef(update)
  notify.current=update
  const id=file.file_id, revision=file.observed_revision_id
  useEffect(()=>{
    const controller=new AbortController()
    let timer:number|undefined
    async function load() {
      try {
        const next=await api.preparation(id,controller.signal)
        if (controller.signal.aborted) return
        if (next.revision_id!==revision) {setError('资料已换版，请刷新页面。');return}
        setState(next);notify.current(next.status)
        if (parsing(next)) timer=window.setTimeout(load,3000)
      } catch (e) { if (!controller.signal.aborted) setError(problem(e)) }
    }
    setError('');setState(undefined);void load()
    return ()=>{controller.abort();clearTimeout(timer)}
  },[id,revision,refresh])
  async function submit(action:PrepareAction) {
    if (!state || pending) return
    setPending(true);setError('')
    try {
      const next=await api.prepare(id,state,action)
      if (next.revision_id!==revision) {setError('资料已换版，请刷新页面。');return}
      setState(next);update(next.status,true)
      if (parsing(next)) setRefresh(n=>n+1)
    } catch(e) {setError(problem(e))}
    finally {setPending(false)}
  }

  const job=state?.parse
  const local=state?.indexed && state.chunks>0
  const vector=local && state.vectors===state.chunks
  const answer=cloud && vector && state.query && state.answer
  const action=nextAction(state,cloud)
  const labels={parse:'发送此 PDF 至 MinerU 解析',retry:'重试原解析任务',index:'建立本地索引',embed:'发送正文切片并建立向量索引'}
  return <section className="source-prep" aria-label="资料准备">
    <header><strong>资料准备 · 修订 {revision?.slice(0,8)}</strong>
      <div className="prepare-actions">
        <button type="button" className="quiet-button" disabled={pending} onClick={()=>setRefresh(n=>n+1)}>刷新状态</button>
        <button type="button" className="quiet-button" aria-label="收起资料准备" title="收起资料准备" onClick={close}><Icon name="close"/></button>
      </div>
    </header>
    {error ? <p role="alert" className="error">{error}</p> : !state ? <p role="status">读取状态…</p> : <>
      <dl>
        <div><dt>阅读</dt><dd>{state.view_id?'可阅读':parsing(state)?'正在解析…':job?.error?'解析受阻':!job?'请重新同步':state.parser?'待解析':'未配置 MinerU'}</dd></div>
        <div><dt>关键词</dt><dd>{local?state.chunks+' 段':state.indexed?'无可检索正文':'未建索引'}</dd></div>
        <div><dt>向量覆盖</dt><dd>{!state.embedding?'服务未配置':local?state.vectors+' / '+state.chunks+' 段':'等待正文'}</dd></div>
        <div><dt>原文问答</dt><dd>{!cloud?'仅本地':!state.answer?'未启用回答模型':!state.query?'未启用查询向量':
          !answer?'等待向量':state.enhanced?'Fast · Enhanced':'仅 Fast'}</dd></div>
        {pdf && <div><dt>笔记生成</dt><dd>{!cloud?'仅本地':!state.view_id?'等待解析':!state.generation?'未启用模型':
          state.vision?'可预览':'视觉未启用'}</dd></div>}
      </dl>
      {job && !state.view_id && <p role="status">解析任务 {job.job_id.slice(0,8)}
        {job.status==='QUEUED' && (job.allowed?' · 已排队':' · 等待启动')}
        {job.error==='MINERU_CONNECT_FAILED' && ' · 无法连接 MinerU，尚未发送申请。请检查网络后重试。'}
        {job.error==='MINERU_AUTH_FAILED' && ' · 请检查 MinerU 凭证。'}
        {job.status==='NEEDS_REVIEW' && ' · 无法确认远端进度，请核对原任务，勿重复上传。'}
        {job.error && '（'+job.error+'）'}</p>}
      {!cloud && <p>本次登录仅本地。如需外发，请退出后重新选择模型授权。</p>}
      {action && <div className="prepare-actions"><button className="primary" disabled={pending}
        onClick={()=>void submit(action)}>{pending?'正在处理…':labels[action]}</button>
        {action==='embed' && <small>将发送当前修订的标题和正文至向量服务。</small>}</div>}
    </>}
  </section>
}
