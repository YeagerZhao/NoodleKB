import type { ReactNode } from 'react'

const paths = {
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
