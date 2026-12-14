import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { RefObject } from 'react'
import { Icon } from './ui'

export type ReadingPlace = {positions?:Map<string,number>; positionKey?:string}

// Only the open workbench holds offsets. Never cache file bodies or local file names.
export function useReadingPlace(area:RefObject<HTMLDivElement|null>, {positions,positionKey}:ReadingPlace, visible:boolean) {
  useLayoutEffect(()=>{
    const el=area.current
    if (!visible || !el || !positions || !positionKey) return
    const ratio=positions.get(positionKey)
    if (ratio !== undefined) el.scrollTop=ratio*(el.scrollHeight-el.clientHeight)
    const record=()=>{
      if (!el.clientHeight || el.scrollHeight<=el.clientHeight) return
      positions.set(positionKey,el.scrollTop/(el.scrollHeight-el.clientHeight))
    }
    el.addEventListener('scroll',record,{passive:true})
    return ()=>el.removeEventListener('scroll',record)
  },[area,positions,positionKey,visible])
}

export function PageJump({current,count,jump}:{current:number;count:number;jump(page:number):void}) {
  const [value,setValue]=useState<string>()
  return <form className="page-jump" onSubmit={event=>{
    event.preventDefault()
    jump(Number(value ?? current))
    setValue(undefined)
  }}>
    <input type="number" required aria-label="跳至 PDF 页码" min={1} max={count} value={value??current}
      onFocus={event=>event.currentTarget.select()} onChange={event=>setValue(event.currentTarget.value)}
      onKeyDown={event=>{if(event.key==='Escape')setValue(undefined)}}/>
    <span> / {count}</span><button type="submit" aria-label="跳转到指定页" title="跳转到指定页"><Icon name="arrow" size={15}/></button>
  </form>
}

// Search rendered text only. Keep Markdown and its clickable references unmodified.
export function FindInArticle({scope,close,onMove}:{
  scope:RefObject<HTMLDivElement|null>;close():void;onMove():void
}) {
  const [query,setQuery]=useState('')
  const [index,setIndex]=useState(0)
  const [hits,setHits]=useState<Range[]>([])
  const move=useRef(onMove)
  move.current=onMove
  useEffect(()=>{
    const root=scope.current, text=query.trim()
    const matches:Range[]=[]
    if (root && text) {
      const nodes=document.createTreeWalker(root,NodeFilter.SHOW_TEXT)
      const pattern=new RegExp(text.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'),'giu')
      for(let node=nodes.nextNode();node && matches.length<1000;node=nodes.nextNode()){
        for(const match of (node.nodeValue||'').matchAll(pattern)){
          const range=document.createRange()
          range.setStart(node,match.index); range.setEnd(node,match.index+match[0].length)
          matches.push(range)
          if (matches.length===1000) break
        }
      }
    }
    setHits(matches);setIndex(0)
  },[query,scope])
  useEffect(()=>{
    const root=scope.current, hit=hits[index]
    if (!root || !hit) return
    move.current()
    root.scrollTop+=hit.getBoundingClientRect().top-root.getBoundingClientRect().top-root.clientHeight*.28
    if ('highlights' in CSS && typeof Highlight!=='undefined') {
      CSS.highlights.set('reader-match',new Highlight(hit))
      return ()=>{CSS.highlights.delete('reader-match')}
    }
    const selection=window.getSelection()
    selection?.removeAllRanges()
    selection?.addRange(hit)
    return ()=>{if(selection?.rangeCount && selection.getRangeAt(0)===hit)selection.removeAllRanges()}
  },[scope,hits,index])
  function next(delta:number) {
    if(hits.length)setIndex(value=>(value+delta+hits.length)%hits.length)
  }
  return <div className="reader-find" role="search" onKeyDown={event=>{
    if (event.key==='Escape') close()
    if (event.key==='Enter' && !event.nativeEvent.isComposing && event.target instanceof HTMLInputElement) {
      event.preventDefault()
      next(event.shiftKey?-1:1)
    }
  }}>
    <input autoFocus type="search" aria-label="查找正文" placeholder="查找正文" value={query}
      onChange={event=>setQuery(event.currentTarget.value)}/>
    <span role="status">{query.trim() && (hits.length ? (index+1)+'/'+hits.length+(hits.length===1000?'+':'') : '无匹配')}</span>
    <button type="button" aria-label="上一处" disabled={!hits.length} onClick={()=>next(-1)}><Icon name="chevronLeft"/></button>
    <button type="button" aria-label="下一处" disabled={!hits.length} onClick={()=>next(1)}><Icon name="chevronRight"/></button>
    <button type="button" aria-label="关闭查找" onClick={close}><Icon name="close"/></button>
  </div>
}
