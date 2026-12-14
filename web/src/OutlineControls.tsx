import { Icon } from './ui'

export function OutlineControls({open,onToggle,id,label='目录'}:{
  open:boolean;onToggle():void;id:string;label?:string
}) {
  const action = (open?'收起':'展开')+label
  return <button className="outline-toggle" type="button" aria-label={action} title={action}
    aria-expanded={open} aria-controls={id} onClick={onToggle}>
    <Icon name="panel"/>{label}
  </button>
}
