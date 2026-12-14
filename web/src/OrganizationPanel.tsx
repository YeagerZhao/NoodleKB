import { useState } from 'react'
import { canOrganize } from './organization'
import type { Organization, Plan, PlanItem } from './organization'
import { Icon, Status } from './ui'
import './organization.css'

const labels={ready:'可归位',clarify:'待澄清',conflict:'冲突',keep:'保留',suggested:'建议'}
const states={COMPLETED:'已归位',CONFLICT:'冲突',NEEDS_REVIEW:'需核对',PREPARED:'待核对'}
const folders={'sources/courses':'课程','sources/papers':'论文','sources/books':'书籍','sources/projects':'项目'}

function Row({item,index,assign,disabled,rejected}:{
  item:PlanItem;index:number;assign:Organization['assign'];disabled:boolean;rejected?:boolean
}) {
  const suggestion=item.status==='suggested' && item.to_path?.split('/').slice(0,-1).join('/')
  const [destination,setDestination]=useState(suggestion || '')
  const op=item.operation
  const status=op ? states[op.state] : rejected ? '已取消' : labels[item.status]
  const canAssign=!op && ['clarify','conflict','suggested'].includes(item.status)
  return <li>
    <div className="organize-name">
      <strong>{index+1}. {item.from_path}</strong>
      <Status tone={op?.state==='COMPLETED'?'success':!op && item.status==='ready'?'active':
        !op && item.status==='keep'?'plain':'warning'}>{status}</Status>
    </div>
    {item.to_path && <div className="organize-target"><Icon name="arrow" size={14}/><span>{item.to_path}</span></div>}
    <p>{item.reason}</p>
    {op?.error_code && <p className="error">{op.error_code}</p>}
    {item.share_client_id && item.status==='ready' && <div className="organize-share">
      <strong>{op?.state==='COMPLETED'?'已共享给':rejected?'已放弃共享给':'拟共享给'} {item.share_client_id}</strong>
      <p>原文修订 {item.revision_id}</p>
      <p>涉及 {new Set(item.affected_notes?.map(n=>n.note_id)).size} 篇来源笔记，共 {item.affected_notes?.length ?? 0} 个版本</p>
      {item.affected_notes?.map(n=><p key={n.revision_id}>{n.title} · 修订 {n.revision_id}</p>)}
    </div>}
    {canAssign && !disabled && <div className="organize-assign">
      <select value={destination} aria-label={'指定目标目录 '+item.from_path} onChange={e=>setDestination(e.target.value)}>
        <option value="">指定目标目录</option>
        {Object.entries(folders).map(([value,label])=>
          <option key={value} value={value}>{label} · {value}</option>)}
      </select>
      <button type="button" disabled={!destination} onClick={()=>void assign(item.file_id,destination)}>预览目标</button>
    </div>}
    <details>
      <summary>{op ? '查看操作回执' : '查看依据与版本'}</summary>
      {op && <p>操作号 {op.operation_id}</p>}
      {item.rule_id && <p>规则 {item.rule_id}</p>}
      <p>原文修订 {item.revision_id || '未核实'}</p>
      {!item.share_client_id && <p>共享范围不变 · 关联笔记 {item.note_count} 篇</p>}
    </details>
  </li>
}

