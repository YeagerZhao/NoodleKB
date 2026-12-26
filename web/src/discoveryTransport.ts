import type { FixedSource } from './readerModel'
import { request } from './api'

export type Scope = ({kind:'source'} & FixedSource) | {kind:'folder';folder:string} | {kind:'all'}
export type Tier = 'local' | 'fast' | 'enhanced'
export type Locator = {page?:number; line_start?:number; line_end?:number; note_line?:number}
export type Evidence = FixedSource & {
  openCurrent?:boolean
  locator?:Locator; title?:string; relative_path?:string; text?:string; kind?:'PDF'|'MARKDOWN';
  source_stale?:boolean; note_id?:string;note_revision_id?:string;heading?:string;citation_id?:string
}
export type DiscoverRequest = {query:string; scope:Scope; tier:Tier; target:'sources'|'notes';
  allow_query_cloud:boolean;allow_rerank_cloud:boolean;allow_generation_cloud?:boolean}
const headers={'Content-Type':'application/json'}
export const search = (body:DiscoverRequest, signal:AbortSignal) => request<{results:Evidence[]}>('/v1/workbench/search',
  {method:'POST',headers,body:JSON.stringify(body),signal:AbortSignal.any([signal,AbortSignal.timeout(45000)])})
