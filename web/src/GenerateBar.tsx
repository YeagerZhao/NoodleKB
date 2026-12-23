import { OutlineControls } from './OutlineControls'
import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import { canOpen, fileName, isPdf } from './LibraryHome'
import type { Generation, GenerationSummary, GenerationRequest, Kind, NoteDigest, Preview, SourceFile } from './api'
import { Icon,Status,useSidebar } from './ui'
import { sameSource } from './readerModel'
import { generationActions } from './generationActions'
import type { FixedSource } from './readerModel'
import type { GenerationIntent } from './workbenchChatTransport'
import { BookForm, Chapters, bookLabel, previewBook, submitBook } from './BookGeneration'
import type { BookCounts, BookProgress, BookRequest } from './BookGeneration'
const ArticlePane = lazy(()=>import('./ArticlePane').then(module=>({default:module.ArticlePane})))

export function DraftPreview({markdown,label,close}:{markdown:string;label?:string;close():void}) {
  const [nav,setNav] = useSidebar(820)
  const navId = label ? 'batch-draft-outline' : 'draft-outline'
  return <section className="draft-preview">
    <h2>{label && label+' · '}未保存草稿，不会出现在正式笔记里</h2>
    <OutlineControls id={navId} open={nav} onToggle={()=>setNav(!nav)}/>
    <button type="button" onClick={close}>{label?'返回批量任务':'关闭草稿'}</button>
    <Suspense fallback={<p role="status">正在打开草稿…</p>}>
      <ArticlePane navId={navId} navOpen={nav} setNavOpen={setNav} label="待处理草稿正文" markdown={markdown}/>
    </Suspense>
  </section>
}

const SLOT = 'noodlekb.c2.task'
type Tracked = {request?:GenerationRequest|BookRequest; jobId?:string; turnId?:string; source:FixedSource; label:string}
function restore(slot:string): Tracked|undefined {
  try {
    const record = JSON.parse(sessionStorage.getItem(slot) || 'null') as Tracked|null
    return (record?.request?.idempotency_key || record?.jobId) && record.source?.revision_id ? record : undefined
  } catch { return undefined }
}
export function clearGenerationTracking(slot?:string) {
  try {
    if(slot) sessionStorage.removeItem(slot)
    else for(const k of Object.keys(sessionStorage)) {
      if(k===SLOT || k.startsWith(SLOT+':') || k.startsWith('noodlekb.batch:')) sessionStorage.removeItem(k)
    }
  } catch { /* storage disabled */ }
}
function message(error:unknown) {
  if(error instanceof ApiError && (error.code==='TARGET_EXISTS' || error.code==='NOTE_TARGET_CONFLICT'))
    return '保存路径已被占用，原文件未变。请改用新的 .md 路径后再提交。'
  return error instanceof ApiError ? error.message : '暂时连不上服务。确认提交结果前，不会新建任务。'
}
const stages:Record<string,string> = {source:'检查原文',visual:'视觉理解',plan:'结构规划',
  writing:'正文撰写',review:'审阅返修',figures:'图文组装',save:'保存'}