function Result({state,plan,cloud}:{state:Organization;plan:Plan;cloud:boolean}) {
  const [client,setClient]=useState('')
  const {busy,preview,execute,reject,assign}=state
  const {items,trace}=plan
  const done=items.filter(item=>item.operation?.state==='COMPLETED').length
  const pending=items.filter(item=>item.operation?.state==='PREPARED')
  const ready=items.filter(item=>item.status==='ready' && !item.operation)
  const eligible=pending.length ? pending : ready
  const share=eligible.some(item=>item.share_client_id)
  const requestedShare=items.some(item=>item.share_client_id)
  const unresolved=items.filter(item=>item.share_client_id && !item.operation)
  const validClient=/^[A-Za-z0-9_-]{1,64}$/.test(client.trim())
  const completed=items.some(item=>item.operation)
  const locked=!!busy || !!plan.rejected
  const title=plan.rejected?(done?'余下计划已取消':'计划已取消'):completed?'整理结果':plan.manual?'指定目标确认':'整理预览'
  return <>
    <h3 role="status">{title} · {items.length} 份原件</h3>
    {!items.length ? <p>这里没有已登记的原件。请检查目录或从首页同步资料。</p> :
      completed ? <p>已归位 {done} 份，未完成 {items.length-done} 份。</p> :
      !plan.rejected && <p>可归位 {ready.length} 份，尚未移动文件。</p>}
    {!!pending.length && <p className="organize-share">有 {pending.length} 份已受理，需从原计划核对进度。</p>}
    {!plan.rejected && !!eligible.length && !share &&
      <button type="button" className="primary" disabled={locked} onClick={()=>void execute(eligible)}>
        {pending.length?'恢复待核对项':plan.manual?'确认归位到指定目录':'执行可归位项'}（{eligible.length}）
      </button>}
    <ul>{items.map((item,index)=><Row key={item.file_id} item={item} index={index} assign={assign}
      rejected={plan.rejected} disabled={locked || !!pending.length || requestedShare}/>)}</ul>
    {!plan.rejected && requestedShare && (!!unresolved.length || !!pending.length) && <div className="organize-decide">
      {share ? <>
        <p>确认后将处理 {eligible.length} 份原件，指定客户端将获得对应原文和关联笔记的读取权限。</p>
        <button type="button" className="primary" disabled={locked} onClick={()=>void execute(eligible,true)}>
          {pending.length?'核对已受理的共享':'确认归位并共享'}
        </button>
      </> : <p>仍有 {unresolved.length} 份原件未处理，无法直接共享。拒绝共享会取消余下计划，已完成的操作保持不变。</p>}
      {!pending.length && <button type="button" disabled={locked} onClick={()=>void reject()}>拒绝共享</button>}
    </div>}
    {!completed && !plan.manual && !plan.rejected && !requestedShare && !!items.length && <details>
      <summary>其他预览选项</summary>
      {cloud && <button type="button" disabled={locked} onClick={()=>void preview(plan.prefix,{intelligent:true})}>
        用已授权模型分析内容
      </button>}
      <label>拟共享的客户端 ID
        <input type="text" value={client} disabled={locked} maxLength={64} autoComplete="off" onChange={e=>setClient(e.target.value)}/>
      </label>
      {client && !validClient && <p role="alert">只能使用英文字母、数字、下划线和连字符。</p>}
      <button type="button" disabled={locked || !validClient} onClick={()=>void preview(plan.prefix,{share_client_id:client.trim()})}>预览共享影响</button>
    </details>}
    <details>
      <summary>查看整理记录</summary>
      <p>计划号 {plan.plan_id}</p>
      <p>规则摘要 {plan.rule_digest}</p>
      {trace && <>
        <p>模型调用 {trace.model_calls} 次，发送 {trace.model_sends} 次，用时 {trace.elapsed_seconds} 秒。</p>
        {trace.model_calls>0 && <p>用量 {trace.usage==='unknown'?'未知':
          Object.entries(trace.usage).map(([key,n])=>key+' '+n).join(' · ') || '未知'}</p>}
        {trace.stop && <p>停止原因 {trace.stop}</p>}
      </>}
    </details>
  </>
}

export function OrganizationPanel({state,cloud}:{state:Organization;cloud:boolean}) {
  const {prefix,plan,busy,error,message,unknown,close,preview}=state
  return <>
    <section className="agent-context" aria-label="原件整理">
      <div className="context-bar">
        <strong>整理原件</strong>
        <button type="button" className="quiet-button" disabled={!!busy || !!state.hold} onClick={close}>
          <Icon name="back" size={14}/>返回对话
        </button>
      </div>
      <div className="organize-folder"><Icon name="folder" size={15}/><span>{prefix}</span>
        {!unknown && canOrganize(prefix) && <button type="button" disabled={!!busy || !!state.hold} onClick={()=>void preview(prefix)}>重新预览</button>}
      </div>
    </section>
    <div className="discover-thread-area">
      <section className="discover-thread organize-plan" tabIndex={0} aria-label="整理计划" key={plan?.plan_id}>
        {busy && <p role="status">{busy}</p>}
        {error && <p className="error" role="alert">{error}</p>}
        {(message || state.hold) && <p role="status">{message || state.hold}</p>}
        {unknown && <button type="button" disabled={!!busy} onClick={()=>void state.recover(unknown)}>重新查询</button>}
        {plan && <Result state={state} plan={plan} cloud={cloud}/>}
      </section>
    </div>
  </>
}
