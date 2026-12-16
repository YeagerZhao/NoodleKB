import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { NoteDigest, SourceFile } from './api'
import { asEvidence, chatTracking, recentChats, decideEdit, getReceipt, getThread, submitChat, trackChat, watchChat } from './workbenchChatTransport'
import type { ChatInput, ChatTurn, GenerationIntent, EditProposal } from './workbenchChatTransport'
import type { FixedSource } from './readerModel'
import type { Evidence } from './discoveryTransport'
import { canOpen, fileName } from './LibraryHome'
import type { Organization } from './organization'
import { continueIntent, inbox, organizationIntent } from './organization'
import { OrganizationPanel } from './OrganizationPanel'
import { Icon, Status } from './ui'

const ChatMarkdown=lazy(()=>import('./ChatMarkdown'))

const stages: Record<string,string> = {accepted:'已提交',resolving:'正在理解问题',searching:'正在检索选定资料',
  reading:'正在回读固定原页',answering:'正在根据证据回答',planning_edit:'正在选择修改步骤',
  reading_section:'正在读取目标小节',preparing_edit:'正在生成改动预览'}
const stepNames:Record<string,string>={accepted:'接收请求',resolving:'理解问题',searching:'检索资料',reading:'回读原文',
  answering:'生成回答',planning_edit:'选择工具',reading_section:'读取小节',preparing_edit:'准备预览'}
const states: Record<string,string> = {partial:'部分有据，尚未核对完整',insufficient:'选定资料没有足够证据',
  needs_clarification:'请明确资料、问题或页码',unsupported:'暂不支持这个操作',
  no_matches:'没有找到匹配的资料或笔记。',
  forbidden:'这轮所用的资料已不可访问',interrupted:'本轮执行已中断，可发起新一轮',failed:'本轮未能完成'}
const issues: Record<string,string> = {CHAT_EDIT_CLARIFY:'还不能确定要改的单节或缺少有效证据，请说得更具体。',
  CHAT_CONTINUE_PERMISSION:'仅本人启用模型后可接着修改笔记。',
  CHAT_CONTINUE_SCOPE:'请清除目录、全库或多选范围，再指定一份原文。',
  CHAT_CONTINUE_UNSAVED:'上次生成还没有保存回执，请先在底栏检查任务。',
  CHAT_CONTINUE_PENDING:'请先确认或拒绝上一次修改预览。',
  CHAT_CONTINUE_MISSING:'本对话没有对应的已保存笔记。请打开目标笔记，从“更多”发起修改。',
  CHAT_CONTINUE_AMBIGUOUS:'本对话有多篇候选。请打开目标笔记，从“更多”发起修改。',
  NOTE_EXTERNAL_CHANGE:'磁盘上的笔记已变化，请重新核对内容。',
  select_generation_pdf:'请只加入一份已解析的 PDF，再发送“生成笔记”。',
  generation_owner_only:'只有资料库所有者可以发起笔记生成。',
  CHAT_EDIT_SECTION:'请指定一个不含子节、图片或复杂块的正文小节。',
  CHAT_EDIT_NO_CHANGE:'没有需要保存的改动。', CHAT_EDIT_BUDGET:'本轮已达到工具调用上限，没有修改笔记。',
  CHAT_EDIT_REPEAT:'工具动作重复，本轮已停止，没有修改笔记。',
  CHAT_EDIT_SOURCE:'请选择这份笔记对应的同版原文。',
  CHAT_EDIT_PATCH:'小节或引用未通过校验，原稿未改动。请从笔记的“更多”重新发起，写明小节标题和原文页码。',
  NOTE_VERSION_CONFLICT:'笔记版本已变，请重新打开后再生成预览。',scope_empty:'这个范围没有可检索的资料。',
  WORKBENCH_SCOPE_CHANGED:'范围或索引已变化，请重新选择后重试。',
  WORKBENCH_INDEX_NOT_READY:'选定的资料还没完成索引。',CHAT_MODEL_UNAVAILABLE:'问答模型未启用或未获得外发许可。',
  VECTOR_INDEX_NOT_READY:'选定资料还没有可用的向量索引。请先建索引或取消云检索。',
  EMBEDDING_NOT_AUTHORIZED:'服务未允许查询向量外发。', EMBEDDING_NOT_CONFIGURED:'未配置向量服务。',
  ENHANCED_NOT_AUTHORIZED:'请先在服务端配置并允许问题规划和正文重排。',
  EVIDENCE_NOT_AUTHORIZED:'服务端尚未允许发送正文判断证据。',
  PLAN_NOT_CONFIGURED:'未配置问题规划服务。',RERANK_NOT_CONFIGURED:'未配置正文重排服务。',
  EVIDENCE_NOT_CONFIGURED:'未配置证据判断服务。',
  CHAT_MODEL_FAILED:'模型服务未完成请求，请稍后重试。',CHAT_MODEL_CONTRACT:'无法验证模型返回的格式。',
  CHAT_MODEL_TIMEOUT:'问答模型响应超时。',CHAT_MODEL_RATE_LIMITED:'问答模型暂时限流，请稍后重试。',
  CHAT_MODEL_INPUT_BUDGET:'本轮超出输入预算，请缩小范围。'}
