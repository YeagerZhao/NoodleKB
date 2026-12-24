import {useEffect, useRef, useState} from 'react'
import {ApiError, request} from './api'
import {Icon, Segmented, Status} from './ui'
import {
  folderInput, folderRestriction, grantKey, permissions, prerequisites, projectSources, selectGrants, togglePermission,
  type AccessList, type Client, type Permission,
} from './mcpGrants'
import './mcpAccess.css'

const root = '/v1/workbench/mcp/'
const clientPath = (client:Client) => 'clients/'+encodeURIComponent(client.client_id)
const kinds = {files:'文件操作',edit:'笔记修改',access:'权限申请'}
const descriptions:Record<Permission,string> = {
  sources:'可向云端发送查询，返回原文片段', notes:'按已授权原文查找笔记',
  enhanced:'允许将原文片段发往云端模型', edit:'读取笔记，改稿由本人确认后写入',
  generate:'向外部客户端提供原文与图片', publish:'允许新建笔记，不覆盖已有笔记',
  files:'查看片段并规划移动，默认需本人确认', files_auto:'无需本人逐次确认，请谨慎开启',
}
const impact = {
  files:'批准后立即按上方计划移动文件。',
  edit:'批准后立即保存为新版笔记。',
  access:'批准后立即生效。该客户端的其他待确认申请将失效。',
}
type Section = 'clients'|'pending'|'events'
type Token = {client_id:string;token:string}
type Mutation = {path:string;body:unknown;method?:'PUT';message:string;approval?:keyof typeof kinds}
type Receipt = Partial<Token> & {result?:{revision_id?:string;moved?:number;items?:unknown[]}}

function receiptMessage(change:Mutation,result:Receipt['result']) {
  if(change.approval==='edit'&&result?.revision_id)
    return change.message+' 已保存新修订 '+result.revision_id
  if(change.approval==='files'&&result?.items&&result.moved!==undefined)
    return change.message+' 实际归位 '+result.moved+' / '+result.items.length+' 份，请在外部任务中核对回执。'
  return change.message
}

function TokenReceipt({value,done}:{value:Token;done:()=>void}) {
  const [shown,setShown]=useState(false)
  const [notice,setNotice]=useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(value.token)
      setNotice('已复制，请妥善保管。')
    } catch { setNotice('无法访问剪贴板，请显示令牌后手动复制。') }
  }
  return <div className="project-body mcp-secret">
    <h3>{value.client_id} 的新令牌</h3>
    <p>令牌只在这里提供一次。请保存到该客户端的安全配置中，关闭后无法再次查看。</p>
    {shown&&<pre>{value.token}</pre>}
    <div className="project-flex">
      <button aria-expanded={shown} onClick={()=>setShown(!shown)}>{shown?'隐藏令牌':'显示令牌'}</button>
      <button onClick={()=>void copy()}>复制令牌</button>
      <button className="primary" onClick={done}>完成并关闭令牌</button>
    </div>
    <p role="status">{notice}</p>
  </div>
}

