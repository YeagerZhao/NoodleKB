import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { GlobalWorkerOptions } from 'pdfjs-dist/legacy/build/pdf.mjs'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import worker from 'pdfjs-dist/legacy/build/pdf.worker.min.mjs?url'
import { openPdfBytes } from './pdfBytes'
import { jumpWithin, readingIndex } from './readerModel'
GlobalWorkerOptions.workerSrc = worker

function PdfPage({pdf, page, ratio}: {pdf: PDFDocumentProxy; page: number; ratio:number}) {
  const box = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const [visible, setVisible] = useState(false)
  const [error, setError] = useState(false)
  useEffect(() => {
    if (!box.current) return
    const observer = new IntersectionObserver(([entry]) => { setVisible(entry.isIntersecting) },
      {root: box.current.closest('.pdf-scroll'), rootMargin: '65% 0px'})
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [])
  useEffect(() => {
    if (!visible) return
    let gone = false
    let cancel: (() => void) | undefined
    pdf.getPage(page).then(value => {
      const viewport = value.getViewport({scale: 1.4})
      if (gone || !canvas.current) return
      const target = canvas.current
      target.width = Math.ceil(viewport.width); target.height = Math.ceil(viewport.height)
      const task = value.render({canvas: target, viewport})
      cancel = () => task.cancel()
      return task.promise
    }).catch(() => {if (!gone) setError(true)})
    return () => {gone = true; cancel?.()}
  }, [pdf, page, visible])
  return <div className="pdf-page" ref={box} data-page={page}>
    <span>第 {page} 页</span>
    <div className="pdf-sheet" style={{aspectRatio: ratio}}>
      {visible && <canvas aria-label={'PDF 第 ' + page + ' 页'} ref={canvas} />}
      {error && <p role="alert">这一页无法渲染。</p>}
    </div>
  </div>
}
export function PdfPane({url, jump, onCurrent, onCount}: {
  url: string; jump?: {page: number; serial: number}; onCurrent(page: number, manual: boolean): void; onCount?(count: number): void
}) {
  const [pdf, setPdf] = useState<PDFDocumentProxy>()
  const [ratio,setRatio] = useState(.77)
  const [error, setError] = useState(false)
  const area = useRef<HTMLDivElement>(null)
  const suppressed = useRef(false)
  const active = useRef(0)
  const frame = useRef(0)
  const callback = useRef(onCount); callback.current = onCount
  useEffect(() => {
    const controller = new AbortController()
    let close: (() => Promise<void>) | undefined
    const fail = () => {
      if (controller.signal.aborted) return
      setError(true); setPdf(undefined)
      controller.abort(); void close?.().catch(()=>{})
    }
    openPdfBytes(url,controller,fail).then(({task}) => {
      if (controller.signal.aborted) return task.destroy()
      close = () => task.destroy()
      return task.promise.then(async doc => {
        const viewport = (await doc.getPage(1)).getViewport({scale:1})
        if (!controller.signal.aborted) { setRatio(viewport.width/viewport.height); setPdf(doc); callback.current?.(doc.numPages) }
      })
    }).catch(fail)
    return () => {
      controller.abort(); cancelAnimationFrame(frame.current); void close?.().catch(()=>{})
    }
  }, [url])
  useLayoutEffect(() => {
    if (!area.current || !pdf || !jump) return
    const target = area.current.querySelector<HTMLElement>('[data-page="' + jump.page + '"]')
    if (target) jumpWithin(area.current, target, suppressed)
  }, [jump, pdf])
  const manual = () => {suppressed.current = false}
  return <div className="pdf-scroll" aria-label="PDF 原文" tabIndex={0} ref={area}
    onPointerDown={manual} onTouchStart={manual} onWheel={manual} onKeyDown={manual} onScroll={() => {
      cancelAnimationFrame(frame.current)
      frame.current = requestAnimationFrame(() => {
        const root = area.current
        if (!root) return
        const current = Number(readingIndex(root,[...root.querySelectorAll<HTMLElement>('[data-page]')])?.dataset.page)
        if (Number.isInteger(current) && active.current !== current) {
          active.current = current; onCurrent(current, !suppressed.current)
        }
      })
    }}>
    {error ? <p role="alert">无法读取固定版本 PDF。请确认权限和原文版本。</p>
      : pdf ? Array.from({length:pdf.numPages}, (_,index) => <PdfPage key={index} pdf={pdf} page={index + 1} ratio={ratio}/>)
      : <p role="status">正在加载固定 PDF…</p>}
  </div>
}
