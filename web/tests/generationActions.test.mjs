import assert from 'node:assert/strict'
import test from 'node:test'
import { generationActions } from '../src/generationActions.ts'

const held = {state:'FAILED', error_code:'GENERATION_DRAFT_NOT_READY', result:{draft_available:true}}

test('a frozen partial draft can be read without resubmitting the failed note', () => {
  assert.deepEqual(generationActions(held), {draft:true, resume:false})
  assert.deepEqual(generationActions({...held,result:{draft_available:false}}), {draft:false, resume:false})
  assert.deepEqual(generationActions({...held,book:{restart_blocked:'new-attempt'}}), {draft:false, resume:true})
})

test('a save failure keeps recovery available, stale draft flags do not expose running or saved notes', () => {
  assert.deepEqual(generationActions({...held,error_code:'SAVE_FAILED'}), {draft:true, resume:true})
  assert.deepEqual(generationActions({...held,error_code:'GENERATION_STOPPED',result:null}), {draft:false, resume:true})
  for(const state of ['QUEUED','RUNNING','CANCELLED','COMPLETED']){
    assert.deepEqual(generationActions({...held,state}), {draft:false, resume:false})
  }
})
