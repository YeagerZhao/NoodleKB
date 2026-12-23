import assert from 'node:assert/strict'
import test from 'node:test'
import {layoutGraph,topicMembers,matchingGraph} from '../src/projectGraphLayout.ts'
import {spatialLayout,placeLabels} from '../src/spatialLayout.ts'

import {distinguishNotes} from '../src/projectGraphLayout.ts'

test('same-title lecture notes keep their original evidence and use visible source names',()=>{
  const graph=project(3)
  graph.nodes[0].title=graph.nodes[2].title='Lecture'
  const visible=distinguishNotes(graph)
  assert.deepEqual(visible.nodes.filter(n=>n.kind==='note').map(n=>n.title),
    ['讲义0 · Lecture','讲义1 · Lecture','第 2 讲'])
  assert.equal(graph.nodes[0].title,'Lecture')
  assert.equal(visible.nodes[0].id,graph.nodes[0].id)
  graph.nodes=graph.nodes.filter(n=>n.id!=='s0')
  assert.equal(distinguishNotes(graph).nodes[0].title,'Lecture')
})

function project(notes,topics=0) {
  const nodes=[],edges=[]
  for(let i=0;i<topics;i++)nodes.push({kind:'topic',id:'concept:'+i,title:'共享主题'+i})
  for(let i=0;i<notes;i++){
    const origin='n'+i,target='s'+i
    nodes.push({kind:'note',id:origin,title:'第 '+i+' 讲'},{kind:'source',id:target,title:'项目/讲义'+i+'.pdf'})
    edges.push({origin,target,relation:'source'})
    for(let j=0;j<topics;j++)edges.push({origin,target:'concept:'+j,relation:'topic'})
  }
  return {nodes,edges}
}

test('only note-backed originals and current project topics enter the map',()=>{
  const graph=project(2,1)
  graph.nodes.push({kind:'source',id:'isolated'},{kind:'topic',id:'topic:old-label'})
  graph.edges.push({origin:'n0',target:'not-in-project',relation:'link'},
    {origin:'n1',target:'topic:old-label',relation:'topic'},{origin:'removed',target:'isolated',relation:'source'})
  const {nodes,edges,sources}=layoutGraph(graph)
  assert.deepEqual([...nodes.keys()].sort(),['concept:0','n0','n1','s0','s1'])
  assert.equal(edges.length,4)
  assert.equal(sources.size,2)
  assert.equal(layoutGraph({nodes:[{kind:'source',id:'s'}],edges:[]}).nodes.size,0)
  assert.equal(layoutGraph({nodes:[],edges:[]}).nodes.size,0)
})

test('a topic highlights its notes only, even with other topics, backlinks and shared chapter sources',()=>{
  const graph=project(4,2)
  graph.edges=graph.edges.filter(edge=>edge.origin!=='n3'||edge.target!=='concept:0')
  graph.edges.find(edge=>edge.origin==='n1'&&edge.relation==='source').target='s0'
  graph.edges.push({origin:'n0',target:'n3',relation:'link'})
  const {edges,groups}=layoutGraph(graph)
  assert.equal(groups.length,1)
  assert.equal(groups[0].files.length,3)
  assert.deepEqual(groups[0].files[0].notes.map(n=>n.id),['n0','n1'])
  assert.deepEqual([...topicMembers(edges,'concept:0')],['n0','n1','n2'])
  assert.deepEqual([...topicMembers(edges,'concept:1')],['n0','n1','n2','n3'])
  assert.equal(topicMembers(edges,'removed').size,0)
  assert.equal(edges.filter(l=>l.relation==='link').length,1)
})

test('original anchors stay next to notes regardless of inventory order and retain the exact reading scope',()=>{
  const graph=project(3)
  graph.nodes.reverse()
  const binding={source_revision_id:'r1',source_view_id:'v1',source_scope:{page_start:8,page_end:15}}
  Object.assign(graph.edges[0],binding)
  const {sources,groups}=layoutGraph(graph)
  assert.equal(groups.length,3)
  assert.deepEqual(sources.get('n0'),{origin:'n0',target:'s0',relation:'source',...binding})
  for(const group of groups){
    const [{notes,source}]=group.files
    assert.equal(sources.get(notes[0].id).target,source.id)
  }
})