export { stages as generationStages }
const duration=(n:number)=>n<60?n.toFixed(1)+' 秒':Math.floor(n/60)+' 分 '+(n%60).toFixed(1)+' 秒'
function TotalTime({seconds,stale}: {seconds?:number|null;stale?:boolean}) {
  if(typeof seconds!=='number'||!Number.isFinite(seconds))return null
  return <small className="generation-total" title="从服务接收任务起计时，含排队与重试等待">
    {stale?'上次总耗时':'总耗时'} {duration(seconds)}</small>
}
function GenerationStages({timing,state,stale,sections}:{
  timing?:Generation['timing'];state:string;stale?:boolean;sections?:Generation['atomic_progress']
}) {
  if(!timing) return <p>还没有可用的阶段记录。</p>
  const active=state==='RUNNING'?timing.active:null
  const observed=new Map(timing.stages.map(({key,seconds})=>[key,seconds]))
  const order=[...new Set([...Object.keys(stages),...observed.keys(),...(active?[active]:[])])]
  const keys=order.filter((key,index)=>observed.has(key)||key===active||
    Boolean(active&&key!=='visual'&&index>order.indexOf(active)))
  return <ol className="generation-stages" aria-label="生成阶段">{keys.map((key,index)=>{
    const seconds=observed.get(key), current=key===active
    return <li key={key} data-state={current?(stale?'stale':'active'):seconds===undefined?'pending':'recorded'}
      aria-current={current&&!stale?'step':undefined}>
      <div className="stage-dot" aria-hidden="true">{!current && seconds!==undefined && state==='COMPLETED'?<Icon name="check" size={13}/>:index+1}</div>
      <strong>{stages[key]||'其他阶段'}</strong>
      <span>{current?(stale?'最后确认':'进行中'):seconds===undefined?'待开始':
        state==='COMPLETED'||(active&&order.indexOf(key)<order.indexOf(active))?'已结束':'有用时记录'}{seconds!==undefined && <> · {duration(seconds)}</>}</span>
      {current && key==='writing' && sections && sections.total>0 && <small>已写 {sections.completed}/{sections.total} 节</small>}
    </li>
  })}</ol>
}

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
    TARGET_EXISTS:'保存路径已有文件，已保留原文件。请换一个路径重新生成。',
    NOTE_TARGET_CONFLICT:'保存路径已有笔记，已保留原笔记。请换一个路径重新生成。',
    FIGURE_REVIEW_REQUIRED:'仍有配图需要处理，未保存正式笔记。',
    FIGURE_REVIEW_UNRESOLVED:'配图还有未解决的问题，未保存正式笔记。',
    GENERATION_DRAFT_NOT_READY:'草稿不完整或未通过检查，尚未保存正式笔记。',
    GENERATION_RESTART_REQUIRED:'章节状态已变化，请重新打开任务核对。',
    GENERATION_BOOK_PARTIAL:'部分章节未完成。继续时会保留已保存的章节。',
    GENERATION_INVALID_EVIDENCE:'引文未通过来源范围校验，未保存。请核对章节范围后重新生成。',
    GENERATION_INVALID_OUTPUT:'模型返回的正文结构无效，未保存。请重新生成。',
  }
  return common[code] || '任务停止，请查看反馈或用错误码定位原因。'
}
const terminal = (state?:string) => state === 'FAILED' || state === 'COMPLETED' || state === 'CANCELLED'

