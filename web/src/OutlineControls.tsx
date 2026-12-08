import { ResizeHandle } from './ResizeHandle'
export function OutlineControls({open,onToggle,width,resize,id,label='目录'}:{
  open:boolean;onToggle():void;width:number;resize(value:number):void;id:string;label?:string
}) {
  return <>
    <button className="outline-toggle" type="button" aria-label={(open?'收起':'展开')+label} aria-expanded={open} aria-controls={id} onClick={onToggle}>{label}
      <span aria-hidden="true"> {open?'−':'+'}</span></button>
    {open && <ResizeHandle label="调整左侧阅读目录宽度" value={width} min={168} max={310} onChange={resize}/>}
  </>
}
