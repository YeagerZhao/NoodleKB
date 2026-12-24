import assert from 'node:assert/strict'
import test from 'node:test'
import {pastedFolder,projectLocation} from '../src/projectLocations.ts'

test('Explorer paste removes wrapping quotes without changing the complete folder path',()=>{
  const chosen='D:\\Study\\机器学习 课程'
  assert.equal(pastedFolder('  "'+chosen+'" '),chosen)
  assert.equal(pastedFolder(chosen),chosen)
})

test('resolve only the current project in file and preparation views',()=>{
  const project={prefix:'sources/ML-a1',path:'E:\\Study\\机器学习'}
  assert.equal(projectLocation(project,'sources/ML-a1/课程/笔记.md'),'E:\\Study\\机器学习\\课程\\笔记.md')
  assert.equal(projectLocation(project,'sources/ML-a10/other.pdf'),'sources/ML-a10/other.pdf')
  assert.equal(projectLocation({prefix:'sources/旧项目'},'sources/旧项目/one.pdf'),'sources/旧项目/one.pdf')
})