export function GenerateBar({cloud, reading, file:libraryFile, request, openSaved, onReceipt, onNotesChanged, dismiss,project}: {
  project?:{id:string;prefix:string}
  onNotesChanged():void
  cloud:boolean; reading:boolean
  file?:SourceFile; request?:{intent?:GenerationIntent}; openSaved(source:FixedSource,label:string,note:NoteDigest):void
  onReceipt(turn?:string,job?:Generation):void; dismiss():void
}) {
  const [intent,setIntent]=useState<GenerationIntent>()
  const file:SourceFile|undefined=intent ? {file_id:intent.source.file_id,relative_path:intent.label,
    observed_revision_id:intent.source.revision_id,status:'READY'} : libraryFile
  const eligible = Boolean(cloud && file && canOpen(file) && isPdf(file))
  const [expanded,setExpanded] = useState(false)
  const slot=project?SLOT+':'+project.id:SLOT
  const [detailsOpen,setDetailsOpen] = useState(()=>Boolean(restore(slot)))
  const observedRequest = useRef<typeof request>(undefined)
  const readingPreviously = useRef(reading)
  const [input,setInput] = useState<{kind:Kind|'book'; path:string}>({kind:'auto',path:''})
  const [preview,setPreview] = useState<Preview>()
  const [tracked,setTracked] = useState(()=>restore(slot))
  const [job,setJob] = useState<Generation & {book?:BookProgress}>()
  const [error,setError] = useState('')
  const [watchError,setWatchError] = useState('')
  const [unknown,setUnknown] = useState(false)
  const [busy,setBusy] = useState(false)
  const [draft,setDraft] = useState<string>()
  const [historyOpen,setHistoryOpen]=useState(false)
  const [history,setHistory]=useState<(GenerationSummary & {book?:BookCounts})[]>()
  const [historyError,setHistoryError]=useState('')
  const [watch,setWatch] = useState(0)
  const [reconnected,setReconnected] = useState(false)
  const interrupted = useRef(false)
  const lock = useRef(false)
  const jobId = job?.job_id || tracked?.jobId
  const stopped = terminal(job?.state)
  const selected = file?.file_id
  const revision = file?.observed_revision_id
  const relative = file?.relative_path
  const kind = input.kind
  useEffect(()=>{
    if (reading && !readingPreviously.current) {
      setDetailsOpen(false)
      setHistoryOpen(false)
      setDraft(undefined)
    }
    readingPreviously.current=reading
  },[reading])
  useEffect(()=>{
    if (watchError || job?.error_code) setDetailsOpen(true)
  },[watchError,job?.error_code])
  useEffect(()=>{
    onReceipt(tracked?.turnId,job)
  },[tracked,job,onReceipt])
  useEffect(()=>{
    if(!request || request===observedRequest.current) return
    observedRequest.current=request
    const next=request.intent
    setHistoryOpen(false)
    if (tracked && (!stopped || busy || (next && next.turn_id===tracked.turnId))) {
      setDetailsOpen(true)
      if (next ? next.turn_id!==tracked.turnId : tracked.source.file_id!==libraryFile?.file_id) {
        setError('正在跟踪另一项任务。结束后再打开所需的生成设置或任务。')
      }
      return
    }
    if (next && !next.job_id && !cloud) return
    if(tracked) forget()
    setError('');setIntent(next)
    if(next?.job_id) {
      const record={jobId:next.job_id,turnId:next.turn_id,source:next.source,label:next.label}
      try { sessionStorage.setItem(slot,JSON.stringify(record)) } catch { /* can reopen via chat */ }
      setTracked(record);setDetailsOpen(true);setExpanded(false)
    } else {
      setExpanded(true)
    }
  },[request,tracked,libraryFile,stopped,busy,cloud])

  useEffect(() => {
    setInput({kind:'auto',path:relative ? 'notes/'+relative.split('/').at(-1)!.replace(/\.pdf$/i,'-学习笔记.md') : ''})
  }, [selected, revision, relative, intent?.turn_id])
  useEffect(() => {
    setPreview(undefined)
    if (!expanded || tracked || !eligible || !selected || !revision) return
    const c = new AbortController()
    // Read the fixed view independently; a preview must not silently upgrade
    // the user's selected revision or the parse it is about to consume.
    const fixed = api.source(selected,revision,true,c.signal)
    fixed.then(source => (kind==='book'?previewBook(selected,c.signal):api.preview(selected,kind,c.signal)).then(value => {
      if (!sameSource(value.source,source) || source.revision_id !== revision ||
          (intent && !sameSource(value.source,intent.source))) {
        throw new Error('资料版本已变化，请刷新列表后再预览。')
      }
      if (c.signal.aborted) return
      // The requested kind is part of the preview hash. Bind a book to its
      // explicit preview; chat submission keys stay single-note only.
      if (!intent && kind==='auto' && value.document_kind==='book') {
        setInput(previous=>({...previous,kind:'book'}))
      } else setPreview(value)
    })).catch(err => { if (!c.signal.aborted) setError(err instanceof Error ? err.message : message(err)) })
    return () => c.abort()
  }, [expanded,tracked,eligible,selected,revision,kind,intent])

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
          await api.generationByKey(tracked!.request!.idempotency_key,c.signal)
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
        const rows=await api.generationHistory(abort.signal,project?.id)
        if(abort.signal.aborted)return
        setHistory(project?rows.filter(row=>row.label.toLowerCase().startsWith(project.prefix.toLowerCase()+'/')):rows);setHistoryError('')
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
    if(!record.request)return
    const body=record.request
    const value = await ('output_dir' in body?submitBook(body):api.generate(body)).catch(err=>{
      // Only a definitive rejection permits corrected settings, including after a lost POST.
      if (err instanceof ApiError && (([401,403,404,409,422].includes(err.status) && err.code!=='IDEMPOTENCY_CONFLICT') ||
          ['GENERATION_MODEL_UNAVAILABLE','GENERATION_VISION_UNAVAILABLE'].includes(err.code || ''))) {
        clearGenerationTracking(slot); setTracked(undefined); setWatchError(''); setUnknown(false)
        setExpanded(Boolean(intent) || 'output_dir' in body)
      }
      throw err
    })
    if (!sameSource(record.source,value.source)) throw new ApiError(409,'任务回执的资料版本不一致。')
    setJob(value); setUnknown(false); setWatchError('');setDetailsOpen(true)
  }
  async function submit(book?:BookRequest) {
    if (!preview || !eligible || tracked || !cloud ||
        preview.source.file_id !== selected || preview.source.revision_id !== revision) return
    let body:GenerationRequest|BookRequest
    if (book) {
      if (intent || kind!=='book' || preview.document_kind!=='book' || book.preview_hash!==preview.preview_hash) return
      body=book
    } else {
      if (!input.path.trim() || preview.state!=='PLANNED' || kind==='book' || preview.document_kind==='book') return
      body={...(intent && {chat_turn_id:intent.turn_id,allow_text_cloud:cloud}),
        source_file_id:preview.source.file_id, document_kind:kind, preview_hash:preview.preview_hash,
        relative_path:input.path.trim(), idempotency_key:intent?.key ?? crypto.randomUUID(), allow_visual_cloud:cloud}
    }
    await perform(async () => {
      const record:Tracked = {source:{file_id:preview.source.file_id,revision_id:preview.source.revision_id,
        view_id:preview.source.view_id},label:file!.relative_path, turnId:intent?.turn_id, request:body}
      try { sessionStorage.setItem(slot,JSON.stringify(record)) }
      catch { throw new ApiError(409,'浏览器未允许保留提交回执。为避免刷新后重复提交，本次没有发送。') }
      setDetailsOpen(true);setTracked(record)
      await send(record)
    })
  }
  function forget() {
    clearGenerationTracking(slot); setExpanded(false); setDetailsOpen(false); setDraft(undefined); setTracked(undefined)
    setJob(undefined); setUnknown(false); setWatchError(''); setError(''); setReconnected(false); interrupted.current=false
  }
  // Re-open by server-issued job ID. Never replay a submission from history.
  function inspect(entry:GenerationSummary) {
    if (busy || (tracked && !stopped && jobId!==entry.job_id)) return
    if (jobId!==entry.job_id) {
      forget()
      setIntent(undefined)
      dismiss()
      const record:Tracked={jobId:entry.job_id, source:entry.source, label:entry.label}
      try { sessionStorage.setItem(slot,JSON.stringify(record)) } catch { /* History remains available. */ }
      setTracked(record)
    }
    setDetailsOpen(true)
    setHistoryOpen(false)
  }
  function readSaved(source:FixedSource,label:string,note:NoteDigest) {
    setHistoryOpen(false)
    setDetailsOpen(false)
    setDraft(undefined)
    openSaved(source,label,note)
  }

  const result = job?.result
  const book=job?.book
  const allSaved=book && book.saved===book.total && job.state==='COMPLETED'
  const saved = job?.state === 'COMPLETED' && Boolean(result?.note_id && result.revision_id)
  const savedRevision=saved ? result?.revision_id : undefined
  useEffect(()=>{
    if (savedRevision || book?.saved) onNotesChanged()
  },[savedRevision,book?.saved,onNotesChanged])
  const figurePending = job?.error_code === 'FIGURE_REVIEW_REQUIRED' || job?.error_code === 'FIGURE_REVIEW_UNRESOLVED' ||
    job?.diagnostics?.reasons.some(reason => reason.kind === 'figure_review_pending' || reason.kind === 'hard_boundary')
  const partial = job?.diagnostics?.body === 'partial'
  const summary= book && job ? bookLabel(book,job.state) : saved ? (partial ? '笔记已保存，部分正文未完成' : '笔记已保存') : job?.state === 'COMPLETED' ? '已结束，未取得保存回执' :
    job?.state === 'FAILED' ? job.save_state==='failed' ? (partial ? '部分正文未完成，保存失败' : '正文已生成，保存失败') :
      result?.draft_available ? '草稿可读，尚未保存' : figurePending ? '待检查配图，未保存' : '任务未完成，未确认保存' :
    job?.state === 'CANCELLED' ? '任务已取消' : job?.state === 'QUEUED' ? '已受理，排队中' :
    job ? (job.timing?.active ? '正在处理 · '+(stages[job.timing.active]||job.timing.active) : '正在生成') : '正在核对提交回执'
  const measured=job?.timing?.stages.find(s=>s.key===job.timing?.active)?.seconds
  if (reading && !tracked && !intent && !error) return null
  return <section className="generate-bar" aria-label="笔记生成栏" data-reading={reading}>
    <div className="generate-row">
      <strong className="generation-title"><Icon name="spark" />生成任务</strong>
      {tracked ? <div className="generate-overview" role="status">
        <span title={tracked.label}>{fileName(tracked.label)}</span>
        <Status tone={partial?'warning':saved||allSaved?'success':job?.state==='FAILED'||watchError?'warning':'active'}>
          {watchError ? (unknown?'回执待核对':'状态暂未更新 · 上次：'+summary) : summary}{!watchError && measured!==undefined && ' · 本阶段 '+duration(measured)}
        </Status>
        <TotalTime seconds={job?.elapsed_seconds} stale={Boolean(watchError)}/>
      </div> : <span className="generate-hint">{!cloud ? '仅本地模式 · 可查看任务记录' : eligible ? fileName(file!.relative_path) : '从已解析的 PDF 发起生成'}</span>}
      {tracked ? <button type="button" aria-controls="current-generation" aria-expanded={detailsOpen}
        onClick={()=>setDetailsOpen(x=>!x)}><Icon name="down" size={15}/>{detailsOpen?'收起详情':'任务详情'}</button>:
        cloud && <button type="button" className="primary" disabled={!eligible} aria-expanded={expanded}
          aria-controls="generation-settings" onClick={()=>{setError('');setExpanded(!expanded)
            if(expanded && intent){setIntent(undefined);dismiss()}}}>
          {expanded?'收起设置':'设置生成'}</button>}
      <button type="button" className="quiet-button" aria-controls="generation-history" aria-expanded={historyOpen}
        onClick={()=>setHistoryOpen(x=>!x)}>{historyOpen?'收起记录':'任务记录'}</button>
    </div>
    {!tracked && expanded && eligible && <div id="generation-settings" className="generate-form">
      {intent && <strong>对话选定的 PDF · {intent.label}</strong>}
      <label>文档类型 <select value={kind} onChange={e=>{setError('');setPreview(undefined);setInput({...input,kind:e.target.value as Kind|'book'})}}>
        <option value="auto">自动识别</option><option value="lecture">课件</option><option value="paper">论文</option>
        {!intent && <option value="book">书籍（按章）</option>}
      </select></label>
      <p>提交后将使用已授权的文本模型，必要时发送页图给视觉模型。</p>
      {kind==='book' && !intent ? preview?.document_kind==='book' ?
        <BookForm key={preview.preview_hash} preview={preview} folder={'notes/books/'+fileName(file!.relative_path).replace(/\.pdf$/i,'')}
          cloud={cloud} disabled={busy || preview.source.file_id!==selected || preview.source.revision_id!==revision}
          onSubmit={body=>void submit(body)}/> : <p role="status">正在读取书籍目录和页码…</p> :
      <form className="single-generation" onSubmit={e=>{e.preventDefault();void submit()}}>
      <label>保存路径（库内相对路径）<input value={input.path} maxLength={4096} required
        onChange={e=>{setError('');setInput({...input,path:e.target.value})}}/></label>
      <p role="status">{!preview ? '等待固定版本的生成预览。' : preview.document_kind === 'book' ?
        '对话仅发起单篇生成。请收起设置，从资料列表选择该 PDF，打开生成设置并选择书籍。' :
        preview.state !== 'PLANNED' ? '无法自动确定类型，请手动选择文档类型重新预览。' :
        '将使用当前解析版本，第 '+preview.outputs[0]?.start_page+'–'+preview.outputs[0]?.end_page+' 页。完成后自动保存，不覆盖已有文件。'}</p>
      <button type="submit" className="primary" disabled={busy || !cloud || !input.path.trim() ||
        preview?.state !== 'PLANNED' || preview.document_kind === 'book' ||
        preview?.source.file_id !== selected || preview.source.revision_id !== revision}>开始生成</button>
      </form>}
    </div>}
    {tracked && <div id="current-generation" className="generate-task" hidden={!detailsOpen}>
      {tracked.label.includes('/') && <small className="task-path">{tracked.label}</small>}
      {watchError && <p className="error" role="alert">{watchError}</p>}
      {reconnected && !watchError && <span role="status">连接已恢复</span>}
      {book && job?.timing && <strong>当前章节进度</strong>}
      {job && (!book || job.timing) && <GenerationStages timing={job.timing} state={job.state} stale={Boolean(watchError)} sections={job.atomic_progress}/>}
      {book && <Chapters book={book} stale={Boolean(watchError)} reason={errorReason}
        read={note=>readSaved(tracked.source,tracked.label,note)}/>}
      {job?.error_code && <p className="error">{errorReason(job.error_code)} <small>{job.error_code}</small></p>}
      {job?.diagnostics?.feedback.length ? <ul>{job.diagnostics.feedback.map((line,i)=><li key={i}>{line}</li>)}</ul>:null}
      {saved && <button className="primary" onClick={()=>readSaved(tracked.source,tracked.label,
        {note_id:result!.note_id!,revision_id:result!.revision_id!,title:''})}>打开已保存笔记</button>}
      {unknown && !job && <button disabled={busy || !cloud} onClick={()=>void perform(()=>send(tracked))}>用同一提交键重试</button>}
      {tracked.jobId && !job && watchError && <button disabled={busy} onClick={()=>{forget();setIntent(undefined);dismiss()}}>停止跟踪</button>}
      {!stopped && watchError && <button disabled={busy} onClick={()=>setWatch(x=>x+1)}>重新查询</button>}
      {book?.restart_blocked && <p>草稿受阻的章节需要整章重新调用模型，可能产生费用。已保存的章节不会重写。</p>}
      {job && generationActions(job).resume && !figurePending && <button disabled={busy || !cloud} onClick={()=>void perform(async ()=>{
        setDraft(undefined);setJob(await api.resume(job.job_id,book?.restart_blocked))
      })}>{book?.restart_blocked?'重新生成受阻章节并继续':'从已有进度继续'}</button>}
      {job && generationActions(job).draft &&
        <button disabled={busy} onClick={()=>void perform(async()=>setDraft(await api.draft(job.job_id)))}>查看未保存草稿</button>}
      {stopped && <button disabled={busy} onClick={()=>{forget();setIntent(undefined);dismiss()}}>关闭任务卡</button>}
    </div>}
    {historyOpen && <section id="generation-history" className="generation-history" aria-label="最近生成任务">
      <div className="generation-history-heading"><h2>最近生成任务</h2><span>{project?'当前项目最近 12 项':'仅显示当前服务记录'}</span></div>
      {historyError && <p className="error" role="alert">{historyError}</p>}
      {!history && !historyError && <p role="status">正在读取任务记录…</p>}
      {history?.length===0 && <p>还没有生成任务。选择一份已解析 PDF 开始。</p>}
      {history?.map(entry=><details key={entry.job_id} className="generation-history-item">
        <summary><strong title={entry.label}>{fileName(entry.label)}</strong><Status tone={entry.generation_state==='incomplete'?'warning':entry.note_id || (entry.book && entry.book.saved===entry.book.total)?'success':entry.state==='FAILED'?'warning':'active'}>
          {entry.generation_state==='incomplete' ? '已保存，正文待补' : entry.book ? bookLabel(entry.book,entry.state) : entry.state==='COMPLETED' ? (entry.note_id && entry.revision_id ? '已保存' : '已结束，无保存回执') : entry.state==='FAILED' ? '未完成' : entry.state==='CANCELLED' ? '已取消' : entry.state==='RUNNING' ? '生成中' : entry.state==='QUEUED' ? '排队中' : entry.state}
        </Status><TotalTime seconds={entry.elapsed_seconds}/><time dateTime={entry.updated_at}>{new Date(entry.updated_at).toLocaleString()}</time></summary>
        {!entry.book && <GenerationStages timing={entry.timing} state={entry.state}/>}
        {tracked && !stopped && jobId!==entry.job_id ?
          <p>当前正在跟踪其他任务，结束后可在此查看详情。</p> :
          <button type="button" disabled={busy} onClick={()=>inspect(entry)}>查看任务详情</button>}
        {entry.note_id&&entry.revision_id&&<button type="button" onClick={()=>readSaved(entry.source,entry.label,
          {note_id:entry.note_id!,revision_id:entry.revision_id!,title:''})}>从记录打开笔记</button>}
      </details>)}
    </section>}
    {error && <p role="alert" className="error">{error}</p>}
    {draft !== undefined && <DraftPreview markdown={draft} close={()=>setDraft(undefined)}/>}
  </section>
}
