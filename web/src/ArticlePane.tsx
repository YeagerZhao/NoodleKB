import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { renderMarkdown } from './markdown'
import { jumpWithin, readingIndex, readRef } from './readerModel'
import type { Link } from './readerModel'

type Heading = { id: string; title: string; depth: number; line?: number; refs: Link[] }
export type ArticleReference = Link & {lineEnd?: number}
export type ArticleJump = {id?: string; line?: number; serial: number}
type Props = {
  markdown: string; label: string; hidden?: boolean; imageUrl?: (asset: string) => string; showOutline?: boolean
  jump?: ArticleJump; onCurrent?: (heading: Heading, manual: boolean) => void
  onReference?: (ref: ArticleReference) => void; onHeadings?: (headings: Heading[]) => void
}

export function ArticlePane({markdown, label, hidden = false, imageUrl, showOutline = true, jump, onCurrent, onReference, onHeadings}: Props) {
  const body = useRef<HTMLDivElement>(null)
  const outline = useRef<HTMLElement>(null)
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
    const resize = new ResizeObserver(schedule)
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
    const entry = jump.id ? headings.find(h => h.id === jump.id) : headings.find(h => h.line === jump.line)
    const target = entry && selectors().find(el => el.dataset.heading === entry.id)
    if (target && entry) {
      lastJump.current = jump.serial
      pinned.current = entry.id; last.current = entry.id; jumpWithin(body.current, target, suppress); setActive(entry.id)
      refs.current.onCurrent?.(entry, false)
    }
  }, [jump, headings, hidden])
  useEffect(() => {
    const nav = outline.current
    const current = nav?.querySelector<HTMLElement>('[aria-current="location"]')
    if (!nav || !current || !follow.current) return
    const item = current.getBoundingClientRect(), area = nav.getBoundingClientRect()
    if (item.top < area.top || item.bottom > area.bottom) nav.scrollTop += item.top - area.top - area.height * .33
  }, [active])
  return <div hidden={hidden} className={'reader-article' + (showOutline ? '' : ' no-outline')}>
    {showOutline && <nav aria-label={label + '目录'} ref={outline} onWheel={() => {follow.current = false}}
      onTouchStart={() => {follow.current = false}} onPointerDown={() => {follow.current = false}} onKeyDown={() => {follow.current = false}}>
      <h2>目录</h2>{!headings.length && <p>没有可定位的标题。</p>}
      {headings.map(h => <button key={h.id} aria-current={active === h.id ? 'location' : undefined}
        style={{paddingInlineStart: Math.max(0, h.depth - 1) * 9 + 6}} onClick={() => {
          const node = selectors().find(el => el.dataset.heading === h.id)
          if (!node || !body.current) return
          follow.current = true
          pinned.current = h.id; last.current = h.id; setActive(h.id)
          jumpWithin(body.current, node, suppress)
          refs.current.onCurrent?.(h, true)
        }}>{h.title}</button>)}
    </nav>}
    <div className="markdown-scroll" aria-label={label} tabIndex={0} ref={body} onClick={event => {
      const element = (event.target as Element).closest<HTMLElement>('button[data-source]')
      const ref = element?.dataset.source && readRef(element.dataset.source)
      if (ref) {
        const lineEnd = ref.kind === 'line' ? Number(element?.dataset.source?.match(/&line_end=(\d+)$/)?.[1]) : undefined
        onReference?.({...ref, lineEnd: lineEnd || undefined})
      }
    }}><article className="markdown" dangerouslySetInnerHTML={payload} /></div>
  </div>
}
