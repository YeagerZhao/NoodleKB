import { useState } from 'react'
import { canOrganize } from './organization'
import type { Organization, Plan, PlanItem } from './organization'
import { Icon, Status } from './ui'
import './organization.css'

const labels={ready:'可归位',clarify:'待澄清',conflict:'冲突',keep:'保留',suggested:'建议'}
const states={COMPLETED:'已归位',CONFLICT:'冲突',NEEDS_REVIEW:'需核对',PREPARED:'待核对'}
const folders:Record<string,string>={'sources/courses':'课程','sources/papers':'论文','sources/books':'书籍','sources/projects':'项目'}
const directory=(item:PlanItem)=>item.to_path?.split('/').slice(0,-1).join('/') || ''

type Classify=(item:PlanItem)=>void

function Row({item,index,state,plan,disabled,classify}:{
  item:PlanItem;index:number;state:Organization;plan:Plan;disabled:boolean;classify?:Classify
}) {
  const target=directory(item)
  const suggested=item.status==='suggested'
  const [destination,setDestination]=useState(suggested ? target : '')
  const [filename,setFilename]=useState('')
  const {rejected}=plan
  const op=item.operation
  const status=op ? states[op.state] : rejected ? '已取消' : item.code==='not_prepared'?'待准备':
    item.code==='pending_classification'?'待继续':item.code==='continued'?'已转下一批':
    item.child_plan_id?'单独处理':labels[item.status]
  const canAssign=!op && !disabled && !plan.manual && item.status!=='keep'
  const choices=plan.destinations ?? Object.keys(folders)
  const options=target && !choices.includes(target) ? [target,...choices] : choices
  const changeTarget=canAssign && options.length>0 && <div className="organize-assign">
    <select value={destination} aria-label={'指定目标目录 '+item.from_path} onChange={e=>setDestination(e.target.value)}>
      <option value="">指定目标目录</option>
      {options.map(path=><option key={path} value={path}>
        {folders[path] && folders[path]+' · '}{path}</option>)}
    </select>
    <input aria-label={'指定新文件名 '+item.from_path} value={filename} maxLength={255}
      placeholder="可选新文件名（含原扩展名）" onChange={e=>setFilename(e.currentTarget.value)}/>
    <button type="button" disabled={!destination || (!filename && item.status==='ready' && destination===target)}
      onClick={()=>void state.assign(item.file_id,destination,filename || undefined)}>
      {filename?'预览改名':suggested && destination===target?'采纳建议':'预览目标'}
    </button>
  </div>
  return <li>
    <div className="organize-name">
      <strong>{index+1}. {item.from_path}</strong>
      <Status tone={op?.state==='COMPLETED'?'success':!op && item.status==='ready'?'active':
        !op && item.status==='keep'?'plain':'warning'}>{status}</Status>
    </div>
    {item.to_path && <div className="organize-target"><Icon name="arrow" size={14}/><span>
      {item.create_folder && !op && !rejected && <strong>将新建目录 · </strong>}{item.to_path}
    </span></div>}
    {!op && <p>{item.code==='not_prepared'&&classify?'仅凭文件名还不能确定归属。':item.reason}</p>}
    {classify && !op && !rejected && !item.child_plan_id && item.code==='not_prepared' && item.revision_id && /\.pdf$/i.test(item.from_path) &&
      <div className="organize-agent">
        <button type="button" className="primary" disabled={disabled} title={item.from_path}
          onClick={()=>classify(item)}>按内容分类</button>
        <p>解析并建索引，确认后才移动。</p>
      </div>}
    {op?.error_code && <p className="error">{op.error_code}</p>}
    {item.share_client_id && item.status==='ready' && <div className="organize-share">
      <strong>{op?.state==='COMPLETED'?'已共享给':rejected?'已放弃共享给':'拟共享给'} {item.share_client_id}</strong>
      <p>原文修订 {item.revision_id}</p>
      <p>涉及 {new Set(item.affected_notes?.map(n=>n.note_id)).size} 篇来源笔记，共 {item.affected_notes?.length ?? 0} 个版本</p>
      {item.affected_notes?.map(n=><p key={n.revision_id}>{n.title} · 修订 {n.revision_id}</p>)}
    </div>}
    {item.child_plan_id && <button type="button"
      disabled={!!state.busy || (!!state.hold && !(state.childPending && op?.state==='PREPARED'))}
      onClick={()=>void state.recover(item.child_plan_id!)}>查看单项计划</button>}
    {item.status!=='ready' && item.code!=='not_prepared' && changeTarget}
    <details>
      <summary>{op ? '查看操作回执' : (item.status==='ready'||item.code==='not_prepared') && changeTarget ? '调整目标与查看依据' : '查看依据与版本'}</summary>
      {(item.status==='ready'||item.code==='not_prepared') && changeTarget}
      {op && <p>操作号 {op.operation_id}</p>}
      {item.rule_id && <p>规则 {item.rule_id}</p>}
      <p>原文修订 {item.revision_id || '未核实'}</p>
      {!item.share_client_id && <p>共享范围不变 · 关联笔记 {item.note_count} 篇</p>}
    </details>
  </li>
}

