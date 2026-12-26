import { lazy, Suspense, useCallback, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, ApiError } from './api'
import type { Generation, Session, SourceFile } from './api'
import { GenerateBar, GenerationHistory, clearGenerationTracking, restoredGeneration } from './GenerateBar'
import { ProjectGraph } from './ProjectGraph'
import type { NoteDigest } from './api'
import { canOpen, FolderRail, LibraryRows } from './LibraryHome'
import { SyncLibrary } from './Preparation'
import { readingTarget, type FixedSource } from './readerModel'
import { Discovery } from './Discovery'
import { KnowledgeMap } from './KnowledgeMap'
import { AgentChat } from './AgentChat'
import { canOrganize, trackOrganization, useOrganization } from './organization'
import { clearChatTracking } from './workbenchChatTransport'
import {prepareFile} from './PrepareSource'
import { useReaderNavigation } from './useReaderNavigation'
import type { Evidence } from './discoveryTransport'
import { Icon, useSidebar } from './ui'
import './style.css'
import './home.css'
import './discovery.css'
import './generation.css'
import './reader.css'
import { SpaceRail, SpaceDialog, type ProjectsState, type SpacePanel } from './ProjectSpace'
import { rememberProject, rememberedProject, projectsApi, type Project } from './projectService'
import './projects.css'

const Reader = lazy(() => import('./Reader').then(module => ({default:module.Reader})))
const StandaloneNotes = lazy(() => import('./StandaloneNotes').then(module => ({default:module.StandaloneNotes})))
const NoteCatalog = lazy(() => import('./NoteCatalog').then(module => ({default:module.NoteCatalog})))
const PAGE_SIZE = 50
const SESSION_CHANNEL = 'noodlekb-workbench-session'
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'

function Launcher({ onLogin, notice }: { onLogin(session: Session): void; notice:string }) {
  // The launcher opens a new tab. Keep pending reading links in this tab intact.
  useEffect(() => {
    const request = new AbortController()
    function resume() {
      if (document.visibilityState !== 'visible') return
      api.session(request.signal).then(session => {
        if (!request.signal.aborted) onLogin(session)
      }).catch(() => { /* No session yet. The launcher remains available. */ })
    }
    // Two windows can both be visible. A notification is only a hint to recheck the cookie.
    const channel = new BroadcastChannel(SESSION_CHANNEL)
    channel.onmessage = resume
    document.addEventListener('visibilitychange', resume)
    return () => {
      request.abort()
      channel.close()
      document.removeEventListener('visibilitychange', resume)
    }
  }, [onLogin])
  return <main className="entrance">
    <section className="login">
      <p className="wordmark">NoodleKB</p>
      <h1>打开你的资料库</h1>
      {notice && <p className="error" role="alert">{notice}</p>}
      <p>在项目文件夹里双击 <strong>Open-NoodleKB.cmd</strong>。工作台会在默认浏览器中打开，无需输入密码。</p>
      <p>登录后，在同一浏览器切回此页即可继续。会话有效期为 8 小时，退出或重启服务后请重新双击启动器。</p>
    </section>
  </main>
}

function ManualAccess({ onLogin }: { onLogin(session: Session): void }) {
  const field = useRef<HTMLInputElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (!field.current || busy) return
    const credential = field.current.value
    field.current.value = ''
    setBusy(true)
    setError('')
    try { onLogin(await api.signIn(credential)) }
    catch (error) { setError(errorText(error)) }
    finally { setBusy(false) }
  }
  return <main className="entrance">
    <section className="login">
      <p className="wordmark">NoodleKB</p>
      <h1>使用已有授权访问</h1>
      <p>本人可通过 <a href="/">本机启动器</a> 登录，无需在此输入密钥。</p>
      <form onSubmit={submit}>
        <label htmlFor="credential">访问凭证</label>
        <input id="credential" type="password" required maxLength={512} ref={field} autoComplete="off" />
        <button className="primary" disabled={busy}>{busy ? '正在验证…' : '进入工作台'}</button>
        {error && <p role="alert" className="error">{error}</p>}
      </form>
    </section>
  </main>
}

