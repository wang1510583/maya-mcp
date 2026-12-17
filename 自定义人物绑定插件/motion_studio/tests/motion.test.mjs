import test from 'node:test'
import assert from 'node:assert/strict'
import { Quaternion, Vector3 } from 'three'
import {
  setupModel,
  mixPose,
  world,
  sample,
  solveIK,
  mapping,
  newTuning,
  tune,
  translate,
  clearance,
  alignLimbs,
  longTravel,
  compareBend,
  comparisonSpan,
} from '../src/pose.js'
import {
  compile,
  player,
  fragment,
  track,
  slice,
  end,
  duration,
  blank,
  validateProject,
  boneMask,
} from '../src/sequence.js'
import { decode, pack } from '../src/api.js'
import { tangentGuides } from '../src/exportTangents.js'

const close = (a, b, eps = 1e-4) => assert.ok(Math.abs(a - b) <= eps, 'expected ' + b + ' got ' + a)
const point = (a, b, eps = 1e-4) =>
  assert.ok(a.distanceTo(b) < eps, 'expected (' + b.toArray() + ') got (' + a.toArray() + ')')
const joint = (x = 0, y = 0, z = 0) => [x, y, z, 0, 0, 0, 1, 1, 1, 1]
function fixture(scale = 1) {
  const parts = ['root', 'body', 'body', 'arm_L', 'arm_L', 'arm_L', 'leg_L', 'leg_L', 'leg_L', 'leg_L', 'head']
  const parents = [-1, 0, 1, 2, 3, 4, 1, 6, 7, 8, 2]
  const base = [
    ...joint(),
    ...joint(0, 10),
    ...joint(0, 5),
    ...joint(2, 1),
    ...joint(4, -0.5),
    ...joint(3, 0.5),
    ...joint(2, 0),
    ...joint(0, -5, 1),
    ...joint(0, -4, -1),
    ...joint(0, -1, 1),
    ...joint(0, 3),
  ]
  const transform = base.map((n, i) => (i % 10 < 3 ? n * scale : n))
  const bones = parts.map((part, i) => ({ part, name: 'bone' + i, parent: parents[i] }))
  return setupModel({
    base: transform,
    reference: transform,
    bones,
    chains: { body: [1, 2], arm_L: [3, 4, 5], leg_L: [6, 7, 8, 9], head: [10] },
    meshes: [],
    soles: {
      leg_L: [
        { index: 8, point: [0, -scale, 0], floor: 0 },
        { index: 9, point: [0, 0, scale], floor: 0 },
      ],
    },
  })
}
function clip(model, from, to) {
  const a = model.reference.slice(),
    b = a.slice()
  a[0] = from
  b[0] = to
  return { times: [0, 1], boneCount: model.bones.length, values: new Float32Array([...a, ...b]) }
}
const A = { id: 'a', duration: 1 },
  B = { id: 'b', duration: 1 }
const testRig = () => {
  const model = fixture()
  return { model, clips: { a: clip(model, 0, 10), b: clip(model, -5, 20) } }
}
test('FBX tangent guides preserve the output grid and prioritize fractional support', () => {
  const model = fixture()
  const take = clip(model, 0, 50)
  const original = take.values.slice()
  const play = (time) => ({ pose: sample(take, time) })
  const fit = (bytes = 1024) => tangentGuides(take, model, 4, 30, 0.1, 0.2, play, bytes)
  assert.equal(fit(), undefined)
  take.solved = { method: 'direct' }
  assert.equal(fit(), undefined)
  take.solved.method = 'human'
  take.toePins = [{ part: 'leg_L', start: 3.5 / 30, end: 5.5 / 30 }]
  const curve = fit()
  for (let f = 0; f < 4; f++) curve.capture(f)
  const { times, bones, values } = curve.payload(pack)
  assert.equal(times.length, 3)
  assert.ok(times[0][0] > 0.5 && times[2][1] < 0.5)
  assert.deepEqual(times[1], [1 / 3, 2 / 3])
  assert.deepEqual([...new Set(bones)], bones)
  for (const j of [0, 1, 6, 7, 8, 9]) assert.ok(bones.includes(j))
  const decoded = decode(values)
  assert.equal(decoded.length, 3 * 2 * 7 * bones.length)
  close(decoded[bones.indexOf(0) * 7], 50 * (3 + times[0][0]) / 30)
  assert.deepEqual(take.values, original)
  assert.equal(fit(46 * 1024 * 1024), undefined)
  take.toePins = [{ part: 'leg_L', start: 4 / 30, end: 5 / 30 }]
  const landing = fit().payload(pack).times
  assert.ok(landing[0][1] >= 0.85 && landing[2][0] <= 0.15)
  assert.deepEqual(landing[1], [1 / 3, 2 / 3])
  take.times = [0, 0.499999, 0.5, 1]
  assert.equal(fit(), undefined)
})