function AccessEditor({data,client,cancel,save,busy,error}:{
  data:AccessList;client?:Client;cancel():void;save(change:Mutation):void;busy:boolean;error:string
}) {
  const [name,setName]=useState(client?.client_id||'')
  const [caps,setCaps]=useState<Permission[]>(client?.capabilities||['sources'])
  const [ids,setIds]=useState(client?.project_ids||[])
  const [grants,setGrants]=useState(client?.grants||[])
  const [allow,setAllow]=useState(client?.allow_folders||[])
  const [deny,setDeny]=useState(client?.deny_folders||[])
  const rules=[['允许',allow,setAllow],['排除',deny,setDeny]] as const
  const [draft,setDraft]=useState('')
  const path=folderInput(draft)
  const restricted=allow.length>0||deny.length>0
  const pendingPath=!!draft.trim()
  const [query,setQuery]=useState('')
  const [folder,setFolder]=useState('')
  const project=data.projects.find(item=>item.id===folder)
  const scope=project?projectSources(data.sources,project.prefix):data.sources
  const visible=scope.filter(item=>item.path.toLowerCase().includes(query.trim().toLowerCase()))
  const selected=new Set(grants.map(grantKey))
  const restrictions=new Map(data.sources.map(source=>[grantKey(source),folderRestriction(source.path,allow,deny)]))
  const stale=grants.filter(grant=>!restrictions.has(grantKey(grant)))
  const effective=grants.filter(grant=>restrictions.get(grantKey(grant))==='').length
  const eligible=visible.filter(source=>!restrictions.get(grantKey(source)))
  const views=new Map<string,number>()
  for(const source of data.sources)views.set(source.file_id,(views.get(source.file_id)||0)+1)
  const validName=/^[A-Za-z0-9_-]{1,64}$/.test(name)
  const needsProject=caps.includes('files')&&!ids.length
  function submit() {
    const body={capabilities:caps,project_ids:caps.includes('files')?ids:[],grants,allow_folders:allow,deny_folders:deny}
    save(client
      ? {path:clientPath(client),method:'PUT',body:{...body,version:client.version},message:name+' 的授权已更新。'}
      : {path:'clients',body:{...body,client_id:name},message:name+' 已创建。'})
  }
  return <>
    <div className="project-body mcp-editor">
      {client ? <h3>修改授权 · {client.client_id}</h3> :
        <label className="mcp-name">客户端 ID
          <input aria-label="客户端 ID" disabled={busy} value={name} onChange={e=>setName(e.target.value)} autoComplete="off" spellCheck={false}
            placeholder="例如 codex-home" maxLength={64} aria-describedby="mcp-id-rule"/>
          <small id="mcp-id-rule">1 至 64 位英文字母、数字、下划线或短横线</small>
        </label>}
      {client&&data.pending.some(item=>item.client_id===name)&&
        <p className="mcp-warning">保存授权后，该客户端的待确认申请将失效。</p>}
      <fieldset disabled={busy}>
        <legend>允许的操作</legend>
        <div className="mcp-options">
          {(Object.keys(permissions) as Permission[]).map(key=>{
            const parent=prerequisites[key]
            const locked=parent&&!caps.includes(parent)
            return <label key={key}><input type="checkbox" checked={caps.includes(key)} disabled={locked}
              aria-label={permissions[key]} onChange={()=>setCaps(togglePermission(caps,key))}/>
              <span>{permissions[key]}<small>{locked?'需先开启「'+permissions[parent]+'」':descriptions[key]}</small></span>
            </label>
          })}
        </div>
      </fieldset>
      {caps.includes('files')&&<fieldset disabled={busy}>
        <legend>文件管理项目</legend>
        <p>只可管理所选项目中已获授权的资料。请在下方单独勾选资料。</p>
        {data.projects.map(item=><label key={item.id}>
          <input type="checkbox" checked={ids.includes(item.id)} onChange={e=>setIds(e.target.checked
            ? [...ids,item.id] : ids.filter(id=>id!==item.id))}/>
          <span>{item.title}<small>{item.prefix}</small></span>
        </label>)}
        {!data.projects.length&&<p>暂无项目，请先在对话首页创建。</p>}
      </fieldset>}
      <fieldset disabled={busy}>
        <legend>授权资料 · 已选 {grants.length} 项，生效 {effective} 项</legend>
        <p>只授权所选文件的当前修订和解析视图。新增或换版的资料需另行勾选。</p>
        <details className="mcp-folders">
          <summary>目录限制 · {allow.length?'允许 '+allow.length+' 个目录':'全部已选资料'}{deny.length>0&&'，排除 '+deny.length+' 个目录'}</summary>
          <p>目录包含所有子目录。允许列表为空时，全部已选资料均可用。排除优先，已勾选的版本会保留，移出限制后恢复生效。</p>
          <div className="project-flex">
            <input aria-label="资料库相对目录" placeholder="选择或输入资料库相对目录" list="mcp-folders"
              autoComplete="off" spellCheck={false} value={draft} onChange={e=>setDraft(e.target.value)}/>
            <datalist id="mcp-folders">{data.folders.map(value=><option key={value} value={value}/>)}</datalist>
            {rules.map(([label,items,set])=>
              <button key={label} disabled={!path||items.length>=128||items.some(item=>item.toLowerCase()===path.toLowerCase())}
                onClick={()=>{set([...items,path]);setDraft('')}}>添加{label}目录</button>)}
          </div>
          {pendingPath&&!path&&<p role="alert" className="error">请输入相对目录，例如 sources/课程/参考。不可包含上级路径。</p>}
          {rules.some(([,items])=>items.length>=128)&&<p>允许和排除目录各可添加 128 个。</p>}
          {rules.map(([label,items,set])=>
            items.map(item=><div className="project-flex mcp-rule" key={label+item}>
              <strong>{label}</strong><span>{item}</span>
              <button aria-label={'移除'+label+'目录 '+item} onClick={()=>set(items.filter(entry=>entry!==item))}>移除</button>
            </div>))}
        </details>
        <div className="project-flex mcp-filters">
          <select aria-label="按项目筛选资料" value={folder} onChange={e=>{setFolder(e.target.value);setQuery('')}}>
            <option value="">全部项目</option>
            {data.projects.map(item=><option key={item.id} value={item.id}>{item.title} · {item.prefix}</option>)}
          </select>
          <input type="search" placeholder="按路径查找" aria-label="按路径查找" value={query}
            onChange={e=>setQuery(e.target.value)}/>
          <button disabled={pendingPath||!eligible.length} onClick={()=>setGrants(selectGrants(grants,eligible,true))}>
            {query.trim()?'勾选筛选结果':project&&!restricted?'勾选项目资料':'全选范围内资料'}（{eligible.length}）</button>
        </div>
        {visible.some(source=>views.get(source.file_id)!>1)&&
          <p>同一文件有多个解析视图，请按需勾选。批量勾选包含范围内的全部视图。</p>}
        {stale.length>0&&<p className="mcp-warning">有 {stale.length} 份原授权不在当前列表，未自动换版。
          <button onClick={()=>setGrants(selectGrants(grants,stale,false))}>移除失效授权</button></p>}
        <div className="mcp-sources">
          {visible.map(source=>{
            const key=grantKey(source), reason=restrictions.get(key), checked=selected.has(key)
            return <label key={key} className={reason?'mcp-filtered':''}>
            <input type="checkbox" checked={checked} disabled={!!reason&&!checked}
              onChange={e=>setGrants(selectGrants(grants,[source],e.target.checked))}/>
            <span>{source.path}{views.get(source.file_id)!>1&&<small>视图 {source.view_id}</small>}</span>
            {(reason||checked)&&<small>{reason||'生效'}</small>}
          </label>})}
          {!visible.length&&<p>{data.sources.length?'没有匹配的资料。':'暂无可授权资料，请先同步并解析原文。'}</p>}
        </div>
      </fieldset>
    </div>
    <footer>
      {error&&<p className="error" role="alert">{error}</p>}
      <small>{pendingPath?'请先添加或清空输入的目录':!caps.length?'请至少选择一项操作':needsProject?'请选择文件管理项目':
        !validName?'请填写有效的客户端 ID':caps.length+' 项操作 · '+effective+' / '+grants.length+' 项资料生效'}</small>
      <button disabled={busy} onClick={cancel}>取消</button>
      <button className="primary" disabled={busy||pendingPath||!validName||!caps.length||needsProject}
        onClick={submit}>{client?'保存授权':'创建并生成令牌'}</button>
    </footer>
  </>
}

