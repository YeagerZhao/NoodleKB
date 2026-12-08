import type { FixedSource } from './readerModel'
import { ApiError, request } from './api'

export type Scope = ({kind:'source'} & FixedSource) | {kind:'folder';folder:string} | {kind:'all'}
export type Tier = 'local' | 'fast' | 'enhanced'
export type Locator = {page?:number; line_start?:number; line_end?:number}
export type Evidence = FixedSource & {
  locator?:Locator; title?:string; relative_path?:string; text?:string; kind?:'PDF'|'MARKDOWN';
  note_id?:string;note_revision_id?:string;citation_id?:string
}
export type Answer = {claims:{text:string; citation_ids:string[]}[];citations:Evidence[];evidence_gaps:string[]}
export type DiscoverRequest = {query:string; scope:Scope; tier:Tier; target:'sources'|'notes';
  allow_query_cloud:boolean;allow_rerank_cloud:boolean;allow_generation_cloud?:boolean}
const headers={'Content-Type':'application/json'}
export const search = (body:DiscoverRequest, signal:AbortSignal) => request<{results:Evidence[]}>('/v1/workbench/search',
  {method:'POST',headers,body:JSON.stringify(body),signal:AbortSignal.any([signal,AbortSignal.timeout(45000)])})

export type ProgressStage='searching'|'reading'|'generating'|'verifying'
export type ConversationTransport = (body:DiscoverRequest, signal:AbortSignal,
  onProgress:(stage:ProgressStage)=>void)=>Promise<Answer>

/** POST-based progress-only SSE. No implicit replay, auto-retry, or simulated deltas. */
export const streamAnswer:ConversationTransport = async (body,signal,onProgress) => {
  const response=await fetch('/v1/workbench/ask',{
    method:'POST',credentials:'same-origin',cache:'no-store',headers:{...headers,Accept:'text/event-stream'},
    body:JSON.stringify(body),signal:AbortSignal.any([signal,AbortSignal.timeout(120000)]),
  })
  if (!response.ok) {
    const error=await response.json().catch(()=>({}))
    throw new ApiError(response.status,error.message || '问答暂不可用。',error.code)
  }
  if (!response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    throw new Error('没有收到有效的问答连接。请检查服务是否正常。')
  }
  return readAnswerStream(response.body, onProgress)
}

export async function readAnswerStream(stream:ReadableStream<Uint8Array>, onProgress:(stage:ProgressStage)=>void) {
  const reader=stream.getReader()
  const decoder=new TextDecoder('utf-8',{fatal:true})
  let buffer=''
  try {
    for (;;) {
      const chunk=await reader.read()
      if (chunk.done) break
      buffer+=decoder.decode(chunk.value,{stream:true})
      if (buffer.length>2*1024*1024) throw new Error('问答事件过大，未显示不完整结果。')
      for (let boundary=/\r?\n\r?\n/.exec(buffer); boundary; boundary=/\r?\n\r?\n/.exec(buffer)) {
        const lines=buffer.slice(0,boundary.index).split(/\r?\n/)
        buffer=buffer.slice(boundary.index+boundary[0].length)
        const name=lines.find(line=>line.startsWith('event:'))?.slice(6).trim()
        if (!name || !['progress','error','result'].includes(name)) continue
        const payload=JSON.parse(lines.filter(line=>line.startsWith('data:')).map(line=>line.slice(5).replace(/^ /,'')).join('\n'))
        if (name==='progress') {
          if (['searching','reading','generating','verifying'].includes(payload?.stage)) onProgress(payload.stage)
        } else if (name==='result') {
          if (!Array.isArray(payload?.claims) || !Array.isArray(payload?.citations) || !Array.isArray(payload?.evidence_gaps)) {
            throw new Error('回答未通过格式检查。')
          }
          return payload as Answer
        } else throw new ApiError(0,payload.message || '问答暂不可用。',payload.code)
      }
    }
    throw new Error('连接已中断，未收到完整回答。不会自动再次发送。')
  } finally {
    await reader.cancel().catch(()=>{})
    reader.releaseLock()
  }
}
