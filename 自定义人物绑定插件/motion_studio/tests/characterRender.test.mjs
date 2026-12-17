import test from 'node:test'
import assert from 'node:assert/strict'
import { Matrix4, Texture, TextureLoader, Vector3 } from 'three'
import { pack } from '../src/api.js'
import { makeActor } from '../src/render.js'

function model(count) {
  const meshes = Array.from({length: count}, (_, i) => ({
    name: 'plate' + i,
    visible: true,
    joints: [i % 2],
    inverse: pack(new Float32Array(new Matrix4().makeTranslation(-i,0,0).elements)),
    vertex: pack(new Float32Array([0, 1, 2].flatMap(z =>
      [i,0,z, 0,1,0, 0,0, 0,0,0,0, 1,0,0,0]))),
    groups: [{material: 'a', index: pack(new Uint32Array([0,1,2]))}],
  }))
  return {
    bones: [{parent:-1}, {parent:0}],
    reference: new Float32Array([0,0,0, 0,0,0,1, 1,1,1, 5,0,0, 0,0,0,1, 1,1,1]),
    materials: {a:{}, b:{}},
    meshes,
  }
}
const skins = actor => actor.group.children.filter(c => c.isSkinnedMesh)

test('many parts keep skin slots, distinct inverse binds and individual visibility', () => {
  const m = model(470)
  const original = JSON.stringify(m.meshes)
  const actor = makeActor(m)
  actor.group.updateMatrixWorld(true)
  assert.equal(skins(actor).length, 1)
  const [mesh] = skins(actor)
  assert.equal(mesh.skeleton.bones.length, 470)
  assert.equal(mesh.geometry.drawRange.count, 1410)
  for (const i of [0,1,43,216,469]) {
    const p = mesh.getVertexPosition(3*i + 2, new Vector3())
    assert.deepEqual(p.toArray(), [(i%2)*5,0,2])
  }
  actor.set(m.reference, {hidden:[0,1,216]})
  assert.equal(mesh.geometry.drawRange.count, 467*3)
  assert.equal(mesh.geometry.index.getX(0), 6)
  assert.equal(mesh.geometry.index.getX(214*3), 217*3)
  actor.set(m.reference, {hidden:m.meshes.map((_,i) => i)})
  assert.equal(mesh.visible, false)
  actor.set(m.reference, {hidden:[]})
  assert.equal(mesh.geometry.drawRange.count, 1410)
  assert.equal(mesh.visible, true)
  assert.equal(JSON.stringify(m.meshes), original)
  actor.dispose()
})

test('multi-material parts stay independent, each image loads and disposes once per actor', async t => {
  let loads = 0, disposals = 0
  t.mock.method(TextureLoader.prototype, 'load', (url, done) => {
    loads++
    const tex = new Texture()
    tex.addEventListener('dispose', () => disposals++)
    queueMicrotask(done)
    return tex
  })
  const m = model(470)
  m.materials.a.map = 'texture1'
  m.materials.b.map = 'texture2'
  m.meshes[0].groups.push({...m.meshes[0].groups[0], material: 'b'})
  m.meshes[1].groups[0].material = 'b'
  const actor = makeActor(m)
  await actor.loaded
  assert.equal(loads,2)
  assert.equal(skins(actor).length,3)
  assert.equal(skins(actor)[0].material.length,2)
  actor.set(m.reference,{style:'rig'})
  assert.ok(skins(actor).every(x=>!x.visible))
  actor.set(m.reference,{style:'wire'})
  actor.dispose()
  assert.equal(disposals,2)
})
