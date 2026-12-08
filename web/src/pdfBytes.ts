import { getDocument, PDFDataRangeTransport } from 'pdfjs-dist/legacy/build/pdf.mjs'

const MIME = 'application/vnd.noodlekb.pdf-bytes'
const base = new URL(import.meta.env.BASE_URL + 'pdfjs-support/', location.href).href
const support = {wasmUrl:base+'wasm/', cMapUrl:base+'cmaps/', cMapPacked:true,
  standardFontDataUrl:base+'standard_fonts/', enableXfa:false}
const CHUNK = 64 * 1024
const bytesRead = (url: string, signal: AbortSignal, span?: string, etag?: string) => fetch(url,{
  headers: {'Accept': MIME, ...(span ? {Range:span} : {}), ...(etag ? {'If-Range':etag} : {})},
  credentials:'same-origin', cache:'no-store', redirect:'error', signal,
})
function requireBinary(response: Response) {
  if (response.headers.get('Content-Type') !== MIME) throw new Error('Reader did not receive its fixed byte stream.')
}
export async function openPdfBytes(url:string, controller: AbortController, onError:()=>void) {
  const signal = controller.signal
  const first = await bytesRead(url,signal,'bytes=0-'+(CHUNK-1))
  if (first.status === 204) {
    // Some download integrations intercept Range. Retry only the byte route
    // in the original Noodle Agent full-fetch mode; never bypass access errors.
    const full = await bytesRead(url,signal)
    if (full.status !== 200) throw new Error('Failed to read PDF.')
    requireBinary(full)
    const data = new Uint8Array(await full.arrayBuffer())
    return {task:getDocument({...support,data})}
  }
  if (first.status !== 206) throw new Error('Failed to read fixed PDF range.')
  requireBinary(first)
  const match = /^bytes 0-(\d+)\/(\d+)$/.exec(first.headers.get('Content-Range') || '')
  const fingerprint = first.headers.get('ETag')
  if (!match || !fingerprint || !/^"[a-f0-9]{64}"$/.test(fingerprint)) throw new Error('Invalid PDF range metadata.')
  const initial = new Uint8Array(await first.arrayBuffer())
  const length = Number(match[2])
  if (!Number.isSafeInteger(length) || initial.length !== Number(match[1])+1 ||
      initial.length !== Math.min(length,CHUNK)) throw new Error('Invalid PDF range length.')
  if (initial.length === length) return {task:getDocument({...support,data:initial})}

  class ReaderTransport extends PDFDataRangeTransport {
    override requestDataRange(begin: number, end: number) {
      void bytesRead(url,signal,'bytes='+begin+'-'+(end-1),fingerprint!).then(async response=>{
        requireBinary(response)
        if (response.status !== 206 || response.headers.get('ETag') !== fingerprint ||
            response.headers.get('Content-Range') !== 'bytes '+begin+'-'+(end-1)+'/'+length) {
          throw new Error('PDF range changed or access was revoked.')
        }
        const data = new Uint8Array(await response.arrayBuffer())
        if (data.length !== end-begin) throw new Error('Incomplete PDF range.')
        if (!signal.aborted) this.onDataRange(begin,data)
      }).catch(()=>{if (!signal.aborted) onError()})
    }
    override abort() {controller.abort()}
  }
  return {task:getDocument({...support,range:new ReaderTransport(length,initial), rangeChunkSize:CHUNK,
    disableStream:true, disableAutoFetch:true})}
}
