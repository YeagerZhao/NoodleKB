import {useLayoutEffect,useRef} from 'react'
import {PerspectiveCamera,Vector3} from 'three'
import {OrbitControls} from 'three/addons/controls/OrbitControls.js'
import type {MapNode} from './KnowledgeMap'
import {placeLabels,spatialLayout,type Network} from './spatialLayout'
import {Icon} from './ui'
import './spatialGraph.css'

type Props={
  network:Network;topic:string;members:Set<string>;focus:string
  select:(id:string)=>void;read:(node:MapNode)=>void
}
type Command='in'|'out'|'home'|'left'|'right'|'up'|'down'
const keys:Record<string,Command>={ArrowLeft:'left',ArrowRight:'right',ArrowUp:'up',ArrowDown:'down',
  '+':'in','=':'in','-':'out',Home:'home'}

// The three-dimensional scene is projected into the same native buttons as the
// rest of the workbench. No WebGL context, texture atlas or perpetual render loop.
function mountScene(stage:HTMLDivElement,network:Network) {
  const camera=new PerspectiveCamera(44,1,.01,200)
  const controls=new OrbitControls(camera,stage)
  controls.rotateSpeed=.65
  controls.screenSpacePanning=true
  const elements=Array.from(stage.querySelectorAll<HTMLButtonElement>('[data-node-id]'))
  const lines=Array.from(stage.querySelectorAll<SVGLineElement>('line'))
  const vertices=elements.map(button=>{
    const id=button.dataset.nodeId!
    const name=button.querySelector<HTMLElement>('.spatial-name')!
    const radius=parseFloat(button.querySelector<HTMLElement>('.spatial-sphere')!.style.width)/2
    const priority={topic:0,note:1,source:2}[network.nodes.get(id)!.kind]
    return {button,id,name,radius,priority,position:new Vector3(),screen:new Vector3(),w:0,h:0,gap:0}
  }).sort((a,b)=>a.priority-b.priority)
  const byId=new Map(vertices.map(v=>[v.id,v]))
  const edges=network.edges.map((edge,i)=>({line:lines[i],a:byId.get(edge.origin)!,b:byId.get(edge.target)!}))
  let width=0,height=0,frame=0,distance=0
  function render(){
    frame=0
    camera.updateMatrixWorld()
    for(const vertex of vertices){
      const {button,position,screen}=vertex
      screen.copy(position).project(camera)
      const depth=distance/position.distanceTo(camera.position)
      const x=(screen.x+1)*width/2,y=(1-screen.y)*height/2
      screen.x=x;screen.y=y
      button.style.transform='translate3d('+x+'px,'+y+'px,0) translate(-50%,-50%)'
      const scale=Math.min(1.45,Math.max(.56,depth))
      vertex.gap=Math.max(25,vertex.radius*scale+10)
      button.style.setProperty('--perspective',String(scale))
      button.style.zIndex=String(Math.round(100*depth))
      button.style.visibility=screen.z>1||screen.z< -1?'hidden':''
    }
    const places=placeLabels(vertices.map(v=>({x:v.screen.x,y:v.screen.y,width:v.w,height:v.h,gap:v.gap})),width,height)
    for(const [i,{name}] of vertices.entries()){
      const pos=places[i]
      name.classList.toggle('unplaced',!pos)
      name.style.transform=pos?'translate('+pos.x+'px,'+pos.y+'px)':''
    }
    for(const {line,a,b} of edges){
      line.setAttribute('x1',String(a.screen.x));line.setAttribute('y1',String(a.screen.y))
      line.setAttribute('x2',String(b.screen.x));line.setAttribute('y2',String(b.screen.y))
      line.style.visibility=a.screen.z>1||b.screen.z>1?'hidden':''
    }
  }
  function schedule(){if(!frame)frame=requestAnimationFrame(render)}
  function fit(){
    // The dialog stays mounted while reading. Preserve the camera on return.
    if(!stage.clientWidth||!stage.clientHeight||(stage.clientWidth===width&&stage.clientHeight===height))return
    width=stage.clientWidth;height=stage.clientHeight
    const points=spatialLayout(network,width<height||width<360)
    const center=new Vector3(),span=new Vector3()
    for(const axis of ['x','y','z'] as const){
      const values=points.map(p=>p[axis])
      center[axis]=(Math.min(...values)+Math.max(...values))/2
      span[axis]=Math.max(1,Math.max(...values)-Math.min(...values))
    }
    camera.aspect=width/height
    const tangent=Math.tan(camera.fov*Math.PI/360)
    // Fit the initial projection to the actual reading area on each axis.
    // Preserve the simulated depth for parallax when the camera orbits.
    distance=Math.max(8,span.z*2.65)
    const density=Math.min(1,Math.sqrt(points.length/7))
    const dx=(width-Math.min(255,width*.23))*density/span.x
    const dy=(height-Math.min(122,height*.26))*density/span.y
    for(const v of vertices){
      v.w=v.name.offsetWidth
      v.h=v.name.offsetHeight
    }
    for(const point of points){
      const p=byId.get(point.id)!.position.copy(point).sub(center)
      const unit=2*tangent*(distance-p.z)/height
      p.x*=dx*unit
      p.y*=dy*unit
    }
    camera.far=distance*8
    camera.updateProjectionMatrix()
    camera.position.set(0,0,distance)
    controls.target.set(0,0,0)
    controls.minDistance=.33*distance
    controls.maxDistance=distance*2.25
    controls.maxTargetRadius=distance*.65
    controls.update()
    controls.saveState()
    schedule()
  }
  const observer=new ResizeObserver(fit)
  observer.observe(stage)
  controls.addEventListener('change',schedule)
  fit()

  // Drag a node in the plane parallel to the screen at its existing depth.
  // Changes are local to this view, never edits to the graph.
  let drag:{pointer:number;x:number;y:number;position:Vector3;start:Vector3;active:boolean}|undefined
  function start(event:PointerEvent){
    if(event.pointerType==='touch'||event.button!==0||!event.isPrimary)return
    event.stopPropagation()
    const button=event.currentTarget as HTMLButtonElement
    const position=byId.get(button.dataset.nodeId!)!.position
    drag={pointer:event.pointerId,x:event.clientX,y:event.clientY,position,
      start:position.clone().project(camera),active:false}
    button.setPointerCapture(event.pointerId)
  }
  // Let OrbitControls see both fingers, even when one lands on a label.
  // Restore the original target after OrbitControls captures a tap on the stage.
  function touch(event:PointerEvent){
    if(event.pointerType==='touch'&&event.isPrimary){
      const button=(event.target as Element).closest<HTMLButtonElement>('[data-node-id]')
      button?.setPointerCapture(event.pointerId)
    }
  }
  function move(event:PointerEvent){
    if(!drag||event.pointerId!==drag.pointer)return
    const dx=event.clientX-drag.x,dy=event.clientY-drag.y
    if(!drag.active&&Math.hypot(dx,dy)<6)return
    drag.active=true
    drag.position.copy(drag.start)
    drag.position.x+=2*dx/width
    drag.position.y-=2*dy/height
    drag.position.unproject(camera)
    schedule()
  }
  let dragged=false
  function finish(){dragged=!!drag?.active;drag=undefined}
  function click(event:MouseEvent){
    if(event.detail&&dragged){
      event.preventDefault()
      event.stopPropagation()
    }
    dragged=false
  }
  function cancel(){drag=undefined}
  for(const button of elements)button.addEventListener('pointerdown',start)
  stage.addEventListener('pointerdown',touch)
  stage.addEventListener('pointermove',move)
  stage.addEventListener('pointerup',finish)
  stage.addEventListener('pointercancel',cancel)
  stage.addEventListener('click',click,true)
  return {
    command(action:Command){
      switch(action){
        case 'in': controls.dollyIn(.82); break
        case 'out': controls.dollyOut(.82); break
        case 'left': controls.rotateLeft(.22); break
        case 'right': controls.rotateLeft(-.22); break
        case 'up': controls.rotateUp(.18); break
        case 'down': controls.rotateUp(-.18); break
        case 'home': controls.reset();width=0;fit();break
      }
    },
    dispose(){
      observer.disconnect()
      controls.removeEventListener('change',schedule)
      controls.dispose()
      cancelAnimationFrame(frame)
      for(const button of elements)button.removeEventListener('pointerdown',start)
      stage.removeEventListener('pointerdown',touch)
      stage.removeEventListener('pointermove',move)
      stage.removeEventListener('pointerup',finish)
      stage.removeEventListener('pointercancel',cancel)
      stage.removeEventListener('click',click,true)
    }
  }
}

