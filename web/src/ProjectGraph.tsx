import {lazy,Suspense,useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react'
import {request} from './api'
import type {Evidence} from './discoveryTransport'
import {BoundSource,type MapNode,type Projection} from './KnowledgeMap'
import {fileName} from './LibraryHome'
import {failureText,projectPath,type Project} from './projectService'
import {connector,distinguishNotes,layoutGraph,matchingGraph,topicMembers} from './projectGraphLayout'
import {Icon,Segmented,useSidebar} from './ui'

const SpatialGraph=lazy(()=>import('./SpatialGraph'))

type Network=ReturnType<typeof layoutGraph>
type NoteNode=MapNode & {can_extract_topics?:boolean}
type Props={project:Project;open(item:Evidence):void;cloud:boolean}

function displayName(node:MapNode) {
  if(node.kind!=='source')return node.title
  const name=fileName(node.title)
  return /^[a-f0-9]{32,}\.pdf$/i.test(name)?'PDF · '+name.slice(0,7)+'…':name
}

// Native buttons provide wrapping, keyboard navigation and touch targets.
// The SVG only needs fresh coordinates when content or the viewport resizes.
function Connections({network,topic,compact}:{network:Network;topic:string;compact:boolean}) {
  const layer=useRef<SVGSVGElement>(null)
  // A selected path must sit above muted paths at crossings and shared endpoints.
  const edges=useMemo(()=>topic?[...network.edges.filter(e=>e.target!==topic),
    ...network.edges.filter(e=>e.target===topic)]:network.edges,[network,topic])
  useLayoutEffect(()=>{
    const svg=layer.current!,canvas=svg.parentElement!
    const anchors=new Map(Array.from(canvas.querySelectorAll<HTMLElement>('[data-node-id]'),
      item=>[item.dataset.nodeId!,item.closest<HTMLElement>('.graph-note')||item]))
    function draw(){
      const base=canvas.getBoundingClientRect()
      if(!base.width)return
      const boxes=new Map<string,{left:number;right:number;y:number}>()
      for(const [id,el] of anchors){
        const rect=el.getBoundingClientRect()
        boxes.set(id,{left:rect.left-base.left,right:rect.right-base.left,y:rect.top-base.top+rect.height/2})
      }
      edges.forEach((edge,index)=>{
        const from=boxes.get(edge.origin)!,to=boxes.get(edge.target)!
        svg.children[index].setAttribute('d',connector(edge,from,to,compact))
      })
    }
    const observer=new ResizeObserver(draw)
    observer.observe(canvas)
    for(const el of anchors.values())observer.observe(el)
    draw()
    return ()=>observer.disconnect()
  },[edges,compact])
  return <svg className="graph-lines" aria-hidden="true" ref={layer}>
    {edges.map(edge=><path key={edge.origin+'-'+edge.target}
      data-origin={edge.origin} data-target={edge.target} data-relation={edge.relation}
      className={!topic?'':edge.target===topic?'is-member':'is-muted'}/>)}
  </svg>
}

function Graph({graph,project,open,cloud,refresh}:Props & {graph:Projection;refresh():void}){
  const [view,setView]=useState<'space'|'list'>('space')
  const [focus,setFocus]=useState('')
  const [selected,setSelected]=useState('')
  const [search,setSearch]=useState('')
  const [near,setNear]=useState(false)
  const [confirm,setConfirm]=useState('')
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [,,compact]=useSidebar(720)
  const full=useMemo(()=>layoutGraph(distinguishNotes(graph)),[graph])
  const topic=full.nodes.has(selected)?selected:''
  const active=full.nodes.has(focus)?focus:full.groups[0]?.files[0]?.notes[0].id
  const query=search.trim().toLocaleLowerCase()
  const center=near?(topic||active):''
  const network=useMemo(()=>query||center?matchingGraph(full,query,center):full,[full,query,center])
  const members=topicMembers(network.edges,topic)
  const shared=network.topics.length>0
  useEffect(()=>{
    if(selected&&!full.nodes.has(selected))setSelected('')
    if(focus&&!full.nodes.has(focus))setFocus('')
  },[full,focus,selected])
  if(!active)return <p className="graph-empty">这里还没有已保存的笔记。原文可在「项目文件」中查看。</p>

  function read(node:MapNode,item=node.evidence){
    if(item){setFocus(node.id);open(item)}
  }
  async function extract(node:NoteNode){
    const item=node.evidence
    if(!item?.note_id||!item.note_revision_id||busy||!cloud)return
    setBusy(true)
    setMessage('')
    try{
      const result=await request<{state:'ready';count:number;reused:boolean}>(
        projectPath(project.id)+'/notes/'+encodeURIComponent(item.note_id)+'/topics',
        {method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({note_revision_id:item.note_revision_id,allow_cloud:true})})
      setMessage(result.count?'这篇笔记已记录 '+result.count+' 个主题。至少两份独立原文涉及同一主题时显示关联。':'这篇笔记没有可确认的主题。')
      refresh()
    }catch(e){setMessage(failureText(e))}
    finally{setBusy(false);setConfirm('')}
  }
  function noteItem(note:NoteNode){
    const member=members.has(note.id)
    const edge=network.sources.get(note.id)
    const revision=note.evidence?.note_revision_id
    return <div className="graph-note" key={note.id}>
      <button type="button" data-node-id={note.id} aria-current={focus===note.id||undefined}
        aria-label={'打开笔记 '+note.title} className={'key-note'+(member?' is-member':topic?' is-muted':'')}
        onClick={()=>read(note)} disabled={!note.evidence}>
        <Icon name="note" size={19}/><span>{note.title}</span>
      </button>
      {edge&&<BoundSource note={note} edge={edge} open={item=>read(note,item)}/>}
      {note.can_extract_topics&&revision&&confirm!==revision&&<button type="button" className="graph-extract" disabled={busy||!cloud}
        title={cloud?'从这篇已保存的笔记中提取主题':'需先授权使用模型'}
        onClick={()=>{setMessage('');setConfirm(revision)}}>提取主题</button>}
      {revision&&confirm===revision&&<div className="graph-consent">
        <p>将这篇已保存笔记的标题和正文发送给已配置的模型，提取主题。不会改写笔记。</p>
        <button className="primary" disabled={busy||!cloud} onClick={()=>void extract(note)}>{busy?'提取中…':'发送并提取'}</button>
        <button disabled={busy} onClick={()=>setConfirm('')}>取消</button>
      </div>}
    </div>
  }

  return <div className="constellation">
    <div className="project-flex graph-tools">
      <label className="graph-search"><Icon name="search"/><input type="search" aria-label="查找主题、笔记或原文"
        placeholder="查找主题、笔记或原文" value={search} onChange={e=>{setSearch(e.target.value);setNear(false);setSelected('')}}/></label>
      <label className="graph-near"><input type="checkbox" checked={near} onChange={e=>{setNear(e.target.checked);setSearch('')}}/> 只看直接关联</label>
      <Segmented<'space'|'list'> label="图谱视图" value={view} onChange={v=>{setConfirm('');setView(v)}}
        options={[{value:'space',label:'三维'},{value:'list',label:'列表'}]}/>
    </div>
    {message&&<p className="graph-result" role="status">{message}</p>}
    {!network.groups.length?<p role="status">未找到匹配的主题、笔记或原文。</p>:
    view==='space'?<Suspense fallback={<p role="status">正在加载三维图谱…</p>}>
      <SpatialGraph network={network} topic={topic} members={members} focus={focus} select={setSelected} read={read}/>
    </Suspense>:<div className={'constellation-window'+(shared?'':' no-topics')} role="group" aria-label="笔记关系图">
      <div className="graph-head">
        {shared&&<span>共享主题</span>}<span>{compact?'笔记与原文':'笔记'}</span>{!compact&&<span>原文</span>}
      </div>
      <div className="graph-canvas">
        <Connections network={network} topic={topic} compact={compact}/>
        {network.groups.map((group,i)=><div className="graph-group" key={group.files[0].notes[0].id}>
          {shared&&<div className="graph-topics">
            {!group.topics.length&&i>0&&network.groups[i-1].topics.length>0&&<span>暂无共享主题</span>}
            {group.topics.map(n=><button type="button" key={n.id} data-node-id={n.id}
              className={'key-topic'+(topic&&n.id!==topic?' is-muted':'')} aria-label={'高亮主题 '+n.title}
              aria-pressed={n.id===topic} onClick={()=>setSelected(topic===n.id?'':n.id)}>{n.title}</button>)}
          </div>}
          <div className="graph-files">
            {group.files.map(({source,notes})=><div className="graph-file" key={source?.id||notes[0].id}>
              <div className="graph-notes">{notes.map(noteItem)}</div>
              {source&&<button type="button" className="key-source" title={source.title}
                data-node-id={source.id} aria-label={'打开原文 '+source.title}
                aria-current={focus===source.id||undefined} disabled={!source.evidence} onClick={()=>read(source)}>
                <Icon name="file"/><span>{displayName(source)}{!source.evidence&&'（待准备）'}</span>
              </button>}
            </div>)}
          </div>
        </div>)}
      </div>
    </div>}
    {!!network.groups.length&&<p className="graph-caption">{view==='space'?
      <>{compact?'拖动旋转，双指缩放。':'拖动空白处旋转，滚轮缩放。'}{shared?'点主题高亮，点笔记或原文阅读。':'当前范围暂无共享主题。'}
        {network.groups.some(g=>g.files.some(f=>f.notes.some((n:NoteNode)=>n.can_extract_topics)))&&'可在列表中提取主题。'}</>:
      <>{shared?'选择主题可高亮相关笔记，再选一次取消。':'当前范围暂无共享主题。'}点击标题阅读。</>}</p>}
  </div>
}
export function ProjectGraph({project,open,cloud,epoch}:Props & {epoch:number}) {
  const [graph,setGraph]=useState<Projection>()
  const [error,setError]=useState('')
  const [attempt,setAttempt]=useState(0)
  useEffect(()=>{
    const controller=new AbortController()
    setError('')
    request<Projection>(projectPath(project.id)+'/graph',{signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)setGraph(data)})
      .catch(e=>{if(!controller.signal.aborted){setGraph(undefined);setError(failureText(e))}})
    return ()=>controller.abort()
  },[project.id,attempt,epoch])
  if(error)return <p className="error" role="alert">{error} <button onClick={()=>setAttempt(v=>v+1)}>重试</button></p>
  return graph?<Graph graph={graph} project={project} open={open} cloud={cloud} refresh={()=>setAttempt(v=>v+1)}/>:<p role="status">正在读取项目关联…</p>
}
