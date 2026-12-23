import {forceCollide,forceLink,forceSimulation} from 'd3-force-3d'
import type {layoutGraph} from './projectGraphLayout'

export type Network=ReturnType<typeof layoutGraph>
type Point={id:string;x:number;y:number;z:number}
type Spring={source:Point;target:Point;distance:number}

// Seed each connected component separately. Small independent files occupy
// the gaps around the shared reading cluster, never connected by synthetic edges.
export function spatialLayout(network:Network,portrait:boolean) {
  const points=new Map<string,Point>()
  const groups=network.groups.slice().sort((a,b)=>
    Number(!!b.topics.length)-Number(!!a.topics.length)||b.files.length-a.files.length)
  const around=groups.length-1
  const put=(id:string,x:number,y:number,z:number)=>{
    points.set(id,{id,x:portrait?-y:x,y:portrait?x:y,z})
  }
  for(const [index,group] of groups.entries()){
    const notes=group.files.flatMap(f=>f.notes)
    const theta=2.1+2*Math.PI*(index-1)/Math.max(1,around)
    const ring=around>6?2.4*Math.sqrt(index):3.15
    const cx=index?Math.cos(theta)*ring:0,cy=index?Math.sin(theta)*ring:0
    const cz=index?Math.cos(theta*1.4)*1.2:0
    group.topics.forEach((node,i)=>{
      const a=2*Math.PI*i/group.topics.length+1.15,r=group.topics.length===1?0:.85
      put(node.id,cx+r*Math.cos(a),cy+r*Math.sin(a),cz+.75*Math.sin(a))
    })
    let ordinal=0
    for(const {source,notes:chapters} of group.files){
      const mid=ordinal+(chapters.length-1)/2
      // Leave a bend at a two-note subject so its label can sit inside the angle.
      const angle=(i:number)=>.42+i*2*Math.PI/(notes.length===2?2.36:notes.length)
      for(const node of chapters){
        const a=angle(ordinal++),r=notes.length===1&&!group.topics.length?-.76:2.14
        put(node.id,cx+r*Math.cos(a),cy+r*Math.sin(a),cz+1.22*Math.cos(a+.28))
      }
      if(!source)continue
      const a=angle(mid)+(notes.length>1?.19:0)
      const r=notes.length===1&&!group.topics.length?.95:3.86
      put(source.id,cx+r*Math.cos(a),cy+r*Math.sin(a),cz-.8*Math.sin(a+.16))
    }
  }
  // d3 mutates positions and link endpoints. Give it private objects, so a
  // drag, refresh or second projection cannot change a reading receipt.
  const nodes=[...points.values()]
  const springs=network.edges.map(edge=>({
    source:points.get(edge.origin)!,target:points.get(edge.target)!,
    distance:edge.relation==='source'?2:2.55,
  }))
  forceSimulation(nodes,3).stop()
    .force('links',forceLink<Point,Spring>(springs).distance(e=>e.distance).strength(.36))
    .force('collision',forceCollide<Point>(1.04))
    .tick(24)
  return nodes
}

type Label={x:number;y:number;width:number;height:number;gap:number}
type Box={x:number;y:number;width:number;height:number}

// Try both sides of a node before hiding its label. Reserve every hit area
// first so another title can never cover a sphere, including on touch screens.
export function placeLabels(labels:Label[],width:number,height:number){
  const occupied:Box[]=labels.map(({x,y})=>({x:x-22,y:y-22,width:44,height:44}))
  return labels.map(({x,y,width:w,height:h,gap})=>{
    if(x<0||x>width||y<0||y>height)return
    const left=Math.max(5,Math.min(width-w-5,x-w/2))
    const candidates=[
      [left,y+gap],[left,y-gap-h],[x+gap,y-h/2],[x-w-gap,y-h/2],
      [x-w+12,y+gap],[x-12,y+gap],[x-w+12,y-h-gap],[x-12,y-h-gap],
    ]
    for(const [tx,ty] of candidates){
      if(tx<2||tx+w>width-2||ty< -3||ty+h>height+10)continue
      if(occupied.some(b=>b.x<tx+w+2&&b.x+b.width+2>tx&&b.y<ty+h+2&&b.y+b.height+2>ty))continue
      occupied.push({x:tx,y:ty,width:w,height:h})
      return {x:tx-x,y:ty-y}
    }
  })
}
