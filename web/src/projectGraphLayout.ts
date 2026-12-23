import type {Projection,MapNode} from './KnowledgeMap'

type Edge=Projection['edges'][number]
type FileGroup={source?:MapNode;notes:MapNode[]}
type Component={topics:MapNode[];files:FileGroup[]}

// Lectures can share one cover title. Disambiguate only from visible source edges.
export function distinguishNotes(graph:Projection):Projection {
  const counts=new Map<string,number>()
  const sources=new Map<string,string>()
  for(const n of graph.nodes){
    if(n.kind==='note')counts.set(n.title,(counts.get(n.title)||0)+1)
    if(n.kind==='source')sources.set(n.id,n.title.split('/').pop()!.replace(/\.pdf$/i,''))
  }
  const origin=new Map(graph.edges.filter(e=>e.relation==='source').map(e=>[e.origin,sources.get(e.target)]))
  return {...graph,nodes:graph.nodes.map(n=>{
    const name=origin.get(n.id)
    return n.kind==='note' && name && (counts.get(n.title)||0)>1
      ? {...n,title:name+' · '+n.title} : n
  })}
}

// A topic is a one-hop selection. Neither the original nor a backlink joins it.
export function topicMembers(edges:Edge[],topic:string) {
  return new Set(edges.filter(e=>e.relation==='topic'&&e.target===topic).map(e=>e.origin))
}

// Build the visible network before grouping. Ignore unnoted originals and old
// free-form navigation tags even when the API also supplies the file inventory.
export function layoutGraph(graph:Projection) {
  const all=new Map(graph.nodes.map(n=>[n.id,n]))
  const edges=graph.edges.filter(({origin,target,relation})=>{
    const node=all.get(target)
    if(all.get(origin)?.kind!=='note')return false
    if(relation==='topic')return node?.kind==='topic'&&target.startsWith('concept:')
    return node?.kind===(relation==='source'?'source':'note')
  })
  const linked=new Set(edges.map(e=>e.target))
  const nodes=new Map([...all].filter(([id,n])=>n.kind==='note'||linked.has(id)))
  const adjacent=new Map<string,Set<string>>()
  for(const id of nodes.keys())adjacent.set(id,new Set())
  const sources=new Map<string,Edge>()
  for(const edge of edges){
    adjacent.get(edge.origin)!.add(edge.target)
    adjacent.get(edge.target)!.add(edge.origin)
    if(edge.relation==='source')sources.set(edge.origin,edge)
  }

  // One pass through the connected components. Start at shared topics so an
  // unrelated first file never takes precedence over connected reading.
  const groups:Component[]=[]
  const visited=new Set<string>()
  const topics=[...nodes.values()].filter(n=>n.kind==='topic')
  for(const start of [...topics,...nodes.values()]){
    if(visited.has(start.id))continue
    const queue=new Set([start.id])
    const group:Component={topics:[],files:[]}
    const files=new Map<string,FileGroup>()
    for(const id of queue){
      visited.add(id)
      const node=nodes.get(id)!
      if(node.kind==='topic')group.topics.push(node)
      if(node.kind==='note'){
        const source=sources.get(id)?.target
        const key=source||id
        if(!files.has(key))files.set(key,{source:source?nodes.get(source):undefined,notes:[]})
        files.get(key)!.notes.push(node)
      }
      for(const neighbor of adjacent.get(id)!)queue.add(neighbor)
    }
    group.files=[...files.values()]
    groups.push(group)
  }
  return {nodes,edges,groups,sources,adjacent,topics}
}

// Keep a matched note's immediate context, including its source. A search for
// an original or a topic should find all its notes, without expanding transitively.
export function matchingGraph(graph:ReturnType<typeof layoutGraph>,query:string,focus:string) {
  const {nodes,adjacent,edges,sources}=graph
  const ids=new Set<string>()
  for(const [id,n] of nodes){
    if(query?!n.title.toLocaleLowerCase().includes(query):id!==focus)continue
    ids.add(id)
    for(const neighbor of adjacent.get(id)!)ids.add(neighbor)
  }
  for(const id of ids){
    const source=sources.get(id)
    if(source)ids.add(source.target)
  }
  return layoutGraph({
    nodes:[...nodes.values()].filter(n=>ids.has(n.id)),
    edges:edges.filter(e=>ids.has(e.origin)&&ids.has(e.target)),
  })
}

type Anchor={left:number;right:number;y:number}
export function connector(edge:Edge,from:Anchor,to:Anchor,compact=false) {
  // Edges live in the gaps between columns, never behind titles. Backlinks
  // take a short detour along the left of the notes column.
  if(edge.relation==='link'){
    const side=from.left-(compact?14:28)
    return 'M'+from.left+' '+from.y+' C'+side+' '+from.y+' '+side+' '+to.y+' '+to.left+' '+to.y
  }
  if(compact&&edge.relation==='source'){
    const side=from.right+14
    return 'M'+from.right+' '+from.y+' C'+side+' '+from.y+' '+side+' '+to.y+' '+to.right+' '+to.y
  }
  const [a,b]=edge.relation==='topic'?[to,from]:[from,to]
  const middle=(a.right+b.left)/2
  return 'M'+a.right+' '+a.y+' C'+middle+' '+a.y+' '+middle+' '+b.y+' '+b.left+' '+b.y
}
