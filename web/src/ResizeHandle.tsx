import { useRef } from 'react'

export function ResizeHandle({label,value,min,max,onChange,reverse=false}:{
  label:string;value:number;min:number;max:number;onChange(value:number):void;reverse?:boolean
}) {
  const drag=useRef<{x:number;width:number}|null>(null)
  const update=(n:number)=>onChange(Math.max(min,Math.min(max,n)))
  const sign=reverse?-1:1
  return <div className="split-handle" role="separator" aria-label={label} aria-orientation="vertical"
    aria-valuemin={min} aria-valuemax={max} aria-valuenow={value} tabIndex={0}
    onPointerDown={e=>{if(e.button!==0)return; e.preventDefault(); e.currentTarget.focus();drag.current={x:e.clientX,width:value};e.currentTarget.setPointerCapture(e.pointerId)}}
    onPointerMove={e=>{if(drag.current && e.currentTarget.hasPointerCapture(e.pointerId))update(drag.current.width+(e.clientX-drag.current.x)*sign)}}
    onLostPointerCapture={()=>{drag.current=null}}
    onKeyDown={e=>{if(e.key==='ArrowLeft')update(value-16*sign)
      else if(e.key==='ArrowRight')update(value+16*sign)
      else if(e.key==='Home')update(min)
      else if(e.key==='End')update(max)
      else return
      e.preventDefault()
    }}/>
}
