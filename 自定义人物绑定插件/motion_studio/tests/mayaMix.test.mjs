import assert from 'node:assert/strict'
import test from 'node:test'
import { mixKeys } from '../src/mayaMix.js'

const motions = new Map([
  ['a', { times: [0, 0.25, 0.5, 0.75, 1], events: [] }],
  ['b', { times: [0, 1], events: [{ time: 0.5 }] }],
])
const strip = (motion, start = 0) => ({ motion, start, in: 0, out: 1, rate: 1, fadeIn: 0, fadeOut: 0 })
const track = (...clips) => ({ clips, weight: 1 })
const stamps = (...tracks) => mixKeys({ tracks }, motions, { a: {}, b: {} })

test('Maya blend keys follow trim, rate, fade, crossfade and mode boundaries', () => {
  const trimmed = { ...strip('a'), in: 0.25, out: 0.75, rate: 2 }
  assert.deepEqual(stamps(track(trimmed)), [0, 0.125, 0.25])
  const mixed = stamps(track(trimmed, strip('b', 0.125)))
  assert.deepEqual(mixed.slice(0, 6), [0, 0.125, 0.15625, 0.1875, 0.21875, 0.25])
  assert.ok(mixed.includes(0.625 - 1 / 6000))
  assert.equal(mixed.at(-1), 1.125)
  const faded = stamps(track({ ...strip('b'), fadeIn: 0.25, fadeOut: 0.25 }))
  assert.ok(faded.includes(0.0625) && faded.includes(0.9375))
})

test('Maya does not bake held curves or introduce keys at an unmodified split', () => {
  const a = strip('a')
  const cut = track({ ...a, out: 0.1 }, { ...a, start: 0.1, in: 0.1 })
  const muted = { ...track(strip('b')), mute: true }
  assert.deepEqual(stamps(cut, muted), motions.get('a').times)
  assert.throws(() => stamps(muted), /没有启用/)
  assert.throws(() => stamps(track(strip('missing'))), /缓存不完整/)
})
