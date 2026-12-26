import { FindInArticle, useReadingPlace } from './ReadingTools'
import type { ReadingPlace } from './ReadingTools'
import { Icon } from './ui'
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { renderMarkdown } from './markdown'
import { jumpWithin, readingIndex, readRef } from './readerModel'
import type { Heading, Link, PdfDirectory } from './readerModel'

export type ArticleReference = Link
export type ArticleJump = {id?: string; line?: number; serial: number}
type Props = ReadingPlace & {
  finding?: boolean; closeFind?():void
  navId?:string; navOpen:boolean; setNavOpen(open:boolean):void
  markdown: string; label: string; hidden?: boolean; imageUrl?: (asset: string) => string; showOutline?: boolean
  jump?: ArticleJump; onCurrent?: (heading: Heading, manual: boolean) => void
  onReference?: (ref: ArticleReference) => void; onHeadings?: (headings: Heading[]) => void
}

export function ArticlePane({positions, positionKey, finding, closeFind, navId="reader-outline", navOpen, setNavOpen, markdown, label, hidden = false, imageUrl, showOutline = true, jump, onCurrent, onReference, onHeadings}: Props) {
  const body = useRef<HTMLDivElement>(null)
  useReadingPlace(body,{positions,positionKey},!hidden)
  const suppress = useRef(false)
  const follow = useRef(true)
  const last = useRef('')
  const pinned = useRef('')
  const lastJump = useRef<number | undefined>(undefined)
  const [active, setActive] = useState('')
  const [headings, setHeadings] = useState<Heading[]>([])
  const {html, headingLines} = useMemo(() => renderMarkdown(markdown, imageUrl), [markdown, imageUrl])
  const payload = useMemo(() => ({__html: html}), [html])
  const selectors = () => [...(body.current?.querySelectorAll<HTMLElement>('[data-heading]') || [])]
  const refs = useRef({onCurrent, onHeadings})
  refs.current = {onCurrent, onHeadings}

  useEffect(() => {
    const scope = body.current
    if (!scope) return
    follow.current = true
    last.current = ''
    pinned.current = ''
    const elements = selectors()
    const list = elements.map((node, index): Heading => ({
      id: node.dataset.heading!, title: node.textContent || '', depth: Number(node.tagName.slice(1)),
      line: elements.length === headingLines.length ? headingLines[index] : undefined, refs: [],
    }))
    let section: Heading | undefined
    for (const node of scope.querySelectorAll<HTMLElement>('[data-heading],button[data-source]')) {
      if (node.dataset.heading) section = list.find(item => item.id === node.dataset.heading)
      else if (node.dataset.source && section) {
        const ref = readRef(node.dataset.source)
        if (ref) section.refs.push(ref)
      }
    }
    setHeadings(list)
    refs.current.onHeadings?.(list)
    let frame = 0
    const measure = () => {
      frame = 0
      const selected = readingIndex(scope, elements)
      const heading = list.find(item => item.id === (pinned.current || selected?.dataset.heading))
      if (!heading || !scope.clientHeight) return
      const manual = !suppress.current
      if (heading.id !== last.current) {
        last.current = heading.id
        setActive(heading.id)
        refs.current.onCurrent?.(heading, manual)
      }
    }
    const schedule = () => { if (!frame) frame = requestAnimationFrame(measure) }
    const manual = () => { follow.current = true; suppress.current = false; pinned.current = '' }
    scope.addEventListener('scroll', schedule, {passive:true})
    for (const event of ['wheel', 'pointerdown', 'touchstart', 'keydown']) scope.addEventListener(event, manual, {passive:true})
    const resize = new ResizeObserver(() => {
      // Switching to split view reflows all preceding paragraphs and images.
      // Keep a selected heading in place until the reader scrolls manually.
      const anchor = pinned.current && elements.find(el=>el.dataset.heading===pinned.current)
      if (anchor && scope.clientHeight) jumpWithin(scope,anchor,suppress)
      schedule()
    })
    resize.observe(scope)
    if (scope.firstElementChild) resize.observe(scope.firstElementChild)
    schedule()
    return () => {
      resize.disconnect(); cancelAnimationFrame(frame)
      scope.removeEventListener('scroll', schedule)
      for (const event of ['wheel', 'pointerdown', 'touchstart', 'keydown']) scope.removeEventListener(event, manual)
    }
  }, [html, headingLines])

  useLayoutEffect(() => {
    if (!jump || !body.current || hidden || lastJump.current === jump.serial) return
    const entry = jump.id ? headings.find(h => h.id === jump.id)
      : headings.filter(h => h.line && jump.line && h.line <= jump.line).at(-1)
    if (jump.line && !entry && headings.length) {
      body.current.scrollTop=0
      pinned.current=''; lastJump.current=jump.serial
      return
    }
    const target = entry && selectors().find(el => el.dataset.heading === entry.id)
    if (target && entry) {
      lastJump.current = jump.serial
      pinned.current = entry.id; last.current = entry.id; jumpWithin(body.current, target, suppress); setActive(entry.id)
      refs.current.onCurrent?.(entry, false)
    }
  }, [jump, headings, hidden])
  return <div hidden={hidden} data-outline-open={navOpen} className={'reader-article' + (showOutline ? '' : ' no-outline')}>
    {showOutline&&<ReadingOutline {...{navOpen,hidden,navId,label,headings,active,follow,setNavOpen}} select={h=>{
      const node=selectors().find(el=>el.dataset.heading===h.id)
      if(!node||!body.current)return
      pinned.current=h.id;last.current=h.id;setActive(h.id)
      jumpWithin(body.current,node,suppress)
      refs.current.onCurrent?.(h,true)
    }}/>}
    <div className="article-text">
    {finding && closeFind && <FindInArticle key={markdown.length} scope={body} close={closeFind}
      onMove={()=>{suppress.current=false;pinned.current='';follow.current=true}}/>}
    <div className="markdown-scroll" aria-label={label} tabIndex={0} ref={body} onClick={event => {
      const element = (event.target as Element).closest<HTMLElement>('button[data-source]')
      const ref = element?.dataset.source && readRef(element.dataset.source)
      if (ref) onReference?.(ref)
    }}><article className="markdown" dangerouslySetInnerHTML={payload} /></div>
    </div>
  </div>
}

