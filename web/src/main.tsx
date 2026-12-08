import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { createRoot } from 'react-dom/client'
import { api, ApiError } from './api'
import type { Session, SourceFile } from './api'
import { GenerateBar, clearGenerationTracking } from './GenerateBar'
import type { NoteDigest } from './api'
import type { FixedSource } from './readerModel'
import { Discovery } from './Discovery'
import type { Evidence, Locator } from './discoveryTransport'
import { Icon, Status } from './ui'
import './style.css'
import './generation.css'
import './reader.css'

const Reader = lazy(() => import('./Reader').then(module => ({default:module.Reader})))
const PAGE_SIZE = 50
const fileName = (path: string) => path.split('/').at(-1) || path
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试。'

function Login({ onLogin }: { onLogin(session: Session): void }) {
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
      <p>使用本机服务的本人凭证或只读凭证进入；可见资料以实际授权为准。</p>
      <form onSubmit={submit}>
        <label htmlFor="credential">访问凭证</label>
        <input id="credential" type="password" required maxLength={512} ref={field} autoComplete="off" />
        <button className="primary" disabled={busy}>{busy ? '正在验证…' : '进入工作台'}</button>
        {error && <p role="alert" className="error">{error}</p>}
      </form>
    </section>
  </main>
}

function Workbench({ session, onEnd }: { session: Session; onEnd(): void }) {
  const [files, setFiles] = useState<SourceFile[]>([])
  const [folder, setFolder] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [reading,setReading] = useState<SourceFile>()
  const [opened,setOpened] = useState<{note:NoteDigest; source:FixedSource}>()
  const [reference,setReference] = useState<{source:FixedSource; locator?:Locator; serial:number}>()
  const [discovery,setDiscovery] = useState(false)
  const [openFailure,setOpenFailure] = useState('')
  const [editing,setEditing] = useState(false)
  const jumpSequence=useRef(0)
  const [local,setLocal] = useState<{name:string; markdown:string}>()
  const picker = useRef<HTMLInputElement>(null)
  const localRead = useRef(0)
  const [busy, setBusy] = useState(false)
  const [more, setMore] = useState(true)
  const [error, setError] = useState('')
  const [signingOut, setSigningOut] = useState(false)
  const controller = useRef<AbortController | null>(null)
  const selected = files.find(file => file.file_id === selectedId)
  const pathParts = folder ? folder.split('/') : []
  const prefix = folder ? folder + '/' : ''
  const inFolder = files.filter(file => file.relative_path.startsWith(prefix))
  const folders = Array.from(new Set(inFolder.map(file => file.relative_path.slice(prefix.length))
    .filter(relative => relative.includes('/')).map(relative => relative.split('/')[0]))).sort()
  const visible = inFolder.filter(file => !file.relative_path.slice(prefix.length).includes('/'))

  async function loadPage(offset: number) {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setBusy(true)
    setError('')
    try {
      const page = await api.files(offset, current.signal)
      if (current.signal.aborted) return
      setFiles(previous => offset === 0 ? page : [...previous, ...page])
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
  function openFolder(next: string) { setFolder(next); setSelectedId('') }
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
    setDiscovery(false)
  }
  async function signOut() {
    setSigningOut(true)
    try { await api.signOut(); clearGenerationTracking(); controller.current?.abort(); onEnd() }
    catch (error) { setError(errorText(error)) }
    finally { setSigningOut(false) }
  }

  return <div className={'workbench-app'+(discovery?' with-discovery':'')}>
  <div className="workbench-canvas">
  {(reading || local) && <div className="reader-tools">
    <span className="wordmark"><Icon name="book" />NoodleKB</span>
    <button type="button" aria-controls="workbench-discovery" aria-expanded={discovery}
      onClick={()=>{setOpenFailure('');setDiscovery(x=>!x)}}><Icon name="search" />检索与问答</button>
  </div>}
  {(reading || local) && <Suspense fallback={<p role="status">正在打开阅读台…</p>}><Reader
    key={(reading?.file_id || local?.name) + (opened?.note.revision_id || '') + (reference?.serial || '')} file={reading} local={local}
    owner={session.role==='owner'} preferred={opened} fixed={reference?.source} locator={reference?.locator} onEditing={setEditing}
    close={() => {setReading(undefined);setLocal(undefined);setOpened(undefined);setReference(undefined)}} /></Suspense>}
  {!(reading || local) && <div className="desk">
    <header className="top">
      <div className="wordmark"><span aria-hidden="true" className="mark"><Icon name="book" /></span>NoodleKB</div>
      <div className="account"><button type="button" aria-expanded={discovery} aria-controls="workbench-discovery"
        onClick={()=>{setOpenFailure('');setDiscovery(x=>!x)}}><Icon name="search" />检索与问答</button><input aria-label="选择本地 Markdown" ref={picker} type="file" accept=".md,.markdown" hidden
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
        }} /><button onClick={() => picker.current?.click()}>打开本地 Markdown</button><span>{session.role === 'owner' ? '本人' : '只读'}</span>
        <button onClick={signOut} disabled={signingOut}>{signingOut ? '正在退出…' : '退出'}</button></div>
    </header>
    <aside className="rail"><div className="rail-label"><Icon name="folder"/>资料库</div>
      <button className="rail-home" onClick={() => openFolder('')}>全部资料</button>
      <p>按资料在本机的实际目录浏览。只显示当前会话有权查看的文件。</p>
    </aside>
    <main className="library">
      <nav aria-label="当前目录" className="crumbs">
        <button onClick={() => openFolder('')}>全部资料</button>
        {pathParts.map((part, index) => <span key={index}> / <button
          onClick={() => openFolder(pathParts.slice(0, index + 1).join('/'))}>{part}</button></span>)}
      </nav>
      <h1>{pathParts.at(-1) || '资料'}</h1>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="file-list" aria-busy={busy}>
        {folders.map(name => <button key={name} className="row" onClick={() => openFolder(prefix + name)}>
          <span className="badge" aria-hidden="true"><Icon name="folder" /></span><span>{name}</span><span aria-hidden="true">›</span>
        </button>)}
        {visible.map(file => <button key={file.file_id} className={'row' + (selectedId === file.file_id ? ' selected' : '')}
          aria-pressed={selectedId === file.file_id} onClick={() => setSelectedId(file.file_id)}>
          <span className="badge">{file.relative_path.toLowerCase().endsWith('.pdf') ? 'PDF' : 'MD'}</span>
          <span className="row-name">{fileName(file.relative_path)}</span><Status tone={['READY','PARSED'].includes(file.status)?'success':'plain'}>
            {{READY:'已就绪',PARSED:'已解析',OBSERVATION_FAILED:'无法读取'}[file.status] || file.status}</Status>
        </button>)}
        {!visible.length && !folders.length && !busy && !error && <p className="muted">{more ? '已加载资料中没有这一层的文件。' : '这里暂时没有可查看的资料。'}</p>}
      </div>
      {(more || error) && <div className="paging">
        <button disabled={busy} onClick={() => void loadPage(files.length)}>{busy ? '正在读取…' : error ? '重试读取' : '加载更多资料'}</button>
        {more && files.length > 0 && <small>仅显示已加载的目录，不代表全库清单。</small>}
      </div>}
    </main>
    <aside className="details" aria-label="资料详情">
      <h2>资料详情</h2>
      {selected ? <><h3>{fileName(selected.relative_path)}</h3>
        <p>{selected.relative_path}</p>
        {selected.observed_revision_id && <><p className="revision">修订 {selected.observed_revision_id.slice(0,8)}</p><button onClick={() => {++localRead.current;setReading(selected)}}>阅读资料</button></>}
      </> : <p>选择一份资料，查看路径和当前修订。</p>}
      <p className="boundary">可以打开固定版本的原文和已保存的关联笔记。</p>
    </aside>
  </div>}
  {session.role==='owner' && <div hidden={Boolean(reading || local)}>
    <GenerateBar file={selected} openSaved={(source,label,note)=>{
      ++localRead.current
      setReference(undefined)
      setOpened({source,note})
      setReading({file_id:source.file_id,relative_path:label,observed_revision_id:source.revision_id,status:'READY'})
    }}/>
  </div>}
  </div>
  {openFailure && <p className="open-failure" role="alert">{openFailure}</p>}
  <Discovery hidden={!discovery} owner={session.role==='owner'} close={()=>setDiscovery(false)}
    source={reading || (!local ? selected : undefined)} folder={folder} open={openEvidence}/>
  </div>
}

function App() {
  const [session, setSession] = useState<Session>()
  const [loading, setLoading] = useState(true)
  const [connectionError, setConnectionError] = useState('')
  function restore() {
    setLoading(true)
    setConnectionError('')
    api.session().then(setSession).catch(error => {
      if (!(error instanceof ApiError && error.status === 401)) setConnectionError(errorText(error))
    }).finally(() => setLoading(false))
  }
  useEffect(restore, [])
  if (loading) return <main className="entrance"><p role="status">正在连接本机工作台…</p></main>
  if (connectionError) return <main className="entrance"><section className="login">
    <h1>未能连接工作台</h1><p role="alert">{connectionError}</p><button onClick={restore}>重试</button>
  </section></main>
  return session ? <Workbench session={session} onEnd={() => setSession(undefined)} /> : <Login onLogin={setSession} />
}

createRoot(document.getElementById('root')!).render(<App />)
