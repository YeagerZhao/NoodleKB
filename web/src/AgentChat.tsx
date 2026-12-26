import { lazy, Suspense, useEffect, useEffectEvent, useRef, useState } from 'react'
import { api, ApiError } from './api'
import type { Generation, NoteDigest, SourceFile } from './api'
import { asEvidence, classifyForTurn, pinnedChatSources, rememberChatSources, prepareGenerationSource, chatTracking, recentChats, decideEdit, resumeAgent, status as getAgentTurn, getReceipt, getThread, submitChat, trackChat, watchChat } from './workbenchChatTransport'
import type { ChatInput, ChatPreset, ChatTurn, EditDecision, EditProposal, ToolStep } from './workbenchChatTransport'
import { IndexAction, prepareFile } from './PrepareSource'
import { GenerationCard, generationStages } from './GenerateBar'
import type { FixedSource } from './readerModel'
import { noteLabel, sameSource } from './readerModel'
import type { Evidence } from './discoveryTransport'
import { canOpen, fileName, isPdf } from './LibraryHome'
import type { Organization, PlanItem } from './organization'
import { inbox } from './organization'
import { autoOrigin, chatRetrieval, citationText, continuationInput, conversationScope, decisionResult, entryLink, expectedPlanId,
  goalStates, lastPlanTurn, resumeReadiness, retrievalLabel, statusNoteLink, traceEnding, upsertChatTurn } from './chatRuntime'
import type { ReactNode } from 'react'
import { OrganizationPanel } from './OrganizationPanel'
import { Icon, Status } from './ui'
import { createPortal } from 'react-dom'
import { ProjectPlanPreview, ProjectReport } from './ProjectRuns'
import { ProjectThreads, type SpacePanel } from './ProjectSpace'
import type { Project } from './projectService'

const ChatMarkdown=lazy(()=>import('./ChatMarkdown'))

const stages: Record<string,string> = {accepted:'已提交',resolving:'正在理解问题',searching:'正在检索资料',
  reading:'正在回读固定原页',answering:'正在根据证据回答',planning_edit:'正在选择修改步骤',
  reading_section:'正在读取目标小节',preparing_edit:'正在生成改动预览',organizing:'正在核对并整理原件',
  checking_plan:'正在查询整理记录',selecting_sources:'正在确认本次资料'}
const stepNames:Record<string,string>={accepted:'接收请求',resolving:'理解问题',searching:'检索资料',reading:'回读原文',
  answering:'生成回答',planning_edit:'选择工具',reading_section:'读取小节',preparing_edit:'准备预览',
  organizing:'整理原件',checking_plan:'查询计划',selecting_sources:'确认资料'}
const states: Record<string,string> = {insufficient:'选定资料没有足够证据',
  needs_clarification:'请明确资料、问题或页码',unsupported:'暂不支持这个操作',
  no_matches:'没有找到匹配的资料或笔记。',
  forbidden:'这轮所用的资料已不可访问',interrupted:'本轮执行已中断，可发起新一轮',failed:'本轮未能完成'}
const issues: Record<string,string> = {CHAT_EDIT_CLARIFY:'还不能确定要改的单节或缺少有效证据，请说得更具体。',
  select_sources:'请先选择资料、文件夹或全库，再输入问题。',
  select_page_source:'想看哪份 PDF？请告诉我课件名称和页码。',
  invalid_page:'这份 PDF 没有这一页，请核对页码。',
  CHAT_PLAN_MISSING:'本对话没有可接续的整理计划。请先预览整理收件箱。',
  CHAT_PLAN_POSITION:'请按本次整理计划的编号指定原件。',
  CHAT_PLAN_SCOPE:'请核对当前资料范围和上一次整理的目录。',
  CHAT_PLAN_NO_MATCH:'这批资料中没有符合要求的原件。',
  CHAT_PLAN_UNAVAILABLE:'无法回读本次整理计划，请先核对计划和资料状态。',
  CHAT_PLAN_CHANGED:'本对话的整理计划已变化。请刷新并核对当前计划，再决定是否继续。',
  CHAT_SELECTION_COUNT:'所选资料数量与指令不一致，请核对后再发送。',
  CHAT_PLAN_UNCERTAIN:'请明确要先预览整理建议，还是执行归位。',
  CHAT_FOLDER_AMBIGUOUS:'阅读中的原件和文件列表分属不同目录。请回到列表打开目标目录，或选中要整理的资料后再试。',
  CHAT_OVERVIEW_LIMIT:'一次最多概述 5 份。请核对已有整理结果，再选择最多 5 份资料进行概述。',
  CHAT_RUNTIME_LIMIT:'本轮已达到动作上限，请按执行记录确认结果后再继续。',
  CHAT_CONTINUE_PERMISSION:'仅本人启用模型后可接着修改笔记。',
  CHAT_TASK_CONFLICT:'任务条件不明确，请说明要生成、修改还是只查进度。',
  CHAT_EDIT_FORMULA:'未能保留公式，请手动检查该节。原稿未改动。',
  CHAT_EDIT_LENGTH:'改写未满足篇幅或句数要求。原稿未改动，请重新提出修改要求。',
  CHAT_CONTINUE_SCOPE:'请清除目录、全库或多选范围，再指定一份原文。',
  CHAT_CONTINUE_UNSAVED:'笔记暂未保存，可在生成消息或「生成记录」里查看进度。',
  CHAT_CONTINUE_PENDING:'请先确认或拒绝上一次修改预览。',
  CHAT_CONTINUE_MISSING:'暂时没找到对应的笔记。可以从项目笔记打开后继续。',
  CHAT_CONTINUE_AMBIGUOUS:'这份资料有多篇笔记。请打开想看的那一篇，再接着问。',
  NOTE_EXTERNAL_CHANGE:'磁盘上的笔记已变化，请重新核对内容。',
  select_generation_pdf:'请选择一份 PDF 后再试。',
  generation_owner_only:'只有资料库所有者可以发起笔记生成。',
  CHAT_EDIT_SECTION:'请指定要修改的正文标题或序号。',
  CHAT_EDIT_STRUCTURE:'这一节包含无法安全改写的内容，请选中有普通正文的小节。图片和公式会保留原样。',
  CHAT_EDIT_TOO_LONG:'这一节较长，请直接说出其中一个小标题再修改。',
  CHAT_EDIT_NO_CHANGE:'没有需要保存的改动。', CHAT_EDIT_BUDGET:'本轮已达到工具调用上限，没有修改笔记。',
  CHAT_EDIT_REPEAT:'工具动作重复，本轮已停止，没有修改笔记。',
  CHAT_EDIT_SOURCE:'请选择这份笔记对应的同版原文。',
  CHAT_EDIT_PATCH:'小节或引用未通过校验，原稿未改动。请指定一个更小的段落再试。',
  NOTE_VERSION_CONFLICT:'笔记版本已变，请重新打开后再生成预览。',scope_empty:'这个范围没有可检索的资料。',
  WORKBENCH_SCOPE_CHANGED:'范围或索引已变化，请重新选择后重试。',
  WORKBENCH_INDEX_NOT_READY:'选定的资料还没完成索引。',CHAT_MODEL_UNAVAILABLE:'问答模型未启用或未获得外发许可。',
  VECTOR_INDEX_NOT_READY:'选定资料还没有可用的向量索引。请先建索引或取消云检索。',
  EMBEDDING_NOT_AUTHORIZED:'服务未允许查询向量外发。', EMBEDDING_NOT_CONFIGURED:'未配置向量服务。',
  ENHANCED_NOT_AUTHORIZED:'请先在服务端配置并允许问题规划和正文重排。',
  EVIDENCE_NOT_AUTHORIZED:'服务端尚未允许发送正文判断证据。',
  PLAN_NOT_CONFIGURED:'未配置问题规划服务。',RERANK_NOT_CONFIGURED:'未配置正文重排服务。',
  EVIDENCE_NOT_CONFIGURED:'未配置证据判断服务。',
  CHAT_MODEL_FAILED:'模型服务未完成请求，请稍后重试。',CHAT_MODEL_CONTRACT:'助手没能给出可执行的下一步。请先核对本轮操作记录，再说明要处理的资料或小节。',
  CHAT_MODEL_TIMEOUT:'问答模型响应超时。',CHAT_MODEL_RATE_LIMITED:'问答模型暂时限流，请稍后重试。',
  CHAT_MODEL_INPUT_BUDGET:'本轮超出输入预算，请缩小范围。'}