type Selected = { ref: FixedSource; label: string }
const labels: Record<string,string> = {read_note_section:'读笔记小节',read_source_page:'读原页',
  search_sources:'查原文',propose_note_edit:'提议修改',clarify:'追问',unknown:'未知动作',
  read:'已读取',edit_preview:'已生成预览',no_evidence:'无证据'}
const errorText = (error:unknown) => error instanceof ApiError ? error.message : '连接中断。恢复只找回本轮，不会自动重新发送。'

function CopyAnswer({text}:{text:string}) {
  const [result,setResult]=useState('')
  useEffect(()=>{
    if (!result) return
    const id=window.setTimeout(()=>setResult(''),2500)
    return ()=>clearTimeout(id)
  },[result])
  return <button className="quiet-button copy-answer" type="button" aria-live="polite" onClick={async()=>{
    try { await navigator.clipboard.writeText(text);setResult('已复制') }
    catch { setResult('请手动选择并复制') }
  }}>{result || '复制回答'}</button>
}

function ProposalActions({proposal,blocked,decide}:{proposal:EditProposal;blocked:boolean;decide(action:'confirm'|'reject'):void}) {
  const deadline=Date.parse(proposal.expires_at)
  const [expired,setExpired]=useState(()=>Date.now()>=deadline)
  useEffect(()=>{
    const timer=window.setTimeout(()=>setExpired(true),Math.max(0,deadline-Date.now()))
    return ()=>clearTimeout(timer)
  },[deadline])
  return <>
    <p role="status">{expired?'预览已过期。请先放弃这份预览，再重新提出修改。':
      '尚未保存 · 有效至 '+new Date(deadline).toLocaleTimeString('zh-CN')}</p>
    <p>原小节</p><pre>{proposal.before}</pre>
    <p>建议替换为</p><pre>{proposal.after}</pre>
    <div className="scope-actions">
      {!expired && <button type="button" className="primary" disabled={blocked} onClick={()=>decide('confirm')}>确认保存这一节</button>}
      <button type="button" disabled={blocked} onClick={()=>decide('reject')}>{expired?'放弃过期预览':'不采纳'}</button>
    </div>
  </>
}

function RecentConversations({current,choose}:{current?:string;choose(id:string):void}) {
  const [ids]=useState(recentChats)
  const [titles,setTitles]=useState<Record<string,string>>({})
  useEffect(()=>{
    const controller=new AbortController()
    async function load() {
      for (const id of ids) {
        if (controller.signal.aborted) return
        const history=await getThread(id,controller.signal).catch(()=>null)
        if (controller.signal.aborted) return
        const title=history?.turns.find(turn=>turn.question)?.question || '暂时无法读取标题'
        setTitles(prev=>({...prev,[id]:title}))
      }
    }
    void load()
    return ()=>controller.abort()
  },[ids])
  return <div className="scope-menu recent-threads" aria-label="最近对话">
    <p>此标签页最近 8 个对话 · 退出后清除</p>
    {!ids.length && <p>暂无对话记录。</p>}
    {ids.map((id,i)=><button type="button" key={id} disabled={current===id}
      aria-current={current===id?'true':undefined} onClick={()=>choose(id)} title={titles[id]}>
      <span>{titles[id] || '对话 '+(i+1)}</span>{current===id && <small>当前</small>}</button>)}
  </div>
}

type RecordAnswer = (draft:{title:string;markdown:string})=>void

