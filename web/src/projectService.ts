import { request } from './api'

export type Project = {id:string;workspace:string;name:string;prefix:string;path?:string;allow_moves?:boolean}
export type ProjectPlan = {
  phase:'suggest'|'confirm'
  items:{path:string;folder?:string;reason:string}[]
  notices:string[]
  inventory?:string
}
export type Thread = {thread_id:string;title:string;updated_at:string}
export type RunItem = {
  path:string;file_id?:string;revision_id?:string;view_id?:string;from_path?:string
  parse:string;organization:string;indexed:boolean;vectors:number;chunks:number;code?:string
  suggestion?:string;reason?:string;message?:string
}
export type ProjectRun = {
  id:string;project_id:string;state:string;stage:string;action:string;organize:boolean;items:RunItem[]
  summary:{total:number;moved:number;ready:number;indexed:number;parsed:number;pending:number}
  errors:{code:string;message:string;relative_path?:string}[];unsupported?:number
  withdrawn?:{file_id:string;relative_path:string}[]
  stage_seconds?:Record<string,number>
}
export type Removed = {file_id:string; revision_id:string; path:string}
export type ChangeResult = {state:string;path:string;notes?:number;digest?:string;run?:ProjectRun}
type FileChange = {request_id:string; allow_cloud:boolean} & (
  {action:'import';filename:string;content_base64:string} |
  {action:'restore'|'remove';file_id:string;revision_id:string;confirm?:boolean;preview_digest?:string}
)

const base='/v1/workbench/projects'
export const projectPath=(id:string)=>base+'/'+encodeURIComponent(id)
const post=(body:unknown)=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
export const projectsApi={
  list:(signal:AbortSignal)=>request<{projects:Project[]}>(base,{signal}),
  open:(directory:string)=>request<Project>(base,post({directory})),
  pickFolder:()=>request<{path:string|null}>(base+'/pick-folder',{method:'POST'}),
  permissions:(id:string,allow_moves:boolean)=>request<Project>(projectPath(id)+'/permissions',{
    ...post({allow_moves}),method:'PUT'
  }),
  threads:(id:string|undefined,signal:AbortSignal)=>request<{threads:Thread[]}>(
    '/v1/workbench/chat/threads'+(id?'?'+new URLSearchParams({project_id:id}):''),{signal}),
  runs:(id:string,signal:AbortSignal)=>request<{runs:ProjectRun[]}>(projectPath(id)+'/runs',{signal}),
  report:(id:string,run:string,signal:AbortSignal)=>request<ProjectRun>(
    projectPath(id)+'/runs/'+encodeURIComponent(run), {signal:AbortSignal.any([signal,AbortSignal.timeout(12000)])}),
  prepare:(id:string,body:{request_id:string;action:'preview'|'prepare'|'resume';allow_cloud:boolean;organize?:boolean;run_id?:string})=>
    request<ProjectRun>(projectPath(id)+'/runs',post(body)),
  change:(id:string,body:FileChange)=>request<ChangeResult>(projectPath(id)+'/files',post(body)),
  removed:(id:string,signal:AbortSignal)=>request<{removed:Removed[]}>(projectPath(id)+'/files',{signal}),
}

const selected='noodlekb.selected-project'
export function rememberedProject() {
  try {return sessionStorage.getItem(selected) || ''} catch {return ''}
}
export function rememberProject(id?:string) {
  try {
    if (id) sessionStorage.setItem(selected,id)
    else sessionStorage.removeItem(selected)
  } catch { /* The current workspace remains usable without browser storage. */ }
}
export const failureText=(e:unknown)=>e instanceof Error ? e.message : '连接工作台失败，请重试。'