test('fitted FBX keeps the wrist and sole fixed between keys without editing source transforms', () => {
  const m = fixture()
  const a = m.reference.slice()
  const b = a.slice()
  const start = world(m, a)
  b[11] -= 1.6
  b[10] += 1.9
  solveIK(m, b, m.chains.leg_L, start[8].pos.clone())
  solveIK(m, b, m.chains.arm_L, start[5].pos.clone())
  const data = {
    times: [0, 1],
    boneCount: m.bones.length,
    values: new Float32Array([...a, ...b]),
    handPins: [{ part: 'arm_L', start: 0, end: 1 }],
    solved: { method: 'human', source: 'fbx' },
  }
  const original = data.values.slice()
  assert.ok(Math.abs(clearance(m, world(m, sample(data, 0.5)), 'leg_L')) > 0.01)
  for (const t of [0.15, 0.37, 0.5, 0.85]) {
    const fk = world(m, sample(data, t, m))
    close(clearance(m, fk, 'leg_L'), 0)
    point(fk[5].pos, start[5].pos)
    point(fk[8].pos, start[8].pos)
  }
  assert.deepEqual(data.values, original)
  data.solved.method = 'direct'
  assert.deepEqual(sample(data, 0.5, m), sample(data, 0.5))
})
test('a planted toe keeps its world anchor during a moving heel between FBX samples', () => {
  const m = fixture(), a = m.reference.slice(), b = a.slice()
  m.soles.leg_L[1].role = 'toe_end'
  const tip = (fk) => new Vector3(0, 0, 1).applyQuaternion(fk[9].rot).add(fk[9].pos)
  const point0 = tip(world(m, a))
  const turn = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 0.64)
  turn.toArray(b, 83)
  const offset = new Vector3(0, -1, 2).applyQuaternion(turn)
  solveIK(m, b, m.chains.leg_L, point0.clone().sub(offset))
  point(tip(world(m, b)), point0)
  const data = {
    times: [0, 1], boneCount: m.bones.length, values: new Float32Array([...a, ...b]),
    toePins: [{ part: 'leg_L', start: 0, end: 1 }],
    solved: { method: 'human', source: 'fbx' },
  }
  for (const t of [0.12, 0.35, 0.5, 0.7, 0.95]) {
    const fk = world(m, sample(data, t, m))
    point(tip(fk), point0)
    assert.ok(fk[8].pos.y > 1)
  }
  delete data.toePins
  assert.ok(tip(world(m, sample(data, 0.5, m))).distanceTo(point0) > 0.01)
})
test('camera detects travel on parent or hips without changing preview poses', () => {
  const m = fixture()
  const run = clip(m, 0, 20 * m.height)
  const saved = run.values.slice()
  assert.equal(longTravel(m, run), true)
  assert.deepEqual(run.values, saved)
  const pose = clip(m, 0, 0)
  pose.values[1] = m.height * 2
  assert.equal(longTravel(m, pose), false)
  pose.values[m.hips * 10 + 2] = -2 * m.height
  assert.equal(longTravel(m, pose), true)
  assert.equal(longTravel(m, null), false)
})
test('a matching wrist position cannot hide a reversed elbow', () => {
  const src = fixture(), dst = fixture()
  const source = src.reference.slice(), target = dst.reference.slice()
  target[41] *= -1
  target[51] *= -1
  const original = world(src, source), wrong = world(dst, target)
  point(original[5].pos, wrong[5].pos)
  assert.equal(compareBend(src, original, dst, wrong, 'arm_L').reversed, true)
  const out = tune(dst, target, { ...newTuning(), mode: 'ik' }, src, source)
  const solved = world(dst, out)
  point(solved[4].pos, original[4].pos)
  point(solved[5].pos, original[5].pos)
  close(solved[5].rot.angleTo(wrong[5].rot), 0)
  assert.equal(compareBend(src, original, dst, solved, 'arm_L').reversed, false)
  assert.deepEqual(source, src.reference)
})
test('a partially weighted IK correction keeps wrist world orientation', () => {
  const m = fixture(), out = m.reference.slice()
  const start = world(m, out)
  solveIK(m, out, m.chains.arm_L, new Vector3(4, 12, 2), 0.45)
  const partial = world(m, out)
  close(start[5].rot.angleTo(partial[5].rot), 0)
  assert.ok(start[5].pos.distanceTo(partial[5].pos) > 0.01)
})
test('short legs give up horizontal reach before locking a bent support knee', () => {
  const src = fixture(2)
  const dst = fixture()
  dst.reference[71] = -3
  dst.reference[81] = -6
  dst.base = dst.reference.slice()
  setupModel(dst)
  const source = translate(src, src.reference.slice(), new Vector3(0, -5, 0))
  solveIK(src, source, src.chains.leg_L, new Vector3(12, 2, 3))
  const cfg = { ...newTuning(), mode: 'ik', ground: true, hip: 2.1 }
  const out = tune(dst, dst.reference.slice(), cfg, src, source)
  const fk = world(dst, out)
  const bend = compareBend(src, world(src, source), dst, fk, 'leg_L')
  assert.ok(bend.original > 45 && bend.fitted > 35)
  assert.equal(bend.locked, false)
  assert.equal(bend.reversed, false)
  close(clearance(dst, fk, 'leg_L'), 0)
  for (const i of [6, 7])
    close(fk[i].pos.distanceTo(fk[i + 1].pos), dst.rest[i].pos.distanceTo(dst.rest[i + 1].pos))
  assert.ok(Math.abs(fk[8].pos.x - fk[6].pos.x) < 4)
})
test('straight starts, jumps and zero-length segments do not invent a knee flip', () => {
  const src = fixture(), dst = fixture(0.7)
  const target = dst.reference.slice()
  const source = translate(src, src.reference.slice(), new Vector3(0, 12, 0))
  source[72] = source[82] = 0
  const result = tune(dst, target, { ...newTuning(), mode: 'ik', ground: true }, src, source)
  assert.ok(result.every(Number.isFinite))
  const fk = world(dst, result)
  assert.ok(clearance(dst, fk, 'leg_L') > 7)
  assert.equal(compareBend(src, world(src, source), dst, fk, 'leg_L').reversed, false)
  source[71] = 0
  assert.ok(tune(dst, result.slice(), { ...newTuning(), mode: 'ik' }, src, source).every(Number.isFinite))
})
test('a Maya-fitted cache is not scaled twice and a missing source cannot replace a limb', () => {
  const src = fixture(2), dst = fixture()
  const target = translate(dst, dst.reference.slice(), new Vector3(10, -4, 20))
  const source = translate(src, src.reference.slice(), new Vector3(20, -8, 40))
  const cfg = { ...newTuning(), mode: 'ik' }
  point(world(dst, tune(dst, target.slice(), cfg, src, source))[dst.hips].pos, new Vector3(10, 6, 20))
  const a = testRig(), b = testRig(), project = blank('target', 'source', 'a')
  project.tuning.target = cfg
  delete b.clips.a
  a.clips.a.values[41] = 0.5
  const result = player({ target: a, source: b }, project, 'retarget', 'a')(0)
  assert.deepEqual(result.pose, sample(a.clips.a, 0))
  assert.ok(!result.source)
})
test('interleaved, permuted finger targets map by digit before segment', () => {
  const src = fixture(), dst = fixture()
  src.chains.hand_L = dst.chains.hand_L = [11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
  src.digits = { hand_L: [[15, 20], [12, 17], [13, 18], [11, 16], [14, 19]] }
  dst.digits = { hand_L: [[11, 16], [12, 17], [13, 18], [14, 19], [15, 20]] }
  const map = mapping(src, dst)
  assert.deepEqual(dst.chains.hand_L.map((i) => map[i]), [15, 12, 13, 11, 14, 20, 17, 18, 16, 19])
})
test('the comparison camera accounts for asymmetric travel without moving either actor', () => {
  const target = testRig(), source = testRig()
  source.clips.a = clip(source.model, 0, -45)
  const old = source.clips.a.values.slice()
  close(comparisonSpan(target, source, 'a', 100), 155)
  close(comparisonSpan(target, source, 'missing', 100), 100)
  assert.deepEqual(source.clips.a.values, old)
})
test('stationary world IK holds the wrist while the shoulder travels, including subframes and backwards seeks', () => {
  const target = testRig(), source = testRig()
  const m = target.model, chain = m.chains.arm_L, anchor = new Vector3(7, 13, 1)
  const times = [0, 0.25, 0.6, 0.8, 1]
  const poses = times.map((t) => {
    const frame = translate(m, m.reference.slice(), new Vector3(t * 3, -t * 1.5, 0))
    if (t > 0 && t < 1) solveIK(m, frame, chain, anchor)
    return Array.from(frame)
  })
  target.clips.a = {
    times, boneCount: m.bones.length, values: new Float32Array(poses.flat()),
    handPins: [{ part: 'arm_L', start: 0.25, end: 0.8, ground: true }],
  }
  const raw = target.clips.a.values.slice()
  const project = blank('dst', 'src', 'a')
  for (const mode of ['ik', 'native']) {
    project.tuning.dst = { ...newTuning(), mode, ground: true }
    const play = player({ target, source }, project, 'retarget', 'a')
    for (const t of [0.8, 0.25, 0.3125, 0.67, 0.6, 0.51, 0.25]) {
      const fk = world(m, play(t).pose)
      point(fk[5].pos, anchor)
      close(fk[5].rot.angleTo(m.rest[5].rot), 0)
      close(fk[1].pos.y, m.rest[1].pos.y - 1.5*t)
    }
    assert.ok(world(m, play(1).pose)[5].pos.distanceTo(anchor) > 1)
  }
  assert.deepEqual(raw, target.clips.a.values)
})
test('a planted wrist releases into FK in world space without a dip or a final-tick snap', () => {
  const target = testRig(), m = target.model, chain = m.chains.arm_L
  const times = [0, 1, 1 + 99 / 6000, 1 + 1 / 60]
  const frames = times.map((t, i) => {
    const out = m.reference.slice()
    const goal = new Vector3([7, 7, 6, 6][i], [13, 13, 12.6, 13][i], 1)
    solveIK(m, out, chain, goal)
    if (i === 3) {
      const parent = world(m, out)[4].rot
      const rot = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 0.3)
      parent.invert().multiply(rot).toArray(out, 53)
    }
    return Array.from(out)
  })
  const pin = { part: 'arm_L', start: 0, end: 1, release: times[3], ground: true }
  const c = target.clips.a = {
    times, boneCount: m.bones.length, values: new Float32Array(frames.flat()), handPins: [pin],
  }
  const timeline = () => player({ target }, blank('dst', '', 'a'), 'library', 'a')
  const play = timeline()
  for (const u of [0, 1, 0.99, 0.5, 0.01, 0.75]) {
    const wrist = world(m, play(1 + u / 60).pose)[5]
    point(wrist.pos, new Vector3(7 - u, 13, 1))
    close(wrist.rot.angleTo(m.rest[5].rot), 0.3 * u)
  }
  delete pin.release
  const raw = world(m, sample(c, times[2]))[5]
  close(raw.pos.y, 12.6)
  point(world(m, timeline()(times[2]).pose)[5].pos, raw.pos)
})
test('a hand pinned above ground can still rotate at an authored key', () => {
  const target = testRig(), m = target.model
  const c = target.clips.a = clip(m, 0, 0)
  c.handPins = [{ part: 'arm_L', start: 0, end: 1, ground: false }]
  const endRotation = new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 0.7)
  endRotation.toArray(c.values, m.bones.length*10 + 53)
  const play = player({ target }, blank('dst', '', 'a'), 'library', 'a')
  const endPose = world(m, play(1).pose)
  point(endPose[5].pos, m.rest[5].pos)
  close(endPose[5].rot.angleTo(endRotation), 0)
})
test('float transport retains every bit including negative zero', () => {
  const a = new Float32Array([0, -0, -0.1, 0.1, Math.PI, 13, -173.55])
  assert.deepEqual(decode(pack(a)), a)
})
test('irregular time sampling never modifies source, shortest arc for quaternions', () => {
  const model = fixture(),
    raw = clip(model, 0, 10),
    before = raw.values.slice()
  const qs = [0.15, 0.37, 0.77, 0.99].map((t) => sample(raw, t))
  close(qs[2][0], 7.7)
  qs[0][1] = 20
  assert.deepEqual(raw.values, before)
  const a = model.reference.slice(),
    b = a.slice()
  b[6] = -1
  close(Math.abs(mixPose(a, b, 0.5)[6]), 1)
  raw.times = [0, 1 / 6000]
  close(sample(raw, 1 / 12000)[0], 5)
  close(sample(raw, 5)[0], 10)
})
test('two-bone IK hits reachable end, retains hand orientation and bone lengths', () => {
  const m = fixture(),
    pose = m.reference.slice(),
    goal = new Vector3(6, 12, 2)
  const initial = world(m, pose)
  solveIK(m, pose, m.chains.arm_L, goal)
  const fk = world(m, pose)
  point(fk[5].pos, goal)
  close(fk[5].rot.angleTo(initial[5].rot), 0)
  for (const i of [3, 4])
    close(fk[i].pos.distanceTo(fk[i + 1].pos), initial[i].pos.distanceTo(initial[i + 1].pos))
  solveIK(m, pose, m.chains.arm_L, new Vector3(400, 500, -100))
  assert.ok(pose.every(Number.isFinite))
  assert.ok(world(m, pose)[5].pos.distanceTo(fk[3].pos) < 7.2)
})
test('rest alignment only changes local rotations and supports unequal chains', () => {
  const a = fixture(),
    b = fixture(1.5)
  a.chains.body = [1, 2, 10]
  assert.equal(mapping(a, b)[2], 10)
  const pose = alignLimbs(b, a)
  const out = tune(b, b.reference.slice(), { ...newTuning(), pose }, a, a.reference)
  for (let i = 0; i < out.length; i++) if (i % 10 < 3) assert.equal(out[i], b.reference[i])
  const settings = { ...newTuning(), mode: 'ik', armIK: 1, legIK: 1 }
  const result = tune(b, b.reference.slice(), settings, a, a.reference)
  point(world(b, result)[5].pos, b.rest[5].pos)
})
test('IK scales hip travel about rest, preserves horizontal travel and old project settings', () => {
  const src = fixture(2)
  const dst = fixture()
  const source = translate(src, src.reference.slice(), new Vector3(7, -8, 11))
  const target = translate(dst, dst.reference.slice(), new Vector3(7, -8, 11))
  const raw = target.slice()
  const hipPosition = (opts) => world(dst, tune(dst, target.slice(), opts, src, source))[dst.hips].pos
  const ik = { ...newTuning(), mode: 'ik' }
  point(hipPosition(ik), new Vector3(7, 6, 11))
  point(hipPosition({ ...ik, hip: 1 }), new Vector3(7, 7, 11))
  for (const options of [newTuning(), { ...ik, fitHip: false }, { ...ik, fitHip: undefined }])
    point(hipPosition(options), new Vector3(7, 2, 11))
  assert.deepEqual(target, raw)
})
test('contact correction uses heel and toe, while airborne poses remain elevated', () => {
  const m = fixture(),
    cfg = { ...newTuning(), ground: true, hip: -1 }
  const out = tune(m, m.reference.slice(), cfg)
  close(clearance(m, world(m, out), 'leg_L'), 0)
  const jump = translate(m, m.reference.slice(), new Vector3(0, 5, 0))
  close(clearance(m, world(m, tune(m, jump, cfg)), 'leg_L'), 4)
  const tilted = m.reference.slice()
  new Quaternion().setFromAxisAngle(new Vector3(1, 0, 0), 0.3).toArray(tilted, 83)
  assert.ok(clearance(m, world(m, tilted), 'leg_L') < 0)
  assert.ok(clearance(m, world(m, tune(m, tilted, { ...newTuning(), ground: true })), 'leg_L') >= -1e-4)
})
test('sparse clips overlap smoothly, hold position in gaps and preserve XZ displacement', () => {
  const rig = testRig(),
    p = blank(),
    row = p.tracks[0]
  row.clips = [fragment(A), fragment(B, 0.5)]
  const evalPose = compile(rig, p, 'edit')
  close(evalPose(0.5)[0], 5)
  close(evalPose(0.75)[0], 9.375)
  close(evalPose(1)[0], 17.5)
  close(evalPose(1.5)[0], 30)
  close(evalPose(1.85)[0], 30)
  close(evalPose(0.75)[0], 9.375)
  row.clips[1].start = 2
  const gap = compile(rig, p, 'edit')
  close(gap(1.6)[0], 10)
  close(gap(2)[0], 10)
  close(gap(3)[0], 35)
})
test('slice does not change motion during a crossfade or after a speed change', () => {
  const rig = testRig(),
    p = blank(),
    row = p.tracks[0]
  const b = { ...fragment(B, 0.6), rate: 1.3 }
  row.clips = [fragment(A), b]
  const old = compile(rig, p, 'edit')
  row.clips = [row.clips[0], ...slice(b, 0.75)]
  close(duration(p.tracks), end(b))
  const now = compile(rig, p, 'edit')
  for (let i = 0; i < 125; i++) close(now(i / 90)[0], old(i / 90)[0])
})
test('upper and lower masks partition bones, arm track does not move the root', () => {
  const rig = testRig(),
    m = rig.model,
    p = blank(),
    row = track('arm_L')
  const high = boneMask(m, 'upper'),
    low = boneMask(m, 'lower')
  high.forEach((x, i) => assert.notEqual(x, low[i]))
  assert.deepEqual(
    boneMask(m, 'arm_L').flatMap((v, i) => (v ? [i] : [])),
    [3, 4, 5]
  )
  row.clips = [fragment(B)]
  p.tracks[0].clips = [fragment(A)]
  p.tracks.push(row)
  rig.clips.b.values[4 * 10] = 33
  const evalPose = compile(rig, p, 'edit')
  close(evalPose(0)[40], 33)
  close(evalPose(0)[0], 0)
  row.mute = true
  close(compile(rig, p, 'edit')(0)[40], 4)
})
test('project validation rejects missing assets, invalid rates and duplicate ids', () => {
  const p = blank(),
    lib = { motions: [A, B], characters: [] }
  const first = fragment(A)
  p.tracks[0].clips.push(first)
  assert.equal(validateProject(p, lib), p)
  first.rate = 0
  assert.throws(() => validateProject(p, lib))
  first.rate = 1
  first.motion = 'missing'
  assert.throws(() => validateProject(p, lib))
  first.motion = A.id
  p.tracks[0].clips.push(first)
  assert.throws(() => validateProject(p, lib))
})

test('original pose is the unchanged FBX bind, independent of tuning, timeline and playback time', () => {
  const target = testRig()
  const m = target.model
  m.base.set([0, 1, 0, 0], 3) // Bind faces the opposite direction.
  m.base[0] = 15
  const saved = m.base.slice()
  const p = blank('test')
  p.tuning.test = { ...newTuning(), hip: 3, pose: { 3: [15, 30, -20] } }
  p.tracks[0].clips = [fragment(A)]
  for (const mode of ['library', 'edit']) {
    const original = player({ target }, p, mode, 'a', true, true)
    assert.deepEqual(original(0.5).pose, saved)
    original(0).pose.fill(0)
    assert.deepEqual(original(1).pose, saved)
    assert.deepEqual(m.base, saved)
    const initial = player({ target }, p, mode, 'a', true)(0.5).pose
    assert.equal(initial[0], 0)
    assert.notEqual(initial[3 * 10 + 3], 0)
    assert.equal(player({ target }, p, mode, 'a')(0.5).pose[0], 5)
  }
})
