import { useEffect, useRef, useState } from 'react'
import { ApiError, request } from './api'

const base='/v1/workbench/organization'
const slot='noodlekb.organization.plan'
export const inbox='00_inbox'
export function canOrganize(folder:string) {
  return /^(?:00_inbox|sources)(?:\/|$)/i.test(folder) && !/(^|\/)(notes|\.noodle|\.{1,2})(\/|$)/i.test(folder)
}

export function continueIntent(text:string) {
  return /^(?:请)?(?:帮我|给我)?继续整理(?:剩余(?:资料|文件|原件))?[。！!]*$/.test(text.replace(/\s+/g,''))
}

// This only routes a short command. The server decides whether it can act.
// In particular, “整理成笔记” stays in the existing generation flow.
export function organizationIntent(text:string, inPlan:boolean) {
  if (!text || text.length>96 || /[\r\n“”"「」]|笔记|小节|摘要|引用|问答|举例|怎么|如何|为什么|什么意思/.test(text)) return false
  const command=text.replace(/\s+/g,'')
  if (continueIntent(command)) return true
  if (inPlan && /执行|归位|运行|应用|共享|拒绝|取消|放弃|预览|确认|放入|归到|放到|移到|移至|分到|指定|目标|按内容|分类|整理|归档|计划/.test(command)) return true
  return /整理|归位|归档|分类|移动|分拣|收纳|计划/.test(command) &&
    /收件箱|待整理区|00_inbox|sources|文件|资料|原件|当前目录|这个目录/i.test(command)
}

export type PlanItem = {
  file_id:string
  revision_id:string|null
  view_id:string|null
  from_path:string
  to_path:string|null
  status:'ready'|'clarify'|'conflict'|'keep'|'suggested'
  code?:string
  reason:string
  create_folder?:boolean
  child_plan_id?:string
  rule_id?:string|null
  note_count:number
  share_client_id?:string|null
  affected_notes?:{note_id:string;revision_id:string;title:string}[]
  operation?:{operation_id:string;state:'COMPLETED'|'CONFLICT'|'NEEDS_REVIEW'|'PREPARED';error_code?:string|null}
}
export type Plan = {
  plan_id:string
  prefix:string
  rule_digest:string
  skill_version?:number
  items:PlanItem[]
  manual?:boolean
  autonomous?:boolean
  destinations?:string[]
  parent_plan_id?:string
  previous_plan_id?:string
  next_plan_id?:string
  remaining_count?:number
  rejected?:boolean
  trace?:{model_calls:number;model_sends:number;usage:Record<string,number>|'unknown';stop:string;elapsed_seconds:number}
}
type Reply={action:'preview'|'execute'|'assign'|'reject'|'clarify'|'unhandled';message:string;plan?:Plan}

const endpoint=(id:string)=>base+'/plans/'+encodeURIComponent(id)
function post<T>(url:string,data:unknown,signal:AbortSignal) {
  return request<T>(url,{signal,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)})
}

export function trackOrganization(id?:string) {
  try {
    if (id) sessionStorage.setItem(slot,id)
    else sessionStorage.removeItem(slot)
  } catch { /* The open plan is still usable without cross-reload recovery. */ }
}

export function useOrganization(owner:boolean,refresh:()=>void) {
  const [prefix,setPrefix]=useState('')
  const [plan,setPlan]=useState<Plan>()
  const [busy,setBusy]=useState('')
  const [error,setError]=useState('')
  const [message,setMessage]=useState('')
  const [unknown,setUnknown]=useState('')
  const active=useRef<AbortController|null>(null)
  // A read-only preview may be replaced. A prepared operation or unresolved
  // sharing decision must keep its original recovery ID and scope.
  // A child's projected receipt can only be resumed with its own plan ID.
  const prepared=plan?.items.filter(i=>i.operation?.state==='PREPARED') ?? []
  const pending=prepared.filter(i=>!i.child_plan_id)
  const childPending=!!prepared.length && !pending.length
  const sharing=plan && !plan.rejected && plan.items.some(i=>i.share_client_id && !i.operation)
  const hold=pending.length ? '请先核对本计划已受理的操作。' :
    childPending ? '请打开待核对的单项计划，在原计划内恢复操作。' :
    sharing ? '请先核对共享影响，确认或拒绝这次共享。' : ''
  const canContinue=!!plan?.autonomous && !plan.manual && !plan.rejected && !plan.next_plan_id && !hold && !busy &&
    !plan.items.some(i=>i.share_client_id || i.operation?.state==='NEEDS_REVIEW') && (plan.remaining_count ?? 0)>0

  // Persist the opaque plan ID before sending. Refresh and reconnection can
  // only query the same plan, never replay a move or a sharing decision.
  async function run(id:string,folder:string,label:string,task:(signal:AbortSignal)=>Promise<Reply>,retainBatch=false) {
    if (!owner || active.current) return true
    const controller=new AbortController()
    active.current=controller
    setBusy(label);setError('');setMessage('')
    trackOrganization(id)
    try {
      const reply=await task(controller.signal)
      if (controller.signal.aborted) return true
      if (reply.action==='unhandled') {
        trackOrganization(plan?.plan_id)
        return false
      }
      const result=reply.plan
      setPrefix(result?.prefix || folder)
      setMessage(reply.action==='execute' && result ? '' : reply.message)
      setUnknown('')
      if (result) {
        setPlan(result)
        trackOrganization(result.plan_id)
        if (result.items.some(item=>item.operation)) refresh()
      } else {
        if (folder!==plan?.prefix) setPlan(undefined)
        trackOrganization(folder===plan?.prefix ? plan.plan_id : undefined)
      }
    } catch(e) {
      if (controller.signal.aborted) return true
      setPrefix(folder)
      if (e instanceof ApiError && e.status>=400 && e.status<500 &&
          (e.status!==404 || (retainBatch && plan)) && e.code!=='ORGANIZATION_PLANNING') {
        setError(e.message)
        if (retainBatch && plan && e.status!==401 && e.status!==403) {
          // A refused continuation or navigation must not erase the source batch.
          trackOrganization(plan.plan_id)
        } else if (e.status===409 && e.code==='ORGANIZATION_ASSIGN' && plan && !plan.rejected && folder===plan.prefix) {
          // A refused correction never created a child. Preserve the original batch on reload.
          setError(e.message+' 当前仍为原计划，请重新选择目标。')
          trackOrganization(plan.plan_id)
        } else if ([401,403].includes(e.status) || id!==plan?.plan_id || folder!==plan.prefix) {
          setPlan(undefined);setUnknown('');trackOrganization()
        }
      } else {
        setPlan(undefined);setUnknown(id)
        setError(e instanceof ApiError && e.code==='ORGANIZATION_PLANNING' ? e.message :
          '还没有查到整理回执。请重新查询，避免重复操作。')
      }
    } finally {
      if (active.current===controller) {active.current=null;setBusy('')}
    }
    return true
  }
  function recover(id:string) {
    return run(id,prefix || '上次计划','正在核对原计划…',async signal=>({
      action:'preview',message:'',plan:await request<Plan>(endpoint(id),{signal})
    }),true)
  }
  useEffect(()=>{
    if (!owner) return
    let id=''
    try { id=sessionStorage.getItem(slot) || '' } catch { /* Storage disabled. */ }
    if (/^[a-f0-9-]{36}$/i.test(id)) {
      setPrefix('上次计划')
      void recover(id)
    }
    return ()=>{active.current?.abort();active.current=null}
  },[owner])

  function preview(folder:string,options:{intelligent:true;share_client_id?:never}|{intelligent?:never;share_client_id?:string}={}) {
    if (!owner || !canOrganize(folder) || active.current || hold) return
    const id=crypto.randomUUID()
    setPrefix(folder);setPlan(undefined);setUnknown('')
    const label=options.intelligent?'Agent 正在查看目录和资料，规划归属…':
      options.share_client_id?'正在核对共享影响…':'正在按本地规则检查文件名…'
    return run(id,folder,label,async signal=>({
      action:'preview',message:'',plan:await post<Plan>(base+'/preview',{request_id:id,prefix:folder,...options},signal)
    }))
  }
  function command(text:string,folder:string,cloud=false) {
    const words=text.replace(/\s+/g,'')
    if (hold) {
      if (!prepared.length && /^(?:请)?(?:帮我|给我)?(?:取消|拒绝|放弃)(?:本次|这次|这个|刚才的?)?(?:整理|归档|共享|计划)(?:计划|操作)?[。！!]*$/.test(words)) {
        return reject()
      }
      setMessage(hold)
      return true
    }
    if (continueIntent(words)) {
      if (active.current) return true
      if (plan?.next_plan_id) return recover(plan.next_plan_id)
      if (!plan || !canContinue || !cloud) {
        if (!plan) setPrefix('请先预览')
        setMessage(!cloud?'本次登录未授权模型，无法继续按内容分类。':
          plan?'当前计划没有可继续预览的资料。':'请先打开一份有待继续资料的整理计划。')
        return true
      }
      const request_id=crypto.randomUUID()
      return run(request_id,plan.prefix,'正在预览剩余资料，原件不会移动…',signal=>
        post<Reply>(base+'/agent',{request_id,text,prefix:plan.prefix,plan_id:plan.plan_id},signal),true)
    }
    const namedInbox=/收件箱|待整理区|00_inbox/i.test(words)
    const namedSources=/sources/i.test(words)
    const currentFolder=/当前目录|这个目录|当前文件夹|这个文件夹/.test(words)
    // Explicit paths and conflicting locations must never be widened to the
    // entire inbox, sources tree or a previous plan.
    if (/[\\/]/.test(words) || (namedInbox && namedSources) ||
        (currentFolder && (namedInbox || namedSources || !canOrganize(folder)))) {
      setPrefix('请选择目录');setPlan(undefined);setError('');trackOrganization()
      setMessage('请在资料库打开要整理的文件夹，再说“整理当前目录”。可选 00_inbox、sources 或其子目录。')
      return true
    }
    const request_id=crypto.randomUUID()
    const scope=currentFolder ? folder : namedInbox ? inbox : namedSources ? 'sources' : canOrganize(prefix) ? prefix : undefined
    const current=plan && scope===plan.prefix ? plan.plan_id : undefined
    const existing=current && /执行|取消|拒绝|放弃|应用|运行|上次|刚才/.test(text)
    return run(existing ? current : request_id,scope || inbox,'正在核对整理请求…',signal=>
      post<Reply>(base+'/agent',{request_id,text,prefix:scope,plan_id:current},signal))
  }
  function execute(items:PlanItem[],confirmShare=false) {
    if (!plan || plan.rejected || !items.length || (sharing && !confirmShare)) return
    if (childPending || items.some(i=>i.child_plan_id || (pending.length && !pending.includes(i)))) return
    const id=plan.plan_id
    return run(id,prefix,'正在逐项核对原件和目标…',async signal=>({
      action:'execute',message:'',plan:await post<Plan>(endpoint(id)+'/execute',{
        file_ids:items.map(item=>item.file_id),confirm_share:confirmShare
      },signal)
    }))
  }
  function assign(file_id:string,destination:string,filename?:string) {
    if (!plan || plan.rejected || hold) return
    const id=crypto.randomUUID()
    return run(id,prefix,'正在核对指定目录…',async signal=>({
      action:'assign',message:'',plan:await post<Plan>(endpoint(plan.plan_id)+'/assign',{request_id:id,file_id,destination,filename},signal)
    }))
  }
  function reject() {
    if (!plan || plan.rejected || prepared.length) return
    return run(plan.plan_id,prefix,'正在取消本次计划…',async signal=>({
      action:'reject',message:'',plan:await request<Plan>(endpoint(plan.plan_id)+'/reject',{method:'POST',signal})
    }))
  }
  function close() {
    if (active.current || hold) return false
    setPrefix('');setError('');setMessage('');setPlan(undefined);setUnknown('');trackOrganization()
    return true
  }
  return {prefix,plan,busy,error,message,unknown,hold,pending,childPending,canContinue,recover,preview,execute,assign,reject,command,close}
}
export type Organization = ReturnType<typeof useOrganization>