type Selected = { ref: FixedSource; label: string }
const labels: Record<string,string> = {partial:'部分完成',read_note_section:'读笔记小节',read_source_page:'读原页',
  agent_step:'主助手决策',finish:'结束本轮',files:'列文件清单',notes:'查关联笔记',lookup:'查关键词',
  filter:'筛选文件',overview:'概述资料开头',note:'阅读笔记',note_answer:'根据笔记回答',page:'打开原页',
  find_items:'查找资料和笔记',read_content:'读取正文',get_task_status:'查询任务状态',
  prepare_index:'准备原文索引',index_ready:'可建索引',preparation_ready:'等待准备原文',prepare_generation:'准备笔记生成',plan_organization:'规划整理',task_status:'已查回任务状态',
  waiting:'等待正式保存',running:'正在执行',blocked:'暂时无法接续',cancelled:'已取消',saved:'已保存',
  cancel_continuation:'取消后续修改',receipt_pending:'保存回执待同步',prepared:'等待设置',queued:'排队中',
  candidate:'候选稿就绪',draft:'已生成草稿',save_failed:'保存失败',pending:'待确认',expired:'已过期',rejected:'已拒绝',
  organize_files:'规划整理',get_organization_plan:'查询整理计划',execute_organization:'执行归位',
  prepare_project:'准备项目资料',change_project_files:'管理项目文件',
  select_sources:'选择资料',read_sources:'读取开头摘录',search_knowledge:'检索资料',generate_note:'提出笔记生成请求',
  fast:'检索资料 · Fast',enhanced:'检索资料 · Enhanced',gap:'补读原文',
  summarize:'概述资料',search:'检索',unsupported:'暂不支持',plan_route:'判断计划追问',edit_step:'选择编辑动作',
  answer:'组织回答',validate:'核实引用',route:'判断意图',edit_note:'编辑笔记',organization:'已处理整理请求',empty:'未找到',
  preview:'已预览',execute:'已执行',assign:'已指定目标',reject:'已取消',status:'已查回',
  answered:'已回答',found:'已找到',generation_ready:'待确认设置',ok:'完成',completed:'完成',matched:'已命中',
  search_sources:'查原文',propose_note_edit:'提议修改',clarify:'追问',unknown:'未知动作',
  read:'已读取',edit_preview:'已生成预览',no_evidence:'无证据'}
const errorText = (error:unknown) => error instanceof ApiError ? issues[error.code || ''] || error.message : '连接中断。恢复只找回本轮，不会自动重新发送。'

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

// Keep the changed passage in view. Unchanged media stays in the original note.
function ChangedSection({before,after}:{before:string;after:string}){
  const a=before.split(/\r?\n/), b=after.split(/\r?\n/)
  let start=0,end=0
  while(start<Math.min(a.length,b.length)&&a[start]===b[start])start++
  while(end<Math.min(a.length,b.length)-start&&a[a.length-end-1]===b[b.length-end-1])end++
  function excerpt(lines:string[]){
    const text=lines.slice(start,lines.length-end).join('\n')
      .replace(/!?\[([^\]\n]*)\]\(\.noodle-assets\/[^)]+\)/g,'〔$1 · 保留〕').trim()
    return !text?<p>（此处删除）</p>:<Suspense fallback={<p>{text}</p>}><ChatMarkdown text={text}/></Suspense>
  }
  return <div className="section-changes">
    <details><summary>查看修改前的段落</summary>{excerpt(a)}</details>
    <p>修改后</p>{excerpt(b)}
    <details><summary>核对完整 Markdown</summary>
      <p>原小节</p><pre>{before}</pre><p>建议替换为</p><pre>{after}</pre>
    </details>
  </div>
}

function ProposalActions({proposal,blocked,decide}:{proposal:EditProposal;blocked:boolean;decide(action:EditDecision):void}) {
  const deadline=Date.parse(proposal.expires_at)
  const [expired,setExpired]=useState(()=>Date.now()>=deadline)
  useEffect(()=>{
    const timer=window.setTimeout(()=>setExpired(true),Math.max(0,deadline-Date.now()))
    return ()=>clearTimeout(timer)
  },[deadline])
  return <>
    <p role="status">{expired?'预览已过期。若已点过保存，可查回回执，不会再次写入。':
      '待确认 · 有效至 '+new Date(deadline).toLocaleTimeString('zh-CN')}</p>
    <ChangedSection before={proposal.before} after={proposal.after}/>
    <div className="scope-actions">
      {expired ? <button type="button" disabled={blocked} onClick={()=>decide('recover')}>查回保存回执</button> :
        <button type="button" className="primary" disabled={blocked} onClick={()=>decide('confirm')}>确认保存这一节</button>}
      <button type="button" disabled={blocked} onClick={()=>decide('reject')}>{expired?'放弃过期预览':'不采纳'}</button>
    </div>
  </>
}

function RecentConversations({current,choose,rail,disabled}:{current?:string;choose(id:string):void;rail?:boolean;disabled?:boolean}) {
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
  return <div className={rail?'project-threads':'scope-menu recent-threads'} aria-label="最近对话">
    {!rail&&<p>此标签页最近 8 个对话 · 退出后清除</p>}
    {!ids.length && <p>暂无对话记录。</p>}
    {ids.map((id,i)=><button type="button" key={id} disabled={disabled||current===id}
      aria-current={current===id?'true':undefined} onClick={()=>choose(id)} title={titles[id]}>
      <span>{titles[id] || '对话 '+(i+1)}</span>{current===id && <small>当前</small>}</button>)}
  </div>
}

type RecordAnswer = (draft:{title:string;markdown:string})=>void

function ToolSteps({steps}:{steps:ToolStep[]}) {
  return <ol>{steps.map((tool,i)=><li key={i}>{tool.selected_by==='model' ? (tool.choices===1?'模型核对':'模型选择')
    : '程序执行'} · {labels[tool.mode || tool.action] || labels[tool.action] || '工具操作'}
    {tool.mode==='gap' && tool.question_id!=null && '（子问 '+tool.question_id+'）'}
    {tool.page!=null && ' 第 '+tool.page+' 页'}
    {tool.choices!=null && '（'+tool.choices+' 个业务选项）'}
    {' · '}{decisionResult(tool,labels[tool.result] || issues[tool.result] || states[tool.result] || tool.result)}
    {tool.observation?.count!=null && ' · '+tool.observation.count+(tool.observation.has_more?' 份以上':' 份')}
    {tool.observation?.moved!=null && '，已归位 '+tool.observation.moved+' 份'}
    {tool.seconds!=null && <time> · {tool.seconds.toFixed(2)} 秒</time>}
    {tool.remaining_before!=null && '（执行前剩 '+tool.remaining_before+' 步）'}</li>)}</ol>
}

type ChooseFile=(source:SourceFile,view?:string)=>void

function ReadResult({value,open,labelFor,choose}:{choose?:ChooseFile;value:NonNullable<ChatTurn['result']>;open(item:Evidence):void;labelFor(id:string):string}) {
  const {task_status:status,items,note_content:note}=value
  if (status) {
    const link=statusNoteLink(status)
    return <section className="answer-sources task-result" aria-label="任务状态">
      <strong>{{generation:'笔记生成',edit:'小节修改',continuation:'后续修改'}[status.kind]} · 查询时状态</strong>
      {status.source && <div>{fileName(labelFor(status.source.file_id))}</div>}
      <p>{status.message}</p>
      {status.stage && generationStages[status.stage] && <div>阶段 · {generationStages[status.stage]}</div>}
      {link && <button type="button" className="evidence-link" onClick={()=>open({...link,openCurrent:true})}>打开笔记</button>}
    </section>
  }
  if (items) return <section aria-label="目录内容">
    <p>{items.prefix || '关联笔记'} · {items.total==null ? '列出 '+items.entries.length+' 项' : '共 '+items.total+' 项'}
      {items.has_more && '，仅显示部分结果'}</p>
    <ol className="agent-matches">{items.entries.map((entry,i)=>{
      const link=entryLink(entry)
      const label=entry.title || entry.relative_path
      const eligible=choose && entry.file_id && entry.revision_id && !entry.note_id && entry.kind==='PDF'
      return <li key={i}>{link ?
        <button type="button" className="evidence-link" title={entry.relative_path} onClick={()=>open({...link,openCurrent:true})}>{label}</button> :
        <span>{label}</span>}
        {eligible && <button className="quiet-button" type="button"
          title={entry.relative_path}
          onClick={()=>choose({file_id:entry.file_id,observed_revision_id:entry.revision_id!,
            relative_path:entry.relative_path,status:link?'READY':'PENDING'},entry.view_id || undefined)}>
          {link?'加入对话':'准备并加入对话'}</button>}</li>
    })}</ol>
    {choose&&items.entries.some(e=>!e.view_id&&e.kind==='PDF'&&e.revision_id) &&
      <p className="discover-hint">准备时会通过已授权的服务解析所选 PDF 并建立向量索引。</p>}
  </section>
  if (note) return <section className="answer-sources" aria-label="笔记正文">
    <strong>{noteLabel(note.title || '笔记')}</strong>
    <Suspense fallback={<p>{note.text}</p>}><ChatMarkdown text={note.text || ''}/></Suspense>
    {note.truncated && <p className="discover-hint">只展示了部分正文。</p>}
    {note.file_id && note.revision_id && note.view_id && note.note_id && note.note_revision_id &&
      <button type="button" className="evidence-link" onClick={()=>open({...note,openCurrent:true})}>打开笔记</button>}
  </section>
  return null
}

