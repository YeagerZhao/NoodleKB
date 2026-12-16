import { lazy, Suspense, useCallback, useEffect, useEffectEvent, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, ApiError } from './api'
import type { Session, SourceFile } from './api'
import { GenerateBar, clearGenerationTracking } from './GenerateBar'
import type { NoteDigest } from './api'
import { canOpen, FolderRail, LibraryRows } from './LibraryHome'
import { SyncLibrary } from './Preparation'
import { readingTarget, type FixedSource } from './readerModel'
import { Discovery } from './Discovery'
import { KnowledgeMap } from './KnowledgeMap'
import { AgentChat } from './AgentChat'
import { canOrganize, trackOrganization, useOrganization } from './organization'
import { clearChatTracking } from './workbenchChatTransport'
import type { GenerationIntent } from './workbenchChatTransport'
import { useReaderNavigation } from './useReaderNavigation'
import type { Evidence } from './discoveryTransport'
import { Icon, useSidebar } from './ui'
import './style.css'
import './home.css'
import './discovery.css'
import './generation.css'
import './reader.css'

const Reader = lazy(() => import('./Reader').then(module => ({default:module.Reader})))
const StandaloneNotes = lazy(() => import('./StandaloneNotes').then(module => ({default:module.StandaloneNotes})))
const NoteCatalog = lazy(() => import('./NoteCatalog').then(module => ({default:module.NoteCatalog})))
const PAGE_SIZE = 50
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'

function Login({ onLogin, notice }: { onLogin(session: Session): void; notice:string }) {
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
      <h1>打开你的资料库</h1>
      {notice && <p className="error" role="alert">{notice}</p>}
      <p>在项目文件夹双击 <strong>Open-NoodleKB.cmd</strong>，即可在默认浏览器中以本人身份进入。</p>
      <p>本机会话有效期为 8 小时。退出或重启服务后，重新双击即可。</p>
      <details>
        <summary>只读访问或其他登录方式</summary>
        <form onSubmit={submit}>
          <label htmlFor="credential">访问凭证</label>
          <input id="credential" type="password" required maxLength={512} ref={field} autoComplete="off" />
          <button className="primary" disabled={busy}>{busy ? '正在验证…' : '进入工作台'}</button>
          {error && <p role="alert" className="error">{error}</p>}
        </form>
      </details>
    </section>
  </main>
}

function ModelAccess({ enter }: {enter(session:Session):void}) {
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  async function choose(cloud:boolean) {
    setBusy(true)
    try { enter(await api.chooseModels(cloud)) }
    catch (failure) { setError(errorText(failure));setBusy(false) }
  }
  return <main className="entrance"><section className="login">
    <p className="wordmark">NoodleKB · 本人</p>
    <h1>本次登录如何使用模型？</h1>
    <p>授权后，所有对话共用此设置。Fast 使用向量检索，Enhanced 还会规划问题、重排并筛选原文。</p>
    <p>主动解析会将所选 PDF 原件发送至 MinerU，建立向量索引会将该版本的正文切片与标题发送至向量服务。同步目录本身不上传文件。</p>
    <p>问答、检索与改写可将问题、相关历史、必要片段、标题、相对路径和目标笔记小节发送至已配置的云服务。生成笔记时还可发送必要页图，可能产生费用。</p>
    <p>授权后，对话整理可将目录名、标题和必要片段发送给模型。说“整理收件箱”可在 sources 下新建分类目录并移动原件，保留原名。说“先看看收件箱里哪些资料能整理”只预览。扩大共享需另行确认。</p>
    <p>修改笔记仍需确认。退出后可重新选择，已受理的任务会继续运行。</p>
    {error && <p role="alert" className="error">{error}</p>}
    <div className="login-actions">
      <button className="primary" disabled={busy} onClick={()=>void choose(true)}>授权并进入工作台</button>
      <button disabled={busy} onClick={()=>void choose(false)}>仅本地阅读与查找</button>
    </div>
  </section></main>
}

