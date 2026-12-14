import { ResizeHandle } from './ResizeHandle'
import type { CSSProperties } from 'react'
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, ApiError } from './api'
import type { Session, SourceFile } from './api'
import { GenerateBar, clearGenerationTracking } from './GenerateBar'
import type { NoteDigest } from './api'
import { FolderRail, LibraryRows } from './LibraryHome'
import { SyncLibrary } from './Preparation'
import type { FixedSource } from './readerModel'
import { Discovery } from './Discovery'
import { AgentChat } from './AgentChat'
import { clearChatTracking } from './workbenchChatTransport'
import type { GenerationIntent } from './workbenchChatTransport'
import type { Evidence, Locator } from './discoveryTransport'
import { Icon } from './ui'
import './style.css'
import './home.css'
import './generation.css'
import './reader.css'

const Reader = lazy(() => import('./Reader').then(module => ({default:module.Reader})))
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
    <p>修改笔记仍需确认。退出后可重新选择，已受理的任务会继续运行。</p>
    {error && <p role="alert" className="error">{error}</p>}
    <div className="login-actions">
      <button className="primary" disabled={busy} onClick={()=>void choose(true)}>授权并进入工作台</button>
      <button disabled={busy} onClick={()=>void choose(false)}>仅本地阅读与查找</button>
    </div>
  </section></main>
}