function ModelAccess({ enter }: {enter(session:Session):void}) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  async function choose(cloud:boolean) {
    setBusy(true)
    try {
      const session = await api.chooseModels(cloud)
      enter(session)
      const channel = new BroadcastChannel(SESSION_CHANNEL)
      channel.postMessage('ready')
      channel.close()
    }
    catch (failure) { setError(errorText(failure));setBusy(false) }
  }
  return <main className="entrance"><section className="login">
    <p className="wordmark">NoodleKB · 本人</p>
    <h1>允许使用云服务？</h1>
    <p>本次登录的所有对话共用此选择。提问、整理和生成笔记会按需发送资料和问题，可能产生费用。解析时会上传所选 PDF 原件。</p>
    <p>授权后可按你的指令移动允许整理的原件。修改笔记、扩大共享仍需确认。</p>
    <details>
      <summary>查看发送范围和授权说明</summary>
      <p>解析使用 MinerU，建立索引会把标题和正文切片发给向量服务。同步目录本身不上传文件。</p>
      <p>问答、检索、整理和写作可能发送相关对话、目录名、相对路径、标题、必要片段、笔记小节和页图。检索默认由模型选择向量检索或增强检索。</p>
      <p>整理收件箱可在 sources 下新建分类目录并移动原件。只想了解方案时可以先问“怎么分比较好”。退出后可重新选择，已受理的任务会继续运行。</p>
    </details>
    {error && <p role="alert" className="error">{error}</p>}
    <div className="login-actions">
      <button className="primary" disabled={busy} onClick={()=>void choose(true)}>授权并进入工作台</button>
      <button disabled={busy} onClick={()=>void choose(false)}>仅本地阅读与查找</button>
    </div>
  </section></main>
}

function Workbench({ session, onEnd, onSession }: { session: Session; onEnd(): void; onSession(value: Session): void }) {
  const owner=session.role==='owner'
  const [list,setList]=useState<Project[] | undefined>(owner ? undefined : [])
  const [current,setCurrent]=useState<Project>()
  const [library,setLibrary]=useState(false)
  const [error,setError]=useState('')
  const [retry,setRetry]=useState(0)
  const [resume,setResume]=useState(()=>owner&&!location.hash?rememberedProject():'')
  useEffect(()=>{
    if(!owner)return
    const controller=new AbortController()
    projectsApi.list(controller.signal).then(({projects})=>{
      if(controller.signal.aborted)return
      const prior=projects.find(p=>p.id===resume)
      setCurrent(prior)
      setError(resume&&!prior?'上次的项目已不可用。':'')
      setList(projects)
    }).catch(e=>{if(!controller.signal.aborted){setError(errorText(e));setList([])}})
    return ()=>controller.abort()
  },[owner,retry])
  if(!list)return <p className="status" role="status">正在读取项目…</p>
  if(error&&resume)return <section className="project-restore" role="alert">
    <h2>无法恢复上次项目</h2><p>{error}</p>
    <div className="project-flex">
      <button type="button" className="primary" onClick={()=>{setList(undefined);setRetry(n=>n+1)}}>重试</button>
      <button type="button" onClick={()=>{rememberProject();setResume('');setLibrary(true)}}>离开项目，进入资料库</button>
    </div>
  </section>
  function choose(project?:Project){
    if(project)setList(prev=>prev?.some(item=>item.id===project.id)
      ?prev.map(item=>item.id===project.id?project:item):[...(prev||[]),project])
    rememberProject(project?.id)
    setLibrary(!project)
    setCurrent(project)
  }
  function update(project:Project){
    setList(prev=>prev?.map(item=>item.id===project.id?project:item))
    setCurrent(prev=>prev?.id===project.id?project:prev)
  }
  // Remount on project change so the old chat, scope and job receipts never cross projects.
  return <Desktop key={current?.id||'library'} projects={{list,current,choose,update,error}} initialLibrary={library}
    session={session} onSession={onSession} onEnd={onEnd}/>
}

