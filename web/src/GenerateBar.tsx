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
import { prepareFile } from './PrepareSource'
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
const generationBase=(project?:string)=>project?SLOT+':'+project:SLOT
type DialogRequest={history?:boolean;file?:SourceFile;offset?:number;detailId?:string}
const pageSize=12

// Only remember a visible dialog, never reopen a dismissed one. An unsubmitted
// preview has no receipt, so refreshing cannot start or retry generation.
function rememberDialog(request:DialogRequest,project?:string){
  try{
    sessionStorage.setItem(generationBase(project)+':visible',JSON.stringify({
      history:request.history,offset:request.offset,detailId:request.detailId,fileId:request.file?.file_id
    }))
  }catch{ /* User can still open the task history. */ }
}
export function restoredGeneration(project?:string):DialogRequest|undefined {
  if(location.hash)return
  const base=generationBase(project)
  try{
    const active=JSON.parse(sessionStorage.getItem(base+':visible')||'null')
    if(active?.history===true)return {history:true,offset:Number.isSafeInteger(active.offset)&&active.offset>=0?active.offset:0,
      detailId:typeof active.detailId==='string'?active.detailId:undefined}
    if(!active?.fileId)return
    const record=restore(base+':file:'+active.fileId)
    if(record?.source.file_id===active.fileId && !record?.turnId && record){
      return {file:{file_id:record.source.file_id,observed_revision_id:record.source.revision_id,
        relative_path:record.label,status:'READY'}}
    }
  }catch{ /* Ignore corrupt local metadata. */ }
}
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
  return error instanceof ApiError || (error instanceof Error && error.name==='Error') ? error.message :
    '暂时连不上服务。确认提交结果前，不会新建任务。'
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
    GENERATION_STOPPED:'生成已中断。',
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
  return common[code] || '生成已中断，笔记尚未保存。'
}
const terminal = (state?:string) => state === 'FAILED' || state === 'COMPLETED' || state === 'CANCELLED'

type GenerationProps = {
  project?:{id:string;prefix:string}
  cloud:boolean
  openSaved(source:FixedSource,label:string,note:NoteDigest):void
  onReceipt(turn?:string,job?:Generation):void
  onNotesChanged():void
}