function Reply({turn,files,open,decide,blocked,generate,receipt,record}:{turn:ChatTurn;files:SourceFile[];open(e:Evidence):void;record?:RecordAnswer;
  decide(action:'confirm'|'reject'):void;blocked:boolean;generate(intent:GenerationIntent):void;receipt?:string}) {
  const [preview,setPreview]=useState<string>()
  const value = turn.result
  const intent=value?.generation
  const jobId=intent?.job_id || receipt || null
  const evidence = value?.evidence || []
  const proposal = value?.proposal
  const location = (e:Evidence) => e.locator?.page ? '第 '+e.locator.page+' 页' : e.locator?.line_start ?
    '第 '+e.locator.line_start+' 行' : '打开原文'
  function labelFor(id:string) {
    const file=files.find(row=>row.file_id===id)
    return file?.relative_path || '固定原文 '+id.slice(0,6)
  }
  const sources=new Set(evidence.map(e=>e.file_id))
  function keepAnswer() {
    // Record an editable personal excerpt. Only server-resolved evidence supplies locators.
    const refs=new Map<string,number>()
    const lines:string[]=[]
    const paragraphs=value?.paragraphs?.map(item=>{
      const marks=item.evidence_ids.map(id=>{
        const e=evidence.find(row=>row.evidence_id===id)
        if(!e)return ''
        if(!refs.has(id)) {
          const number=refs.size+1
          refs.set(id,number)
          const pos=e.locator?.page ? '?page='+e.locator.page : e.locator?.line_start ?
            '?line_start='+e.locator.line_start+'&line_end='+(e.locator.line_end ?? e.locator.line_start) : ''
          lines.push('['+number+'] '+labelFor(e.file_id)+' · '+location(asEvidence(e))+
            ' `noodlekb://sources/'+e.file_id+'/revisions/'+e.revision_id+'/views/'+e.view_id+pos+'`')
        }
        return '['+refs.get(id)+']'
      }).join('')
      return item.text+' '+marks
    }) || []
    record?.({title:(turn.question || '对话摘录').replace(/\s+/g,' ').slice(0,80),
      markdown:['> 资料助手回答摘录',...paragraphs,...lines].join('\n\n')})
  }
  return <article className="discover-result" aria-label="一轮资料对话">
    <header className="discover-turn-head"><div className="discover-question">{turn.question ?? '这轮内容不可见'}</div>
      {turn.source_count !== undefined && <div className="discover-attribution">{turn.source_count} 份固定资料</div>}
    </header>
    <div className="discover-reply">
      <div className="answer-head"><Icon name="spark" size={17}/>资料助手
        {turn.status === 'running' && <span className="live-stage" role="status">{stages[turn.stage] || '正在核对结果'}</span>}
        {value?.timing && <span>{value.timing.total_seconds.toFixed(2)} 秒</span>}
      </div>
      {states[turn.status] && <p role="status">{issues[value?.reason || ''] || states[turn.status]}</p>}
      {intent && <div>
        <p>{intent.label}</p>
        <p role="status">{jobId ? '任务已受理。进度、草稿和保存结果见任务详情。' : '请在底栏确认预览和保存路径。'}</p>
        <button type="button" disabled={blocked} onClick={()=>generate({...intent,job_id:jobId})}>
          {jobId?'查看生成任务':'查看生成设置'}</button>
      </div>}
      {!!value?.matches?.length && <ul className="agent-matches" aria-label="查找结果">
        {value.matches.map((item,i)=><li key={item.note_revision_id || item.view_id+'-'+i}>
          <button type="button" className="evidence-link" onClick={()=>open(item)}>
            {item.title || item.relative_path || '查看命中'}{item.locator?.page ? ' · '+location(item) : ''}
          </button>
          {item.source_stale && <span className="discover-hint">原文已有新版</span>}
          {item.text && <p>{item.text}</p>}
        </li>)}
      </ul>}
      {proposal && <section aria-label="小节修改预览" className="answer-sources">
        <strong>{proposal.title} · {proposal.heading}</strong>
        {proposal.state==='pending' ? <ProposalActions proposal={proposal} blocked={blocked} decide={decide}/> :
          <p role="status">{proposal.state==='saved' ? '已保存第 '+proposal.receipt?.version+' 版' : '已拒绝，未改原稿'}</p>}
        {proposal.receipt && evidence[0] && <button type="button" className="evidence-link" onClick={()=>{
          const ref=evidence[0]
          open({file_id:ref.file_id,revision_id:ref.revision_id,view_id:ref.view_id,title:proposal.title,
            kind:ref.locator?.page ? 'PDF' : 'MARKDOWN',
            note_id:proposal.receipt!.note_id,note_revision_id:proposal.receipt!.revision_id})
        }}>打开已保存笔记</button>}
      </section>}
      {value?.paragraphs?.map((item,i)=><div className="answer-part" key={i}>
        <Suspense fallback={<p>{item.text}</p>}><ChatMarkdown text={item.text}/></Suspense>
        {item.evidence_ids.map(id=>{
        const found = evidence.find(e=>e.evidence_id===id)
        if (!found) return null
        const ref = asEvidence(found)
        return <button type="button" className="inline-cite" key={id} aria-label={'出处 '+(evidence.indexOf(found)+1)+' '+location(ref)} onClick={()=>open(ref)}
          title={found.quote}>{evidence.indexOf(found)+1}</button>
      })}</div>)}
      {!!value?.paragraphs?.length && <>
        <CopyAnswer text={value.paragraphs.map(item=>item.text).join('\n\n')}/>
        {record && <button type="button" className="quiet-button copy-answer" disabled={blocked}
          onClick={keepAnswer}>摘到独立笔记</button>}
      </>}
      {value?.page_only && value.source && <button type="button" className="evidence-link" onClick={()=>open({
          ...value.source!, locator:{page:value.physical_page}})}>打开第 {value.physical_page} 页</button>}
      {evidence.length > 0 && !value?.page_only && <section className="evidence-cards" aria-label="引用出处">
        <h3>引用出处 <span>{sources.size} 份资料</span></h3>
        {evidence.map((item,i)=><div className="citation-group" key={item.evidence_id}>
          <button className="citation" type="button"
          title={labelFor(item.file_id)+' · '+location(asEvidence(item))+'\n'+item.quote} onClick={()=>open(asEvidence(item))}>
          <span className="cite-index">{i+1}</span>
          <strong>{fileName(labelFor(item.file_id))}</strong><span>{location(asEvidence(item))}</span><Icon name="upRight" size={14}/>
          <small>{item.quote}</small>
          </button>
          <button type="button" className="quiet-button preview-toggle" aria-label={'预览引用 '+(i+1)}
            aria-expanded={preview===item.evidence_id} onClick={()=>setPreview(preview===item.evidence_id?undefined:item.evidence_id)}>
            {preview===item.evidence_id?'收起':'预览'}</button>
          {preview===item.evidence_id && <div className="citation-preview">
            <span>{labelFor(item.file_id)} · 修订 {item.revision_id.slice(0,8)}</span>
            <blockquote>{item.quote}</blockquote>
            <button type="button" onClick={()=>open(asEvidence(item))}>打开原文 · {location(asEvidence(item))}</button>
          </div>}
        </div>)}
      </section>}
      {value?.retrieval && <p className="discover-hint retrieval-label">{value.retrieval.mode==='fast' || value.retrieval.mode==='enhanced'
        ? (value.retrieval.mode==='fast' ? 'Fast · 纯向量检索' : 'Enhanced · 双语混合检索与证据筛选')
          + (value.retrieval.complete===false ? ' · 部分资料缺少向量索引' : '')
          + (value.retrieval.status==='partial' ? ' · 证据仅支持部分问题' : '')
        : value.retrieval.mode==='hybrid'
        ? (value.retrieval.complete ? '混合检索：关键词和向量' : '混合检索：部分资料还没有向量索引')
        : value.retrieval.reason==='rewritten_query_local' ? '本次追问使用本地关键词检索'
        : '向量不可用，本次使用本地关键词检索'}</p>}
      {value?.timing && (value.timing.stages.length>0 || value.trace) &&
      <details className="answer-sources run-details">
        <summary>{value.trace?'本轮执行记录':value.timing.stages.map(s=>stepNames[s.stage]||s.stage).join(' → ')}</summary>
        <ul>{value.timing.stages.map((step,i)=><li key={i}>{stepNames[step.stage] || step.stage} <time>{step.seconds.toFixed(2)} 秒</time></li>)}</ul>
        {value.trace && <>
        <p>工具上限 {value.trace.tool_limit} 步 · 模型调用 {value.trace.model_steps} 次 · 实际发送 {value.trace.model_sends} 次</p>
        <ol>{value.trace.tools.map((tool,i)=><li key={i}>{tool.selected_by==='runtime'?'程序定位':'模型选择'} · {labels[tool.action]} · {labels[tool.result] || issues[tool.result] || tool.result}
          （执行前剩 {tool.remaining_before} 步）</li>)}</ol>
        <p>结束原因 · {labels[value.trace.stop] || issues[value.trace.stop] || value.trace.stop}</p>
        <div style={{overflowWrap:'anywhere'}}>本轮 {turn.turn_id}
          {value.task?.from_turn_id && <div>接续自 {value.task.from_turn_id}</div>}
          {value.task?.job_id && <div>生成任务 {value.task.job_id}</div>}
          {proposal?.receipt?.operation_id && <div>保存操作 {proposal.receipt.operation_id}</div>}
        </div>
        </>}
      </details>}
    </div>
  </article>
}