function Result({state,plan,cloud,continueBatch,classify}:{
  state:Organization;plan:Plan;cloud:boolean;continueBatch:()=>void;classify?:Classify
}) {
  const [client,setClient]=useState('')
  const {busy,preview,execute,reject,pending,childPending}=state
  const {items,trace}=plan
  const done=items.filter(item=>item.operation?.state==='COMPLETED').length
  const ready=childPending ? [] : items.filter(item=>item.status==='ready' && !item.operation && !item.child_plan_id)
  const eligible=pending.length ? pending : ready
  const share=eligible.some(item=>item.share_client_id)
  const requestedShare=items.some(item=>item.share_client_id)
  const unresolved=items.filter(item=>item.share_client_id && !item.operation)
  const validClient=/^[A-Za-z0-9_-]{1,64}$/.test(client.trim())
  const completed=items.some(item=>item.operation)
  const toPrepare=items.filter(item=>item.code==='not_prepared' && !item.operation).length
  const toCreate=new Set(ready.filter(item=>item.create_folder).map(directory)).size
  const locked=!!busy || !!plan.rejected
  return <>
    {plan.skill_version && <p>本机整理规则 v{plan.skill_version}</p>}
    {!items.length ? <p>这里没有已登记的原件。请检查目录或从首页同步资料。</p> :
      completed ? <p>已归位 {done} 份{done!==items.length?'，未完成 '+(items.length-done)+' 份':''}。</p> :
      !plan.rejected && ready.length>0 && <p>可归位 {ready.length} 份，尚未移动文件。</p>}
    {!plan.rejected && !pending.length && toCreate>0 &&
      <p>执行时将按需新建 {toCreate} 个目录。</p>}
    {!plan.rejected && toPrepare>0 && (!cloud||!classify) && <p>需进一步判断 {toPrepare} 份资料的归属，也可以指定目标目录。</p>}
    {trace?.stop && <p role="status" className="organize-share">本批分类暂停 · {trace.stop}</p>}
    {!!pending.length && <p className="organize-share">有 {pending.length} 份已受理，需从原计划核对进度。</p>}
    {items.some(i=>i.operation?.state==='NEEDS_REVIEW') &&
      <p className="organize-share">有移动结果需要人工核对。请先检查对应的操作回执和文件位置，再继续整理。</p>}
    {!plan.rejected && !!eligible.length && !share &&
      <button type="button" className="primary" disabled={locked} onClick={()=>void execute(eligible)}>
        {pending.length?'恢复待核对项':plan.manual?'确认归位到指定目录':plan.autonomous?'执行归位':'执行可归位项'}（{eligible.length}）
      </button>}
    {!requestedShare && !plan.rejected && !state.hold && items.some(i=>!i.operation && !i.child_plan_id && i.status!=='keep') &&
      <button type="button" className="quiet-button" disabled={locked}
        onClick={()=>void reject()}>{completed?'取消余下计划':'取消计划'}</button>}
    {plan.parent_plan_id && <button type="button" className="quiet-button" disabled={!!busy || !!state.hold}
      onClick={()=>void state.recover(plan.parent_plan_id!)}>返回整批计划</button>}
    {cloud && state.canContinue && <div className="organize-agent">
      <button type="button" onClick={continueBatch}>继续预览剩余 {plan.remaining_count} 份</button>
      <p>另起一轮模型分析，只预览待继续的资料，不移动原件。</p>
    </div>}
    {(plan.previous_plan_id || plan.next_plan_id) && <div className="organize-agent">
      {plan.previous_plan_id && <button type="button" disabled={!!busy || !!state.hold}
        onClick={()=>void state.recover(plan.previous_plan_id!)}>返回上一批</button>}
      {plan.next_plan_id && <button type="button" disabled={!!busy || !!state.hold}
        onClick={()=>void state.recover(plan.next_plan_id!)}>查看下一批</button>}
    </div>}
    {cloud && !toPrepare && !plan.autonomous && !plan.manual && !plan.rejected && !requestedShare && !completed && !!items.length &&
      <div className="organize-agent">
        <button type="button" disabled={locked} onClick={()=>void preview(plan.prefix,{intelligent:true},items)}>让 Agent 按内容整理</button>
        <p>先预览。模型可读取目录名、标题和必要片段，归位时保留原名。</p>
      </div>}
    <ul>{items.map((item,index)=><Row key={item.file_id} item={item} index={index} state={state} plan={plan}
      classify={cloud&&!requestedShare&&!plan.manual?classify:undefined} disabled={locked || !!state.hold || requestedShare}/>)}</ul>
    {!plan.rejected && requestedShare && (!!unresolved.length || !!pending.length) && <div className="organize-decide">
      {share ? <>
        <p>确认后将处理 {eligible.length} 份原件，指定客户端将获得对应原文和关联笔记的读取权限。</p>
        <button type="button" className="primary" disabled={locked} onClick={()=>void execute(eligible,true)}>
          {pending.length?'核对已受理的共享':'确认归位并共享'}
        </button>
      </> : <p>仍有 {unresolved.length} 份原件未处理，无法直接共享。拒绝共享会取消余下计划，已完成的操作保持不变。</p>}
      {!pending.length && <button type="button" disabled={locked} onClick={()=>void reject()}>拒绝共享</button>}
    </div>}
    {!completed && !plan.manual && !plan.autonomous && !plan.rejected && !requestedShare && !!items.length && <details>
      <summary>其他预览选项</summary>
      <label>拟共享的客户端 ID
        <input type="text" value={client} disabled={locked} maxLength={64} autoComplete="off" onChange={e=>setClient(e.target.value)}/>
      </label>
      {client && !validClient && <p role="alert">只能使用英文字母、数字、下划线和连字符。</p>}
      <button type="button" disabled={locked || !validClient} onClick={()=>void preview(plan.prefix,{share_client_id:client.trim()},items)}>预览共享影响</button>
    </details>}
    <details>
      <summary>查看整理记录</summary>
      <p>计划号 {plan.plan_id}</p>
      <p>规则摘要 {plan.rule_digest}</p>
      {trace && <>
        <p>模型调用 {trace.model_calls} 次，发送 {trace.model_sends} 次，用时 {trace.elapsed_seconds} 秒。</p>
        {trace.model_calls>0 && <p>用量 {trace.usage==='unknown'?'未知':
          Object.entries(trace.usage).map(([key,n])=>key+' '+n).join(' · ') || '未知'}</p>}
      </>}
    </details>
  </>
}