function ClientRow({client,data,busy,edit,save}:{
  client:Client;data:AccessList;busy:boolean;edit():void;save(change:Mutation):void
}) {
  const [action,setAction]=useState<'rotate'|'revoke'>()
  const names=new Map(data.sources.map(source=>[grantKey(source),source.path]))
  const {allow_folders:allow=[],deny_folders:deny=[]}=client
  const grants=client.grants.map(item=>{
    const path=names.get(grantKey(item))
    const reason=path?folderRestriction(path,allow,deny):'当前不可用'
    return {item,path,reason:client.enabled?reason:'已撤销'}
  })
  const rotate=client.enabled?'轮换令牌':'重新启用'
  return <article className="project-report">
    <div className="project-flex">
      <strong>{client.client_id}</strong>
      <Status tone={client.enabled?'success':'plain'}>{client.enabled?'已启用':'已撤销'}</Status>
      <small>版本 {client.version}</small>
    </div>
    <p>{!client.enabled&&'已停用的权限 · '}{client.capabilities.map(key=>permissions[key]||key).join('、')}</p>
    <details>
      <summary>授权范围 · {grants.filter(entry=>!entry.reason).length} / {grants.length} 项资料生效 · {client.project_ids.length} 个文件管理项目</summary>
      <p>允许目录 · {allow.join('、')||'全部已选资料'}<br/>排除目录 · {deny.join('、')||'无'}</p>
      {client.project_ids.map(id=><p key={id}>项目 · {data.projects.find(p=>p.id===id)?.prefix||id}</p>)}
      {grants.map(({item,path,reason})=><p key={grantKey(item)}>{reason||'生效'} · {path||item.file_id}
        <small>修订 {item.revision_id} · 视图 {item.view_id}</small></p>)}
    </details>
    {action?<div className="mcp-warning">
      <p>{action==='revoke'?'撤销后，客户端将无法再使用旧令牌访问资料。':
        client.enabled?'新令牌立即生效，旧令牌永久失效。':'将恢复上方授权并生成新令牌，旧令牌永久失效。'}</p>
      {data.pending.some(item=>item.client_id===client.client_id)&&<p>该客户端的待确认申请也将失效。</p>}
      <div className="project-flex">
        <button disabled={busy} onClick={()=>setAction(undefined)}>取消</button>
        <button className="mcp-danger" disabled={busy} onClick={()=>save({
          path:clientPath(client)+'/'+action,body:{version:client.version},
          message:client.client_id+(action==='revoke'?' 的授权已撤销。':' 已生成新令牌。')
        })}>确认{action==='revoke'?'撤销':rotate}</button>
      </div>
    </div>:<div className="project-flex mcp-actions">
      {client.enabled&&<button disabled={busy} onClick={edit}>修改授权</button>}
      <button disabled={busy} onClick={()=>setAction('rotate')}>{rotate}</button>
      {client.enabled&&<button className="mcp-danger" disabled={busy} onClick={()=>setAction('revoke')}>撤销授权</button>}
    </div>}
  </article>
}

