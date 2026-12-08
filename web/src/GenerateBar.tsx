import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { Generation, GenerationSummary, GenerationRequest, Kind, NoteDigest, Preview, SourceFile } from './api'
import { Icon,Status } from './ui'
import { sameSource } from './readerModel'
import type { FixedSource } from './readerModel'
const ArticlePane = lazy(()=>import('./ArticlePane').then(module=>({default:module.ArticlePane})))

const SLOT = 'noodlekb.c2.task'
type Tracked = {request:GenerationRequest; source:FixedSource; label:string}
function restore(): Tracked|undefined {
  try {
    const record = JSON.parse(sessionStorage.getItem(SLOT) || 'null') as Tracked|null
    return record?.request?.idempotency_key && record.source?.revision_id ? record : undefined
  } catch { return undefined }
}
export function clearGenerationTracking() { try { sessionStorage.removeItem(SLOT) } catch { /* storage disabled */ } }
function message(error:unknown) {
  return error instanceof ApiError ? error.message : '暂时连不上服务。确认提交结果前，不会新建任务。'
}
const stages:Record<string,string> = {source:'检查原文',visual:'视觉理解',plan:'结构规划',
  writing:'正文撰写',review:'审阅与局部返修',figures:'图文组装',save:'保存'}
function errorReason(code:string) {
  const common:Record<string,string> = {
    GENERATION_MODEL_UNAVAILABLE:'服务尚未配置笔记生成模型。',
    GENERATION_CLOUD_NOT_ALLOWED:'服务未允许文本模型处理原文。',
    GENERATION_VISUAL_CLOUD_NOT_ALLOWED:'这份 PDF 需要读图，但本次没有勾选图像外发许可。',
    GENERATION_VISION_UNAVAILABLE:'服务尚未配置视觉模型。',
    GENERATION_ANSWER_TIMEOUT:'模型响应超时，可以尝试从检查点继续。',
    GENERATION_ANSWER_TRANSPORT_ERROR:'服务连不上模型，请检查模型服务和网络。',
    GENERATION_ANSWER_PROVIDER_HTTP_ERROR:'模型服务拒绝请求，请检查额度、频率限制或配置。',
    GENERATION_SEND_BUDGET_EXHAUSTED:'本阶段的请求次数已用完，不会无限重试。',
    GENERATION_INPUT_CHANGED:'原文或解析版本已经变化，不能沿用此任务。',
    FIGURE_REVIEW_REQUIRED:'仍有配图需要处理，未保存正式笔记。',
    FIGURE_REVIEW_UNRESOLVED:'配图还有未解决的问题，未保存正式笔记。',
    GENERATION_DRAFT_NOT_READY:'草稿仍有实质问题，未保存正式笔记。',
  }
  return common[code] || '任务停止，请查看反馈或用错误码定位原因。'
}
const terminal = (state?:string) => state === 'FAILED' || state === 'COMPLETED' || state === 'CANCELLED'

