// node --test web/tests/chatRuntime.test.mjs (Node 24+)
import assert from 'node:assert/strict'
import test from 'node:test'
import { autoOrigin, chatRetrieval, citationText, continuationInput, conversationScope, decisionResult, entryLink, expectedPlanId,
  goalStates, lastPlanTurn, resumeReadiness, retrievalLabel, statusNoteLink, traceEnding, upsertChatTurn } from '../src/chatRuntime.ts'

test('only authorized chat queries send a preference and Fast never grants reranking', () => {
  for (const preset of ['auto','fast','enhanced']) {
    assert.deepEqual(chatRetrieval(true,preset), {allow_query_cloud:true,preset,allow_rerank_cloud:preset!=='fast'})
    assert.deepEqual(JSON.parse(JSON.stringify(chatRetrieval(false,preset))), {allow_query_cloud:false,allow_rerank_cloud:false})
  }
})

test('retrieval receipts distinguish vector hits, evidence support and incomplete indexing', () => {
  assert.match(retrievalLabel({mode:'fast',status:'matched'}), /^Fast.*命中相关片段/)
  assert.match(retrievalLabel({mode:'enhanced',status:'matched'}), /^Enhanced.*支持各个问题/)
  assert.match(retrievalLabel({mode:'enhanced',status:'partial',complete:false}), /^Enhanced.*部分问题.*缺少向量索引/)
  assert.match(retrievalLabel({mode:'fast',status:'no_results'}), /^Fast.*未命中/)
  assert.doesNotMatch(retrievalLabel({mode:'enhanced',status:'no_results'}), /原文引用/)
  assert.match(retrievalLabel({mode:'enhanced',status:'no_results'},true), /^Enhanced.*未命中.*原文引用/)
  assert.doesNotMatch(retrievalLabel({mode:'enhanced'}), /支持|命中/)
})

test('partial causes distinguish limited reads and unsupported paragraphs without repeating index status', () => {
  const observation={limitations:['index_incomplete','paragraph_filtered'],supplement_cited:false,
    retrieval:{status:'matched',index_complete:false}}
  const label=decisionResult({mode:'enhanced',observation,result:'partial'},'部分有据')
  assert.equal(label.match(/索引不完整/g)?.length,1)
  assert.match(label,/过滤空段或无效引用/)
  assert.match(label,/未引用补读原文/)
  assert.doesNotMatch(decisionResult({result:'partial',observation:{limitations:['opening_only']}},'概览'),/索引|预算/)
})

test('decision coverage keeps question numbers and counts final sources separately from citations', () => {
  const observation={citations:4,sources:2,retrieval:{status:'partial',index_complete:false,
    questions:[{id:2,status:'matched'},{id:3,status:'partial'},{id:4,status:'no_match'}]}}
  const display=decisionResult({mode:'enhanced',observation,result:'partial'},'部分有据')
  assert.match(display,/子问 2 命中.*子问 3 部分命中.*子问 4 未命中.*索引不完整/)
  assert.match(display,/4 条依据.*2 份来源/)
  assert.equal(decisionResult({observation:{citations:1}},'已回答'),'已回答 · 1 条依据')
})

test('gap reads distinguish no new evidence from empty inventory and original page citations', () => {
  const empty='未找到资料'
  assert.equal(decisionResult({mode:'gap',result:'no_matches'},empty),'未补充新证据')
  assert.equal(decisionResult({mode:'notes',result:'no_matches'},empty),empty)
  const retrieval={status:'no_results',index_complete:true,questions:[1,2].map(id=>({id,status:'no_match'}))}
  const step={mode:'enhanced',result:'answered',observation:{retrieval,citations:2,sources:1}}
  assert.match(decisionResult(step,'已回答'),/子问 1 未命中.*子问 2 未命中.*原文回读有据.*2 条依据.*1 份来源/)
  assert.doesNotMatch(decisionResult({...step,observation:{retrieval,citations:0,sources:0}},'未找到依据'),/原文回读有据/)
})

