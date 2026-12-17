// node --test web/tests/chatRuntime.test.mjs (Node 24+)
import assert from 'node:assert/strict'
import test from 'node:test'
import { conversationScope, expectedPlanId, lastPlanTurn } from '../src/chatRuntime.ts'

const reader = { file_id:'reading', revision_id:'r1', view_id:'v1' }
const pinned = { file_id:'selected', revision_id:'r2', view_id:'v2' }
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