export function McpAccess({close,tasks,refreshFiles}:{close():void;tasks():void;refreshFiles():void}) {
  const dialog=useRef<HTMLDialogElement>(null)
  const [section,setSection]=useState<Section>('clients')
  const [editor,setEditor]=useState<Client|'new'>()
  const [token,setToken]=useState<Token>()
  const [data,setData]=useState<AccessList>()
  const [reload,setReload]=useState(0)
  const [error,setError]=useState('')
  const [status,setStatus]=useState('')
  const [busy,setBusy]=useState(false)
  useEffect(()=>{dialog.current?.showModal()},[])
  useEffect(()=>{
    if(token)return
    const ctrl=new AbortController()
    request<AccessList>(root+'clients',{signal:ctrl.signal}).then(result=>{
      if(!ctrl.signal.aborted)setData(result)
    }).catch(e=>{if(!ctrl.signal.aborted)setError(e.message)})
    return ()=>ctrl.abort()
  },[reload,token])
  function reset() {
    setError('');setStatus('');setEditor(undefined)
  }
  async function save(change:Mutation) {
    if(busy)return
    setBusy(true);setError('');setStatus('')
    try {
      const result=await request<Receipt>(root+change.path,{
        method:change.method||'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(change.body)
      })
      setData(undefined);setEditor(undefined);setStatus(receiptMessage(change,result?.result))
      if(result?.token&&result.client_id)setToken({client_id:result.client_id,token:result.token})
      else setReload(n=>n+1)
      if(change.approval==='files'||change.approval==='edit')refreshFiles()
    } catch(e) {
      setError(e instanceof ApiError ? e.message : '未收到回执，请刷新核对结果。令牌丢失时请轮换。')
    } finally {setBusy(false)}
  }
  return <dialog className="host-dialog mcp-access" ref={dialog} aria-label="外部授权"
    onCancel={e=>{if(busy)e.preventDefault()}} onClose={close}>
    <header>
      <h2>外部授权</h2>
      {!token&&!editor&&<>
        <button disabled={busy} onClick={tasks}>外部任务</button>
        <button disabled={busy} onClick={()=>{reset();setData(undefined);setReload(n=>n+1)}}>刷新</button>
      </>}
      <button className="quiet-button" disabled={busy} onClick={close} aria-label="关闭"><Icon name="close"/></button>
    </header>
    {token?<TokenReceipt value={token} done={()=>setToken(undefined)}/>:
      editor&&data?<AccessEditor data={data} client={editor==='new'?undefined:editor} cancel={reset} busy={busy}
        error={error} save={save}/>:<div className="project-body">
      <div className="project-flex mcp-nav">
        <Segmented<Section> label="授权管理" value={section} onChange={next=>{if(data)reset();setSection(next)}} options={[
          {value:'clients',label:'客户端',disabled:busy},
          {value:'pending',label:'待确认'+(data?.pending.length?' '+data.pending.length:''),disabled:busy},
          {value:'events',label:'审计记录',disabled:busy},
        ]}/>
        {data&&section==='clients'&&<button className="primary" disabled={busy} onClick={()=>{reset();setEditor('new')}}>
          <Icon name="plus"/>新建客户端</button>}
      </div>
      {status&&<p role="status">{status}</p>}
      {error&&<p role="alert" className="error">{error}</p>}
      {!data&&!error&&<p role="status">正在读取授权…</p>}
      {data&&section==='clients'&&<>
        <p>这里显示整个资料库中通过工作台创建的 MCP 客户端。每个客户端按所选操作和资料访问。</p>
        {!data.clients.length&&<p>暂无客户端。新建后可将令牌配置到外部应用。</p>}
        {data.clients.map(client=><ClientRow key={client.client_id} client={client} data={data}
          busy={busy} edit={()=>{reset();setEditor(client)}} save={save}/>)}
      </>}
      {data&&section==='pending'&&<>
        <p>核对申请内容后再决定。需要审图的候选稿请到「外部任务」处理。</p>
        {!data.pending.length&&<p>暂无待确认的申请。</p>}
        {data.pending.map(item=><article className="project-report" key={item.id}>
          <strong>{item.client_id} · {kinds[item.kind]}</strong>
          <p>{item.summary}</p>
          <small>申请内容含客户端提供的文字，请核对实际变更。</small>
          <pre>{item.details}</pre>
          <p>{impact[item.kind]}</p>
          <div className="project-flex">
            {[false,true].map(approved=><button key={String(approved)} disabled={busy} className={approved?'primary':''}
              onClick={()=>void save({path:'decisions/'+encodeURIComponent(item.id),body:{approved},
                approval:approved?item.kind:undefined,message:item.client_id+' 的'+kinds[item.kind]+'已'+(approved?'批准。':'拒绝。')})}>
              {approved?'批准':'拒绝'}</button>)}
          </div>
        </article>)}
      </>}
      {data&&section==='events'&&<>
        <p>最近 100 条操作，按时间从新到旧排列。</p>
        {!data.events.length&&<p>暂无审计记录。</p>}
        {data.events.map((event,i)=><article className="project-report" key={i}>
          <div className="project-flex"><strong>{event.client_id}</strong><span>{event.result}</span>
            <small>{new Date(event.at).toLocaleString()} · {event.duration_ms} ms</small></div>
          <p>{[event.tool,event.action].filter(Boolean).join(' · ')}</p>
        </article>)}
      </>}
    </div>}
  </dialog>
}
