import { useState } from 'react'
import { request } from './api'
import type { Generation, NoteDigest, Preview } from './api'

type Range = {start_page:number; end_page:number}
type Chapter = Range & {title:string}
type Exclusion = Range & {reason:string}
type BookPreview = Preview & {
  pending_ranges?:Exclusion[]
  chapter_candidates?:{page:number;title:string}[]
}
export type BookRequest = {
  source_file_id:string; output_dir:string; idempotency_key:string; preview_hash:string
  outputs:Chapter[]; exclusions:Exclusion[]; allow_visual_cloud:boolean
}
export type BookCounts = {total:number; saved:number}
export type BookProgress = BookCounts & {
  output_dir:string; exclusions:Exclusion[]; restart_blocked?:string
  chapters:(Chapter & {output_id:string;state:string;error_code?:string;note_id?:string;revision_id?:string})[]
}

function post<T>(path:string, body:unknown, signal:AbortSignal) {
  return request<T>('/v1/note-generation/'+path, {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal,
  })
}
export const previewBook = (id:string,signal:AbortSignal) =>
  post<BookPreview>('preview',{source_file_id:id,document_kind:'book'},signal)
export const submitBook = (body:BookRequest) =>
  post<Generation & {book:BookProgress}>('book',body,AbortSignal.timeout(15000))

type Row = Range & {kind:'chapter'|'exclude'|'undecided';text:string}
function outline(preview:BookPreview):Row[] {
  const rows:Row[] = preview.outputs.map(({title,start_page,end_page})=>({kind:'chapter',text:title,start_page,end_page}))
  for (const {start_page,end_page} of preview.pending_ranges || []) {
    // Even front matter is a user decision, never an implicit exclusion.
    rows.push({kind:'undecided',text:'',start_page,end_page})
  }
  if (!rows.length) rows.push({kind:'chapter',text:'',start_page:1,end_page:preview.page_count})
  return rows.sort((a,b)=>a.start_page-b.start_page)
}

function check(rows:Row[],pages:number) {
  let next=1, count=0
  for (const row of rows) {
    if (row.start_page!==next || !Number.isInteger(row.end_page) || row.end_page<next || row.end_page>pages)
      return '请从第 '+next+' 页开始按页码顺序划分，不能重叠或漏页。'
    if (row.kind==='undecided') return '请决定第 '+next+'–'+row.end_page+' 页是单独成章还是跳过。'
    if (!row.text.trim()) return '请填写第 '+next+'–'+row.end_page+' 页的'+(row.kind==='chapter'?'章节名称。':'跳过原因。')
    if (row.kind==='chapter') count++
    next=row.end_page+1
  }
  if (next<=pages) return '第 '+next+'–'+pages+' 页尚未分配。'
  if (count<2) return '请至少划分两章。单篇笔记可选择课件或论文。'
  if (count>128 || rows.length-count>128) return '最多可生成 128 章、跳过 128 段。'
  return ''
}