test('connected reading leads the map even if an unrelated note appears first',()=>{
  const graph=project(5,2)
  graph.edges=graph.edges.filter(e=>e.relation!=='topic' || (
    e.target==='concept:0'?['n2','n4'].includes(e.origin):['n1','n3'].includes(e.origin)
  ))
  const {groups}=layoutGraph(graph)
  assert.deepEqual(groups.map(g=>g.files.map(f=>f.notes[0].id)),[['n2','n4'],['n1','n3'],['n0']])
  assert.deepEqual(groups.map(g=>g.topics.length),[1,1,0])
})

test('topic and search filters retain related notes with their exact sources',()=>{
  const graph=project(3,2)
  graph.edges=graph.edges.filter(e=>e.origin!=='n0'||e.target!=='concept:0')
  const network=layoutGraph(graph)
  const topic=matchingGraph(network,'','concept:0')
  assert.deepEqual([...topic.nodes.keys()].sort(),['concept:0','n1','n2','s1','s2'])
  assert.deepEqual([...matchingGraph(network,'共享主题0','').nodes.keys()],[...topic.nodes.keys()])
  assert.deepEqual([...matchingGraph(network,'讲义1','').nodes.keys()],['n1','s1'])
  assert.deepEqual([...matchingGraph(network,'第 1 讲','').nodes.keys()],['concept:0','concept:1','n1','s1'])
  assert.equal(matchingGraph(network,'no results','').nodes.size,0)
})

test('large topic groups show each note and its source only once',()=>{
  const {nodes,groups}=layoutGraph(project(250,3))
  assert.equal(groups.length,1)
  const visible=groups.flatMap(g=>[...g.topics,...g.files.flatMap(f=>[...f.notes,f.source])])
  assert.equal(visible.length,nodes.size)
  assert.equal(new Set(visible.map(n=>n.id)).size,nodes.size)
})

test('3D layout is repeatable, has depth and cannot mutate links or reading identities',()=>{
  const data=project(5,2)
  data.edges.find(e=>e.origin==='n1'&&e.relation==='source').target='s0'
  data.edges.push({origin:'n0',target:'n1',relation:'link'})
  const before=structuredClone(data)
  const graph=layoutGraph(data)
  for(const portrait of [false,true]){
    const positions=spatialLayout(graph,portrait)
    assert.deepEqual(new Set(positions.map(p=>p.id)),new Set(graph.nodes.keys()))
    assert(positions.every(p=>[p.x,p.y,p.z].every(Number.isFinite)))
    assert(new Set(positions.map(p=>p.z)).size>1)
    assert.deepEqual(positions,spatialLayout(graph,portrait))
    positions[0].x+=100
    assert.notDeepEqual(positions,spatialLayout(graph,portrait))
  }
  assert.deepEqual(data,before)
  assert.deepEqual(spatialLayout(layoutGraph(project(0)),false),[])
})

test('on narrow screens a label moves away or hides instead of covering another touch target',()=>{
  const items=[{x:60,y:100},{x:60,y:150},{x:170,y:124},{x:190,y:70}]
    .map(p=>({...p,width:108,height:36,gap:26}))
  const offsets=placeLabels(items,240,240)
  assert(offsets[0]&&offsets[0].y<0)
  const drawn=[]
  offsets.forEach((p,i)=>{
    if(!p)return
    const x=items[i].x+p.x,y=items[i].y+p.y
    for(const node of items)assert(node.x+22<=x||node.x-22>=x+108||node.y+22<=y||node.y-22>=y+36)
    for(const label of drawn)assert(Math.abs(label.x-x)>=108||Math.abs(label.y-y)>=36)
    drawn.push({x,y})
  })
  assert(drawn.length>=2)
})
