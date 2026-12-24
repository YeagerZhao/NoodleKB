import assert from 'node:assert/strict'
import test from 'node:test'
import {folderInput,folderRestriction,projectSources,selectGrants,togglePermission} from '../src/mcpGrants.ts'

test('revoking a permission removes dependent actions without expanding other rights',()=>{
  const all=['sources','notes','enhanced','edit','generate','publish','files','files_auto']
  assert.deepEqual(togglePermission(all,'sources'),['notes','edit','files','files_auto'])
  assert.deepEqual(togglePermission(all,'generate'),['sources','notes','enhanced','edit','files','files_auto'])
  assert.deepEqual(togglePermission(['notes','edit','files','files_auto'],'files'),['notes','edit'])
  assert.deepEqual(togglePermission(['notes','edit'],'notes'),[])
  assert.deepEqual(togglePermission(['notes'],'generate'),['notes'])
  assert.deepEqual(togglePermission(['sources'],'publish'),['sources'])
})

test('project selection is bounded by folder and grants the chosen snapshot only',()=>{
  const scope={file_id:'a',revision_id:'r1',view_id:'v1'}
  const sources=[
    {...scope,path:'sources/SVM/讲义.pdf'},
    {...scope,file_id:'b',path:'sources/SVM2/讲义.pdf'},
    {...scope,file_id:'c',path:'sources/MATH/讲义.pdf'},
  ]
  const listed=projectSources(sources,'sources/svm/')
  const grants=selectGrants([],listed,true)
  assert.deepEqual(grants,[scope])
  assert.deepEqual(selectGrants(grants,listed,true),grants)
  for (const changed of [{revision_id:'r2'},{view_id:'v2'}]) {
    const revised={...scope,...changed}
    assert.deepEqual(selectGrants(grants,[revised],false),grants)
    assert.deepEqual(selectGrants(grants,[revised],true),[scope,revised])
  }
  assert.deepEqual(selectGrants(grants,listed,false),[])
})

test('the directory filter excludes descendants before bulk selection and preserves existing grants',()=>{
  const course='sources/Courses/ML101', excluded=course+'/Private'
  const sources=[course+'/Slides/a.pdf', excluded+'/week1/b.pdf', course+'0/c.pdf', course+'/PrivateShared/d.pdf']
    .map((path,i)=>({path,file_id:String(i),revision_id:'r1',view_id:'v1'}))
  const allowed=({path})=>!folderRestriction(path,[course.toLowerCase()],[excluded])
  assert.equal(folderRestriction(sources[1].path,[excluded+'/week1'],[excluded]),'已排除')
  assert.equal(folderRestriction(sources[2].path,[],[excluded]),'')
  assert.equal(folderRestriction(sources[2].path,[course],[]),'不在允许目录')
  const existing=selectGrants([],[sources[1]],true)
  const selected=selectGrants(existing,sources.filter(allowed),true)
  assert.deepEqual(selected.map(item=>item.file_id),['1','0','3'])
  assert.deepEqual(selectGrants([],sources.filter(allowed),true).map(item=>item.file_id),['0','3'])
})

test('manual folder entry supports future folders without accepting traversal, drives or wildcards',()=>{
  assert.equal(folderInput('sources\\Courses\\ML101\\Private/'),'sources/Courses/ML101/Private')
  for(const invalid of ['','/sources','C:/docs','sources//more','sources/..','sources/./a','sources/*','a'.repeat(1025)])
    assert.equal(folderInput(invalid),'')
})