test('a missed search is distinct from a failed answer, and unfinished goals do not imply publication', () => {
  const observation={retrieval:{status:'no_results',index_complete:true}}
  assert.equal(decisionResult({observation,result:'insufficient'},'没有足够证据'),'检索未命中')
  assert.match(decisionResult({observation,result:'answered'},'已回答'),/检索未命中.*已回答/)
  assert.match(goalStates.pending,/未执行/)
  assert.match(goalStates.waiting,/等待/)
  assert.doesNotMatch(traceEnding({termination:'waiting'},'已保存'),/已保存|完成/)
  assert.match(traceEnding({termination:'no_progress',control:[{selected_by:'runtime',action:'retain'}]},'已回答'),/程序保留已有回答.*未获得新信息/)
  assert.match(traceEnding({termination:'budget_exhausted'},'已回答'),/预算/)
  assert.equal(traceEnding({termination:'clarification',control:[{selected_by:'model',action:'clarify'}]},'请明确资料'),'模型请求澄清')
  assert.match(traceEnding({termination:'waiting',control:[{selected_by:'runtime',action:'resume'}]},'预览'),/程序从保存回执恢复/)
  assert.match(traceEnding({termination:'waiting',control:[{selected_by:'runtime',action:'rebind_saved'}]},'预览'),/按已保存版本重新接续.*等待确认/)
  assert.equal(traceEnding({},'已回答'),'已回答')
})

test('citation cards show readable PDF table cells without interpreting HTML', () => {
  assert.equal(citationText('<table><tr><th>X</th><th>Y</th></tr><tr><td>1</td><td>2</td></tr></table>\nAfter'),
    'X | Y\n1 | 2\n\nAfter')
  assert.equal(citationText('x < y and z > 2'), 'x < y and z > 2')
})

const reader = { file_id:'reading', revision_id:'r1', view_id:'v1' }
const pinned = { file_id:'selected', revision_id:'r2', view_id:'v2' }
const origin={thread_id:'thread',turn_id:'original',status:'generation_ready',result:{
  generation:{turn_id:'original',source:reader,job_id:'job'},
  continuation:{origin_turn_id:'original',state:'waiting',number:2,auto:true},
}}

test('only a single waiting automatic request with a known generation job can be observed', () => {
  const noJob={...origin,result:{...origin.result,generation:{...origin.result.generation,job_id:null}}}
  assert.equal(autoOrigin('thread',[noJob],{}),undefined)
  assert.equal(autoOrigin('thread',[noJob],{original:'accepted'}),noJob)
  assert.equal(autoOrigin('thread',[origin],{}),origin)
  assert.equal(autoOrigin('elsewhere',[origin],{}),undefined)
  const manual={...origin,result:{...origin.result,continuation:{...origin.result.continuation,auto:false}}}
  assert.equal(autoOrigin('thread',[manual],{}),undefined)
  assert.equal(continuationInput(manual,'auto',true),undefined)
  assert.equal(autoOrigin('thread',[origin,{status:'running'}],{}),undefined)
  assert.equal(autoOrigin('thread',[origin,{result:{proposal:{state:'pending'}}}],{}),undefined)
  const another={...origin,turn_id:'second',result:{
    generation:{...origin.result.generation,turn_id:'second',job_id:'another'},
    continuation:{...origin.result.continuation,origin_turn_id:'second'},
  }}
  assert.equal(autoOrigin('thread',[origin,another],{}),undefined)
})

test('only an exact completed generation receipt unlocks the preview', () => {
  const job={job_id:'job',source:reader,state:'COMPLETED',result:{note_id:'note',revision_id:'nv2'}}
  const check=patch=>resumeReadiness({...job,...patch},'job',reader)
  assert.equal(check({}),'saved')
  assert.equal(check({state:'QUEUED'}),'waiting')
  assert.equal(check({state:'RUNNING'}),'waiting')
  assert.equal(check({state:'FAILED'}),'stopped')
  assert.equal(check({result:{draft_available:true}}),'stopped')
  assert.equal(check({result:{note_id:'note'}}),'stopped')
  assert.equal(check({source:{...reader,view_id:'v2'}}),'stopped')
  assert.equal(check({source:pinned}),'stopped')
  assert.equal(check({job_id:'second'}),'stopped')
})