export function OrganizationPanel({state,cloud,blocked,inline=false,compact=false,continueBatch,classify}:{
  state:Organization;cloud:boolean;blocked:boolean;inline?:boolean;compact?:boolean;continueBatch?:()=>void;classify?:Classify
}) {
  const {prefix,plan,busy,error,message,unknown,close,preview}=state
  const title=plan?.rejected?'计划已取消':plan?.items.some(i=>i.operation)?'整理结果':plan?.manual?'指定目标确认':
    plan?.autonomous?'按内容整理':'整理预览'
  return <fieldset className="organize-plan" disabled={blocked} aria-label="整理计划">
    <div className="organize-folder"><Icon name="folder" size={15}/><span>{prefix}</span>
      {!inline && !plan && <button type="button" className="quiet-button" disabled={!!busy || !!state.hold} onClick={close}>关闭</button>}
    </div>
    {busy && <p role="status">{busy}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {(message || state.hold) && <p role="status">{message || state.hold}</p>}
    {unknown && <button type="button" disabled={!!busy} onClick={()=>void state.recover(unknown)}>重新查询</button>}
    {plan && <details key={plan.plan_id} className="organize-items" open={!!state.hold || (!compact && plan.items.length<=3)}>
      <summary>{title} · {plan.items.length} 份原件</summary>
      <Result state={state} plan={plan} cloud={cloud} classify={classify} continueBatch={continueBatch ?? state.continueBatch}/>
      {!inline && !unknown && !plan.parent_plan_id && !plan.previous_plan_id && !plan.next_plan_id && canOrganize(prefix) &&
        <button type="button" disabled={!!busy || !!state.hold} onClick={()=>void preview(prefix,
          cloud && plan.autonomous?{intelligent:true}:{},plan.items.length ? plan.items : undefined)}>重新预览</button>}
    </details>}
  </fieldset>
}