function Workbench({ session, onEnd }: { session: Session; onEnd(): void }) {
  const [homeSearch,setHomeSearch]=useState(false)
  const [files, setFiles] = useState<SourceFile[]>([])
  const [folder, setFolder] = useState('')
  const [recursive,setRecursive] = useState(false)
  const [foldersOpen,setFoldersOpen] = useState(()=>window.innerWidth>820)
  const [folderWidth,setFolderWidth] = useState(240)
  const [chatWidth,setChatWidth] = useState(378)
  const [sort,setSort]=useState<'name'|'recent'>('name')
  const [selectedId, setSelectedId] = useState('')
  const [generationRequest, setGenerationRequest] = useState<{intent?:GenerationIntent}>()
  const [receipts,setReceipts]=useState<Record<string,string>>({})
  const onReceipt=useCallback((turn:string,id:string)=>{
    setReceipts(prev=>prev[turn]===id ? prev : {...prev,[turn]:id})
  },[])
  const [folderExpanded,setFolderExpanded] = useState<Set<string>>(() => new Set())
  const [reading,setReading] = useState<SourceFile>()
  const [opened,setOpened] = useState<{note:NoteDigest; source:FixedSource}>()
  const [reference,setReference] = useState<{source:FixedSource; locator?:Locator; serial:number}>()
  const [discovery,setDiscovery] = useState(false)
  const [editTarget,setEditTarget] = useState<{note:NoteDigest;source:FixedSource}>()
  const [openFailure,setOpenFailure] = useState('')
  const [editing,setEditing] = useState(false)
  const jumpSequence=useRef(0)
  const [local,setLocal] = useState<{name:string; markdown:string}>()
  const picker = useRef<HTMLInputElement>(null)
  const localRead = useRef(0)
  const [busy, setBusy] = useState(false)
  const [more, setMore] = useState(true)
  const cursor = useRef(0)
  const [error, setError] = useState('')
  const [signingOut, setSigningOut] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const selected = files.find(file => file.file_id === selectedId)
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

  async function loadPage(offset: number) {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setBusy(true)
    setError('')
    try {
      const page = await api.files(offset, current.signal)
      if (current.signal.aborted) return
      setFiles(previous => offset === 0 ? page : [...new Map([...previous,...page].map(file=>[file.file_id,file])).values()])
      cursor.current = offset + page.length
      setMore(page.length === PAGE_SIZE)
    } catch (error) {
      if (current.signal.aborted) return
      if (error instanceof ApiError && error.status === 401) onEnd()
      else setError(errorText(error))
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
    if(window.innerWidth<=820)setFoldersOpen(false);setFolder(next);setSelectedId('');setOpenFailure('')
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
    setSelectedId(file.file_id);setOpenFailure('');++localRead.current
    setLocal(undefined);setOpened(preference);setReference(undefined);setReading(file)
  }
  // Both panels occupy the same drawer below the desktop breakpoint.
  useEffect(()=>{
    if (!homeSearch || !discovery) return
    const narrow = window.matchMedia('(max-width: 1080px)')
    function keepAssistant() { if (narrow.matches) setHomeSearch(false) }
    keepAssistant()
    narrow.addEventListener('change', keepAssistant)
    return ()=>narrow.removeEventListener('change', keepAssistant)
  }, [homeSearch, discovery])
  function toggleDiscovery() {setOpenFailure('');setDiscovery(x=>!x)}
  function toggleHomeSearch() {
    if (!homeSearch && window.innerWidth<=1080) setDiscovery(false)
    setHomeSearch(value=>!value)
  }

  function openEvidence(item:Evidence) {
    if (editing) { setOpenFailure('先保存或退出笔记编辑，再打开出处。');return }
    if (!item.file_id || !item.revision_id || !item.view_id) {
      setOpenFailure('这条结果没有可打开的固定版本。');return
    }
    const fixed={file_id:item.file_id,revision_id:item.revision_id,view_id:item.view_id}
    const match=files.find(file=>file.file_id===item.file_id)
    const path=match?.relative_path || item.relative_path ||
      (item.kind==='PDF' || item.locator?.page ? '引用原文.pdf' : '引用原文.md')
    setOpenFailure('');++localRead.current
    setLocal(undefined)
    setReading({file_id:fixed.file_id,relative_path:path,observed_revision_id:fixed.revision_id,status:'READY'})
    setOpened(item.note_id && item.note_revision_id ? {note:{note_id:item.note_id,
      revision_id:item.note_revision_id,title:item.title || ''},source:fixed}:undefined)
    setReference({source:fixed,locator:item.locator,serial:++jumpSequence.current})
    setHomeSearch(false)
    setDiscovery(false)
  }
  async function signOut() {
    setSigningOut(true)
    try { await api.signOut(); clearGenerationTracking(); clearChatTracking(); controller.current?.abort(); onEnd() }
    catch (error) { setError(errorText(error)) }
    finally { setSigningOut(false) }
  }

  return <div className={'workbench-app'+(discovery?' with-discovery':'')}
    style={{'--folder-width':folderWidth+'px','--chat-width':chatWidth+'px'} as CSSProperties}>
  <div className="workbench-canvas">
  {(reading || local) && <Suspense fallback={<p role="status">正在打开阅读台…</p>}><Reader
    key={(reading?.file_id || local?.name) + (opened?.note.revision_id || '') + (reference?.serial || '')} file={reading} local={local}
    owner={owner} onOpenDiscovery={toggleDiscovery}
    onProposeEdit={(note,source)=>{setEditTarget({note:{note_id:note.note_id,revision_id:note.revision_id,title:note.title},
      source:{file_id:source.file_id,revision_id:source.revision_id,view_id:source.view_id}});setDiscovery(true)}} preferred={opened} fixed={reference?.source} locator={reference?.locator} onEditing={setEditing}
    close={() => {setReading(undefined);setLocal(undefined);setOpened(undefined);setReference(undefined)}} /></Suspense>}
  {!(reading || local) && <div className="desk">
    <header className="top">
      <div className="wordmark"><span aria-hidden="true" className="mark"><Icon name="book" /></span>NoodleKB</div>
      <div className="account"><button type="button" aria-expanded={discovery} aria-controls="workbench-discovery"
        onClick={toggleDiscovery}><Icon name="book" />资料助手</button>
        <button type="button" aria-expanded={homeSearch} onClick={toggleHomeSearch}>
          <Icon name="search" />搜索资料</button><input aria-label="选择本地 Markdown" ref={picker} type="file" accept=".md,.markdown" hidden
        onChange={async event => {
          const input = event.currentTarget, file = input.files?.[0]
          input.value = ''
          if (!file) return
          const token = ++localRead.current
          if (!/\.m(?:d|arkdown)$/i.test(file.name) || file.size > 5 * 1024 * 1024) {
            setError('请选择 5 MiB 以内的 Markdown 文件。'); return
          }
          try {
            const markdown = new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer())
            if (token === localRead.current) setLocal({name:file.name,markdown})
          } catch { if (token === localRead.current) setError('无法读取此文件，请使用 UTF-8 Markdown。') }
        }} /><button onClick={() => picker.current?.click()}>打开本地 Markdown</button><span>{owner ? (cloud ? '本人 · 模型已授权' : '本人 · 仅本地') : '只读'}</span>
        <button onClick={signOut} disabled={signingOut}>{signingOut ? '正在退出…' : '退出'}</button></div>
    </header>
    <FolderRail expandedRail={foldersOpen} toggleRail={()=>setFoldersOpen(v=>!v)} width={folderWidth} resize={setFolderWidth} files={files} current={folder} expanded={folderExpanded} partial={more && files.length>0}
      open={openFolder} toggle={toggleFolder}/>
    <main className="library">
      <nav aria-label="当前目录" className="crumbs">
        <button onClick={() => openFolder('')} aria-current={!folder?'location':undefined}>全部资料</button>
        {pathParts.map((part, index) => <span key={index}> / <button aria-current={index===pathParts.length-1?'location':undefined}
          onClick={() => openFolder(pathParts.slice(0, index + 1).join('/'))}>{part}</button></span>)}
      </nav>
      <div className="library-heading">
        <div><h1>{pathParts.at(-1) || '资料库'}</h1>
        <p>当前显示 {visible.length} 份资料 · {folders.length} 个子文件夹</p></div>
        {owner && <SyncLibrary busy={busy} refresh={()=>loadPage(0)}/>}
        <label className="library-recursive"><input type="checkbox" checked={recursive} onChange={e=>setRecursive(e.currentTarget.checked)}/>包含子文件夹</label>
        <label>排序 <select value={sort} onChange={e=>setSort(e.target.value as typeof sort)}>
          <option value="name">按名称</option><option value="recent">最近同步</option>
        </select></label>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      <section className="home-search" hidden={!homeSearch}><Discovery hidden={!homeSearch} cloud={cloud}
        close={()=>setHomeSearch(false)} source={selected} folder={folder} open={openEvidence}/></section>
      <LibraryRows files={visible} folders={folders} selected={selectedId} owner={owner} busy={busy}
        cloud={cloud} updateStatus={(id,status)=>setFiles(prev=>prev.map(f=>f.file_id===id?{...f,status}:f))}
        select={setSelectedId} openFolder={name=>openFolder(prefix+name)}
        showPath={recursive} openFile={openFile} generate={file=>{setSelectedId(file.file_id);setGenerationRequest({})}}/>
      {!visible.length && !folders.length && !error && <p className="empty-state" role="status">{busy
        ? '正在读取资料…' : more ? '已加载资料中没有这一层的文件。' : '这里暂时没有可查看的资料。'}</p>}
      {(more || error) && <div className="paging">
        <button disabled={busy} onClick={() => void loadPage(cursor.current)}>{busy ? '正在读取…' : error ? '重试读取' : '加载更多资料'}</button>
        {more && files.length > 0 && <small>仅显示已加载的目录，不代表全库清单。</small>}
      </div>}
    </main>
  </div>}
  {owner && <div className="generation-dock" hidden={Boolean((reading || local) && (!generationRequest?.intent || editing))}>
    <GenerateBar cloud={cloud} file={selected} request={generationRequest} onReceipt={onReceipt} dismiss={()=>setGenerationRequest(undefined)}
      openSaved={(source,label,note)=>{
      setGenerationRequest(undefined)
      ++localRead.current
      setReference(undefined)
      setOpened({source,note})
      setReading({file_id:source.file_id,relative_path:label,observed_revision_id:source.revision_id,status:'READY'})
    }}/>
  </div>}
  </div>
  {openFailure && <p className="open-failure" role="alert">{openFailure}</p>}
  <div className="discovery-shell" hidden={!discovery}>
  <ResizeHandle label="调整右侧问答栏宽度" value={chatWidth} min={318} max={460} onChange={setChatWidth} reverse/>
  <aside className="discover" id="workbench-discovery" aria-label="资料助手">
    <header className="discover-header">
      <div className="discover-heading"><span className="discover-mark"><Icon name="book" size={19}/></span>
        <div><h2>资料助手</h2><p>只使用你选定的资料</p></div></div>
      <button type="button" className="quiet-button discover-close" aria-label="收起资料助手" onClick={()=>setDiscovery(false)}><Icon name="close"/></button>
    </header>
    <AgentChat source={reading || (!local ? selected : undefined)} fixed={reference?.source}
      receipts={receipts} generate={intent=>{
        if(editing)return
        setGenerationRequest({intent})
        if(window.innerWidth<=1080)setDiscovery(false)
      }}
      folder={folder} owner={owner} cloud={cloud} open={openEvidence} editTarget={editTarget} clearEdit={()=>setEditTarget(undefined)} editing={editing}/>
  </aside>
  </div>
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