// Chat turns own their submission keys. File actions and history must never
// replace the receipt a different turn needs after a lost POST response.
export function GenerationCard({cloud, file:libraryFile, intent, entry, openSaved, onReceipt, onNotesChanged,
  project, disabled, latest=true, prepared=false}: GenerationProps & {
  file?:SourceFile; intent?:GenerationIntent; entry?:GenerationSummary
  disabled?:boolean; latest?:boolean; prepared?:boolean
}) {
  const file:SourceFile|undefined=intent ? {file_id:intent.source.file_id,relative_path:intent.label,
    observed_revision_id:intent.source.revision_id,status:'READY'} : libraryFile
  const eligible = Boolean(cloud && file && canOpen(file) && isPdf(file))
  const [expanded,setExpanded] = useState(latest)
  const base=generationBase(project?.id)
  const slot=base+(intent?':turn:'+intent.turn_id:':file:'+file?.file_id)
  const title=fileName(file?.relative_path || '').replace(/\.pdf$/i,'')
  const [input,setInput] = useState<{kind:Kind|'book'; path:string}>({kind:'auto',path:'notes/'+title+'-学习笔记.md'})
  const [preview,setPreview] = useState<Preview>()
  const [tracked,setTracked] = useState<Tracked|undefined>(()=>{
    if (entry) return {jobId:entry.job_id,source:entry.source,label:entry.label}
    if (intent?.job_id) return {jobId:intent.job_id,turnId:intent.turn_id,source:intent.source,label:intent.label}
    const prior=restore(slot) ?? restore(base)
    if (prior && prior.turnId===intent?.turn_id && prior.source.file_id===file?.file_id &&
        prior.source.revision_id===file?.observed_revision_id && (!intent || sameSource(prior.source,intent.source))) return prior
  })
  const [job,setJob] = useState<Generation & {book?:BookProgress}>()
  const [error,setError] = useState('')
  const [preparing,setPreparing] = useState('')
  const [warning,setWarning] = useState('')
  const preparingRequest=useRef<AbortController|null>(null)
  const [watchError,setWatchError] = useState('')
  const [unknown,setUnknown] = useState(false)
  const [busy,setBusy] = useState(false)
  const [draft,setDraft] = useState<string>()
  const [watch,setWatch] = useState(0)
  const [reconnected,setReconnected] = useState(false)
  const interrupted = useRef(false)
  const lock = useRef(false)
  const jobId = job?.job_id || tracked?.jobId
  const stopped = terminal(job?.state)
  const selected = file?.file_id
  const revision = file?.observed_revision_id
  const kind = input.kind
  useEffect(()=>()=>preparingRequest.current?.abort(),[])
  useEffect(()=>{
    if (job && tracked?.turnId) onReceipt(tracked.turnId,job)
  },[tracked,job,onReceipt])
  const fixedIntent=intent?.source
  useEffect(() => {
    setPreview(undefined)
    if (!expanded || tracked || !eligible || !selected || !revision) return
    const c = new AbortController()
    // Read the fixed view independently; a preview must not silently upgrade
    // the user's selected revision or the parse it is about to consume.
    const fixed = api.source(selected,revision,true,c.signal)
    fixed.then(source => (kind==='book'?previewBook(selected,c.signal):api.preview(selected,kind,c.signal)).then(value => {
      if (!sameSource(value.source,source) || source.revision_id !== revision ||
          (fixedIntent && !sameSource(value.source,fixedIntent))) {
        throw new Error('资料版本已变化，请刷新列表后再预览。')
      }
      if (c.signal.aborted) return
      // The requested kind is part of the preview hash. Bind a book to its
      // explicit preview; chat submission keys stay single-note only.
      if (!fixedIntent && kind==='auto' && value.document_kind==='book') {
        setInput(previous=>({...previous,kind:'book'}))
      } else setPreview(value)
    })).catch(err => { if (!c.signal.aborted) setError(err instanceof Error ? err.message : message(err)) })
    return () => c.abort()
  }, [expanded,tracked,eligible,selected,revision,kind,fixedIntent])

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
        setJob(value); setUnknown(false); setWatchError(''); setError('')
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

  // A failed job may also have been resumed from the task history dialog.
  useEffect(()=>{
    if (!stopped || !jobId) return
    const refresh=()=>{ setJob(undefined);setDraft(undefined);setWatch(x=>x+1) }
    const event='noodlekb:resumed:'+jobId
    window.addEventListener(event,refresh)
    return ()=>window.removeEventListener(event,refresh)
  },[jobId,stopped])

  async function perform(fn:()=>Promise<void>) {
    if (lock.current || disabled) return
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
        setExpanded(true)
      }
      throw err
    })
    if (!sameSource(record.source,value.source)) throw new ApiError(409,'任务回执的资料版本不一致。')
    setJob(value); setUnknown(false); setWatchError('')
  }
  async function submit(book?:BookRequest) {
    if (!preview || !eligible || tracked || !cloud || disabled ||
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
      if (intent && !prepared) {
        const c=new AbortController()
        preparingRequest.current=c
        setWarning('')
        try {
          await prepareFile(file!,c.signal,setPreparing,setWarning)
          c.signal.throwIfAborted()
        } finally {
          preparingRequest.current=null
          setPreparing('')
        }
      }
      const record:Tracked = {source:{file_id:preview.source.file_id,revision_id:preview.source.revision_id,
        view_id:preview.source.view_id},label:file!.relative_path, turnId:intent?.turn_id, request:body}
      try { sessionStorage.setItem(slot,JSON.stringify(record)) }
      catch { throw new ApiError(409,'浏览器未允许保留提交回执。为避免刷新后重复提交，本次没有发送。') }
      setTracked(record)
      await send(record)
    })
  }
  function forget() {
    clearGenerationTracking(slot); setExpanded(true); setDraft(undefined); setTracked(undefined)
    setJob(undefined); setUnknown(false); setWatchError(''); setError(''); setReconnected(false); interrupted.current=false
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
  const sections=job?.atomic_progress
  return <section className="generation-card" aria-label="生成笔记">
    <header className="generation-heading">
      <Icon name="spark" size={17}/>
      <strong title={tracked?.label || file?.relative_path}>{fileName(tracked?.label || file?.relative_path || '')}</strong>
      {!tracked && eligible && !expanded && <button type="button" onClick={()=>setExpanded(true)}>查看生成设置</button>}
    </header>
    {!tracked && !eligible && <p role="status">{cloud?'请重新选择 PDF。':'授权模型后可生成笔记。'}</p>}
    {!tracked && expanded && eligible && <div className="generate-form">
      <details className="generation-options" open={kind==='book'||!!error||preview?.document_kind==='book'}>
        <summary>生成设置</summary>
      <label>文档类型 <select value={kind} disabled={busy || disabled} onChange={e=>{
        setError('');setPreview(undefined);setInput({...input,kind:e.target.value as Kind|'book'})
      }}>
        <option value="auto">自动识别</option><option value="lecture">课件</option><option value="paper">论文</option>
        {!intent && <option value="book">书籍（按章）</option>}
      </select></label>
      {kind!=='book'&&<label>笔记路径<input value={input.path} maxLength={4096} required disabled={busy || disabled}
          onChange={e=>{setError('');setInput({...input,path:e.target.value})}}/></label>}
      </details>
      {kind==='book' && !intent ? preview?.document_kind==='book' ?
        <BookForm key={preview.preview_hash} preview={preview} folder={'notes/books/'+title}
          cloud={cloud} disabled={busy || preview.source.file_id!==selected || preview.source.revision_id!==revision}
          onSubmit={body=>void submit(body)}/> : !error && <p role="status">正在读取书籍目录和页码…</p> :
      <form className="single-generation" onSubmit={e=>{e.preventDefault();void submit()}}>
        <p role="status">{preparing || (!preview ? (!error && '正在核对原文和页码…') : preview.document_kind === 'book' ?
          '书籍请从资料列表选择「生成笔记」，按章节生成。' :
          preview.state !== 'PLANNED' ? '请选择课件或论文，重新核对生成范围。' :
          '第 '+preview.outputs[0]?.start_page+'–'+preview.outputs[0]?.end_page+' 页 · 完成后自动保存。')}</p>
        <small>使用已授权的模型处理正文和必要页图。</small>
        <button type="submit" className="primary" disabled={disabled || busy || !cloud || !input.path.trim() ||
          preview?.state !== 'PLANNED' || preview.document_kind === 'book' ||
          preview?.source.file_id !== selected || preview.source.revision_id !== revision}>{busy?'正在准备…':'开始生成'}</button>
      </form>}
    </div>}
    {tracked && <div className="generate-task">
      <div className="generate-overview" role="status">
        <Status tone={watchError || partial || job?.state==='FAILED'?'warning':saved||allSaved?'success':'active'}>
          {watchError ? (unknown?'回执待核对':'上次状态 · '+summary) : summary}
        </Status>
        {!watchError && measured!==undefined && <small>本阶段 {duration(measured)}</small>}
        {!stopped && !!sections?.total && <small>已写 {sections.completed}/{sections.total} 节</small>}
        <TotalTime seconds={job?.elapsed_seconds} stale={Boolean(watchError)}/>
      </div>
      {watchError && <p className="error" role="alert">{watchError}</p>}
      {reconnected && !watchError && !stopped && <span role="status">连接已恢复</span>}
      {job?.error_code && <p className="error">{errorReason(job.error_code)}</p>}
      {book && <Chapters book={book} stale={Boolean(watchError)} reason={errorReason}
        read={note=>openSaved(tracked.source,tracked.label,note)}/>}
      {saved && <button type="button" className="primary" onClick={()=>openSaved(tracked.source,tracked.label,
        {note_id:result!.note_id!,revision_id:result!.revision_id!,title:''})}>打开笔记</button>}
      {unknown && tracked.request && !job && <button disabled={disabled || busy || !cloud} onClick={()=>void perform(()=>send(tracked))}>重试原请求</button>}
      {!stopped && watchError && <button disabled={busy} onClick={()=>setWatch(x=>x+1)}>重新查询</button>}
      {book?.restart_blocked && <p>草稿受阻的章节需要整章重新调用模型，可能产生费用。已保存的章节不会重写。</p>}
      {job && generationActions(job).resume && !figurePending && <button disabled={disabled || busy || !cloud} onClick={()=>void perform(async ()=>{
        const next=await api.resume(job.job_id,book?.restart_blocked)
        if (next.job_id!==job.job_id || !sameSource(next.source,tracked.source)) throw new ApiError(409,'任务回执与原文不一致。')
        window.dispatchEvent(new Event('noodlekb:resumed:'+job.job_id))
        setDraft(undefined);setJob(next)
      })}>{book?.restart_blocked?'重新生成受阻章节并继续':'从已有进度继续'}</button>}
      {job && generationActions(job).draft &&
        <button disabled={disabled || busy} onClick={()=>void perform(async()=>setDraft(await api.draft(job.job_id)))}>查看未保存草稿</button>}
      {!intent && !entry && stopped && <button disabled={busy} onClick={forget}>再生成一份</button>}
      {job&&(!book||job.timing)&&<GenerationStages timing={job.timing} state={job.state} stale={Boolean(watchError)} sections={sections}/>}
    </div>}
    {warning && <p role="status" className="generation-warning">{warning}</p>}
    {error && <p role="alert" className="error">{error}</p>}
    {draft !== undefined && <DraftPreview markdown={draft} close={()=>setDraft(undefined)}/>}
  </section>
}

