import { useEffect, useState, type ReactNode } from 'react'

// A narrow window uses temporary panels. Returning to desktop restores each choice.
export function useSidebar(breakpoint: number) {
  const [media] = useState(() => window.matchMedia(`(max-width: ${breakpoint}px)`))
  const [compact, setCompact] = useState(media.matches)
  const [desktopOpen, setDesktopOpen] = useState(true)
  const [mobileOpen, setMobileOpen] = useState(false)
  useEffect(() => {
    function change() {
      setCompact(media.matches)
      setMobileOpen(false)
    }
    media.addEventListener('change', change)
    return () => media.removeEventListener('change', change)
  }, [media])
  return compact ? [mobileOpen, setMobileOpen, true] as const : [desktopOpen, setDesktopOpen, false] as const
}

const paths = {
  graph: <><circle cx="6" cy="6" r="3"/><circle cx="18" cy="10" r="3"/><circle cx="8" cy="19" r="3"/><path d="m9 7 6 2M7 9l1 7m2 1 6-5"/></>,
  history: <><path d="M3 12a9 9 0 1 0 2-6L3 8m0-5v5h5M12 7v5l4 2"/></>,
  chevronLeft: <path d="m15 6-6 6 6 6"/>,
  chevronRight: <path d="m9 6 6 6-6 6"/>,
  rightPanel: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/></>,
  panel: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/></>,
  plus: <path d="M5 12h14M12 5v14"/>,
  send: <path d="M12 20V4m-7 7 7-7 7 7"/>,
  note: <><path d="M4 4h16v11l-5 5H4z"/><path d="M15 20v-5h5M8 9h8m-8 4h3"/></>,
  down: <path d="m6 9 6 6 6-6"/>,
  upRight: <path d="M6 18 18 6M7 6h11v11"/>,
  sync: <path d="M4 10a8 8 0 0 1 14-4l2 3m0-5v5h-5M20 14a8 8 0 0 1-14 4l-2-3m0 5v-5h5"/>,
  settings: <path d="M3 8h6m4 0h8M3 16h10m4 0h4M9 5v6h4V5zM13 13v6h4v-6z"/>,
  exit: <path d="M10 4H4v16h6m-1-8h12m-5-5 5 5-5 5"/>,
  search: <><circle cx="10.8" cy="10.8" r="6"/><path d="m15 15 4.5 4.5"/></>,
  chat: <path d="M4 5.5h16v10H9l-5 4V5.5Z"/>,
  folder: <path d="M3 7h6l2 2h10v10H3z"/>,
  file: <><path d="M6 3.5h8l4 4V20H6z"/><path d="M14 3.5V8h4M9 12h6m-6 4h6"/></>,
  book: <><path d="M12 6.5c-2.5-2-5.8-2.5-9-1.4V18c3.2-1.2 6.5-.6 9 1.5 2.5-2.1 5.8-2.7 9-1.5V5.1c-3.2-1.1-6.5-.6-9 1.4Z"/><path d="M12 7v12"/></>,
  close: <path d="m6 6 12 12M18 6 6 18"/>,
  arrow: <path d="M4 12h15m-5-5 5 5-5 5"/>,
  check: <path d="m5 12 4 4L19 6"/>,
  spark: <><path d="M12 3c.9 5.7 3.3 8.1 9 9-5.7.9-8.1 3.3-9 9-.9-5.7-3.3-8.1-9-9 5.7-.9 8.1-3.3 9-9Z"/><path d="M20 2v4m-2-2h4"/></>,
  back: <path d="M20 12H5m5 5-5-5 5-5"/>,
} satisfies Record<string, ReactNode>

export function Icon({name, size = 17, className}: {name: keyof typeof paths; size?: number; className?: string}) {
  return <svg className={className} width={size} height={size} viewBox="0 0 24 24" fill="none"
    stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"
    focusable="false" aria-hidden="true">{paths[name]}</svg>
}

type Tone = 'plain' | 'success' | 'warning' | 'error' | 'active'
export function Status({tone='plain', children, className}: {tone?: Tone; children: ReactNode; className?: string}) {
  return <span className={'ui-status ui-status--'+tone+(className?' '+className:'')}>{children}</span>
}

export function Segmented<T extends string>({label, value, onChange, options, className}: {
  label: string; value:T; onChange(value:T):void; options: readonly {value:T;label:ReactNode;disabled?:boolean}[]; className?:string
}) {
  return <div className={'ui-segmented'+(className?' '+className:'')} role="group" aria-label={label}>
    {options.map(item=><button key={item.value} type="button" aria-pressed={value===item.value}
      disabled={item.disabled} onClick={()=>onChange(item.value)}>{item.label}</button>)}
  </div>
}