function Workbench({ session, onEnd }: { session: Session; onEnd(): void }) {
  const [files, setFiles] = useState<SourceFile[]>([])
  const [notesEpoch,setNotesEpoch]=useState(0)
  const [sourcesEpoch,setSourcesEpoch]=useState(0)
  const notesChanged=useCallback(()=>setNotesEpoch(n=>n+1),[])
  const [folder, setFolder] = useState('')
  const [recursive,setRecursive] = useState(false)
  const [foldersOpen,setFoldersOpen] = useSidebar(820)
  const [sort,setSort]=useState<'name'|'recent'>('name')
  const [selectedId, setSelectedId] = useState('')
  const [generationRequest, setGenerationRequest] = useState<{intent?:GenerationIntent}>()
  const [receipts,setReceipts]=useState<Record<string,string>>({})
  const onReceipt=useCallback((turn:string,id:string)=>{
    setReceipts(prev=>prev[turn]===id ? prev : {...prev,[turn]:id})
  },[])
  const [folderExpanded,setFolderExpanded] = useState<Set<string>>(() => new Set())
  const [discovery,setDiscovery,compact]=useSidebar(960)
  const assistant = useRef<HTMLDialogElement>(null)
  const [editing,setEditing]=useState(false)
  const [notesPanel,setNotesPanel]=useState<'catalog'|{title:string;markdown:string}>()
  const {page,visit,readSource,setReadSource,homeSearch,setHomeSearch,recent,positions,editTarget,setEditTarget,
    onNoteChange,onSaved,openFailure,setOpenFailure,backLabel,entryIndex}=useReaderNavigation(editing)
  const reading=page?.file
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
  const organization=useOrganization(owner,()=>{
    // A page read started before the move may still contain the old paths.
    controller.current?.abort()
    controller.current=null
    notesChanged()
    setSourcesEpoch(n=>n+1)
    void loadPage(0)
  })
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
        const batch=await api.files(next,current.signal)
        if (current.signal.aborted) return
        rows.push(...batch)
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
    visit({file,preferred:preference})
  }

  // Keep one chat instance mounted. Only the compact presentation is modal.
  useLayoutEffect(()=>{
    const dialog=assistant.current!
    if (!discovery) {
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
  },[compact,discovery])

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
      if (key==='p' && !event.shiftKey && !page && !document.querySelector('dialog:modal')) {
        event.preventDefault()
        setFoldersOpen(true)
        requestAnimationFrame(()=>document.getElementById('library-filter')?.focus())
      }
      if (key==='l' && event.shiftKey && !homeSearch && !editing && !document.querySelector('dialog:modal:not(.discovery-shell)')) {
        event.preventDefault()
        toggleDiscovery()
      }
    }
    window.addEventListener('keydown',shortcut)
    return ()=>window.removeEventListener('keydown',shortcut)
  },[compact,page,editing,homeSearch,setDiscovery,setFoldersOpen])

  function openEvidence(item:Evidence, fromSearch=false) {
    if (editing) { setOpenFailure('先保存或退出笔记编辑，再打开出处。');return }
    if (!item.file_id || !item.revision_id || !item.view_id) {
      setOpenFailure('这条结果没有可打开的固定版本。');return
    }
    const fixed={file_id:item.file_id,revision_id:item.revision_id,view_id:item.view_id}
    const match=files.find(file=>file.file_id===item.file_id)
    const path=match?.relative_path || item.relative_path ||
      (item.kind==='PDF' || item.locator?.page ? '引用原文.pdf' : '引用原文.md')
    ++localRead.current
    const file={file_id:fixed.file_id,relative_path:path,observed_revision_id:fixed.revision_id,status:'READY'}
    const preferred=item.note_id && item.note_revision_id ? {note:{note_id:item.note_id,
      revision_id:item.note_revision_id,title:item.title || ''},source:fixed}:undefined
    visit({file,preferred,fixed,locator:item.locator},fromSearch)
    if (compact) setDiscovery(false)
  }
  // This component mounts only after the browser's own login and model choice.
  const followLink = useEffectEvent((target?:Evidence) => {
    if (!target) setOpenFailure('阅读链接无效，或笔记与指定原文不一致。')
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
    try { await api.signOut(); clearGenerationTracking(); clearChatTracking(); trackOrganization(); controller.current?.abort(); onEnd() }
    catch (error) { setNotice(errorText(error)) }
    finally { setSigningOut(false) }
  }

  return <div className={'workbench-app'+(discovery?' with-discovery':'')}>
  <div className="workbench-canvas">
  {page && <Suspense fallback={<p role="status">正在打开阅读台…</p>}><Reader
    key={String(entryIndex)+'-'+(page.preferred?.note.revision_id||'')}
    file={reading} local={page.local} owner={owner} cloud={cloud} positions={positions} initialMode={page.mode}
    leftOpen={foldersOpen} setLeftOpen={setFoldersOpen} onOpenDiscovery={discovery ? undefined : toggleDiscovery}
    onProposeEdit={cloud ? (note,source)=>{
        if (!organization.close()) {setDiscovery(true);return}
      setEditTarget({note:{note_id:note.note_id,revision_id:note.revision_id,title:note.title},
        source:{file_id:source.file_id,revision_id:source.revision_id,view_id:source.view_id}})
      setDiscovery(true)
    }:undefined} preferred={page.preferred} fixed={fixed} locator={page.locator}
    onSource={setReadSource} onEditing={setEditing} onNoteChange={onNoteChange} onNotesChanged={notesChanged}
    backLabel={backLabel} close={()=>history.back()}/></Suspense>}
  <div className="desk" hidden={Boolean(page)}>
    <header className="top">
      <div className="wordmark">
        <span aria-hidden="true" className="mark">N</span><span>NoodleKB<small>本地知识工作台</small></span>
        <button className="folder-rail-toggle" type="button" aria-label={foldersOpen?'收起文件夹栏':'展开文件夹栏'}
          title={foldersOpen?'收起文件夹栏':'展开文件夹栏'} aria-controls="folder-rail-nav" aria-expanded={foldersOpen}
          onClick={()=>setFoldersOpen(v=>!v)}><Icon name={foldersOpen?"chevronLeft":"panel"}/></button>
      </div>
      <div className="account">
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
        }} /><button aria-label="打开本地 Markdown" title="打开本地 Markdown" onClick={() => picker.current?.click()}><Icon name="file" size={16}/><span>打开本地 Markdown</span></button><span className="identity">{owner ? (cloud ? '本人 · 模型已授权' : '本人 · 仅本地') : '只读'}</span>
        <button className="logout" title="退出" aria-label="退出" onClick={signOut} disabled={signingOut}><Icon name="exit"/></button>
        {!discovery && <button type="button" className="assistant-toggle" aria-label="展开资料助手" title="展开资料助手 (Ctrl+Shift+L)" aria-expanded={false} aria-controls="workbench-discovery"
          onClick={toggleDiscovery}><Icon name="rightPanel"/>资料助手</button>}</div>
    </header>
    <FolderRail recent={recentFiles} busy={busy} loadMore={more ? ()=>void loadPage(cursor.current) : undefined}
      selected={selectedId} read={file=>{setSelectedId(file.file_id);if(canOpen(file))openFile(file)}} expandedRail={foldersOpen} files={files} current={folder} expanded={folderExpanded} partial={more && files.length>0}
      open={openFolder} toggle={toggleFolder}/>
    <main key={folder} className="library">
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
        {owner && <button type="button" className="quiet-button" onClick={()=>setNotesPanel('catalog')}>笔记目录</button>}
        {owner && <button type="button" className="quiet-button" onClick={()=>setNotesPanel({title:'',markdown:''})}>独立笔记</button>}
        <KnowledgeMap owner={owner} folder={folder} selectedId={selectedId} onOpen={openEvidence}/>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {notice && <div className="library-notice" role="alert">{notice}
        <button type="button" aria-label="关闭提示" onClick={()=>setNotice('')}><Icon name="close"/></button></div>}
      <LibraryRows active={!page} notesEpoch={notesEpoch} files={visible} folders={folders} selected={selectedId} owner={owner} busy={busy}
        cloud={cloud} updateStatus={(id,status,revision)=>{
          setSourcesEpoch(n=>n+1)
          setFiles(prev=>prev.map(f=>f.file_id===id && f.observed_revision_id===revision && f.status!==status?{...f,status}:f))
        }}
        select={setSelectedId} openFolder={name=>openFolder(prefix+name)}
        preview={path=>previewFolder(prefix+path)} allowPreview={name=>owner && canOrganize(prefix+name)} previewBusy={!!organization.busy || !!organization.hold}
        showPath={recursive} openFile={openFile} generate={file=>{setSelectedId(file.file_id);setGenerationRequest({})}}/>
      {!visible.length && !folders.length && !error && <p className="empty-state" role="status">{busy
        ? '正在读取资料…' : more ? '已加载资料中没有这一层的文件。' : '这里暂时没有可查看的资料。'}</p>}
      {(more || error) && <div className="paging">
        <button disabled={busy} onClick={() => void loadPage(error ? failedOffset.current : cursor.current)}>{busy ? '正在读取…' : error ? '重试读取' : '加载更多资料'}</button>
        {more && files.length > 0 && <small>仅显示已加载的目录，不代表全库清单。</small>}
      </div>}
    </main>
  </div>
  {owner && <div className="generation-dock" hidden={editing}>
    <GenerateBar cloud={cloud} reading={Boolean(page)} file={selected} request={generationRequest}
      onReceipt={onReceipt} onNotesChanged={notesChanged} dismiss={()=>setGenerationRequest(undefined)}
      openSaved={(source,label,note)=>{
        setGenerationRequest(undefined)
        openFile({file_id:source.file_id,relative_path:label,observed_revision_id:source.revision_id,status:'READY'}, {source,note})
      }}/>
  </div>}
  </div>
  {owner && notesPanel && <Suspense fallback={<p role="status">加载笔记…</p>}>
    {notesPanel!=='catalog' ? <StandaloneNotes draft={notesPanel} onClose={()=>setNotesPanel(undefined)}/>
      : <NoteCatalog onOpen={openEvidence} onClose={()=>setNotesPanel(undefined)}/>}
  </Suspense>}
  <Discovery hidden={!homeSearch} cloud={cloud} files={files} notesEpoch={notesEpoch} sourcesEpoch={sourcesEpoch} close={()=>setHomeSearch(false)}
    source={reading || (!page ? selected : undefined)} fixed={readSource ?? fixed} folder={folder} open={item=>openEvidence(item,true)}/>
  {openFailure && <button className="open-failure" type="button" onClick={()=>setOpenFailure('')}>
    <span role="alert">{openFailure}</span><Icon name="close"/></button>}
  <dialog className="discovery-shell" aria-label="资料助手" ref={assistant}
    onCancel={event=>{event.preventDefault();setDiscovery(false)}}
    onClick={event=>{if(compact && event.target===event.currentTarget)setDiscovery(false)}}>
  <aside className="discover" id="workbench-discovery" aria-label="资料助手">
    <header className="discover-header">
      <div className="discover-heading"><h2>资料助手</h2></div>
      <button type="button" className="quiet-button discover-close" aria-label="收起资料助手" title="收起资料助手 (Ctrl+Shift+L)" aria-expanded={true} aria-controls="workbench-discovery" onClick={toggleDiscovery}><Icon name="chevronRight"/></button>
    </header>
    <AgentChat organization={organization} visible={discovery} files={files} following={Boolean(reading)} onSaved={note=>{notesChanged();onSaved(note)}}
      record={owner ? setNotesPanel : undefined}
      source={reading || (!page ? selected : undefined)} fixed={readSource ?? undefined} readFailed={readSource===null}
      receipts={receipts} generate={intent=>{
        if(editing)return
        setGenerationRequest({intent})
        if(compact)setDiscovery(false)
      }}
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
  return session ? <Workbench session={session} onEnd={() => {setNotice('');setSession(undefined)}} />
    : <Login onLogin={setSession} notice={notice} />
}

createRoot(document.getElementById('root')!).render(<App />)