function AnswerScope({limits=[]}:{limits?:string[]}) {
  const notes = [
    limits.includes('index_incomplete') && '有资料尚未建好索引，检索范围不完整。',
    limits.includes('paragraph_filtered') && '已略去无法核对出处的段落。',
    limits.includes('evidence_budget') && '本次只读到了部分原文。',
    limits.includes('opening_only') && '部分资料只查阅了开头。'
  ].filter(Boolean)
  return notes.length ? <p className="coverage-note">{notes.join('')}</p> : null
}

function Reply({turn,files,open,decide,blocked,record,children,choose,planShown}:{planShown:boolean;choose?:ChooseFile;turn:ChatTurn;files:SourceFile[];open(e:Evidence):void;record?:RecordAnswer;children?:ReactNode;
  decide(action:EditDecision):void;blocked:boolean}) {
  const value = turn.result
  const evidence = value?.evidence || []
  const proposal = value?.proposal
  const location = (e:Evidence) => e.note_id ? (e.heading ? '笔记 · '+e.heading :
    e.locator?.note_line ? '笔记第 '+e.locator.note_line+' 行' : '打开笔记') :
    e.locator?.page ? '第 '+e.locator.page+' 页' : e.locator?.line_start ?
    '第 '+e.locator.line_start+' 行' : '打开原文'
  function labelFor(id:string) {
    const file=files.find(row=>row.file_id===id)
    return file?.relative_path || '固定原文 '+id.slice(0,6)
  }
  const referenceTitle=(e:Evidence)=>e.note_id ? noteLabel(e.title || '笔记') : labelFor(e.file_id)
  const sources=new Set(evidence.map(e=>e.note_id || e.file_id))
  const groupKey=(e:typeof evidence[number])=>[e.file_id,e.revision_id,e.view_id,e.note_id,e.note_revision_id,
    e.locator?.note_line ?? e.locator?.page ?? e.locator?.line_start ?? e.evidence_id,e.locator?.line_end].join(':')
  const groups=new Map<string,typeof evidence>()
  for(const e of evidence){
    const key=groupKey(e)
    if(!groups.has(key))groups.set(key,[])
    const entries=groups.get(key)!
    if(!entries.some(existing=>existing.quote===e.quote))entries.push(e)
  }
  const references=new Map(evidence.map(e=>[e.evidence_id,e]))
  const numbers=new Map(Array.from(groups.keys(),(key,index)=>[key,index+1]))
  const cited=new Set<string>()
  function citations(ids:string[]){
    return ids.map(id=>{
      const found=references.get(id)
      if(!found)return null
      const key=groupKey(found)
      if(cited.has(key))return null
      cited.add(key)
      const ref=asEvidence(found)
      const label=referenceTitle(ref)+' · '+location(ref)
      return <button type="button" className="inline-cite" key={id} aria-label={'出处 '+label}
        onClick={event=>{
          const link=event.currentTarget
          open(ref)
          // Full-page chat reflows into a narrower column beside the source.
          requestAnimationFrame(()=>link.scrollIntoView({block:'nearest'}))
        }} title={label}>
        {numbers.get(key)}
      </button>
    })
  }
  const readResult = value && <ReadResult value={value} choose={choose} open={open} labelFor={labelFor}/>
  const notesLast = value?.trace?.decisions?.[0]?.then === 'notes'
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
          const ref=e.note_id && e.note_revision_id
            ? '#note='+[e.file_id,e.revision_id,e.view_id,e.note_id,e.note_revision_id].join('/')
            : 'noodlekb://sources/'+e.file_id+'/revisions/'+e.revision_id+'/views/'+e.view_id+pos
          lines.push('['+number+'] '+referenceTitle(e)+' · '+location(e)+' `'+ref+'`')
        }
        return '['+refs.get(id)+']'
      }).join('')
      return item.text+' '+marks
    }) || []
    record?.({title:(turn.question || '对话摘录').replace(/\s+/g,' ').slice(0,80),
      markdown:['> 资料助手回答摘录',...paragraphs,...lines].join('\n\n')})
  }
  return <article className="discover-result" aria-label="一轮资料对话">
    <header className="discover-turn-head">
      {turn.question==='继续' && value?.task?.from_turn_id && value.task.job_id
        ? <div className="discover-attribution">接续任务 · 保存后准备修改预览</div>
        : <div className="discover-question">{turn.question ?? '这轮内容不可见'}</div>}

    </header>
    <div className="discover-reply" role="group" aria-label="助手回复">
      {turn.status === 'running' && <div className="live-stage" role="status">{stages[turn.stage] || '正在核对结果'}</div>}
      {value?.organization?.message && !planShown && <p>{value.organization.message}</p>}
      {!notesLast && readResult}
      {states[turn.status] &&
        <p role="status">{value?.reason==='no_evidence' && value.retrieval?.mode==='fast'
          ? 'Fast 没有找到足够相关的片段。可切换到 Enhanced 双语混合检索后再问一次。'
          : turn.status==='insufficient' && ['model_found_no_support','no_evidence'].includes(value?.reason || '')
            ? '这次没在资料里找到相关依据。'
          : value?.reason==='CHAT_MODEL_CONTRACT' && value.trace?.tools.length===0 ? '助手没能确认操作参数，本轮还没有调用工具。可取回问题后补充说明。'
          : turn.resumable ? '本轮已中断。可从上个保存点继续，已完成的操作会先核对回执。'
          : issues[value?.reason || ''] || states[turn.status]}</p>}
      {value?.retrieval?.mode==='overview' && <p className="discover-hint retrieval-label">{retrievalLabel(value.retrieval)}</p>}
      {children}
      {!!value?.matches?.length && <ul className="agent-matches" aria-label="查找结果">
        {value.matches.map((item,i)=><li key={item.note_revision_id || item.view_id+'-'+i}>
          <button type="button" className="evidence-link" onClick={()=>open(item)}>
            {item.title || item.relative_path || '查看命中'}{item.locator?.page ? ' · '+location(item) : ''}
          </button>
          {item.source_stale && <span className="discover-hint">原文已有新版</span>}
          {item.text && <Suspense fallback={<p>{item.text}</p>}><ChatMarkdown text={item.text}/></Suspense>}
        </li>)}
      </ul>}
      {proposal && <section aria-label="小节修改预览" className="answer-sources">
        <strong title={proposal.title}>{proposal.heading}</strong>
        {proposal.state==='pending' ? <ProposalActions proposal={proposal} blocked={blocked} decide={decide}/> :
          <p role="status">{proposal.state==='saved' ? '已保存' : '未采纳，原稿未变'}</p>}
        {proposal.receipt && evidence[0] && <button type="button" className="evidence-link" onClick={()=>{
          const ref=evidence[0]
          open({file_id:ref.file_id,revision_id:ref.revision_id,view_id:ref.view_id,title:proposal.title,
            kind:ref.locator?.page ? 'PDF' : 'MARKDOWN',
            note_id:proposal.receipt!.note_id,note_revision_id:proposal.receipt!.revision_id,openCurrent:true})
        }}>打开笔记</button>}
      </section>}
      {value?.paragraphs?.map((item,i)=><div className="answer-part" key={i}>
        <Suspense fallback={<p>{item.text}</p>}><ChatMarkdown text={item.text}/></Suspense>
        {citations(item.evidence_ids)}</div>)}
      {turn.status==='partial' && !!value?.paragraphs?.length && value.retrieval?.mode!=='overview' &&
        <AnswerScope limits={value.limitations}/>}
      {notesLast && readResult}
      {!!value?.paragraphs?.length && <>
        <CopyAnswer text={value.paragraphs.map(item=>item.text).join('\n\n')}/>
        {record && <button type="button" className="quiet-button copy-answer" disabled={blocked}
          onClick={keepAnswer}>摘到独立笔记</button>}
      </>}
      {value?.page_only && value.source && <button type="button" className="evidence-link" onClick={()=>open({
          ...value.source!, locator:{page:value.physical_page}})}>打开第 {value.physical_page} 页</button>}
      {evidence.length>0 && !value?.page_only && <details className="evidence-list">
        <summary>引用出处 · {sources.size} 份资料 · {groups.size} 处</summary>
        <section className="evidence-cards" aria-label="引用出处">
          {Array.from(groups,([key,items])=>{
            const first=asEvidence(items[0])
            return <div className="citation-group" key={key}>
              <button className="citation" type="button" title={referenceTitle(first)+' · '+location(first)} onClick={()=>open(first)}>
                <Icon name={first.note_id?'note':'file'} size={14}/><strong>{numbers.get(key)} · {fileName(referenceTitle(first))}</strong>
                <span>{location(first)}</span><Icon name="upRight" size={14}/>
              </button>
              <details className="citation-preview">
                <summary>展开 {items.length} 段{first.note_id?'笔记':'原文'}</summary>
                {items.map((item,i)=><blockquote key={item.evidence_id}>
                  {item.quote.includes('\uFFFD') && <p className="discover-hint">这段转录有乱码，请打开原页核对。</p>}
                  <Suspense fallback={citationText(item.quote)}><ChatMarkdown text={citationText(item.quote)}/></Suspense>
                </blockquote>)}
              </details>
            </div>
          })}
        </section>
      </details>}
      {(value?.trace || !!value?.timing?.stages.length) &&
      <details className="answer-sources run-details">
        <summary>{value.trace?'本轮执行记录':value.timing?.stages.map(s=>stepNames[s.stage]||s.stage).join(' → ')}</summary>
        {value.timing && <p>本轮用时 {value.timing.total_seconds.toFixed(2)} 秒</p>}
        {value.retrieval && value.retrieval.mode!=='overview' &&
          <p>{retrievalLabel(value.retrieval,evidence.length>0, value.supplement_cited)}</p>}
        {value.timing && <ul>{value.timing.stages.map((step,i)=><li key={i}>{stepNames[step.stage] || step.stage} <time>{step.seconds.toFixed(2)} 秒</time></li>)}</ul>}
        {value.trace && <>
        {!!value.trace.goals?.length && <p>{proposal?'生成预览时的进度':'本轮结束时的进度'} · {value.trace.goals.map((goal,i)=>
          (labels[goal.action] || '目标 '+(i+1))+'（'+goalStates[goal.status]+'）').join('、')}</p>}
        {value.trace.outer_limit!=null && <p>主流程已执行 {value.trace.outer_steps}/{value.trace.outer_limit} 步
          {value.trace.edit_limit && ' · 单节编辑最多 '+value.trace.edit_limit+' 个动作'}</p>}
        <p>{value.trace.scope==='chat'?'对话层':''}模型调用 {value.trace.model_steps} 次 · 实际发送 {value.trace.model_sends} 次
          {value.trace.scope==='chat' && '（不含检索与整理）'}</p>
        {value.timing?.model_calls?.map((call,i)=><p key={i}>{labels[call.task] || call.task} · {call.seconds.toFixed(2)} 秒 · 用量 {call.usage==='unknown'?'未知':
          Object.entries(call.usage).map(([key,n])=>key+' '+n).join(' · ') || '未知'}</p>)}
        {value.trace.organization && <p>整理模型调用 {value.trace.organization.model_steps} 次 · 发送 {value.trace.organization.model_sends} 次
          · {value.trace.organization.seconds.toFixed(2)} 秒 · 用量 {value.trace.organization.usage==='unknown'?'未知':
            Object.entries(value.trace.organization.usage).map(([key,n])=>key+' '+n).join(' · ') || '未知'}</p>}
        {value.trace.decisions?.length ? <>
          <ToolSteps steps={value.trace.decisions}/>
          {value.trace.tools.some((step,i)=>step.action!==value.trace?.decisions?.[i]?.action) &&
            <details><summary>内部步骤</summary><ToolSteps steps={value.trace.tools}/></details>}
        </> : <ToolSteps steps={value.trace.tools}/>}
        <p>{proposal?'预览阶段结束原因':'结束原因'} · {traceEnding(value.trace,
          labels[value.trace.stop] || issues[value.trace.stop] || states[value.trace.stop] || value.trace.stop)}</p>
        <details><summary>回执编号</summary>
          <div style={{overflowWrap:'anywhere'}}>本轮 {turn.turn_id}
            {value.organization?.plan_id && <div>整理计划 {value.organization.plan_id}</div>}
            {value.task?.from_turn_id && <div>接续自 {value.task.from_turn_id}</div>}
            {value.task?.job_id && <div>生成任务 {value.task.job_id}</div>}
            {value.task_status?.origin_turn_id && <div>原轮次 {value.task_status.origin_turn_id}</div>}
            {value.task_status?.job_id && <div>查询任务 {value.task_status.job_id}</div>}
            {proposal?.receipt?.operation_id && <div>保存操作 {proposal.receipt.operation_id}</div>}
          </div>
        </details>
        </>}
      </details>}
    </div>
  </article>
}