function Desktop({session,onEnd,onSession,projects,initialLibrary}:{
  session:Session;onEnd():void;onSession(value:Session):void;projects:ProjectsState;initialLibrary:boolean
}){
  const project=projects.current
  const [talk,setTalk]=useState(Boolean(project)||(!initialLibrary&&session.role==='owner'&&sessionStorage.getItem('noodle-view')==='chat'))
  useEffect(()=>{if(!project)sessionStorage.setItem('noodle-view',talk?'chat':'library')},[talk,project])
  const [space,setSpace]=useState<SpacePanel>()
  const [rail,setRail,railCompact]=useSidebar(820)
  const [threadSlot,setThreadSlot]=useState<HTMLElement|null>(null)
  const [behindReader,setBehindReader]=useState(false)
  const [files, setFiles] = useState<SourceFile[]>([])
  const [notesEpoch,setNotesEpoch]=useState(0)
  const [sourcesEpoch,setSourcesEpoch]=useState(0)
  const notesChanged=useCallback(()=>setNotesEpoch(n=>n+1),[])
  const [folder, setFolder] = useState(project?.prefix||'')
  const [recursive,setRecursive] = useState(true)
  const [foldersOpen,setFoldersOpen] = useSidebar(820)
  const [sort,setSort]=useState<'name'|'recent'>('name')
  const [selectedId, setSelectedId] = useState('')
  const [generationRequest, setGenerationRequest] = useState<{history?:boolean;file?:SourceFile}|undefined>(()=>session.role==='owner'?restoredGeneration(project?.id):undefined)
  type WorkspacePage='notes'|'history'|'graph'
  const [section,setSection]=useState<WorkspacePage|undefined>(()=>generationRequest?.history?'history':undefined)
  function navigate(next?:WorkspacePage){
    if(section==='history' && next!=='history')setGenerationRequest(undefined)
    setSection(next)
    if(railCompact)setRail(false)
  }
  const [preparing,setPreparing]=useState<{file:SourceFile;message:string;failed?:boolean}>()
  const processing=useRef<AbortController|null>(null)
  useEffect(()=>()=>{processing.current?.abort()},[session.cloud])
  async function generate(file:SourceFile) {
    if(processing.current||!cloud)return
    setSelectedId(file.file_id)
    const request=new AbortController()
    processing.current=request
    setNotice('')
    try{
      const ready=await prepareFile(file,request.signal,message=>setPreparing({file,message}),setNotice)
      if(request.signal.aborted)return
      setPreparing(undefined)
      refresh()
      setGenerationRequest({file:ready})
    }catch(error){
      if(!request.signal.aborted)setPreparing({file,message:errorText(error),failed:true})
    }finally{if(processing.current===request)processing.current=null}
  }
  const [receipts,setReceipts]=useState<Record<string,string>>({})
  const [observedJob,setObservedJob]=useState<Generation>()
  const onReceipt=useCallback((turn?:string,job?:Generation)=>{
    if (turn && job) setReceipts(prev=>prev[turn]===job.job_id ? prev : {...prev,[turn]:job.job_id})
    // The Agent only needs transitions. Stage timers stay in the generation bar.
    setObservedJob(prev=>prev?.job_id===job?.job_id && prev?.state===job?.state ? prev : job)
  },[])
  const [folderExpanded,setFolderExpanded] = useState<Set<string>>(() => new Set())
  const [discovery,setDiscovery,compact]=useSidebar(960)
  const assistant = useRef<HTMLDialogElement>(null)
  const [editing,setEditing]=useState(false)
  const [notesPanel,setNotesPanel]=useState<{title:string;markdown:string}>()
  const {page,visit,readSource,setReadSource,homeSearch,setHomeSearch,recent,positions,readingNote,editTarget,setEditTarget,
    onNoteChange,onSaved,openFailure,setOpenFailure,backLabel,entryIndex}=useReaderNavigation(editing)
  const reading=page?.file
  const chatHome=talk&&!page
  const browsing=Boolean(section&&!page)
  const panelHidden=behindReader&&Boolean(page)
  function show(panel:SpacePanel){
    if(editing){setOpenFailure('请先保存笔记或退出编辑。');return}
    setBehindReader(false)
    setSpace(panel)
  }
  const fixed=page?.fixed || page?.preferred?.source
  const [notice,setNotice]=useState('')
  const failedOffset=useRef(0)
  const picker = useRef<HTMLInputElement>(null)
  const localRead = useRef(0)
  const [busy, setBusy] = useState(false)
  const [more, setMore] = useState(true)
  const cursor = useRef(0)
  const [error, setError] = useState('')
  const [signingOut, setSigningOut] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const selected = files.find(file => file.file_id === selectedId)
  const recentFiles=recent.flatMap(id=>files.filter(file=>file.file_id===id && canOpen(file)))
  const pathParts = useMemo(() => folder ? folder.split('/') : [], [folder])
  const prefix = folder ? folder + '/' : ''
  const inFolder = files.filter(file => file.relative_path.startsWith(prefix))
  const folders = Array.from(new Set(inFolder.map(file => file.relative_path.slice(prefix.length))
    .filter(relative => relative.includes('/')).map(relative => relative.split('/')[0]))).sort((a,b)=>a.localeCompare(b,'zh-CN'))
  const visible = inFolder.filter(file => recursive || !file.relative_path.slice(prefix.length).includes('/')).sort((a,b)=>
    (sort==='recent'?(b.last_sync_at || '').localeCompare(a.last_sync_at || ''):0) ||
    a.relative_path.localeCompare(b.relative_path,'zh-CN'))
  const owner = session.role === 'owner'
  const cloud = owner && session.cloud === true
  const refresh=useCallback(()=>{
    // A page read started before the move may still contain the old paths.
    controller.current?.abort()
    controller.current=null
    notesChanged()
    setSourcesEpoch(n=>n+1)
    void loadPage(0)
  },[notesChanged,project?.prefix])
  const organization=useOrganization(owner&&!project,refresh)
  function previewFolder(path:string) {
    setDiscovery(true)
    void organization.preview(path)
  }

  async function loadPage(offset: number) {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setBusy(true)
    setError('')
    try {
      // On sync, replace the complete window the user has already browsed.
      const limit = offset===0 ? Math.max(PAGE_SIZE,cursor.current) : offset+PAGE_SIZE
      const rows:SourceFile[]=[]
      let next=offset, hasMore=true
      while (next<limit && hasMore) {
        const batch=await api.files(next,current.signal,project?.prefix)
        if (current.signal.aborted) return
        rows.push(...(project?batch.filter(file=>file.relative_path.toLowerCase().startsWith(project.prefix.toLowerCase()+'/')):batch))
        next+=batch.length
        hasMore=batch.length===PAGE_SIZE
      }
      setFiles(previous=>[...new Map([...(offset ? previous : []),...rows].map(file=>[file.file_id,file])).values()])
      cursor.current=next
      setMore(hasMore)
    } catch (error) {
      if (current.signal.aborted) return
      if (error instanceof ApiError && error.status === 401) onEnd()
      else { failedOffset.current=offset; setError(errorText(error)) }
    } finally {
      if (controller.current === current) {
        controller.current = null
        setBusy(false)
      }
    }
  }
  useEffect(() => {
    void loadPage(0)
    return () => { controller.current?.abort(); controller.current = null }
  }, [])
  function openFolder(next: string) {
    if(window.innerWidth<=820) setFoldersOpen(false)
    setFolder(next);setSelectedId('');setOpenFailure('')
    if (!next) return
    const parts=next.split('/')
    setFolderExpanded(previous=>new Set([...previous,...parts.map((_,i)=>parts.slice(0,i+1).join('/'))]))
  }
  function toggleFolder(next:string) {
    setFolderExpanded(previous=>{
      const value=new Set(previous)
      if (value.has(next)) value.delete(next);else value.add(next)
      return value
    })
  }
  function openFile(file:SourceFile, preference?:{source:FixedSource; note:NoteDigest}) {
    setSelectedId(file.file_id)
    ++localRead.current
    visit({file,preferred:preference && {...preference,openCurrent:true}})
  }

  // Keep one chat instance mounted. Only the compact presentation is modal.
  useLayoutEffect(()=>{
    const dialog=assistant.current!
    if (chatHome && browsing) {
      dialog.close()
    } else if (chatHome) {
      if (dialog.matches(':modal')) dialog.close()
      dialog.open=true
    } else if (!discovery) {
      if (dialog.open) {
        dialog.close()
        document.querySelector<HTMLButtonElement>('.reader-open-discovery,.desk:not([hidden]) .assistant-toggle')?.focus()
      }
    } else if (compact) {
      if (!dialog.matches(':modal')) {
        dialog.close()
        dialog.showModal()
      }
    } else {
      if (dialog.matches(':modal')) dialog.close()
      dialog.open=true
    }
  },[compact,discovery,chatHome,browsing])

  function toggleDiscovery() { setOpenFailure(''); setDiscovery(open=>!open) }
  function toggleHomeSearch() {
    if (editing) {setOpenFailure('请先保存笔记或退出编辑。');return}
    if (compact) setDiscovery(false)
    setHomeSearch(open=>!open)
  }
  useEffect(()=>{
    function shortcut(event:KeyboardEvent) {
      if (event.defaultPrevented || event.isComposing || !(event.ctrlKey||event.metaKey) || event.altKey) return
      const key=event.key.toLowerCase()
      if (key==='k' && !event.shiftKey && !document.querySelector('dialog:modal:not(.discovery-shell)')) {
        event.preventDefault()
        toggleHomeSearch()
      }
      if (key==='p' && !event.shiftKey && !page && !chatHome && !document.querySelector('dialog:modal')) {
        event.preventDefault()
        setFoldersOpen(true)
        requestAnimationFrame(()=>document.getElementById('library-filter')?.focus())
      }
      if (key==='l' && event.shiftKey && !homeSearch && !chatHome && !editing && !document.querySelector('dialog:modal:not(.discovery-shell)')) {
        event.preventDefault()
        toggleDiscovery()
      }
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[compact,page,editing,homeSearch,chatHome,setDiscovery,setFoldersOpen])

  function openEvidence(item:Evidence, fromSearch=false, compare=false) {
    if (editing) { setOpenFailure('先保存或退出笔记编辑，再打开出处。');return }
    if (!item.file_id || !item.revision_id || !item.view_id) {
      setOpenFailure('这条结果没有可打开的固定版本。');return
    }
    const fixed={file_id:item.file_id,revision_id:item.revision_id,view_id:item.view_id}
    const match=files.find(file=>file.file_id===item.file_id)
    if(project&&!match&&item.relative_path&&!item.note_id&&!item.relative_path.toLowerCase().startsWith(project.prefix.toLowerCase()+'/')){
      setOpenFailure('这份资料不在当前项目内。');return
    }
    const path=match?.relative_path || item.relative_path ||
      (item.kind==='PDF' || item.locator?.page ? '引用原文.pdf' : '引用原文.md')
    ++localRead.current
    const file={file_id:fixed.file_id,relative_path:path,observed_revision_id:fixed.revision_id,status:'READY'}
    const preferred=item.note_id && item.note_revision_id ? {note:{note_id:item.note_id,
      revision_id:item.note_revision_id,title:item.title || ''},source:fixed,openCurrent:item.openCurrent}:undefined
    visit({file,preferred,fixed,locator:item.locator,mode:compare&&preferred?'compare':undefined},fromSearch)
    if (compact) setDiscovery(false)
  }
  // This component mounts only after the browser's own login and model choice.
  const followLink = useEffectEvent((target?:Evidence) => {
    if (!target) setOpenFailure('阅读链接无效，或笔记与指定原文不一致。')
    else if (project&&!files.some(file=>file.file_id===target.file_id)) setOpenFailure('请在资料库中打开项目范围外的阅读链接。')
    else if (notesPanel) setOpenFailure('请先关闭笔记窗口，再打开阅读链接。')
    else openEvidence(target)
  })
  useEffect(()=>{
    let pending:AbortController | undefined
    function consume() {
      pending?.abort()
      const {hash,pathname,search} = window.location
      if (!hash.startsWith('#read=') && !hash.startsWith('#note=')) return
      history.replaceState(history.state,'',pathname)
      if (search) { followLink(); return }
      const request = new AbortController()
      pending = request
      const serial = ++localRead.current
      readingTarget(hash,note=>api.savedNote(note,request.signal)).then(target=>{
        if (!request.signal.aborted && localRead.current===serial) followLink(target)
      }).catch(error=>{
        if (!request.signal.aborted && localRead.current===serial) setOpenFailure(errorText(error))
      })
    }
    consume()
    window.addEventListener('hashchange',consume)
    return ()=>{ pending?.abort(); window.removeEventListener('hashchange',consume) }
  },[])
  async function signOut() {
    setSigningOut(true)
    try { await api.signOut(); rememberProject(); clearGenerationTracking(); clearChatTracking(); trackOrganization(); controller.current?.abort(); onEnd() }
    catch (error) { setNotice(errorText(error)) }
    finally { setSigningOut(false) }
  }

  async function restrictSession() {
    if (!window.confirm('关闭本次登录的模型授权？已提交的后台任务不会取消。重新授权需要退出并重新登录。')) return
    setSigningOut(true)
    try { onSession(await api.chooseModels(false)) }
    catch (error) { window.alert(errorText(error)) }
    finally { setSigningOut(false) }
  }

  const pageLabels={notes:project?'项目笔记':'全部笔记',history:'生成记录',graph:'知识图谱'}
  const shortcuts=owner&&<nav className="library-shortcuts" aria-label="学习工具">
    {(['notes','history','graph'] as const).map(id=><button key={id} aria-current={section===id?'page':undefined}
      onClick={()=>navigate(id)}><Icon name={id==='notes'?'note':id} size={17}/>{pageLabels[id]}</button>)}
  </nav>
  const workspace=owner&&section&&<main className={'workspace-page page-'+section} hidden={!!page} aria-label={pageLabels[section]}>
    <header className="workspace-title">
      {talk&&!rail&&<button className="quiet-button" aria-label="展开项目栏" onClick={()=>setRail(true)}><Icon name="panel"/></button>}
      <button className="quiet-button" aria-label={talk?'返回对话':'返回资料库'} title={talk?'返回对话':'返回资料库'}
        onClick={()=>navigate()}><Icon name="chevronLeft" size={18}/></button>
      <h1>{pageLabels[section]}</h1>
      {project&&<span>{project.name}</span>}
    </header>
    <Suspense fallback={<p role="status">正在加载…</p>}>
      {section==='notes'&&<NoteCatalog project={project?.id} epoch={notesEpoch+sourcesEpoch} onOpen={item=>openEvidence({...item,openCurrent:true})}/>}
      {section==='graph'&&<ProjectGraph project={project} cloud={cloud} open={item=>openEvidence({...item,openCurrent:true})} epoch={notesEpoch+sourcesEpoch}/>}
      {section==='history'&&<div className="history-page">
        <GenerationHistory initial={generationRequest?.history?generationRequest:{history:true}} project={project} cloud={cloud}
          onReceipt={onReceipt} onNotesChanged={notesChanged} openSaved={(source,label,note)=>
            openFile({file_id:source.file_id,relative_path:label,observed_revision_id:source.revision_id,status:'READY'},{source,note})}/>
      </div>}
    </Suspense>
  </main>

  return <div className={'workbench-app'+(discovery&&!chatHome?' with-discovery':'')+(chatHome?' chat-home':'')+(rail?' rail-open':'')}>
  {/* Keep external dialogs and their one-time token mounted when the rail collapses on resize. */}
  {chatHome&&<>
    {railCompact&&rail&&<button className="rail-scrim" aria-label="关闭侧栏" onClick={()=>setRail(false)}/>}
    <SpaceRail shortcuts={shortcuts} hidden={!rail} projects={projects} show={show} slot={setThreadSlot} cloud={cloud} open={openEvidence} refresh={refresh}
      library={()=>{navigate();if(project)projects.choose();else setTalk(false)}} signOut={()=>void signOut()} disabled={signingOut||!!organization.hold}
      collapse={()=>setRail(false)} currentProject={()=>section?navigate():setRail(false)} restrictSession={restrictSession}/>
  </>}
  {space&&<SpaceDialog panel={space} projects={projects} close={()=>setSpace(undefined)} hidden={panelHidden}
    open={item=>{
      if(page || (typeof space==='object' && space.sources.length===1))setSpace(undefined)
      else setBehindReader(true)
      openEvidence(item)
    }} files={files} cloud={cloud}
    refresh={refresh} show={show} read={file=>{setBehindReader(true);openFile(file)}}
    more={more} busy={busy} loadMore={()=>void loadPage(cursor.current)} notesChanged={notesChanged}/>}
  {talk&&workspace}
  <div className="workbench-canvas">
  {page && <Suspense fallback={<p role="status">正在打开阅读台…</p>}><Reader
    key={String(entryIndex)+'-'+(page.preferred?.note.revision_id||'')}
    file={reading} local={page.local} owner={owner} cloud={cloud} positions={positions} initialMode={page.mode}
    leftOpen={foldersOpen} setLeftOpen={setFoldersOpen} onOpenDiscovery={discovery ? undefined : toggleDiscovery}
    onProposeEdit={cloud ? (note,source,section)=>{
      setEditTarget({section,note:{note_id:note.note_id,revision_id:note.revision_id,title:note.title},
        source:{file_id:source.file_id,revision_id:source.revision_id,view_id:source.view_id}})
      setDiscovery(true)
    }:undefined} preferred={page.preferred} fixed={fixed} locator={page.locator}
    onSource={setReadSource} onEditing={setEditing} onNoteChange={onNoteChange} onNotesChanged={notesChanged}
    backLabel={backLabel==='返回资料'?(section?'返回'+pageLabels[section]:talk?'返回对话':backLabel):backLabel}
    close={()=>history.back()}/></Suspense>}
  {!project&&<div className="desk" hidden={Boolean(page)||talk}>
    <header className="top">
      <div className="wordmark">
        <span aria-hidden="true" className="mark">N</span><span>NoodleKB<small>本地知识工作台</small></span>
        <button className="folder-rail-toggle" type="button" aria-label={foldersOpen?'收起文件夹栏':'展开文件夹栏'}
          title={foldersOpen?'收起文件夹栏':'展开文件夹栏'} aria-controls="folder-rail-nav" aria-expanded={foldersOpen}
          onClick={()=>setFoldersOpen(v=>!v)}><Icon name={foldersOpen?"chevronLeft":"panel"}/></button>
      </div>
      <div className="account">
        {!foldersOpen&&shortcuts}
        {owner&&<button type="button" onClick={()=>{navigate();setTalk(true)}}><Icon name="chat" size={16}/>全屏对话</button>
        }
        {owner&&<button type="button" onClick={()=>show('create')}><Icon name="plus" size={16}/>新建项目</button>}
        <button type="button" title="搜索资料 (Ctrl+K)" aria-keyshortcuts="Control+k Meta+k" aria-expanded={homeSearch} onClick={toggleHomeSearch}>
          <Icon name="search" />搜索资料</button><input aria-label="选择本地 Markdown" ref={picker} type="file" accept=".md,.markdown" hidden
        onChange={async event => {
          const input = event.currentTarget, file = input.files?.[0]
          input.value = ''
          if (!file) return
          setNotice('')
          const token = ++localRead.current
          if (!/\.m(?:d|arkdown)$/i.test(file.name) || file.size > 5 * 1024 * 1024) {
            setNotice('请选择 5 MiB 以内的 Markdown 文件。'); return
          }
          try {
            const markdown = new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer())
            if (token === localRead.current) visit({local:{name:file.name,markdown}})
          } catch { if (token === localRead.current) setNotice('无法读取此文件，请使用 UTF-8 Markdown。') }
        }} /><button aria-label="打开本地 Markdown" title="打开本地 Markdown" onClick={() => picker.current?.click()}><Icon name="file" size={16}/><span>打开本地 Markdown</span></button>
        {cloud ? <button type="button" className="identity" disabled={signingOut} onClick={restrictSession}>关闭模型授权</button> :
          <span className="identity">{owner?'本人 · 仅本地':'只读'}</span>}
        <button className="logout" title="退出" aria-label="退出" onClick={signOut} disabled={signingOut}><Icon name="exit"/></button>
        {!discovery && (!owner || !compact) && <button type="button" className="assistant-toggle" aria-label="展开资料助手" title="展开资料助手 (Ctrl+Shift+L)" aria-expanded={false} aria-controls="workbench-discovery"
          onClick={toggleDiscovery}><Icon name="rightPanel"/>资料助手</button>}</div>
    </header>
    <FolderRail shortcuts={<>{shortcuts}
      {owner&&projects.list.length>0&&<div className="rail-project-links">
        {projects.list.map(p=><button key={p.id} title={p.path||p.prefix} disabled={!!organization.hold} onClick={()=>projects.choose(p)}><Icon name="folder" size={16}/>{p.name}</button>)}
      </div>}</>} recent={recentFiles} busy={busy} loadMore={more ? ()=>void loadPage(cursor.current) : undefined}
      selected={selectedId} read={file=>{setSelectedId(file.file_id);if(canOpen(file))openFile(file)}} expandedRail={foldersOpen} files={files} current={folder} expanded={folderExpanded} partial={more && files.length>0}
      open={path=>{navigate();openFolder(path)}} toggle={toggleFolder}/>
    {workspace}
    <main key={folder} className="library" hidden={!!section}>
      {folder && <nav aria-label="当前目录" className="crumbs">
        <button onClick={() => openFolder('')} aria-current={!folder?'location':undefined}>全部资料</button>
        {pathParts.map((part, index) => <span key={index}> / <button aria-current={index===pathParts.length-1?'location':undefined}
          onClick={() => openFolder(pathParts.slice(0, index + 1).join('/'))}>{part}</button></span>)}
      </nav>}
      <div className="library-heading">
        <div><h1>{pathParts.at(-1) || '全部资料'}</h1>
          <p>{folders.length} 个文件夹 · {visible.length} 份资料{more && files.length>0 && '（仅统计已加载资料）'}</p></div>
        {owner && <SyncLibrary busy={busy} refresh={()=>{
          notesChanged()
          setSourcesEpoch(n=>n+1)
          return loadPage(0)
        }}/>}
      </div>
      <div className="list-tools">
        <label><select aria-label="排序" value={sort} onChange={e=>setSort(e.target.value as typeof sort)}>
          <option value="name">按名称</option><option value="recent">最近同步</option>
        </select></label>
        <label className="library-recursive"><input type="checkbox" checked={recursive} onChange={e=>setRecursive(e.currentTarget.checked)}/>包含子文件夹</label>
        {owner && canOrganize(folder) && <button type="button" className="quiet-button" disabled={!!organization.busy || !!organization.hold}
          onClick={()=>previewFolder(folder)}>预览整理</button>}

        {owner && <button type="button" className="quiet-button" onClick={()=>setNotesPanel({title:'',markdown:''})}>独立笔记</button>}
        <KnowledgeMap owner={owner} folder={folder} selectedId={selectedId} onOpen={openEvidence}/>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {notice && <div className="library-notice" role="alert">{notice}
        <button type="button" aria-label="关闭提示" onClick={()=>setNotice('')}><Icon name="close"/></button></div>}
      {preparing&&<div className="preparing-file" role={preparing.failed?'alert':'status'}>
        <div><strong>{preparing.file.relative_path.split('/').at(-1)}</strong><br/>{preparing.message}</div>
        {preparing.failed&&<button onClick={()=>void generate(preparing.file)}>重试</button>}
        <button onClick={()=>{processing.current?.abort();processing.current=null;setPreparing(undefined)}}>{preparing.failed?'关闭':'停止等待'}</button>
      </div>}
      <LibraryRows generating={!!preparing&&!preparing.failed} active={!page&&!talk} notesEpoch={notesEpoch} files={visible} folders={folders} selected={selectedId} owner={owner} busy={busy}
        cloud={cloud} updateStatus={(id,status,revision)=>{
          setSourcesEpoch(n=>n+1)
          setFiles(prev=>prev.map(f=>f.file_id===id && f.observed_revision_id===revision && f.status!==status?{...f,status}:f))
        }}
        select={setSelectedId} openFolder={name=>openFolder(prefix+name)}
        preview={path=>previewFolder(prefix+path)} allowPreview={name=>owner && canOrganize(prefix+name)} previewBusy={!!organization.busy || !!organization.hold}
        showPath={recursive} openFile={openFile} generate={generate}/>
      {!visible.length && !folders.length && !error && <p className="empty-state" role="status">{busy
        ? '正在读取资料…' : more ? '已加载资料中没有这一层的文件。' : '这里暂时没有可查看的资料。'}</p>}
      {(more || error) && <div className="paging">
        <button disabled={busy} onClick={() => void loadPage(error ? failedOffset.current : cursor.current)}>{busy ? '正在读取…' : error ? '重试读取' : '加载更多资料'}</button>
        {more && files.length > 0 && <small>仅显示已加载的目录，不代表全库清单。</small>}
      </div>}
    </main>
  </div>}
  {owner && <>
    {section!=='history'&&<GenerateBar project={project} cloud={cloud} reading={Boolean(page)} file={selected} request={generationRequest?.history?undefined:generationRequest}
      onReceipt={onReceipt} onNotesChanged={notesChanged} dismiss={()=>setGenerationRequest(undefined)}
      openSaved={(source,label,note)=>{
        setGenerationRequest(undefined)
        openFile({file_id:source.file_id,relative_path:label,observed_revision_id:source.revision_id,status:'READY'}, {source,note})
      }}/> }
  </>}
  </div>
  {owner && notesPanel && <Suspense fallback={<p role="status">加载笔记…</p>}>
    <StandaloneNotes draft={notesPanel} onClose={()=>setNotesPanel(undefined)}/>
  </Suspense>}
  <Discovery project={project?.name} hidden={!homeSearch} cloud={cloud} files={files} notesEpoch={notesEpoch} sourcesEpoch={sourcesEpoch} close={()=>setHomeSearch(false)}
    source={reading || (!page ? selected : undefined)} fixed={readSource ?? fixed} folder={folder} open={item=>openEvidence(item,true)}/>
  {openFailure && <button className="open-failure" type="button" onClick={()=>setOpenFailure('')}>
    <span role="alert">{openFailure}</span><Icon name="close"/></button>}
  <dialog className="discovery-shell" aria-label="资料助手" ref={assistant}
    onCancel={event=>{event.preventDefault();setDiscovery(false)}}
    onClick={event=>{if(!chatHome && compact && event.target===event.currentTarget)setDiscovery(false)}}>
  <aside className="discover" id="workbench-discovery" aria-label="资料助手">
    {chatHome?<header className="project-toolbar">
      {!rail&&<button className="quiet-button" title="展开项目栏" aria-label="展开项目栏" aria-controls="space-rail" onClick={()=>setRail(true)}><Icon name="panel"/></button>}
      <h2 title={project?.path||project?.prefix}>{project?.name||'资料助手'}</h2>
      {project?<><button onClick={()=>show('files')}><Icon name="folder" size={16}/>项目文件</button>
        <button onClick={()=>show('runs')}>资料准备</button></>:
        <button onClick={()=>show('create')}><Icon name="plus" size={16}/>新建项目</button>}
      {!rail&&shortcuts}
      <button onClick={toggleHomeSearch} aria-label="搜索资料" title="搜索资料 (Ctrl+K)"><Icon name="search" size={18}/></button>
    </header>:<header className="discover-header">
      <div className="discover-heading"><h2>资料助手</h2></div>
      <button type="button" className="quiet-button discover-close" aria-label="收起资料助手" title="收起资料助手 (Ctrl+Shift+L)" aria-expanded={true} aria-controls="workbench-discovery" onClick={toggleDiscovery}><Icon name="chevronRight"/></button>
    </header>}
    <AgentChat organization={organization} visible={(chatHome&&!browsing)||(!chatHome&&discovery)} project={project} refresh={refresh}
      returnToChat={chatHome&&browsing?()=>navigate():undefined} batchPanel={!panelHidden&&typeof space==='object'?space.turn:undefined}
      home={chatHome} historySlot={chatHome&&rail?threadSlot:null} show={show} collapseRail={()=>{if(railCompact)setRail(false)}}
      files={files} readingNote={readingNote} following={Boolean(reading)} onSaved={note=>{notesChanged();onSaved(note)}}
      compare={item=>openEvidence(item,false,true)} record={owner&&!project ? setNotesPanel : undefined}
      source={reading || (!page ? selected : undefined)} fixed={readSource ?? undefined} readFailed={readSource===null}
      receipts={receipts} observedJob={observedJob} onReceipt={onReceipt} onNotesChanged={notesChanged}
      folder={folder} owner={owner} cloud={cloud} open={openEvidence} editTarget={editTarget} clearEdit={()=>setEditTarget(undefined)} editing={editing}/>
  </aside>
  </dialog>
  </div>
}

function App() {
  const [session, setSession] = useState<Session>()
  const [notice, setNotice] = useState('')
  const [loading, setLoading] = useState(true)
  const [connectionError, setConnectionError] = useState('')
  function restore() {
    setLoading(true)
    setConnectionError('')
    const ticket = /^#launch=([a-f0-9]{64})\.([a-f0-9]{64})$/.exec(location.hash)
    if (location.hash.startsWith('#launch=')) history.replaceState(null, '', location.pathname + location.search)
    const login = ticket ? api.launch(ticket[1], ticket[2]) : api.session()
    login.then(setSession).catch(error => {
      if (ticket) setNotice(errorText(error))
      else if (!(error instanceof ApiError && error.status === 401)) setConnectionError(errorText(error))
    }).finally(() => setLoading(false))
  }
  useEffect(restore, [])
  if (loading) return <main className="entrance"><p role="status">正在连接本机工作台…</p></main>
  if (connectionError) return <main className="entrance"><section className="login">
    <h1>未能连接工作台</h1><p role="alert">{connectionError}</p><button onClick={restore}>重试</button>
  </section></main>
  if (session?.role === 'owner' && session.cloud === undefined) return <ModelAccess enter={setSession}/>
  if (session) return <Workbench onSession={setSession} session={session} onEnd={() => {setNotice('');setSession(undefined)}} />
  if (location.pathname === '/access') return <ManualAccess onLogin={setSession} />
  return <Launcher onLogin={setSession} notice={notice} />
}

createRoot(document.getElementById('root')!).render(<App />)