test('automatic resume after refresh uses one key, the original scope and no write decision', () => {
  assert.equal(continuationInput(origin,'auto',false),undefined)
  const request=continuationInput(origin,'auto',true)
  assert.deepEqual(continuationInput(structuredClone(origin),'auto',true),request)
  assert.deepEqual(request,{thread_id:'thread',selected_sources:[reader],allow_generation_cloud:true,
    text:'继续',client_turn_id:'resume-original',resume_turn_id:'original'})
})

test('only cancellation can target a paused task explicitly, even without model consent', () => {
  assert.equal(continuationInput(origin,'continue',true),undefined)
  const cancel=continuationInput(origin,'cancel',false)
  assert.deepEqual(cancel.selected_sources,[reader])
  assert.equal(cancel.continuation_turn_id,'original')
  assert.equal(cancel.resume_turn_id,undefined)
  assert.equal(cancel.text,'取消后续修改')
  assert.equal(cancel.allow_generation_cloud,false)
  assert.equal(continuationInput({...origin,status:'forbidden'},'cancel',true),undefined)
})

test('a task query leaves the waiting origin intact and a cancellation disables it immediately', () => {
  const turns=upsertChatTurn([origin],{thread_id:'thread',turn_id:'check',status:'task_status',
    result:{task_status:{kind:'generation',state:'saved',origin_turn_id:'original'}}})
  assert.equal(turns[0],origin)
  const updated=upsertChatTurn(turns,{thread_id:'thread',turn_id:'cancel',status:'task_status',
    result:{continuation:{...origin.result.continuation,state:'cancelled'}}})
  assert.equal(updated[0].result.continuation.state,'cancelled')
  assert.equal(continuationInput(updated[0],'cancel',true),undefined)
  assert.equal(continuationInput(updated[0],'auto',true),undefined)
  assert.equal(origin.result.continuation.state,'waiting')
})

test('read-only results link fixed versions, never a partial or unparsed item', () => {
  const entry={...reader,relative_path:'course.pdf',kind:'PDF'}
  assert.deepEqual(entryLink(entry),entry)
  assert.equal(entryLink({...entry,view_id:null}),undefined)
  assert.equal(entryLink({...entry,note_id:'note'}),undefined)
  const status={kind:'generation',state:'saved',source:reader,note_id:'note',revision_id:'note-v2'}
  assert.deepEqual(statusNoteLink(status),{...reader,note_id:'note',note_revision_id:'note-v2'})
  assert.equal(statusNoteLink({...status,revision_id:null}),undefined)
  assert.equal(statusNoteLink({...status,source:null}),undefined)
  assert.equal(statusNoteLink({...status,state:'unknown'}),undefined)
})
const wire = obj => JSON.parse(JSON.stringify(obj))

test('an implicit reader selection may follow a task, an explicit selection must stay fixed', () => {
  const folder='sources/courses'
  assert.deepEqual(wire(conversationScope([reader], undefined, folder, true)), {
    selected_sources:[reader], current_folder:folder, following_source:true
  })
  assert.deepEqual(wire(conversationScope([reader], undefined, folder, false)), {
    selected_sources:[reader], current_folder:folder
  })
  assert.deepEqual(wire(conversationScope([], undefined, '', false)), {selected_sources:[]})
})

test('an explicit note edit cannot inherit the folder, reading pane or a previous selection', () => {
  assert.deepEqual(wire(conversationScope([pinned], {kind:'all'}, '00_inbox', true, reader)), {
    selected_sources:[reader]
  })
})

test('opening a citation in a project keeps the whole project searchable until the user pins a file', () => {
  const folder='sources/courses'
  assert.deepEqual(wire(conversationScope([], undefined, folder, true, undefined, reader)), {
    selected_sources:[], current_folder:folder, reading_source:reader
  })
  assert.deepEqual(wire(conversationScope([pinned], undefined, folder, false, undefined, reader)), {
    selected_sources:[pinned], current_folder:folder
  })
  assert.deepEqual(wire(conversationScope([], undefined, folder, true, pinned, reader)), {
    selected_sources:[pinned]
  })
})