export function AgentChat({organization,readFailed,visible, following, onSaved, files, source, fixed, folder, owner, cloud, open, readingNote, editTarget, clearEdit, editing, onReceipt, onNotesChanged, receipts, observedJob, record,project,historySlot,home,refresh,show:showPanel,returnToChat,batchPanel,collapseRail,compare}:{
  returnToChat?:()=>void;batchPanel?:string
  compare(item:Evidence):void
  project?:Project;historySlot:HTMLElement|null;home:boolean;refresh():void;show(p:SpacePanel):void;collapseRail():void
  record?:RecordAnswer
  organization:Organization
  readFailed?:boolean; visible:boolean; following?:boolean; onSaved?:(note:NoteDigest)=>void; files:SourceFile[];cloud:boolean
  onReceipt(turn?:string,job?:Generation):void;onNotesChanged():void;receipts:Record<string,string>;observedJob?:Generation
  source?:SourceFile;fixed?:FixedSource;folder:string;owner:boolean;open(item:Evidence):void;
  readingNote?:{note:NoteDigest;source:FixedSource;section?:{line?:number}}
  editTarget?:{note:NoteDigest;source:FixedSource;section?:{line?:number;title:string}};clearEdit():void;editing:boolean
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
  const [picks,setScope]=useState<Selected[]>([])
  const scope=picks.map(item=>{
    const path=files.find(file=>file.file_id===item.ref.file_id && file.observed_revision_id===item.ref.revision_id)?.relative_path
    return path ? {...item,label:path} : item
  })
  const [browse,setBrowse]=useState<ChatInput['browse_scope']>()
  const [question,setQuestion]=useState('')
  const [instruction,setInstruction]=useState('')
  const query=editTarget ? instruction : question
  const setQuery=editTarget ? setInstruction : setQuestion
  useEffect(()=>{setInstruction('')}, [editTarget?.note.revision_id])
  const [tier,setTier]=useState<ChatPreset>('auto')
  const queryCloud=cloud && !editTarget
  const [busy,setBusy]=useState(false)
  const [selecting,setSelecting]=useState(false)
  const [progress,setProgress]=useState('')
  const [warning,setWarning]=useState('')
  const [error,setError]=useState('')
  const op=useRef<AbortController|null>(null)
  const selectOp=useRef<AbortController|null>(null)
  const retry=useRef<ChatInput|null>(null)
  const tracking=useRef(chatTracking(project?.id))
  const list=useRef<HTMLDivElement|null>(null)
  const pinned=useRef(true)
  const form=useRef<HTMLFormElement|null>(null)
  useEffect(()=>{
    if (visible && editTarget) form.current?.querySelector('textarea')?.focus()
  },[visible,editTarget])
  const [canReconnect,setCanReconnect]=useState(Boolean(tracking.current.pending || tracking.current.thread))

  function restoreSources(thread:string) {
    setScope(pinnedChatSources(thread).map(ref=>({ref,label:'固定原文 '+ref.file_id.slice(0,6)})))
  }
  const currentThread=turns.at(-1)?.thread_id
  useEffect(()=>{
    if(currentThread)rememberChatSources(currentThread,picks.map(item=>item.ref))
  },[picks,currentThread])
  function save(thread?:string,pending?:string) {
    tracking.current={thread,pending}; trackChat(tracking.current,project?.id);setCanReconnect(Boolean(thread||pending))
  }
  // A batch belongs to its original chat turn. Fetch its receipt after the
  // settings page closes, then follow only jobs still queued or running.
  const lastPanel=useRef<string|undefined>(undefined)
  const activeBatches=turns.filter(t=>t.result?.batch_active).map(t=>t.turn_id).join(',')
  useEffect(()=>{
    const closed=lastPanel.current
    lastPanel.current=batchPanel
    if(!visible||!project||batchPanel)return
    const ids=new Set(activeBatches.split(',').filter(Boolean))
    if(closed&&!closed.startsWith('manual:'))ids.add(closed)
    const controller=new AbortController()
    const {signal}=controller
    const timers:number[]=[]
    async function check(id:string){
      try{
        const receipt=await getAgentTurn(id,signal)
        if(signal.aborted||receipt.thread_id!==tracking.current.thread)return
        setTurns(items=>items.map(item=>item.turn_id===id?receipt:item))
        if(receipt.result?.batch_active)timers.push(window.setTimeout(()=>void check(id),5000))
        else if(receipt.result?.saved_notes?.length)onNotesChanged()
      }catch(e){
        if(signal.aborted)return
        if(e instanceof ApiError&&[401,403,404].includes(e.status))setTurns(items=>items.filter(t=>t.turn_id!==id))
        else setError('暂时无法核对任务，请查看生成记录。')
      }
    }
    ids.forEach(id=>void check(id))
    return ()=>{controller.abort();timers.forEach(id=>clearTimeout(id))}
  },[visible,project?.id,currentThread,batchPanel,activeBatches])
  function show(turn:ChatTurn) {
    if (!turns.some(item=>item.turn_id===turn.turn_id)) pinned.current=true
    const plan=turn.result?.organization?.plan
    const run=turn.result?.project_run
    if(run&&run.action!=='preview'&&run.state!=='running')refresh()
    if (plan) organization.fromChat(plan)
    const target=turn.result?.generation || turn.result?.index
    if(!project&&target&&!browse&&!following&&!editTarget&&!scope.length){
      const linked=[{ref:target.source,label:target.label}]
      setScope(linked)
    }
    setTurns(items=>upsertChatTurn(items,turn))
  }
  async function operate(task:(signal:AbortSignal)=>Promise<void>) {
    if (op.current) return
    const controller=new AbortController(); op.current=controller;setBusy(true);setError('')
    try { await task(controller.signal) }
    catch (failure) {
      if (!controller.signal.aborted) {
        if (failure instanceof ApiError && [401,403].includes(failure.status)) setTurns([])
        setError(failure instanceof Error && failure.name==='Error'?failure.message:errorText(failure))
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
      signal.throwIfAborted();restoreSources(threadId);setTurns(history.turns)
      // A refresh can race the outgoing request. Offer only an explicit
      // retry of that exact key, reconstructed from authorized history.
      if (!current && owner && cloud && pending?.startsWith('resume-')) {
        const original=autoOrigin(threadId,history.turns,{})
        if (original && pending==='resume-'+original.turn_id) {
          retry.current=continuationInput(original,'auto',cloud) ?? null
        }
      }
      const plan=lastPlanTurn(history.turns)?.result?.organization?.plan
      if (plan) organization.fromChat(plan)
      current=current ? history.turns.find(turn=>turn.turn_id===current?.turn_id) || current :
        pending ? undefined : history.turns.find(turn=>turn.status==='running')
    }
    if (current) {
      save(current.thread_id);retry.current=null
      if (!pending?.startsWith('resume-')) setQuery(value=>value.trim()===current?.question?'':value)
      await watchChat(current,signal,show)
    }
  }
  useEffect(()=>{
    void operate(restore)
    return ()=>{op.current?.abort();op.current=null;selectOp.current?.abort()}
    // Restore by opaque IDs only on entry to this pane.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  },[])
  useEffect(()=>{
    const box=list.current
    if(!visible || !pinned.current || !box)return
    const last=box.querySelector<HTMLElement>('.discover-result:last-child')
    // A long reply should enter at the question, never at its endnotes.
    if(last && last.offsetHeight>box.clientHeight){
      box.scrollTop+=last.getBoundingClientRect().top-box.getBoundingClientRect().top-12
    }else box.scrollTop=box.scrollHeight
  },[turns,visible,organization.plan,organization.error])
  useEffect(()=>{selectOp.current?.abort();selectOp.current=null;setSelecting(false);setProgress('')},
    [source?.file_id,source?.observed_revision_id,fixed?.view_id])

  function preparable(file:SourceFile) {
    return owner && cloud && file.observed_revision_id && isPdf(file) && file.status!=='OBSERVATION_FAILED'
  }
  function classify(item:PlanItem,turn?:ChatTurn){
    const plan=organization.plan
    const revision=item.revision_id
    if(!owner||!cloud||!plan||!revision||item.operation||plan.rejected||organization.hold)return
    void operate(async signal=>{
      const file={file_id:item.file_id,observed_revision_id:revision,relative_path:item.from_path,status:'PENDING'}
      setWarning('')
      try{
        await prepareFile(file,signal,setProgress,setWarning)
        const {file_id,revision_id,view_id}=await api.source(item.file_id,revision,true,signal)
        signal.throwIfAborted()
        refresh()
        setProgress('正在根据原文重新判断归属…')
        if(turn && plan.items.length===1){
          const updated=await classifyForTurn(turn.turn_id,{
            file_id,revision_id,view_id,plan_id:plan.plan_id,request_id:crypto.randomUUID()
          },signal)
          signal.throwIfAborted()
          show(updated)
        }else{
          await organization.preview(plan.prefix,{intelligent:true},[item])
        }
        signal.throwIfAborted()
        if(!project&&!browse&&!following&&!editTarget&&!scope.length)
          setScope([{ref:{file_id,revision_id,view_id},label:item.from_path}])
      }finally{setProgress('')}
    })
  }
  function prepareProjectNotes(turn:ChatTurn){
    const shown=turn.result?.prepare_sources
    if(!owner||!cloud||!project||!shown?.length)return
    void operate(async signal=>{
      const current=await getAgentTurn(turn.turn_id,signal)
      show(current)
      if(current.result?.batch_sources)return
      const sources=current.result?.prepare_sources
      if(!sources||sources.length!==shown.length||sources.some((s,i)=>
        s.file_id!==shown[i].file_id||s.revision_id!==shown[i].revision_id||
        s.relative_path!==shown[i].relative_path||s.view_id!==shown[i].view_id)){
        throw new Error('资料已变化，请重新核对生成范围。')
      }
      setWarning('')
      try{
        for(const source of sources){
          if(source.view_id)continue
          await prepareFile({file_id:source.file_id,observed_revision_id:source.revision_id,
            relative_path:source.relative_path,status:'PENDING'},signal,
            status=>setProgress(fileName(source.relative_path)+' · '+status),setWarning)
        }
        const next=await resumeAgent(turn.turn_id,'continue-project',signal)
        signal.throwIfAborted()
        show(next)
        refresh()
        if(next.result?.batch_sources?.length)showPanel({turn:turn.turn_id,sources:next.result.batch_sources})
      }finally{setProgress('')}
    })
  }
  function prepareTurn(turn:ChatTurn){
    const request=turn.result?.preparation
    if(!cloud || !owner || !request || request.action!=='generate')return
    void operate(async signal=>{
      const file={file_id:request.source.file_id,observed_revision_id:request.source.revision_id,
        relative_path:request.label,status:'PENDING'}
      setWarning('')
      try{
        await prepareFile(file,signal,setProgress,setWarning)
        signal.throwIfAborted()
        const source=await api.source(file.file_id,file.observed_revision_id,true,signal)
        const updated=await prepareGenerationSource(turn.turn_id,source.view_id,signal)
        signal.throwIfAborted()
        show(updated)
        refresh()
      }finally{setProgress('')}
    })
  }
  async function addCurrent(source:SourceFile,view?:string) {
    if (!source?.observed_revision_id || selectOp.current) return
    const controller=new AbortController();selectOp.current=controller;setSelecting(true);setError('')
    try {
      if(!canOpen(source) && preparable(source)) {
        setChoosing(false)
        setWarning('')
        await prepareFile(source,controller.signal,setProgress,setWarning)
        controller.signal.throwIfAborted()
        refresh()
      }
      const read=await api.source(source.file_id,source.observed_revision_id,
        source.relative_path.toLowerCase().endsWith('.pdf'),controller.signal,view)
      controller.signal.throwIfAborted()
      const {file_id,revision_id,view_id}=read
      setBrowse(undefined);setChoosing(false)
      setScope(items=>[...items.filter(item=>item.ref.file_id!==file_id),{
        ref:{file_id,revision_id,view_id},label:source.relative_path}])
    } catch (failure) { if (!controller.signal.aborted) setError(failure instanceof Error && failure.name==='Error'?failure.message:errorText(failure)) }
    finally {if(selectOp.current===controller){selectOp.current=null;setSelecting(false);setProgress('')}}
  }
  const reading=following && source?.observed_revision_id ? source : undefined
  const auto=Boolean(reading && !editTarget && !scope.length && !browse)
  // Bind only to the view validated by the reader. A second independent
  // read could select a different parse of the same revision.
  const current=reading && fixed && fixed.file_id===reading.file_id &&
    fixed.revision_id===reading.observed_revision_id ? {ref:fixed,label:reading.relative_path} : undefined
  const selected=!project && auto && current ? [current] : scope
  const projectReading=project && auto ? current?.ref : undefined
  const followingNote=Boolean(!editTarget && readingNote && current && (projectReading ||
    (selected.length===1 && sameSource(current.ref,selected[0].ref))))
  const readingFolder=auto && reading ? reading.relative_path.split('/').slice(0,-1).join('/') : undefined
  const latest=lastPlanTurn(turns)
  const latestId=expectedPlanId(tracking.current.thread,latest)
  // A confirmed child operation also appears in its parent's server receipt.
  // Keep its result in the originating turn and release the composer when settled.
  const child=!!latestId && organization.plan?.parent_plan_id===latestId
  const active=child?latest:organization.plan && lastPlanTurn(turns,organization.plan.plan_id)
  // Folder buttons and manual corrections may show another plan. A text
  // action would still refer to the last plan bound to this thread on the server.
  const settled=organization.plan?.items.length===1 && organization.plan.items[0].operation?.state==='COMPLETED'
  const separatePlan=!!organization.plan && organization.plan.plan_id!==latestId && !(settled && (child ||
    (scope.length===1 && scope[0].ref.file_id===organization.plan.items[0].file_id &&
      scope[0].ref.revision_id===organization.plan.items[0].revision_id)))
  const locked=busy || selecting || !!organization.busy || !!tracking.current.pending
  const requiresSource=!owner && !selected.length && !browse
  const blocked=locked || editing || separatePlan || !!organization.unknown || !!organization.hold ||
    requiresSource || !cloud || (auto && !current && !project)
  const disabled=blocked || !query.trim()
  async function send(input:ChatInput) {
    await operate(async signal=>{
      retry.current=input
      save(input.thread_id || undefined,input.client_turn_id)
      const browse_scope=project&&!input.browse_scope&&!input.selected_sources.length
        ? {kind:'folder' as const,folder:project.prefix}:input.browse_scope
      const turn=await submitChat({...input,project_id:project?.id,browse_scope},signal).catch(failure=>{
        if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
          retry.current=null;save(input.thread_id || undefined)
        }
        throw failure
      })
      signal.throwIfAborted()
      retry.current=null;save(turn.thread_id);show(turn)
      if (input.edit_target) clearEdit()
      if (!input.continuation_turn_id && !input.resume_turn_id) setQuery(value=>value.trim()===input.text?'':value)
      await watchChat(turn,signal,show)
    })
  }

  // Only the active thread may wake up a requested preview. Reuse the bar's
  // watcher. A recovered thread may refer to a different, detached job.
  const attempted=useRef(new Set<string>())
  const [unverified,setUnverified]=useState<string>()
  const candidate=owner && cloud && !editTarget && !blocked && !browse && !error
    ? autoOrigin(tracking.current.thread,turns,receipts) : undefined
  const target=candidate?.result?.generation
  const pending=candidate && target && (!selected.length || selected.length===1 && sameSource(target.source,selected[0].ref))
    ? candidate : undefined
  const jobId=pending && (target?.job_id || receipts[pending.turn_id])
  const tracked=observedJob?.job_id===jobId ? observedJob : undefined
  const resume=useEffectEvent((turn:ChatTurn)=>{
    if (op.current || pending!==turn || tracking.current.thread!==turn.thread_id || attempted.current.has(turn.turn_id)) return
    const input=continuationInput(turn,'auto',cloud)
    if (!input) return
    attempted.current.add(turn.turn_id)
    void send(input)
  })
  useEffect(()=>{
    if (!pending || !jobId || !target || attempted.current.has(pending.turn_id)) return
    const controller=new AbortController()
    const {signal}=controller
    let timer:number
    const verify=async()=>{
      try {
        const job=tracked || await api.generation(jobId,signal)
        if (signal.aborted) return
        const state=resumeReadiness(job,jobId,target.source)
        if (state==='saved') resume(pending)
        else if (state==='stopped') setUnverified(jobId)
        else {
          setUnverified(undefined)
          if (!tracked) timer=window.setTimeout(verify,4000)
        }
      } catch (failure) {
        if (signal.aborted) return
        if (failure instanceof ApiError && [401,403].includes(failure.status)) setTurns([])
        setError('已暂停自动接续。'+errorText(failure))
      }
    }
    timer=window.setTimeout(verify,tracked ? 0 : 1800)
    return ()=>{controller.abort();window.clearTimeout(timer)}
  },[pending,jobId,target,tracked])

  function resetComposer() {
    retry.current=null;setError('');setWarning('');setPanel(undefined);clearEdit();organization.close()
    setScope([]);setBrowse(undefined);setQuestion('');setInstruction('');pinned.current=true
  }
  function newThread() {
    if (busy) return
    if (tracking.current.pending && !window.confirm('上次发送尚未取得回执。新对话将停止查找该回执，仍要继续吗？')) return
    resetComposer();save();setTurns([]);collapseRail()
  }
  function switchThread(id:string) {
    if(returnToChat&&id===tracking.current.thread){returnToChat();return}
    if (query.trim() && !window.confirm('切换对话会清空未发送的内容。继续吗？')) return
    returnToChat?.()
    collapseRail()
    setPanel(undefined)
    void operate(async signal=>{
      const history=await getThread(id,signal)
      signal.throwIfAborted()
      resetComposer();save(id);restoreSources(id);setTurns(history.turns)
      const plan=lastPlanTurn(history.turns)?.result?.organization?.plan
      if (plan) organization.fromChat(plan)
      const running=history.turns.find(turn=>turn.status==='running')
      if (running) await watchChat(running,signal,show)
    })
  }

  async function submit(requestedText?:string) {
    if (blocked || (!requestedText && disabled)) return
    setPanel(undefined)
    pinned.current=true
    await send({thread_id:tracking.current.thread ?? null,client_turn_id:crypto.randomUUID(),
      expected_plan_id:latestId,
      text:requestedText ?? query.trim(),
      ...conversationScope(selected.map(item=>item.ref),browse,folder,auto||followingNote,editTarget?.source,projectReading),
      allow_generation_cloud:cloud,
      ...chatRetrieval(queryCloud,tier),
      reading_note:followingNote && readingNote && current && readingNote.source.file_id===current.ref.file_id &&
        readingNote.source.revision_id===current.ref.revision_id && readingNote.source.view_id===current.ref.view_id
        ? {note_id:readingNote.note.note_id,revision_id:readingNote.note.revision_id,section_line:readingNote.section?.line} : undefined,
      edit_target:editTarget ? {note_id:editTarget.note.note_id,revision_id:editTarget.note.revision_id,section_line:editTarget.section?.line} : undefined})
  }
  function closeSeparatePlan() {
    if (!organization.close()) return
    pinned.current=true
    if (latestId) void organization.recover(latestId)
    form.current?.querySelector('textarea')?.focus()
  }
  function continuationCard(turn:ChatTurn) {
    const task=turn.result?.continuation
    if (!owner || !task || !turn.result?.generation || task.origin_turn_id!==turn.turn_id) return
    const waiting=task.state==='waiting'
    const canAct=!locked && !editing && !editTarget && !separatePlan && !organization.hold && !organization.unknown
    const bound=turn.result.generation.job_id || receipts[turn.turn_id]
    const automatic=task.auto && pending===turn && !attempted.current.has(turn.turn_id)
    const message={cancelled:'已取消后续修改，原生成任务不受影响。',preview:'已产生修改预览。请到后续对话查看处理结果。',
      running:'正在按原要求准备修改预览。',blocked:'未能接续，请核对后续对话和保存结果。',
      waiting:!cloud?'启用模型后可继续准备修改预览。':
        bound && unverified===bound ? '请在「生成记录」核实保存结果。':
        automatic || task.auto && !bound ? '正式保存后，将在本对话按原要求自动准备差异。确认前不会写入。':
        '正式保存后，在本对话说「继续修改」即可查看差异。确认前不会写入。'}
    function cancelFollowup() {
      const input=continuationInput(turn,'cancel',cloud)
      if (canAct && input) void send(input)
    }
    return <section className="answer-sources task-result" aria-label="后续修改">
      <strong>后续修改 · 第 {task.number} 节</strong>
      <p>{message[task.state]}</p>
      {waiting && <div className="scope-actions">
        <button type="button" disabled={!canAct} onClick={cancelFollowup}>取消后续修改</button>
      </div>}
    </section>
  }
  function planCard(turn:ChatTurn) {
    if (!owner) return
    const result=turn.result?.organization
    const planId=result?.plan_id ?? result?.plan?.plan_id
    if (!planId) return
    if (turn===active) return <OrganizationPanel state={organization} cloud={cloud} blocked={busy || editing}
      classify={turn===latest&&!child?item=>classify(item,turn):undefined}
      compact={turn.status!=='organization' || result?.action==='execute'}
      inline continueBatch={turn===latest && !editTarget ? ()=>void submit('继续整理剩余资料') : undefined}/>
    const linked=organization.plan?.plan_id===planId ? organization.plan : undefined
    if(linked && turn!==active)return <p>整理建议已更新，见下方最新结果。</p>
    return <button className="quiet-button" type="button" disabled={locked || !!organization.hold || !!organization.unknown}
      onClick={async()=>{
        await organization.recover(planId)
        requestAnimationFrame(()=>list.current?.querySelector('.organize-plan')?.scrollIntoView({block:'nearest'}))
      }}>查看整理计划{linked && (linked.rejected?' · 已取消':' · 已归位 '+linked.items.filter(i=>i.operation?.state==='COMPLETED').length+'/'+linked.items.length)}</button>
  }
  const historyDisabled=locked||!!organization.hold||!!organization.unknown
  function recent(rail:boolean){
    return owner ? <ProjectThreads project={project} thread={returnToChat?undefined:tracking.current.thread} epoch={turns.length} choose={switchThread} disabled={historyDisabled}/>
      : <RecentConversations key={turns.length} rail={rail} current={tracking.current.thread} choose={switchThread} disabled={historyDisabled}/>
  }
  function suggest(text:string){
    setQuery(text)
    form.current?.querySelector('textarea')?.focus()
  }
  return <>
    {historySlot&&createPortal(<><div className="rail-heading">{project?'项目对话':owner?'最近对话':'本页对话'}</div>{recent(true)}</>,historySlot)}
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
          <Icon name="folder" size={15}/>{selecting?'核对中':scope.length?'固定 '+scope.length+' 份':browse?'自定范围':project?
            <span title={project.name}>{home?'当前项目':project.name}</span>:auto?'跟随阅读':'选择资料'}<Icon name="down" size={14}/>
        </button>}
        {editTarget && <strong>修改单节</strong>}
        {!historySlot&&<button type="button" className="quiet-button recent-trigger" aria-expanded={panel==='recent'}
          disabled={locked || !!organization.hold || !!organization.unknown}
          onClick={()=>setPanel(panel==='recent'?undefined:'recent')}>最近对话</button>}
        <button type="button" className="quiet-button" disabled={busy||selecting||!!organization.busy||!!organization.hold||!!organization.unknown} onClick={newThread}><Icon name="plus" size={14}/>新对话</button>
      </div>
      {panel==='recent' && (owner?<div className="scope-menu">{recent(false)}</div>:recent(false))}
      {editTarget ? <div className="edit-subject"><span>{editTarget.section?.title || editTarget.note.title} · 修订 {editTarget.note.revision_id.slice(0,8)}</span>
        <button disabled={busy} onClick={clearEdit}>取消修改</button></div> :
      <ul className="agent-scope-list">
        {auto && reading && <li>{project?<small>正在读</small>:<Icon name="file" size={15}/>}
          <span title={reading.relative_path}>{fileName(reading.relative_path)}</span>
          {current ? !project && <>
            <button type="button" className="pin-reading" disabled={busy||selecting} title="切换文章时仍查这份资料"
              onClick={()=>setScope([current])}>固定</button></> : <small>{readFailed?'不可用':'核对中…'}</small>}
        </li>}
        {browse && <li><Icon name="folder" size={15}/><span>{browse.kind==='all'?'全部资料':browse.folder}</span>
          <button aria-label="清除范围" disabled={busy} onClick={()=>setBrowse(undefined)}><Icon name="close" size={14}/></button></li>}
        {scope.map(item=><li key={item.ref.file_id}><Icon name="file" size={15}/>
          <span title={item.label+' · 修订 '+item.ref.revision_id}>{fileName(item.label)}</span>
          <button aria-label={'移除 '+item.label} disabled={busy}
            onClick={()=>setScope(items=>items.filter(other=>other!==item))}><Icon name="close" size={14}/></button></li>)}
      </ul>}
      {!project && readingFolder!==undefined && folder && folder!==readingFolder &&
        <p className="discover-hint">阅读目录「{readingFolder || '根目录'}」与列表「{folder}」不同。整理前请明确选择资料。</p>}
      {auto && readFailed && <p role="alert" className="error">{project?'当前原文暂不可用，仍可询问项目内其他资料。':'原文暂不可用，请重新打开或选择其他资料。'}</p>}
      {!project && reading && !editTarget && !auto && !panel && <button className="attach-current" type="button" disabled={busy||selecting}
        title={reading.relative_path} onClick={()=>{setScope([]);setBrowse(undefined);setError('')}}>
        <Icon name="sync" size={15}/>改为跟随阅读 <span>{fileName(reading.relative_path)}</span></button>}
      {!project && !following && !editTarget && !scope.length && !browse && !panel && source?.observed_revision_id && canOpen(source) &&
        <button className="attach-current" type="button" disabled={selecting||busy} title={source.relative_path}
          onClick={()=>void addCurrent(source,fixed?.view_id)}><Icon name="plus" size={15}/>加入当前资料 <span>{fileName(source.relative_path)}</span></button>}
      {choosing && !editTarget && <div className="scope-menu">
        {project && (scope.length>0 || browse) && <button type="button" disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse(undefined);setChoosing(false)}}>
          <Icon name="folder"/>恢复整个项目</button>}
        {!project && reading && !auto && <button type="button" disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse(undefined);setChoosing(false)}}>
          <Icon name="sync"/>跟随阅读 · {fileName(reading.relative_path)}</button>}
        {source?.observed_revision_id && (!project || reading) && canOpen(source) && <button disabled={selecting||busy||scope.length>=20} onClick={()=>void addCurrent(source,fixed?.view_id)}>
          <Icon name="plus" size={15}/>{auto?'固定当前资料':'加入当前资料'} · {fileName(source.relative_path)}</button>}
        {folder && folder!==project?.prefix && <button disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse({kind:'folder',folder});setChoosing(false)}}>
          <Icon name="folder"/>当前文件夹 · {folder}</button>}
        {!project&&<button disabled={busy||selecting} onClick={()=>{setScope([]);setBrowse({kind:'all'});setChoosing(false)}}><Icon name="book"/>选择全库</button>}
        {owner && !editing && !project && <button type="button" disabled={locked || !!organization.hold || !!organization.unknown}
          onClick={()=>{setPanel(undefined);pinned.current=true;void organization.preview(inbox)}}><Icon name="folder"/>预览整理收件箱</button>}
        <p>{project?'仅查指定资料（可选）':auto?'选择下方资料将切换为固定范围':'已加载的可读资料'}</p>
        {files.some(file=>!canOpen(file)&&preparable(file))&&<p>选择待处理的 PDF 会使用已授权的服务解析原件、建立向量索引。</p>}
        {files.filter(file=>canOpen(file)||preparable(file)).map(file=><button key={file.file_id} disabled={busy||selecting||scope.length>=20||
          scope.some(x=>x.ref.file_id===file.file_id && x.ref.revision_id===file.observed_revision_id)}
          onClick={()=>void addCurrent(file)}><Icon name="file" size={15}/>{file.relative_path}{!canOpen(file)&&' · 准备并加入'}</button>)}
      </div>}
    </section>
    <div className="discover-thread-area">
      <div className="discover-thread" role="log" aria-label="资料对话" tabIndex={0} ref={list}
        onScroll={event=>{const el=event.currentTarget;pinned.current=el.scrollHeight-el.scrollTop-el.clientHeight<48}}>
        {!turns.length && !organization.prefix && (!cloud ?
          <div className="discover-empty">
            <h3>当前可在本机阅读和查找</h3>
            <p>{owner?'如需与资料助手对话，请重新登录并授权模型。':'只读访问不支持模型对话。'}</p>
          </div> : home&&!editTarget&&!selected.length&&!browse?
          <div className="discover-empty conversation-start">
            <h3>今天想查什么？</h3>
            <p>{project?'直接提问，默认查整个项目。也可以在问题里提到文件名。':'选定资料开始提问，或新建项目，集中整理一组文件。'}</p>
            <div className="project-flex">
              {project?<><button onClick={()=>showPanel('files')}><Icon name="folder" size={16}/>添加资料</button>
                <button disabled={busy||!!query.trim()} onClick={()=>suggest('帮我盘点这个项目，不要移动资料。')}>盘点项目</button>
                <button disabled={busy||!!query.trim()} onClick={()=>suggest('整理这个项目，建立索引，先不要生成笔记。')}>整理并建索引</button></>:
                <><button onClick={()=>setChoosing(true)}><Icon name="file" size={16}/>选择资料</button>
                  <button disabled={busy||!!query.trim()} onClick={()=>suggest('预览整理收件箱')}>预览整理收件箱</button></>}
            </div>
          </div>:<div className="discover-empty">
          <h3>{editTarget?'想修改哪一节？':selected.length || browse || project?'想了解什么？':owner?'提问或整理资料':'从资料中找答案'}</h3>
          <p>{editTarget?'说明改动要求，确认差异后才会保存。':project && auto?'可以问正在读的内容，也可以对比项目中的其他资料。':selected.length || browse || project?'点击引用可回到笔记或原文。':
            owner?'选一份资料提问，或说“帮我整理收件箱”。':'在上方选择资料、文件夹或全库，再输入问题。'}</p>

        </div>)}
        {turns.map(turn=><Reply files={files} key={turn.turn_id} turn={turn} open={open} record={record} planShown={!!turn.result?.organization?.plan_id&&turn.result.organization.plan_id===organization.plan?.plan_id} blocked={locked || editing || !owner}
          choose={owner&&cloud&&!locked&&!editing&&!editTarget&&scope.length<20?addCurrent:undefined}
          decide={decision=>void operate(async signal=>{
            const proposal=turn.result?.proposal
            if (!proposal) return
            const updated=await decideEdit(turn.turn_id,proposal.digest,decision,signal)
            signal.throwIfAborted()
            show(updated)
            const receipt=updated.result?.proposal?.receipt
            if (receipt) onSaved?.({note_id:receipt.note_id,revision_id:receipt.revision_id,title:proposal.title})
          })}>{planCard(turn)}{continuationCard(turn)}
            {turn.question && turn.result?.reason==='CHAT_MODEL_CONTRACT' && turn.result.trace?.tools.length===0 && !editTarget &&
              <button type="button" disabled={locked||editing||!!query.trim()} onClick={()=>suggest(turn.question!)}>取回问题</button>}
            {owner && turn.result?.generation && <GenerationCard
              intent={turn.result.generation} latest={turn===turns.at(-1)} project={project}
              disabled={locked||editing} cloud={cloud} onReceipt={onReceipt} onNotesChanged={onNotesChanged}
              openSaved={(ref,label,note)=>open({...ref,kind:'PDF',relative_path:label,
                title:note.title,note_id:note.note_id,note_revision_id:note.revision_id,openCurrent:true})}/>}
            {owner && cloud && turn.result?.index && <IndexAction source={turn.result.index.source}/>}
            {owner && cloud && turn.result?.preparation && <section className="task-result">
              <strong>{turn.result.preparation.label}</strong>
              {turn.result.preparation.action==='index'?<IndexAction source={turn.result.preparation.source}/>:<>
                <p>先按需解析这份 PDF 并建立向量索引，再确认笔记范围和保存位置。</p>
                <button type="button" disabled={locked || editing} onClick={()=>prepareTurn(turn)}>准备生成笔记</button>
              </>}
            </section>}
            {turn.resumable && owner && <button type="button" disabled={locked || editing || !cloud}
              title={cloud ? undefined : '请先允许使用模型'}
              onClick={()=>void operate(async signal=>{
                const next=await resumeAgent(turn.turn_id,'resume',signal)
                show(next)
                await watchChat(next,signal,show)
              })}>恢复任务</button>}
            {turn.result?.project_plan ? <ProjectPlanPreview plan={turn.result.project_plan}/> :
              turn.result?.project_message&&(!turn.result.project_run || turn.result.project_run.action==='preview')&&
              <p>{turn.result.project_message}</p>}
            {project&&!!turn.result?.prepare_sources?.length&&<button type="button" className="primary"
              disabled={locked||editing||!owner||!cloud} onClick={()=>prepareProjectNotes(turn)}>
              准备并预览 {turn.result.prepare_sources.length} 份笔记</button>}
            {project && turn.result?.project_proposal?.project_id===project.id && turn===turns.at(-1) &&
              <button className="primary" type="button" disabled={locked || editing || !owner || (turn.result.project_proposal.allow_cloud && !cloud)}
                onClick={()=>void operate(async signal=>show(await resumeAgent(turn.turn_id,'confirm-project',signal)))}>
                {turn.result.project_proposal.action==='resume'?'确认恢复':'确认'}{turn.result.project_proposal.organize?'整理原件并建索引':'仅建索引'}
              </button>}
            {project && turn.result?.after_project==='batch' && <button type="button" disabled={locked || editing}
              onClick={()=>void operate(async signal=>show(await resumeAgent(turn.turn_id,'continue-project',signal)))}>
              核对待生成的课件</button>}
            {project&&turn.result?.manage_project_files===true&&
              <button type="button" disabled={editing} onClick={()=>showPanel('files')}>管理项目文件</button>}
            {project&&turn.result?.saved_notes?.map(note=><div className="project-flex project-saved" key={note.note_id}>
              <button type="button" disabled={editing} onClick={()=>open({...note,openCurrent:true})}>打开笔记{turn.result!.saved_notes!.length>1 && ' · '+noteLabel(note.title||fileName(note.relative_path||''))}</button>
              <button type="button" disabled={editing} onClick={()=>compare({...note,openCurrent:true})}>对照原文</button>
            </div>)}
            {project&&turn.result?.project_run&&<ProjectReport key={turn.result.project_run.id} initial={turn.result.project_run}
              project={project} cloud={cloud} refresh={refresh} compact/>}
            {project&&!!turn.result?.batch_sources?.length&&turn.result.saved_notes?.length!==turn.result.batch_sources.length&&<button type="button" disabled={locked||editing}
              onClick={()=>void operate(async signal=>{
                const fresh=await getAgentTurn(turn.turn_id,signal)
                show(fresh)
                if(fresh.result?.batch_sources?.length)showPanel({turn:turn.turn_id,sources:fresh.result.batch_sources})
              })}>{turn.result.batch_accepted?'查看生成任务':'预览 '+turn.result.batch_sources.length+' 份笔记'}</button>}
          </Reply>)}
        {owner && organization.prefix && !active && <OrganizationPanel state={organization} cloud={cloud} blocked={busy || editing} classify={item=>classify(item)}/>}
      </div>
    </div>
    <form className="discover-form" ref={form} onSubmit={event=>{event.preventDefault();void submit()}}>
      {editing && <p className="discover-hint">请先保存或退出笔记编辑，再发送消息。</p>}

      {progress&&<p role="status">{progress}</p>}
      {warning&&<p role="status">{warning}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      {organization.busy && <p role="status">{organization.busy}</p>}
      {organization.hold && <p role="status">{organization.hold}</p>}
      {separatePlan && !organization.busy && !organization.hold && <div className="scope-actions">
        <span className="discover-hint">当前查看另一份计划，请在卡片内操作。</span>
        <button type="button" disabled={busy} onClick={closeSeparatePlan}>关闭并继续对话</button>
      </div>}
      <div className="discover-composer">
        <textarea aria-label="对话问题" disabled={!cloud} rows={2} maxLength={512} value={query} onChange={event=>setQuery(event.target.value)}
          placeholder={!cloud?'对话需要模型授权':editTarget?'例如，按原文第 2 页把“共享范围”一节改短…':'提问、整理资料或接着上一步…'} onKeyDown={event=>{
            if (event.key==='Enter' && !event.shiftKey && !event.nativeEvent.isComposing && event.nativeEvent.keyCode!==229) {
              event.preventDefault();if(!disabled)form.current?.requestSubmit()
            }
          }}/>
        <div className="discover-submit">
          {queryCloud && <label className="discover-consent">
            <select aria-label="取证方式" value={tier} disabled={busy} onChange={e=>setTier(e.target.value as typeof tier)}>
              <option value="auto">自动 · 模型选择</option>
              <option value="fast">Fast · 向量</option>
              <option value="enhanced">Enhanced · 双语混合</option>
            </select></label>}
          {!cloud && <span className="discover-hint">未启用模型，可在资料库本地查找</span>}
          <button type="submit" className="primary" disabled={disabled} aria-label="发送" title="发送 (Enter)">发送</button>
        </div>
      </div>
      <div className="scope-actions">
        {busy || selecting ? <button type="button" onClick={()=>{op.current?.abort();selectOp.current?.abort()}}>停止等待</button> :
          canReconnect && (error || tracking.current.pending || turns.some(t=>t.status==='running')) && <button type="button" onClick={()=>void operate(restore)}>重新连接</button>}
        {!busy && error && retry.current && !separatePlan && !organization.busy && !organization.hold && !organization.unknown && (!retry.current.allow_generation_cloud || cloud) && <button type="button" onClick={()=>{
          if(retry.current)void send(retry.current)
        }}>按原请求找回或重试</button>}
      </div>
    </form>
  </>
}