const names={note:'笔记',topic:'共享主题',source:'原文'}
function label(node:MapNode){
  if(node.kind==='source'){
    const name=node.title.split('/').pop()!
    return /\.pdf$/i.test(name)?'PDF 原文':name
  }
  return node.title
}

export default function SpatialGraph({network,topic,members,focus,select,read}:Props){
  const stage=useRef<HTMLDivElement>(null)
  const scene=useRef<ReturnType<typeof mountScene>|null>(null)
  useLayoutEffect(()=>{
    const mounted=mountScene(stage.current!,network)
    scene.current=mounted
    return ()=>{mounted.dispose();scene.current=null}
  },[network])
  const nodes=[...network.nodes.values()]
  return <div className="constellation-window spatial-view" role="group" aria-label="三维笔记关系图">
    <div className="spatial-legend">
      {(['topic','note','source'] as const).map(kind=>nodes.some(n=>n.kind===kind)&&
        <span key={kind}><i className={'dot-'+kind}/>{names[kind]}</span>)}
    </div>
    <div ref={stage} className="spatial-stage" onKeyDown={event=>{
      if(event.altKey||event.ctrlKey||event.metaKey)return
      if(Object.hasOwn(keys,event.key)){
        event.preventDefault()
        scene.current?.command(keys[event.key])
      }
    }}>
      <div className="spatial-orbit" tabIndex={0} role="group" aria-label="方向键旋转，加减键缩放，Home 重置视角"/>
      <svg className="spatial-lines" aria-hidden="true">
        {network.edges.map(e=><line key={e.origin+'-'+e.target+'-'+e.relation} data-relation={e.relation}
          className={!topic?'':e.target===topic?'is-member':'is-muted'}/>)}
      </svg>
      {nodes.map(node=>{
        const isTopic=node.kind==='topic',member=members.has(node.id)
        const selected=topic===node.id
        const degree=network.adjacent.get(node.id)?.size||1
        return <button type="button" data-node-id={node.id} key={node.id}
          className={'spatial-node key-'+node.kind+(member?' is-member':topic&&!selected?' is-muted':'')}
          aria-current={focus===node.id||undefined} aria-pressed={isTopic?selected:undefined}
          aria-label={(isTopic?'高亮主题 ':'打开'+names[node.kind]+' ')+node.title}
          title={node.title} disabled={!isTopic&&!node.evidence}
          onClick={()=>isTopic?select(selected?'':node.id):read(node)}>
          <span className="spatial-sphere" style={{width:(node.kind==='source'?14:isTopic?38:29)+Math.min(16,3*Math.sqrt(degree-1))}}/>
          <span className="spatial-name">{label(node)}{!isTopic&&!node.evidence&&'（待准备）'}</span>
        </button>
      })}
    </div>
    <div className="spatial-controls" role="group" aria-label="视角">
      <button type="button" aria-label="放大" title="放大" onClick={()=>scene.current?.command('in')}><Icon name="plus"/></button>
      <button type="button" aria-label="缩小" title="缩小" onClick={()=>scene.current?.command('out')}>
        <svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14" stroke="currentColor" strokeWidth="1.7"/></svg>
      </button>
      <button type="button" aria-label="重置视角" title="重置视角" onClick={()=>scene.current?.command('home')}><Icon name="sync"/></button>
    </div>
  </div>
}