export function GenerateBar({file, openSaved}: {
  file?:SourceFile; openSaved(source:FixedSource,label:string,note:NoteDigest):void
}) {
  const eligible = file?.relative_path.toLowerCase().endsWith('.pdf') && file.observed_revision_id
  const [expanded,setExpanded] = useState(false)
  const [input,setInput] = useState<{kind:Kind; path:string; allowText:boolean; allowVisual:boolean}>(
    {kind:'auto',path:'',allowText:false,allowVisual:false})
  const [preview,setPreview] = useState<Preview>()
  const [tracked,setTracked] = useState(restore)
  const [job,setJob] = useState<Generation>()
  const [error,setError] = useState('')
  const [watchError,setWatchError] = useState('')
  const [unknown,setUnknown] = useState(false)
  const [busy,setBusy] = useState(false)
  const [draft,setDraft] = useState<string>()
  const [historyOpen,setHistoryOpen]=useState(false)
  const [history,setHistory]=useState<GenerationSummary[]>()
  const [historyError,setHistoryError]=useState('')
  const [watch,setWatch] = useState(0)
  const [reconnected,setReconnected] = useState(false)
  const interrupted = useRef(false)
  const lock = useRef(false)
  const jobId = job?.job_id
  const stopped = terminal(job?.state)
  const selected = file?.file_id
  const revision = file?.observed_revision_id
  const relative = file?.relative_path
  const kind = input.kind

  useEffect(() => {
    setInput({kind:'auto',path:relative ? 'notes/'+relative.split('/').at(-1)!.replace(/\.pdf$/i,'-学习笔记.md') : '',allowText:false,allowVisual:false})
  }, [selected, revision, relative])
  useEffect(() => {
    setPreview(undefined)
    if (!expanded || tracked || !eligible || !selected || !revision) return
    const c = new AbortController()
    setError('')
    // Read the fixed view independently; a preview must not silently upgrade
    // the user's selected revision or the parse it is about to consume.
    const fixed = api.source(selected,revision,true,c.signal)
    fixed.then(source => api.preview(selected,kind,c.signal).then(value => {
      if (!sameSource(value.source,source) || source.revision_id !== revision) {
        throw new Error('资料版本已变化，请刷新列表后再预览。')
      }
      if (!c.signal.aborted) setPreview(value)
    })).catch(err => { if (!c.signal.aborted) setError(err instanceof Error ? err.message : message(err)) })
    return () => c.abort()
  }, [expanded,tracked,eligible,selected,revision,kind])

  useEffect(() => {
    const online=()=>setWatch(x=>x+1)
    window.addEventListener('online',online)
    return ()=>window.removeEventListener('online',online)
  }, [])
  useEffect(() => {
    if (!tracked || stopped) return
    const c = new AbortController()
    let timer:ReturnType<typeof setTimeout>
    async function refresh() {
      let delay = 1600
      try {
        const value = jobId ? await api.generation(jobId!, c.signal) :
          await api.generationByKey(tracked!.request.idempotency_key,c.signal)
        if (c.signal.aborted) return
        if (!sameSource(value.source,tracked!.source)) {
          setWatchError('找回的任务不属于选定原文，已停止跟踪。'); return
        }
        setJob(value); setUnknown(false); setWatchError('')
        if (interrupted.current) { interrupted.current=false;setReconnected(true) }
        if (terminal(value.state)) return
      } catch (err) {
        if (c.signal.aborted) return
        if (!jobId && err instanceof ApiError && err.status === 404) {
          setUnknown(true); setWatchError('尚未找到接收回执。可以用同一提交键重试，不会新建重复任务。')
          delay = 3500
        } else {
          interrupted.current=true;setReconnected(false)
          if (err instanceof ApiError && [401,403].includes(err.status)) {
            setWatchError('会话失效或无权读取，请重新登录。任务不会因离开页面而取消。')
          } else {
            setWatchError(jobId ? '任务已接收，暂时无法读取新进度。正在尝试重连，下面是最后一次确认的状态。'
              : '暂时无法核对提交回执。正在尝试重连，不会自动另建任务。')
          }
          delay = 4500
          if (err instanceof ApiError && [401,403].includes(err.status)) return
        }
      }
      timer = setTimeout(refresh,delay)
    }
    // Give a first POST time to finish before treating an absent receipt
    // as an interruption. Refresh/recovery never issues a POST on its own.
    timer = setTimeout(refresh,lock.current ? 1600 : 0)
    return () => { c.abort(); clearTimeout(timer) }
  }, [tracked,jobId,stopped,watch])

  useEffect(()=>{
    if(!historyOpen)return
    const abort=new AbortController()
    let timer:ReturnType<typeof setTimeout>
    async function load() {
      try {
        const rows=await api.generationHistory(abort.signal)
        if(abort.signal.aborted)return
        setHistory(rows);setHistoryError('')
      } catch(err) {
        if(abort.signal.aborted)return
        setHistoryError('暂时读不到最新任务记录。')
      }
      timer=setTimeout(load,4500)
    }
    void load()
    return ()=>{abort.abort();clearTimeout(timer)}
  },[historyOpen,job?.state])

  async function perform(fn:()=>Promise<void>) {
    if (lock.current) return
    lock.current = true; setBusy(true); setError('')
    try { await fn() }
    catch (err) { setError(message(err)) }
    finally { lock.current = false; setBusy(false) }
  }
  async function send(record:Tracked) {
    const value = await api.generate(record.request)
    if (!sameSource(record.source,value.source)) throw new ApiError(409,'任务回执的资料版本不一致。')
    setJob(value); setUnknown(false); setWatchError('')
  }
  async function submit() {
    if (!preview || !eligible || tracked || !input.allowText || !input.path.trim() ||
        preview.source.file_id !== selected || preview.source.revision_id !== revision ||
        preview.state !== 'PLANNED' || preview.document_kind === 'book') return
    await perform(async () => {
      const record:Tracked = {source:{file_id:preview.source.file_id,revision_id:preview.source.revision_id,
        view_id:preview.source.view_id},label:file!.relative_path, request:{
        source_file_id:preview.source.file_id, document_kind:kind, preview_hash:preview.preview_hash,
        relative_path:input.path.trim(), idempotency_key:crypto.randomUUID(), allow_visual_cloud:input.allowVisual,
      }}
      try { sessionStorage.setItem(SLOT,JSON.stringify(record)) }
      catch { throw new ApiError(409,'浏览器未允许保留提交回执。为避免刷新后重复提交，本次没有发送。') }
      setTracked(record)
      try { await send(record) }
      catch (err) {
        // Only a definitive input rejection permits a fresh request.
        if (err instanceof ApiError && (([401,403,404,409,422].includes(err.status) && err.code!=='IDEMPOTENCY_CONFLICT') ||
            ['GENERATION_MODEL_UNAVAILABLE','GENERATION_VISION_UNAVAILABLE'].includes(err.code || ''))) {
          clearGenerationTracking(); setTracked(undefined); setExpanded(false)
        }
        throw err
      }
    })
  }
  function forget() {
    clearGenerationTracking(); setExpanded(false); setDraft(undefined); setTracked(undefined)
    setJob(undefined); setUnknown(false); setWatchError(''); setError(''); setReconnected(false); interrupted.current=false
  }
  const result = job?.result
  const saved = job?.state === 'COMPLETED' && Boolean(result?.note_id && result.revision_id)
  const figurePending = job?.error_code === 'FIGURE_REVIEW_REQUIRED' || job?.error_code === 'FIGURE_REVIEW_UNRESOLVED' ||
    job?.diagnostics?.reasons.some(reason => reason.kind === 'figure_review_pending' || reason.kind === 'hard_boundary')
  const actualStages=job?.timing?.stages || []
  const running=job?.state==='RUNNING' && Boolean(job.timing?.active)
  const shownStages=running ? Object.keys(stages).filter(key=>key!=='visual' || actualStages.some(stage=>stage.key===key)).map(key=>
    ({key,seconds:actualStages.find(stage=>stage.key===key)?.seconds})) : actualStages
  return <section className="generate-bar" aria-label="笔记生成栏">
    {!tracked && <div className="generate-row"><strong className="generation-title"><Icon name="spark" />生成学习笔记</strong>
      <span>{eligible ? file!.relative_path : '先选一份已解析的 PDF。'}</span>
      <button className="primary" disabled={!eligible} aria-expanded={expanded}
        onClick={() => {setError('');setExpanded(!expanded)}}>{expanded ? '收起设置' : '设置生成'}</button>
    </div>}
    {!tracked && expanded && eligible && <form className="generate-form" onSubmit={e=>{e.preventDefault();void submit()}}>
      <label>文档类型 <select value={kind} onChange={e=>setInput({...input,kind:e.target.value as Kind})}>
        <option value="auto">自动识别</option><option value="lecture">课件</option><option value="paper">论文</option>
      </select></label>
      <label>保存路径（库内相对路径）<input value={input.path} maxLength={4096} required
        onChange={e=>setInput({...input,path:e.target.value})}/></label>
      <p role="status">{!preview ? '等待固定版本的生成预览。' : preview.document_kind === 'book' ?
        '检测到书籍。本轮工作台不支持按章提交，请使用书籍工作流。' :
        preview.state !== 'PLANNED' ? '无法自动确定类型，请选课件或论文重新预览。' :
        '将使用当前解析版本，第 '+preview.outputs[0]?.start_page+'–'+preview.outputs[0]?.end_page+' 页。完成后自动保存，不覆盖已有文件。'}</p>
      <label><input type="checkbox" checked={input.allowText} onChange={e=>setInput({...input,allowText:e.target.checked})}/>
        允许服务将必要原文片段交给已配置的文本模型，并保存笔记</label>
      <label><input type="checkbox" checked={input.allowVisual} onChange={e=>setInput({...input,allowVisual:e.target.checked})}/>
        若任务需要读图，允许将必要原文页图交给已配置的视觉模型</label>
      <button type="submit" className="primary" disabled={busy || !input.allowText || !input.path.trim() ||
        preview?.state !== 'PLANNED' || preview.document_kind === 'book' ||
        preview?.source.file_id !== selected || preview.source.revision_id !== revision}>开始生成</button>
    </form>}
    {tracked && <div className="generate-task">
      <strong>{tracked.label}</strong>
      <div role="status"><Status tone={saved?'success':job?.state==='FAILED'?'warning':'active'}>{saved ? '笔记已保存' : job?.state === 'COMPLETED' ? '任务结束，但未取得笔记保存回执' :
        job?.state === 'FAILED' ? figurePending ? '任务暂停，未保存' : '任务未完成，未确认保存' :
        job?.state === 'CANCELLED' ? '任务已取消' :
        job?.state === 'QUEUED' ? '任务已排队' : job ? (job.timing?.active ? '正在处理 · '+stages[job.timing.active] : '正在生成') : '正在核对提交回执'}
        {job?.atomic_progress && !stopped && ' · '+job.atomic_progress.completed+' / '+job.atomic_progress.total+' 节'}</Status>
      </div>
      {watchError && <p className="error" role="alert">{watchError}</p>}
      {reconnected && !watchError && <span role="status">连接已恢复</span>}
      {shownStages.length ? <dl className="stage-timing" aria-label="阶段用时">
        {shownStages.map(stage=><div key={stage.key} data-active={job?.timing?.active===stage.key}
          data-pending={stage.seconds===undefined}><dt>{stages[stage.key]}</dt>
          <dd>{stage.seconds===undefined ? '待开始' : stage.seconds.toFixed(1)+' 秒'+
            (job?.timing?.active===stage.key?'（进行中）':'')}</dd></div>)}
      </dl>:null}
      {job?.error_code && <p className="error">{errorReason(job.error_code)} <small>{job.error_code}</small></p>}
      {job?.diagnostics?.feedback.length ? <ul>{job.diagnostics.feedback.map((line,i)=><li key={i}>{line}</li>)}</ul>:null}
      {saved && <button className="primary" onClick={()=>openSaved(tracked.source,tracked.label,
        {note_id:result!.note_id!,revision_id:result!.revision_id!,title:''})}>打开已保存笔记</button>}
      {unknown && !job && <button disabled={busy} onClick={()=>void perform(()=>send(tracked))}>用同一提交键重试</button>}
      {!stopped && watchError && <button disabled={busy} onClick={()=>setWatch(x=>x+1)}>重新查询</button>}
      {job?.state === 'FAILED' && !figurePending && <button disabled={busy} onClick={()=>void perform(async ()=>{
        setDraft(undefined);setJob(await api.resume(job.job_id))
      })}>从已有进度继续</button>}
      {job?.state === 'FAILED' && (result?.draft_available === true) &&
        <button disabled={busy} onClick={()=>void perform(async()=>setDraft(await api.draft(job.job_id)))}>查看未保存草稿</button>}
      {stopped && <button disabled={busy} onClick={forget}>关闭任务卡</button>}
    </div>}
    <div className="generation-recent-tools">
      <button type="button" className="quiet-button" aria-expanded={historyOpen}
        onClick={()=>setHistoryOpen(x=>!x)}>{historyOpen?'收起任务记录':'最近生成任务'}</button>
    </div>
    {historyOpen && <section className="generation-history" aria-label="最近生成任务">
      {historyError && <p className="error" role="alert">{historyError}</p>}
      {!history && !historyError && <p role="status">正在读取任务记录…</p>}
      {history?.length===0 && <p>还没有生成任务。选择一份已解析 PDF 开始。</p>}
      {history?.map(entry=><details key={entry.job_id} className="generation-history-item">
        <summary><strong>{entry.label}</strong><Status tone={entry.note_id?'success':entry.state==='FAILED'?'warning':'active'}>
          {entry.state==='COMPLETED' ? (entry.note_id && entry.revision_id ? '已保存' : '已结束，无保存回执') : entry.state==='FAILED' ? '未完成' : entry.state==='RUNNING' ? '生成中' : '排队中'}
        </Status><time dateTime={entry.updated_at}>{new Date(entry.updated_at).toLocaleString()}</time></summary>
        {entry.timing?.stages.length ? <dl className="stage-timing">
          {entry.timing.stages.map(stage=><div key={stage.key} data-active={entry.timing?.active===stage.key}>
            <dt>{stages[stage.key]}</dt><dd>{stage.seconds.toFixed(1)} 秒</dd></div>)}</dl>:
          <p>这条任务没有可用的阶段用时。</p>}
        {entry.note_id&&entry.revision_id&&<button type="button" onClick={()=>openSaved(entry.source,entry.label,
          {note_id:entry.note_id!,revision_id:entry.revision_id!,title:''})}>从记录打开笔记</button>}
      </details>)}
    </section>}
    {error && <p role="alert" className="error">{error}</p>}
    {draft !== undefined && <section className="draft-preview"><h2>未保存草稿，不会出现在正式笔记里</h2>
      <button onClick={()=>setDraft(undefined)}>关闭草稿</button><Suspense fallback={<p role="status">正在打开草稿…</p>}><ArticlePane label="待处理草稿正文" markdown={draft}/></Suspense></section>}
  </section>
}
