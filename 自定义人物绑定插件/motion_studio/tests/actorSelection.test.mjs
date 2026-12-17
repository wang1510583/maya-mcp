import test from 'node:test'
import assert from 'node:assert/strict'
import { blank } from '../src/sequence.js'
import {
  set, state, clock, tick, chooseActor, pickMotion, toggleActorPose, togglePlay, showsOriginal, refresh,
} from '../src/studio.js'

globalThis.localStorage = { setItem() {} }
const characters = [
  { id: 'a', ready: true, revision: 1, sourceFormat: 'fbx' },
  { id: 'b', ready: true, revision: 1 },
  { id: 'c', ready: true, revision: 1, sourceFormat: 'cache' },
]
const lib = { characters, motions: [{ id: 'walk', duration: 2 }], jobs: [] }

function reset() {
  set({ lib, rest: false, history: [], future: [], mode: 'library', project: blank('a','b','walk') })
  tick({ playing: false, time: 0.75 })
}

test('pose mode follows the target across FBX, native and cache actors, without seeking', () => {
  for (const original of [false, true]) {
    reset()
    toggleActorPose(original)
    for (const id of ['b','c','a']) {
      chooseActor(id)
      assert.equal(state().project.actor, id)
      assert.equal(state().rest, true)
      assert.equal(showsOriginal(state()), original)
      assert.equal(clock().time, .75)
    }
    toggleActorPose(original)
    assert.equal(state().rest, false)
  }
})

test('playing and selecting a motion leave inspection, switching targets in motion stays in motion', () => {
  reset()
  toggleActorPose(true)
  chooseActor('c')
  togglePlay()
  assert.equal(clock().playing, true)
  assert.equal(state().rest, false)
  chooseActor('b')
  assert.equal(clock().playing, true)
  toggleActorPose(false)
  assert.equal(clock().playing, false)
  pickMotion('walk')
  assert.equal(showsOriginal(state()), false)
  assert.equal(state().rest, false)
})

test('catalog updates retain the pose on a replacement target and release deleted IDs', async (t) => {
  reset()
  toggleActorPose(true)
  set({ checked: ['gone'], clipboard: { motion: 'gone' },
    lib: { ...lib, motions: [...lib.motions, { id: 'gone' }] } })
  t.mock.method(globalThis, 'fetch', async () => Response.json({ ...lib, characters: characters.slice(1) }))
  await refresh()
  assert.equal(state().project.actor, 'b')
  assert.equal(showsOriginal(state()), true)
  assert.deepEqual(state().checked, [])
  assert.equal(state().clipboard, null)
})
