import test from 'node:test'
import assert from 'node:assert/strict'
import {
  hierarchy,
  markers,
  detectedMap,
  jointConflict,
  withJoint,
  projection,
  takeBounds,
} from '../src/fbxMapData.js'

const nodes = [
  { id: 1, parent: 0, name: 'Scene', joint: false, position: [0, 0, 0] },
  { id: 2, parent: 1, name: 'COM', joint: true, position: [0, 90, 0] },
  { id: 3, parent: 2, name: 'Helper', joint: false, position: [0, 90, 0] },
  { id: 4, parent: 3, name: 'Hips', joint: true, position: [0, 90, 0] },
  { id: 5, parent: 2, name: 'Prop', joint: true, position: [3, 94, 6] },
  { id: 6, parent: 4, name: 'Spine', joint: true, position: [0, 110, 0] },
]
const byId = new Map(nodes.map((n) => [n.id, n]))
test('auto-detect prefers fresh recognition to a saved preset and leaves the preset intact', () => {
  const info = { roles: { hips: 4 }, centerParent: 2, detected: { roles: { hips: 6 } } }
  const next = detectedMap(info, 4)
  assert.deepEqual(next, { roles: { hips: 6 }, centerParent: 0 })
  assert.notEqual(next.roles, info.detected.roles)
  assert.equal(info.roles.hips, 4)
  assert.deepEqual(detectedMap({ roles: info.roles, centerParent: 2 }), { roles: { hips: 4 }, centerParent: 2 })
})
test('auto-detect never borrows another character when multiple skeletons are present', () => {
  const first = { roles: { hips: 4, chest: 6 }, centerParent: 2 }
  const second = { roles: { hips: 21, chest: 25 }, centerParent: 9 }
  const info = { detected: first, people: [first, { ...second, name: 'Character B' }] }
  assert.deepEqual(detectedMap(info, 21), second)
  assert.deepEqual(detectedMap(info, 4), first)
  assert.equal(detectedMap(info, 0), null)
  assert.equal(detectedMap(info, 1), null)
  assert.equal(detectedMap(info), null)
})
test('an occupied joint stays with its owner until the animator chooses a resolution', () => {
  const state = { roles: { hips: 4, thigh_L: 21, calf_L: 25 }, centerParent: 2 }
  assert.deepEqual(jointConflict(state, 'calf_L', 21), {
    id: 21,
    slot: 'calf_L',
    owners: ['thigh_L'],
    previous: 25,
    canSwap: true,
  })
  for (const action of [undefined, 'cancel']) {
    assert.equal(withJoint(state, 'calf_L', 21, byId, action), state)
  }
  assert.deepEqual(withJoint(state, 'calf_L', 21, byId, 'move'), {
    roles: { hips: 4, calf_L: 21 },
    centerParent: 2,
  })
  assert.deepEqual(withJoint(state, 'calf_L', 21, byId, 'swap'), {
    roles: { hips: 4, thigh_L: 25, calf_L: 21 },
    centerParent: 2,
  })
  assert.deepEqual(state, { roles: { hips: 4, thigh_L: 21, calf_L: 25 }, centerParent: 2 })
})
test('the same assignment and unassigned candidates need no reassignment prompt', () => {
  const state = { roles: { hips: 4, head: 6 }, centerParent: 2 }
  assert.equal(jointConflict(state, 'head', 6), null)
  assert.equal(withJoint(state, 'head', 6, byId), state)
  assert.equal(jointConflict(state, 'head', 0), null)
  const cleared = withJoint(state, 'head', 0, byId)
  assert.equal(jointConflict(cleared, 'chest', 6), null)
  assert.equal(jointConflict(cleared, 'chest', 4).canSwap, false)
  assert.equal(withJoint(cleared, 'chest', 4, byId, 'swap'), cleared)
})
test('center assignments participate in conflict checks and retain their required order', () => {
  const state = { roles: { hips: 4, chest: 6 }, centerParent: 2 }
  assert.deepEqual(jointConflict(state, 'chest', 2).owners, ['centerParent'])
  assert.equal(jointConflict(state, 'centerParent', 4).canSwap, false)
  assert.equal(withJoint(state, 'hips', 2, byId, 'swap'), state)
  const assigned = withJoint(state, 'chest', 2, byId, 'swap')
  assert.deepEqual(assigned, { roles: { hips: 6, chest: 2 }, centerParent: 4 })
  assert.deepEqual(withJoint(state, 'chest', 2, byId, 'move'), {
    roles: { hips: 4, chest: 2 },
    centerParent: 0,
  })
})
test('legacy duplicates list every owner, and moving clears all conflicting slots atomically', () => {
  const state = { roles: { hips: 4, neck: 6, head: 6, chest: 5 }, centerParent: 2 }
  const conflict = jointConflict(state, 'chest', 6)
  assert.deepEqual(conflict.owners, ['neck', 'head'])
  assert.equal(conflict.canSwap, false)
  assert.equal(jointConflict(state, 'neck', 5).canSwap, false)
  assert.deepEqual(withJoint(state, 'chest', 6, byId, 'move'), {
    roles: { hips: 4, chest: 6 },
    centerParent: 2,
  })
})
test('FBX tree preserves source IDs, hides scene objects and connects through transforms', () => {
  const visible = hierarchy(nodes)
  assert.deepEqual(
    visible.map((n) => n.id),
    [2, 4, 6, 5]
  )
  assert.deepEqual(
    visible.map((n) => n.up),
    [0, 2, 4, 2]
  )
  assert.deepEqual(
    hierarchy(nodes, [3]).map((n) => n.id),
    [2, 3, 4, 6, 5]
  )
})
test('both center selection orders resolve to the same parent and pelvis', () => {
  const initial = { roles: {}, centerParent: 0 }
  for (const [main, other] of [
    [2, 4],
    [4, 2],
  ]) {
    const assigned = withJoint(withJoint(initial, 'hips', main, byId), 'centerParent', other, byId)
    assert.deepEqual(assigned, { roles: { hips: 4 }, centerParent: 2 })
    assert.deepEqual(withJoint(assigned, 'centerParent', 0, byId), { roles: { hips: 4 }, centerParent: 0 })
  }
  assert.deepEqual(initial, { roles: {}, centerParent: 0 })
})
test('status applies to both sides and flags the cleared source candidate', () => {
  const roles = { hips: 4, thigh_R: 5, thigh_L: 6 }
  const state = { roles: { hips: 4, thigh_R: 5 }, centerParent: 2 }
  const data = markers(state, { thigh_L: 'missing', thigh_R: 'wrong' }, roles, Object.keys(roles))
  assert.equal(data.get(2).status, 'valid')
  assert.equal(data.get(4).status, 'valid')
  assert.equal(data.get(5).status, 'error')
  assert.equal(data.get(6).status, 'missing')
})
test('source playback keeps the same scale and vertical motion while following travel', () => {
  const joints = hierarchy(nodes).slice(0, 2)
  const frames = { ids: [2, 4], frames: [0, 1] }
  const values = [0, 90, 0, 0, 100, 0, 100, 92, 0, 100, 102, 0]
  const cam = { yaw: 0, pitch: 0, x: 0, y: 0, zoom: 1 }
  const fit = takeBounds(joints, frames, values, 2, 0, 0)
  const pose = (j) =>
    projection(
      joints,
      new Map([
        [2, values.slice(j, j + 3)],
        [4, values.slice(j + 3, j + 6)],
      ]),
      cam,
      fit
    )
  const a = pose(0),
    b = pose(6)
  assert.equal(a[0].x, b[0].x)
  assert.ok(b[0].y < a[0].y)
  assert.ok(Math.abs(a[1].y - a[0].y - (b[1].y - b[0].y)) < 1e-7)
})
