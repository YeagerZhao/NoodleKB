// node --test web/tests/readingLink.test.mjs (Node 24+)
import assert from 'node:assert/strict'
import test from 'node:test'
import { pdfDirectory, readingTarget } from '../src/readerModel.ts'

test('PDF uses actual chapter anchors and avoids guessing sibling pages',()=>{
  const headings=[1,2,3,3,3].map((depth,i)=>({id:String(i),depth,title:String(i),refs:[]}))
  assert.equal(pdfDirectory(headings,{}),undefined)
  const nav=pdfDirectory(headings,{'1':[3,4,6],'2':[3,4],'3':[4,6]})
  assert.equal(nav.targets[0].page,3)
  assert.equal(nav.active(3),'2')
  assert.equal(nav.active(4),'1')
  assert.equal(nav.active(5),'')
  assert.equal(nav.active(6),'3')
  assert.deepEqual(nav.targets[4],{page:3,chapter:true})
})

const [file_id,revision_id,view_id,note_id,note_revision_id] = [1,2,3,4,5].map(
  n=>'12345678-abcd-4321-1234-00000000000'+n)
const scope = {file_id,revision_id,view_id}
const ref = 'noodlekb://sources/'+file_id+'/revisions/'+revision_id+'/views/'+view_id+'?'
const note = '#note='+[file_id,revision_id,view_id,note_id,note_revision_id].join('/')
const record = {note_id, revision_id:note_revision_id, title:'Section', source_file_id:file_id,
  source_revision_id:revision_id, source_view_id:view_id, source_scope:{page_start:2,page_end:5}}
const unexpected = ()=>assert.fail('unexpected note request')

test('MCP source_ref opens the exact view and preserves both line bounds or a physical page', async()=>{
  assert.deepEqual(await readingTarget('#read='+encodeURIComponent(ref+'line_start=7&line_end=13'),unexpected),
    {...scope,kind:'MARKDOWN',locator:{line_start:7,line_end:13}})
  assert.deepEqual(await readingTarget('#read='+encodeURIComponent(ref+'page=4'),unexpected),
    {...scope,kind:'PDF',locator:{page:4}})
})

test('invalid fragments and extra arguments fail before note access', async()=>{
  for (const value of ['#launch=xxx', '#read=%', '#read=notes/private.md', '#note='+note_id,
    note+'/more', note+'?credential=xxx', note+'#read=foo', '#read='+encodeURIComponent(ref+'page=7\n'),
    ...['page=0','page=2147483648','page=9&text=xyz','page=1&page=2','line_start=2&line_end=1',
        'line_start=2&line_end=4&token=xxx','page=4#launch=xxx'].map(q=>'#read='+encodeURIComponent(ref+q))]) {
    assert.equal(await readingTarget(value,unexpected),undefined,value)
  }
})

test('target=notes checks the browser-authorized revision and source tuple, never falls back to current',async()=>{
  const result = await readingTarget(note, async digest=>{
    assert.equal(digest.note_id,note_id)
    assert.equal(digest.revision_id,note_revision_id)
    return record
  })
  assert.deepEqual(result,{...scope,note_id,note_revision_id,kind:'PDF',title:'Section'})
  const md = await readingTarget(note,async()=>({...record,source_scope:{line_start:1,line_end:8}}))
  assert.equal(md.kind,'MARKDOWN')
  for (const key of ['source_file_id','source_revision_id','source_view_id','note_id','revision_id','source_scope']) {
    assert.equal(await readingTarget(note,async()=>({...record,[key]:null})),undefined)
  }
  await assert.rejects(readingTarget(note,async()=>{ throw new Error('revoked') }),/revoked/)
})