export function ReadingOutline({navOpen,hidden,navId,label,headings,active,follow,setNavOpen,select,targets}:{
  navOpen:boolean; hidden:boolean; navId:string; label:string; headings:Heading[]; active:string
  follow:{current:boolean}; setNavOpen(open:boolean):void; select(h:Heading):void; targets?:PdfDirectory['targets']
}){
  const outline = useRef<HTMLElement>(null)
  const [branches,setBranches]=useState<Record<string,{open:boolean; at:string|undefined}>>({})
  useEffect(() => {
    const nav = outline.current
    const current = nav?.querySelector<HTMLElement>('[aria-current="location"]')
    if (!nav || !current || !follow.current) return
    const item = current.getBoundingClientRect(), area = nav.getBoundingClientRect()
    if (item.top < area.top || item.bottom > area.bottom) nav.scrollTop += item.top - area.top - area.height * .33
  }, [active,navOpen])
  const chain:Heading[]=[]
  const rows=headings.map((h,i)=>{
    while(chain.length && chain.at(-1)!.depth>=h.depth) chain.pop()
    const parents=chain.map(item=>item.id), depth=chain.length
    chain.push(h)
    return {h,parents,depth,hasChildren:Boolean(headings[i+1] && headings[i+1].depth>h.depth)}
  })
  const activeParents=rows.find(({h})=>h.id===active)?.parents||[]
  const isOpen=(id:string,depth:number)=>{
    const branch=branches[id]
    if (activeParents.includes(id) && branch?.at!==active) return true
    return branch?.open ?? depth<2
  }
  const openRows=new Set(rows.filter(({h,depth})=>isOpen(h.id,depth)).map(({h})=>h.id))
  return <nav hidden={!navOpen} id={hidden ? undefined : navId} aria-label={label + '目录'} ref={outline} onWheel={() => {follow.current = false}}
      onTouchStart={() => {follow.current = false}} onPointerDown={() => {follow.current = false}} onKeyDown={() => {follow.current = false}}>
      <h2>目录</h2>{!headings.length && <p>没有可定位的标题。</p>}
      <ul className="outline-list">{rows.filter(({parents})=>parents.every(id=>openRows.has(id))).map(({h,depth,hasChildren})=>
        <li key={h.id} className="outline-entry" data-level={depth===0?'chapter':'section'}
          style={{paddingInlineStart:Math.min(depth,4)*9}}>
          {hasChildren ? <button className="outline-branch" type="button"
            aria-expanded={openRows.has(h.id)} aria-label={(openRows.has(h.id)?'折叠 ':'展开 ')+h.title}
            onClick={()=>setBranches(previous=>({...previous,[h.id]:{open:!openRows.has(h.id),at:active}}))}>
            <Icon name={openRows.has(h.id)?'down':'chevronRight'} size={15}/></button>
          : <span className="outline-branch-spacer" aria-hidden="true"/>}
          <button type="button" className="outline-link" disabled={!!targets&&!targets[h.id]}
            title={targets&&!targets[h.id]?'没有可核对的原文页码':undefined}
            aria-current={active===h.id?'location':undefined} onClick={()=>{
            follow.current=true
            select(h)
            if(window.innerWidth<=820)setNavOpen(false)
          }}>{h.title}{targets&&<small>{targets[h.id]?
            (targets[h.id].chapter?'本章 ':'')+'第 '+targets[h.id].page+' 页':'暂无页码'}</small>}</button>
        </li>)}</ul>
  </nav>
}