export function AgentChat({organization,readFailed,visible, following, onSaved, files, source, fixed, folder, owner, cloud, open, editTarget, clearEdit, editing, generate, receipts, record}:{
  record?:RecordAnswer
  organization:Organization
  readFailed?:boolean; visible:boolean; following?:boolean; onSaved?:(note:NoteDigest)=>void; files:SourceFile[];cloud:boolean
  generate(intent:GenerationIntent):void;receipts:Record<string,string>
  source?:SourceFile;fixed?:FixedSource;folder:string;owner:boolean;open(item:Evidence):void;
  editTarget?:{note:NoteDigest;source:FixedSource};clearEdit():void;editing:boolean
}) {
  const [turns,setTurns]=useState<ChatTurn[]>([])
  const [panel,setPanel]=useState<'scope'|'recent'>()
  const choosing=panel==='scope'
  const setChoosing=(open:boolean)=>setPanel(open?'scope':undefined)
  const context=useRef<HTMLElement>(null)
  useEffect(()=>{
    if (!visible) { setPanel(undefined); return }
    if (!panel) return
    function outside(event:PointerEvent) {
      if (!context.current?.contains(event.target as Node)) setChoosing(false)
    }
    document.addEventListener('pointerdown',outside)
    return ()=>document.removeEventListener('pointerdown',outside)
  },[panel,visible])
  const [scope,setScope]=useState<Selected[]>([])
  const [browse,setBrowse]=useState<ChatInput['browse_scope']>()
  const [question,setQuestion]=useState('')
  const [instruction,setInstruction]=useState('')
  const [command,setCommand]=useState('')
  const organizing=owner && !!organization.prefix && !editTarget
  const query=editTarget ? instruction : organizing ? command : question
  const setQuery=editTarget ? setInstruction : organizing ? setCommand : setQuestion
  useEffect(()=>{
    setCommand('')
    setPanel(undefined)
  },[organization.plan?.plan_id,organizing])
  useEffect(()=>{setInstruction('')}, [editTarget?.note.revision_id])
  const [tier,setTier]=useState<'fast'|'enhanced'>('fast')
  const queryCloud=cloud && !editTarget
  const [busy,setBusy]=useState(false)
  const [selecting,setSelecting]=useState(false)
  const [error,setError]=useState('')
  const op=useRef<AbortController|null>(null)
  const selectOp=useRef<AbortController|null>(null)
  const retry=useRef<ChatInput|null>(null)
  const tracking=useRef(chatTracking())
  const list=useRef<HTMLDivElement|null>(null)
  const pinned=useRef(true)
  const form=useRef<HTMLFormElement|null>(null)
  useEffect(()=>{
    if (visible && editTarget) form.current?.querySelector('textarea')?.focus()
  },[visible,editTarget])
  const [canReconnect,setCanReconnect]=useState(Boolean(tracking.current.pending || tracking.current.thread))

  function save(thread?:string,pending?:string) {
    tracking.current={thread,pending}; trackChat(tracking.current);setCanReconnect(Boolean(thread||pending))
  }
  function show(turn:ChatTurn) {
    setTurns(items=>items.some(item=>item.turn_id===turn.turn_id)
      ? items.map(item=>item.turn_id===turn.turn_id?turn:item) : [...items.slice(-49),turn])
  }
  async function operate(task:(signal:AbortSignal)=>Promise<void>) {
    if (op.current) return
    const controller=new AbortController(); op.current=controller;setBusy(true);setError('')
    try { await task(controller.signal) }
    catch (failure) {
      if (!controller.signal.aborted) {
        if (failure instanceof ApiError && [401,403].includes(failure.status)) setTurns([])
        setError(errorText(failure))
      }
    } finally { if (op.current===controller) {op.current=null;setBusy(false)} }
  }
  async function restore(signal:AbortSignal) {
    const {pending,thread}=tracking.current
    let current:ChatTurn|undefined
    if (pending) {
      try { current=await getReceipt(pending,signal) }
      catch (failure) {
        if (!(failure instanceof ApiError && failure.status===404)) throw failure
        // Never replay a POST implicitly after refresh; the original may still arrive.
        setError('还没找到上一次发送的回执。可以重新连接；请不要另发同一个问题。')
      }
    }
    signal.throwIfAborted()
    const threadId=current?.thread_id || thread
    if (threadId) {
      const history=await getThread(threadId,signal)
      signal.throwIfAborted();setTurns(history.turns)
      current=current ? history.turns.find(turn=>turn.turn_id===current?.turn_id) || current :
        pending ? undefined : history.turns.find(turn=>turn.status==='running')
    }
    if (current) {
      save(current.thread_id);retry.current=null
      setQuery(value=>value.trim()===current?.question?'':value)
      await watchChat(current,signal,show)
    }
  }
  useEffect(()=>{
    void operate(restore)
    return ()=>{op.current?.abort();op.current=null;selectOp.current?.abort()}
    // Restore by opaque IDs only on entry to this pane.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[])
  useEffect(()=>{if(visible && pinned.current && list.current)list.current.scrollTop=list.current.scrollHeight},[turns,busy,visible])
  useEffect(()=>{selectOp.current?.abort();selectOp.current=null;setSelecting(false)},
    [source?.file_id,source?.observed_revision_id,fixed?.view_id])

  async function addCurrent(source:SourceFile,view?:string) {
    if (!source?.observed_revision_id || selectOp.current) return
    const controller=new AbortController();selectOp.current=controller;setSelecting(true);setError('')
    try {
      const read=await api.source(source.file_id,source.observed_revision_id,
        source.relative_path.toLowerCase().endsWith('.pdf'),controller.signal,view)
      controller.signal.throwIfAborted()
      const {file_id,revision_id,view_id}=read
      setBrowse(undefined);setChoosing(false)
      setScope(items=>[...items.filter(item=>item.ref.file_id!==file_id),{
        ref:{file_id,revision_id,view_id},label:source.relative_path}])
    } catch (failure) { if (!controller.signal.aborted) setError(errorText(failure)) }
    finally {if(selectOp.current===controller){selectOp.current=null;setSelecting(false)}}
  }
  const reading=following && source?.observed_revision_id ? source : undefined
  const auto=Boolean(reading && !editTarget && !scope.length && !browse)
  // Bind only to the view validated by the reader. A second independent
  // read could select a different parse of the same revision.
  const current=reading && fixed && fixed.file_id===reading.file_id &&
    fixed.revision_id===reading.observed_revision_id ? {ref:fixed,label:reading.relative_path} : undefined
  const selected=auto && current ? [current] : scope
  const canContinue=owner && cloud && !editing && !browse && scope.length<=1 && turns.some(turn=>
    turn.result?.proposal?.state==='saved' || turn.result?.generation?.job_id || receipts[turn.turn_id])
  const intent=owner && !editing && !editTarget && organizationIntent(query.trim(),organizing)
  const modelPlan=cloud && intent && !organization.hold && /整理|分类|归档|归位|分拣|收纳/.test(query)
    && !/按(?:照)?规则|仅本地|离线|执行|拒绝|取消|放弃|不|别|禁|[?？]|吗|能否/.test(query)
  const requiresSource=auto ? !current : !scope.length && !browse && !canContinue
  const disabled=busy || selecting || !!organization.busy || (editTarget ? editing || !cloud :
    organizing ? editing || !!organization.unknown || (!!organization.hold && !intent) : !intent && requiresSource) ||
    !query.trim() || (!organizing && !!tracking.current.pending)
  async function send(input:ChatInput) {
    await operate(async signal=>{
      retry.current=input
      save(input.thread_id || undefined,input.client_turn_id)
      const turn=await submitChat(input,signal).catch(failure=>{
        if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
          retry.current=null;save(input.thread_id || undefined)
        }
        throw failure
      })
      signal.throwIfAborted()
      retry.current=null;save(turn.thread_id);show(turn)
      if (input.edit_target) clearEdit()
      setQuery(value=>value.trim()===input.text?'':value)
      const final=await watchChat(turn,signal,show)
      if (final.result?.generation && owner && !editing) generate(final.result.generation)
    })
  }
  function resetComposer() {
    retry.current=null;setError('');setPanel(undefined);clearEdit()
    setScope([]);setBrowse(undefined);setQuestion('');setInstruction('');pinned.current=true
  }
  function newThread() {
    if (busy) return
    if (tracking.current.pending && !window.confirm('上次发送尚未取得回执。新对话将停止查找该回执，仍要继续吗？')) return
    resetComposer();save();setTurns([])
  }
  function switchThread(id:string) {
    if (query.trim() && !window.confirm('切换对话会清空未发送的内容。继续吗？')) return
    setPanel(undefined)
    void operate(async signal=>{
      const history=await getThread(id,signal)
      signal.throwIfAborted()
      resetComposer();save(id);setTurns(history.turns)
      const running=history.turns.find(turn=>turn.status==='running')
      if (running) await watchChat(running,signal,show)
    })
  }

  async function submit() {
    if (disabled) return
    setPanel(undefined)
    const text=query.trim()
    if (intent) {
      const handled=await organization.command(text,folder,cloud)
      if (handled) {
        setQuery(value=>value.trim()===text?'':value)
        return
      }
    }
    if (organizing) {
      if (!organization.close()) return
      if (question || requiresSource || tracking.current.pending) {
        if (!question) setQuestion(text)
        setError(question?'已回到对话，保留了原来的草稿。':'请核对资料范围或上次发送的回执，再继续提问。')
        return
      }
    } else if (intent && requiresSource) {
      setError('请选择资料后提问，或输入“预览整理收件箱”。')
      return
    }
    pinned.current=true
    await send({thread_id:tracking.current.thread ?? null,client_turn_id:crypto.randomUUID(),
      text,selected_sources:editTarget ? [editTarget.source] : selected.map(item=>item.ref),
      browse_scope:editTarget ? undefined : browse,allow_generation_cloud:cloud,
      allow_query_cloud:queryCloud,
      preset:queryCloud ? tier : undefined,
      allow_rerank_cloud:queryCloud && tier==='enhanced',
      edit_target:editTarget ? {note_id:editTarget.note.note_id,revision_id:editTarget.note.revision_id} : undefined})
  }
  return <>
    {organizing ? <OrganizationPanel state={organization} cloud={cloud}/> : <>
    <section ref={context} onKeyDown={e=>{
      if(e.key==='Escape' && panel) {
        e.preventDefault()
        e.stopPropagation()
        context.current?.querySelector<HTMLButtonElement>('.context-bar [aria-expanded=true]')?.focus()
        setPanel(undefined)
      }
    }} className="agent-context" aria-label="本轮资料">
      <div className="context-bar">
        {!editTarget && <button type="button" className="scope-trigger" aria-expanded={choosing}
          disabled={busy || selecting} onClick={()=>setChoosing(!choosing)}>
          <Icon name="folder" size={15}/>{selecting?'核对中':auto?'跟随阅读':scope.length?'固定 '+scope.length+' 份':browse?'自定范围':'选择资料'}<Icon name="down" size={14}/>
        </button>}
        {editTarget && <strong>修改单节</strong>}
        <button type="button" className="quiet-button recent-trigger" aria-expanded={panel==='recent'}
          disabled={busy||selecting||Boolean(tracking.current.pending)}
          onClick={()=>setPanel(panel==='recent'?undefined:'recent')}>最近对话</button>
        <button type="button" className="quiet-button" disabled={busy||selecting} onClick={newThread}><Icon name="plus" size={14}/>新对话</button>
      </div>
      {panel==='recent' && <RecentConversations current={tracking.current.thread} choose={switchThread}/>}
      {editTarget ? <div className="edit-subject"><span>{editTarget.note.title} · 修订 {editTarget.note.revision_id.slice(0,8)}</span>
        <button disabled={busy} onClick={clearEdit}>取消修改</button></div> :
      <ul className="agent-scope-list">
        {auto && reading && <li><Icon name="file" size={15}/>
          <span title={reading.relative_path}>{fileName(reading.relative_path)}</span>
          {current ? <><small title={'原文修订 '+current.ref.revision_id}>原文 {current.ref.revision_id.slice(0,6)}</small>
            <button type="button" className="pin-reading" disabled={busy||selecting} title="切换文章时仍查这份资料"
              onClick={()=>setScope([current])}>固定</button></> : <small>{readFailed?'不可用':'核对中…'}</small>}
        </li>}
        {browse && <li><Icon name="folder" size={15}/><span>{browse.kind==='all'?'全部资料':browse.folder}</span>
          <button aria-label="清除范围" disabled={busy} onClick={()=>setBrowse(undefined)}><Icon name="close" size={14}/></button></li>}
        {scope.map(item=><li key={item.ref.file_id}><Icon name="file" size={15}/>
          <span title={item.label+' · 修订 '+item.ref.revision_id}>{item.label}</span>
          <button aria-label={'移除 '+item.label} disabled={busy}
            onClick={()=>setScope(items=>items.filter(other=>other!==item))}><Icon name="close" size={14}/></button></li>)}
      </ul>}
      {auto && readFailed && <p role="alert" className="error">原文暂不可用，请重新打开或选择其他资料。</p>}
      {reading && !editTarget && !auto && !panel && <button className="attach-current" type="button" disabled={busy||selecting}
        title={reading.relative_path} onClick={()=>{setScope([]);setBrowse(undefined);setError('')}}>
        <Icon name="sync" size={15}/>改为跟随阅读 <span>{fileName(reading.relative_path)}</span></button>}
      {!following && !editTarget && !scope.length && !browse && !panel && source?.observed_revision_id && canOpen(source) &&
        <button className="attach-current" type="button" disabled={selecting||busy} title={source.relative_path}
          onClick={()=>void addCurrent(source,fixed?.view_id)}><Icon name="plus" size={15}/>加入当前资料 <span>{fileName(source.relative_path)}</span></button>}
      {choosing && !editTarget && <div className="scope-menu">
        {reading && !auto && <button type="button" disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse(undefined);setChoosing(false)}}>
          <Icon name="sync"/>跟随阅读 · {fileName(reading.relative_path)}</button>}
        {source?.observed_revision_id && canOpen(source) && <button disabled={selecting||busy||scope.length>=20} onClick={()=>void addCurrent(source,fixed?.view_id)}>
          <Icon name="plus" size={15}/>{auto?'固定当前资料':'加入当前资料'} · {fileName(source.relative_path)}</button>}
        {folder && <button disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse({kind:'folder',folder});setChoosing(false)}}>
          <Icon name="folder"/>当前文件夹 · {folder}</button>}
        <button disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse({kind:'all'});setChoosing(false)}}><Icon name="book"/>选择全库</button>
        {owner && !editing && <button type="button" disabled={busy||selecting||!!organization.busy}
          onClick={()=>void organization.preview(inbox)}><Icon name="folder"/>预览整理收件箱</button>}
        <p>{auto?'选择下方资料将切换为固定范围':'已加载的可读资料'}</p>
        {files.filter(canOpen).map(file=><button key={file.file_id} disabled={busy||selecting||scope.length>=20||
          scope.some(x=>x.ref.file_id===file.file_id && x.ref.revision_id===file.observed_revision_id)}
          onClick={()=>void addCurrent(file)}><Icon name="file" size={15}/>{file.relative_path}</button>)}
      </div>}
    </section>
    <div className="discover-thread-area">
      <div className="discover-thread" role="log" aria-label="资料对话" tabIndex={0} ref={list}
        onScroll={event=>{const el=event.currentTarget;pinned.current=el.scrollHeight-el.scrollTop-el.clientHeight<48}}>
        {!turns.length && <div className="discover-empty">
          <h3>{editTarget?'想修改哪一节？':selected.length || browse?'想了解什么？':'从资料中找答案'}</h3>
          <p>{editTarget?'说明改动要求，确认差异后才会保存。':selected.length || browse?'回答中的引用可以带你回到原文。':'在上方选择资料、文件夹或全库，再输入问题。'}</p>
          {!editTarget && cloud && owner && selected.length===1 && /\.pdf$/i.test(selected[0].label) &&
            <button disabled={busy||!!query.trim()} onClick={()=>{setQuery('帮我生成笔记');form.current?.querySelector('textarea')?.focus()}}>帮我生成笔记</button>}
        </div>}
        {turns.map(turn=><Reply files={files} key={turn.turn_id} turn={turn} open={open} record={record} blocked={busy || editing || !owner}
          generate={generate} receipt={receipts[turn.turn_id]}
          decide={decision=>void operate(async signal=>{
            const proposal=turn.result?.proposal
            if (!proposal) return
            const updated=await decideEdit(turn.turn_id,proposal.digest,decision,signal)
            signal.throwIfAborted()
            show(updated)
            const receipt=updated.result?.proposal?.receipt
            if (receipt) onSaved?.({note_id:receipt.note_id,revision_id:receipt.revision_id,title:proposal.title})
          })}/>)}
      </div>
    </div>
    </>}
    <form className="discover-form" ref={form} onSubmit={event=>{event.preventDefault();void submit()}}>
      {!organizing && !editTarget && canContinue && <p className="discover-hint">正式保存后可说“第二节改短”，确认后才会写入。</p>}
      {!organizing && error && <p className="error" role="alert">{error}</p>}
      {!organizing && organization.busy && <p role="status">{organization.busy}</p>}
      {modelPlan && !continueIntent(query) && <p className="discover-hint">模型可查看目录名、标题和必要片段。整理时可建目录并移动原件，保留原名。只想查看建议可说“预览整理收件箱”。</p>}
      <div className="discover-composer">
        <textarea aria-label="对话问题" rows={2} maxLength={512} value={query} onChange={event=>setQuery(event.target.value)}
          placeholder={organizing?'例如，执行刚才可直接归位的…':editTarget?'例如，按原文第 2 页把“共享范围”一节改短…':!cloud?'查找资料或笔记…':'输入问题，或提出修改要求…'} onKeyDown={event=>{
            if (event.key==='Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode!==229) {
              event.preventDefault();if(!disabled)form.current?.requestSubmit()
            }
          }}/>
        <div className="discover-submit">
          {cloud && !editTarget && !organizing && !intent && <label className="discover-consent">
            <select aria-label="取证方式" value={tier} disabled={busy} onChange={e=>setTier(e.target.value as typeof tier)}>
              <option value="fast">Fast · 向量</option>
              <option value="enhanced">Enhanced · 双语混合</option>
            </select></label>}
          {organizing || intent ? <span className="discover-hint">整理原件 · {!cloud?'仅本地规则': modelPlan?'按内容规划':
            organization.plan?.autonomous?'Agent 计划': '核对目录'}</span> :
            !cloud && <span className="discover-hint">仅本地查找与阅读，未启用云模型</span>}
          <button type="submit" className="primary" disabled={disabled} aria-label="发送" title="发送 (Enter)">发送</button>
        </div>
      </div>
      <div className="scope-actions" hidden={organizing}>
        {busy ? <button type="button" onClick={()=>op.current?.abort()}>停止等待</button> :
          canReconnect && (error || tracking.current.pending || turns.some(t=>t.status==='running')) && <button type="button" onClick={()=>void operate(restore)}>重新连接</button>}
        {!busy && error && retry.current && (!retry.current.allow_generation_cloud || cloud) && <button type="button" onClick={()=>{
          if(retry.current)void send(retry.current)
        }}>按原请求找回或重试</button>}
      </div>
    </form>
  </>
}