export function BookForm({preview,folder,cloud,disabled,onSubmit}:{
  preview:BookPreview;folder:string;cloud:boolean;disabled:boolean;onSubmit(body:BookRequest):void
}) {
  const [rows,setRows]=useState(()=>outline(preview))
  const [directory,setDirectory]=useState(folder)
  const [approved,setApproved]=useState(false)
  const issue=check(rows,preview.page_count)
  const count=rows.filter(row=>row.kind==='chapter').length
  function edit(index:number,...replacement:Row[]) {
    setApproved(false)
    setRows([...rows.slice(0,index),...replacement,...rows.slice(index+1)])
  }
  function submit() {
    if (!cloud || disabled || issue || !approved || !directory.trim()) return
    const outputs:Chapter[]=[], exclusions:Exclusion[]=[]
    for (const {kind,text,start_page,end_page} of rows) {
      if (kind==='chapter') outputs.push({title:text.trim(),start_page,end_page})
      else exclusions.push({reason:text.trim(),start_page,end_page})
    }
    onSubmit({source_file_id:preview.source.file_id,output_dir:directory.trim(),preview_hash:preview.preview_hash,
      idempotency_key:crypto.randomUUID(),outputs,exclusions,allow_visual_cloud:cloud})
  }
  if (preview.page_count<2) return <p>这份 PDF 只有一页，无法按章生成。</p>
  return <form className="book-form" onSubmit={e=>{e.preventDefault();submit()}}>
    <label>保存目录（库内相对路径）<input value={directory} required maxLength={4000}
      onChange={e=>{setDirectory(e.target.value);setApproved(false)}}/></label>
    <p>共 {preview.page_count} 页，按 PDF 实际页码划分。每章单独保存为 chapter-001.md、chapter-002.md 等，不覆盖已有笔记。</p>
    {!preview.outputs.length && <p>没有识别到完整目录。请用“拆分”划出各章，再填写名称和页码。</p>}
    {!!preview.chapter_candidates?.length && <details><summary>参考目录（待核实）</summary>
      {preview.chapter_candidates.map(({page,title},i)=><p key={i}>第 {page} 页 · {title}</p>)}</details>}
    <ol className="book-ranges" aria-label="全书页码分配">
      {rows.map((row,i)=>{
        const label='第 '+(i+1)+' 段'
        const middle=Math.floor((row.start_page+row.end_page)/2)
        return <li key={i}>
          <select aria-label={label+'用途'} value={row.kind} onChange={e=>edit(i,{...row,kind:e.target.value as Row['kind'],text:''})}>
            {row.kind==='undecided' && <option value="undecided">待决定</option>}
            <option value="chapter">生成</option><option value="exclude">跳过</option>
          </select>
          <label>从<input aria-label={label+'起页'} type="number" required min={1} max={preview.page_count} value={row.start_page||''}
            onChange={e=>edit(i,{...row,start_page:Number(e.target.value)})}/></label>
          <label>至<input aria-label={label+'末页'} type="number" required min={1} max={preview.page_count} value={row.end_page||''}
            onChange={e=>edit(i,{...row,end_page:Number(e.target.value)})}/></label>
          <input aria-label={label+(row.kind==='exclude'?'跳过原因':'章节名称')} required maxLength={row.kind==='chapter'?200:300}
            disabled={row.kind==='undecided'} placeholder={row.kind==='exclude'?'跳过原因':'章节名称'} value={row.text}
            onChange={e=>edit(i,{...row,text:e.target.value})}/>
          <button type="button" disabled={row.start_page<1 || row.end_page<=row.start_page}
            onClick={()=>edit(i,{...row,end_page:middle},{kind:'chapter',text:'',start_page:middle+1,end_page:row.end_page})}>拆分</button>
          <button type="button" disabled={rows.length<2} onClick={()=>edit(i)}>移除</button>
        </li>
      })}
    </ol>
    <button type="button" onClick={()=>{setRows(outline(preview));setApproved(false)}}>恢复预览</button>
    {issue ? <p role="status">{issue}</p> :
      <label><input type="checkbox" checked={approved} onChange={e=>setApproved(e.target.checked)}/>
        已核对 {count} 章、跳过 {rows.length-count} 段及保存目录，允许逐章调用模型并保存。</label>}
    <button className="primary" type="submit" disabled={!cloud || disabled || !!issue || !approved || !directory.trim()}>按章生成</button>
  </form>
}

export function bookLabel(book:BookCounts,state:string) {
  const status=state==='QUEUED'?'已受理':state==='FAILED'?'未完成':state==='RUNNING'?'生成中':
    state==='CANCELLED'?'已取消':book.saved===book.total?'完成':'回执不全'
  return '全书'+status+' · 已保存 '+book.saved+'/'+book.total+' 章'
}

export function Chapters({book,read,reason,stale}:{
  book:BookProgress;read(note:NoteDigest):void;reason(code:string):string;stale:boolean
}) {
  return <div className="book-results">
    <small>保存目录 · {book.output_dir}</small>
    {book.saved>0 && <small>模型可能漏掉条件或混淆对象。打开生成的笔记，点「更多 → 出处页」核对原文。</small>}
    <ol aria-label="各章保存结果">{book.chapters.map(row=>{
      const {note_id,revision_id,title}=row
      return <li key={row.output_id} aria-current={row.state==='RUNNING'&&!stale?'step':undefined}>
        <span>{title} <small>第 {row.start_page}–{row.end_page} 页</small></span>
        {note_id&&revision_id ? <button type="button" onClick={()=>read({note_id,revision_id,title})}>打开已保存笔记</button> :
          row.error_code ? <span className="error">{reason(row.error_code)} <small>{row.error_code}</small></span> :
          <small>{row.state==='RUNNING'?(stale?'上次正在处理':'正在处理'):row.state==='COMPLETED'?'缺少保存回执':'待处理'}</small>}
      </li>
    })}</ol>
    {!!book.exclusions.length && <details><summary>已跳过 {book.exclusions.length} 段</summary>
      {book.exclusions.map(row=><p key={row.start_page}>第 {row.start_page}–{row.end_page} 页 · {row.reason}</p>)}</details>}
  </div>
}