test('a compound answer and a status check share one plan, while a new thread starts clean', () => {
  const initial={status:'organization',result:{organization:{plan_id:'old'}}}
  const check={status:'organization',result:{organization:{plan_id:'old'}}}
  const combined={status:'partial',result:{organization:{plan_id:'new'},retrieval:{mode:'overview'}}}
  const turns=[initial,check,combined,{status:'running',result:null}]
  assert.equal(lastPlanTurn(turns,'old'),check)
  assert.equal(lastPlanTurn(turns),combined)
  assert.equal(lastPlanTurn(turns,'unknown'),undefined)
  assert.equal(lastPlanTurn([]),undefined)
})

test('chat guards refer to the last visible receipt in this thread, even before a plan exists', () => {
  const record=(status,plan_id)=>({thread_id:'here',status,result:{organization:{plan_id}}})
  const latest=lastPlanTurn([record('organization','known'),record('forbidden','hidden'),record('running','in-flight')])
  assert.equal(expectedPlanId('here',latest),'known')
  assert.equal(expectedPlanId('other',latest),null)
  assert.equal(expectedPlanId(undefined,latest),null)
  assert.deepEqual(wire({expected_plan_id:expectedPlanId('here',lastPlanTurn([]))}),{expected_plan_id:null})
})

test('a pending 51st turn keeps one published plan until a replacement arrives', () => {
  const turn=(id,status='answered',plan_id)=>({turn_id:id,thread_id:'here',status,
    result:plan_id?{organization:{plan_id}}:null})
  const old=turn('initial','organization','known')
  let turns=[old,...Array.from({length:49},(_,i)=>turn(String(i)))]
  turns=upsertChatTurn(turns,turn('next','running','pending'))
  assert.equal(turns.length,51)
  assert.equal(expectedPlanId('here',lastPlanTurn(turns)),'known')
  turns=upsertChatTurn(turns,turn('next','failed'))
  for(let n=0;n<55;n++) turns=upsertChatTurn(turns,turn('question-'+n))
  assert.equal(turns.length,51)
  assert.equal(turns[0],old)
  assert.equal(turns[1].turn_id,'question-5')
  turns=upsertChatTurn(turns,turn('replace','running'))
  turns=upsertChatTurn(turns,turn('replace','failed','moved-before-answer-failed'))
  assert.equal(turns.length,50)
  assert.equal(lastPlanTurn(turns,'known'),undefined)
  assert.equal(expectedPlanId('here',lastPlanTurn(turns)),'moved-before-answer-failed')
  assert.equal(lastPlanTurn(upsertChatTurn(turns,{...turn('other'),thread_id:'other'})),undefined)
})

test('older pending edit and generation controls survive until their own decisions arrive', () => {
  const edit={thread_id:'thread',turn_id:'edit',status:'edit_preview',result:{proposal:{state:'pending'}}}
  const plan={thread_id:'thread',turn_id:'plan',status:'organization',result:{organization:{plan_id:'plan'}}}
  let history=[origin,plan,edit]
  for (let i=0;i<60;i++) history=upsertChatTurn(history,{thread_id:'thread',turn_id:String(i),status:'answered'})
  assert.deepEqual(history.slice(0,3),[origin,plan,edit])
  assert.equal(history.length,53)
  assert.equal(autoOrigin('thread',history,{}),undefined)
  history=upsertChatTurn(history,{...edit,result:{proposal:{state:'saved'}}})
  assert.equal(history.length,52)
  assert.equal(autoOrigin('thread',history,{}),origin)
  history=upsertChatTurn(history,{thread_id:'thread',turn_id:'next',status:'task_status',
    result:{continuation:{...origin.result.continuation,state:'cancelled'}}})
  assert.equal(history.length,51)
  assert.equal(history[0],plan)
  assert.equal(autoOrigin('thread',history,{}),undefined)
})