export function GenerationHistory({initial,...props}:GenerationProps & {initial:DialogRequest}) {
  const [offset,setOffset]=useState(initial.offset||0)
  const [initialDetail,setInitialDetail]=useState(initial.detailId)
  const {project,openSaved}=props
  const [history,setHistory]=useState<(GenerationSummary & {book?:BookCounts})[]>()
  const [historyError,setHistoryError]=useState('')
  const [detail,setDetail]=useState<GenerationSummary>()
  useEffect(()=>{
    if (detail) return
    const abort=new AbortController()
    let timer:ReturnType<typeof setTimeout>
    async function load() {
      try {
        const rows=await api.generationHistory(abort.signal,project?.id,offset,pageSize+1)
        if(abort.signal.aborted)return
        setHistory(rows);setHistoryError('')
        if(initialDetail){
          setDetail(rows.find(row=>row.job_id===initialDetail))
          setInitialDetail(undefined)
        }
      } catch {
        if(abort.signal.aborted)return
        setHistoryError('暂时读不到最新任务记录。')
      }
      timer=setTimeout(load,4500)
    }
    void load()
    return ()=>{abort.abort();clearTimeout(timer)}
  },[project?.id,detail,offset,initialDetail])
  useEffect(()=>{
    rememberDialog({history:true,offset,detailId:detail?.job_id||initialDetail},project?.id)
  },[project?.id,detail,offset,initialDetail])
  function changePage(next:number){
    setHistory(undefined)
    setOffset(next)
  }

  return <section className="generation-history" aria-label="最近生成任务">
    {historyError && <p className="error" role="alert">{historyError}</p>}
    {!history && !historyError && <p role="status">正在读取任务记录…</p>}
    {history?.length===0 && <p>{offset?'没有更早的记录。':'还没有生成任务。可从资料列表或对话发起生成。'}</p>}
    {history?.slice(0,pageSize).map(entry=>entry.job_id===detail?.job_id ?
      <div key={entry.job_id} className="history-expanded">
        <button className="quiet-button" type="button" aria-expanded onClick={()=>setDetail(undefined)}>收起</button>
        <GenerationCard {...props} entry={detail}/>
      </div> : <div key={entry.job_id} className="generation-history-item">
      <strong title={entry.label}>{fileName(entry.label)}</strong>
      <div className="generate-overview">
        <Status tone={entry.generation_state==='incomplete'?'warning':entry.note_id || (entry.book && entry.book.saved===entry.book.total)?'success':entry.state==='FAILED'?'warning':'active'}>
          {entry.generation_state==='incomplete' ? '已保存，正文待补' : entry.book ? bookLabel(entry.book,entry.state) : entry.state==='COMPLETED' ? (entry.note_id && entry.revision_id ? '已保存' : '已结束，无保存回执') : entry.state==='FAILED' ? '未完成' : entry.state==='CANCELLED' ? '已取消' : entry.state==='RUNNING' ? '生成中' : entry.state==='QUEUED' ? '排队中' : entry.state}
        </Status>
        <time dateTime={entry.updated_at}>{new Date(entry.updated_at).toLocaleString()}</time>
        <TotalTime seconds={entry.elapsed_seconds}/>
      </div>
      <button type="button" aria-expanded={false} onClick={()=>setDetail(entry)}>{entry.state==='COMPLETED'?'查看耗时':'查看进度'}</button>
      {entry.note_id&&entry.revision_id&&<button type="button" onClick={()=>openSaved(entry.source,entry.label,
        {note_id:entry.note_id!,revision_id:entry.revision_id!,title:''})}>打开笔记</button>}
    </div>)}
    {history && (offset>0||history.length>pageSize) && <footer className="project-flex">
      <button type="button" disabled={!offset} onClick={()=>changePage(offset-pageSize)}>上一页</button>
      第 {offset/pageSize+1} 页
      <button type="button" disabled={history.length<=pageSize} onClick={()=>changePage(offset+pageSize)}>更早记录</button>
    </footer>}
  </section>
}

export function GenerateBar({request,file,dismiss,...props}:GenerationProps & {
  file?:SourceFile; reading?:boolean; request?:DialogRequest; dismiss():void
}) {
  const dialog=useRef<HTMLDialogElement>(null)
  useEffect(()=>{
    if(request) {
      dialog.current?.showModal()
      rememberDialog(request,props.project?.id)
    }else clearGenerationTracking(generationBase(props.project?.id)+':visible')
  },[request,props.project?.id])
  if (!request) return null
  const selected=request.file || file
  return <dialog ref={dialog} className="generation-dialog" aria-labelledby="generation-title" onCancel={dismiss}>
    <header>
      <h2 id="generation-title">生成笔记</h2>
      <button type="button" className="quiet-button" aria-label="关闭" onClick={dismiss}><Icon name="close"/></button>
    </header>
    <GenerationCard key={selected?.file_id} {...props} file={selected}/>
  </dialog>
}
