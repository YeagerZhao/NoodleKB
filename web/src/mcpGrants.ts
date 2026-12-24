import type {FixedSource} from './readerModel'

export const permissions = {
  sources: '搜索原文', notes: '搜索来源笔记', enhanced: '增强检索', edit: '提交改稿',
  generate: '看图与写作', publish: '发布新笔记', files: '管理项目文件', files_auto: '自动执行文件操作',
}
export type Permission = keyof typeof permissions
export const prerequisites: Partial<Record<Permission,Permission>> = {
  enhanced: 'sources', generate: 'sources', publish: 'generate', edit: 'notes', files_auto: 'files',
}
export type Client = {
  client_id:string; enabled:boolean; version:number
  capabilities:Permission[]; project_ids:string[]; grants:FixedSource[]
  allow_folders:string[]; deny_folders:string[]
}
export type AccessList = {
  clients:Client[]
  folders:string[]
  projects:{id:string;title:string;prefix:string}[]
  sources:(FixedSource & {path:string})[]
  pending:{id:string;client_id:string;kind:'files'|'edit'|'access';summary:string;details:string}[]
  events:{at:string;client_id:string;tool:string;action:string;result:string;duration_ms:number}[]
}

// Removing a parent also removes any dependent right, including indirect ones.
export function togglePermission(current:Permission[], key:Permission):Permission[] {
  if (!current.includes(key)) {
    const parent = prerequisites[key]
    return parent && !current.includes(parent) ? current : [...current,key]
  }
  const keep = (value:Permission):boolean => {
    const parent = prerequisites[value]
    return value !== key && (!parent || keep(parent))
  }
  return current.filter(keep)
}

export const grantKey = ({file_id,revision_id,view_id}:FixedSource) => JSON.stringify([file_id,revision_id,view_id])

function withinFolder(path:string,prefix:string) {
  return path.toLowerCase().startsWith(prefix.toLowerCase().replace(/\/+$/,'')+'/')
}

export function projectSources(sources:AccessList['sources'],prefix:string) {
  return sources.filter(source=>withinFolder(source.path,prefix))
}

export function folderRestriction(path:string,allow:string[],deny:string[]) {
  if(deny.some(prefix=>withinFolder(path,prefix)))return '已排除'
  if(allow.length&&!allow.some(prefix=>withinFolder(path,prefix)))return '不在允许目录'
  return ''
}

export function folderInput(value:string) {
  const path=value.trim().replace(/\\/g,'/').replace(/\/+$/,'')
  return path.length<=1024 && path.split('/').every(part=>part && part===part.trim() && !part.endsWith('.') &&
    !/[\u0000-\u001f<>:"|?*]/.test(part)) ? path : ''
}

// Project shortcuts pick a snapshot. Never serialize paths or derive new grants from a changed file.
export function selectGrants(current:FixedSource[], sources:FixedSource[], allow:boolean):FixedSource[] {
  const selected = new Map(current.map(item=>[grantKey(item),item]))
  for (const source of sources) {
    const {file_id,revision_id,view_id}=source
    if (allow) selected.set(grantKey(source),{file_id,revision_id,view_id})
    else selected.delete(grantKey(source))
  }
  return Array.from(selected.values())
}
