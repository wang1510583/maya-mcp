// Optional paired-actor acceptance test. Read only the disposable catalog.
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { gunzipSync } from 'node:zlib'
import { Matrix4, Quaternion, Vector3 } from 'three'
import { decode } from '../src/api.js'
import { setupModel, compareBend, newTuning, clearance, world } from '../src/pose.js'
import { player, blank } from '../src/sequence.js'

const root = process.env.MOTION_STUDIO_TEST
if (!root) throw new Error('Expected a disposable catalog')
const json = async (name) => {
  const bytes = await fs.readFile(path.join(root, name))
  return JSON.parse(name.endsWith('.gz') ? gunzipSync(bytes) : bytes)
}
const db = await json('library.json')

function palmFrame(starts) {
  const x = starts.reduce((sum, v) => sum.add(v), new Vector3()).normalize()
  const z = x.clone().cross(starts[0].clone().sub(starts.at(-1))).normalize()
  const y = z.clone().cross(x)
  return new Quaternion().setFromRotationMatrix(new Matrix4().makeBasis(x, y, z)).invert()
}

function handFrame(model, fk, side) {
  const wrist = fk[model.chains['arm_' + side][2]].pos
  return palmFrame(model.digits['hand_' + side].slice(1).map(([i]) => fk[i].pos.clone().sub(wrist)))
}

async function sourceHands(key) {
  const raw = await fs.readFile(path.join(root, 'motions', key + '.rigmotion'))
  let { sourceProportions } = JSON.parse(raw)
  if (!sourceProportions) {
    const sha = createHash('sha256').update(raw).digest('hex')
    const file = path.join('motions', '.rigprofiles', sha + '.json')
    try {
      sourceProportions = (await json(file)).sourceProportions
    } catch (error) {
      if (error.code !== 'ENOENT') throw error
    }
  }
  return sourceProportions?.hands || {}
}

// Express each joint's rotation in the source palm. Endpoints alone cannot
// catch roll, especially for the tip, which has no following joint.
function fingerRotations(model, side, profile) {
  const digits = model.digits?.['hand_' + side]
  if (digits?.length !== 5 || profile?.order?.length !== 5) return null
  const chains = profile.order.map((i) => profile.fingers[i].map((m) => new Matrix4().fromArray(m)))
  const palm = palmFrame(chains.slice(1).map(([m]) => new Vector3().setFromMatrixPosition(m)))
  const rest = handFrame(model, model.rest, side)
  const offsets = digits.flatMap((chain, finger) => {
    const rows = chains[finger], source = palm.clone()
    return chain.map((node, j) => {
      source.multiply(new Quaternion().setFromRotationMatrix(new Matrix4().extractRotation(rows[j])))
      const target = rest.clone().multiply(model.rest[node].rot)
      const k = Math.min(j + 1, chain.length - 1)
      const a = new Vector3().setFromMatrixPosition(rows[k]).normalize().applyQuaternion(source)
      const b = new Vector3().fromArray(model.reference, chain[k] * 10).normalize().applyQuaternion(target)
      // Remove the neutral orientation and the swing between neutral axes.
      const offset = target.invert().multiply(new Quaternion().setFromUnitVectors(a, b))
      return { node, offset }
    })
  })
  return (fk) => {
    const current = handFrame(model, fk, side)
    return offsets.map(({ node, offset }) => current.clone().multiply(fk[node].rot).multiply(offset))
  }
}

// Read each hand in a frame oriented along its own palm, independent of
// joint names or the axes chosen by the artist for the rotation channels.
function fingers(model, fk, side) {
  const digits = model.digits?.['hand_' + side]
  if (digits?.length !== 5) return []
  const palm = handFrame(model, fk, side)
  return digits.flatMap((digit) => digit.slice(1).map((node, i) => {
    const axis = fk[node].pos.clone().sub(fk[digit[i]].pos).normalize()
    return axis.applyQuaternion(palm)
  }))
}

async function rig(actor, key) {
  const prefix = path.join('actors', actor.id, String(actor.revision))
  const model = setupModel(await json(path.join(prefix, 'model.json.gz')))
  const clip = await json(path.join(prefix, key + '.gz'))
  clip.values = decode(clip.values)
  return { model, clips: { [key]: clip } }
}

const actors = Object.values(db.characters)
const motions = Object.values(db.motions).filter((m) => !m.archived)
let samples = 0, checks = 0, rotations = 0, pins = 0, releases = 0
for (const motion of motions) {
  // FBX files have no rigmotion sourceProportions. They use the FBX suite.
  if (motion.sourceFormat === 'fbx') continue
  const key = motion.id
  const hands = await sourceHands(key)
  const rigs = await Promise.all(actors.map((actor) => rig(actor, key)))
  for (const [target, source] of [rigs, rigs.slice().reverse()]) {
    const clip = target.clips[key], dst = target.model, src = source.model
    if (!clip.solved?.ratios) continue
    const tests = ['L','R'].map((side) => {
      const profile = hands['hand_' + side]
      return { side, sourceRotations: fingerRotations(src, side, profile), targetRotations: fingerRotations(dst, side, profile) }
    })
    const project = blank('to', 'from', key)
    project.tuning.to = { ...newTuning(), mode: 'ik', ground: true }
    const play = player({ target, source }, project, 'retarget', key)
    const anchors = (clip.handPins || []).map((p) => {
      const node = dst.chains[p.part][2]
      return { ...p, node, goal: world(dst, play(p.start).pose)[node].pos }
    })
    for (const pin of anchors) {
      if (!pin.release) continue
      const entry = world(dst, play(pin.end).pose)[pin.node]
      const exit = world(dst, play(pin.release).pose)[pin.node]
      for (const u of [0.99, 0.5, 0.75, 0.25, 0.01]) {
        const t = pin.end + (pin.release - pin.end) * u
        const wrist = world(dst, play(t).pose)[pin.node]
        const where = motion.name + ' @ ' + t.toFixed(5)
        assert.ok(wrist.pos.distanceTo(entry.pos.clone().lerp(exit.pos, u)) < 0.001, where + ' release')
        assert.ok(wrist.rot.angleTo(entry.rot.clone().slerp(exit.rot, u)) < 1e-5, where + ' release rotation')
        releases++
      }
    }
    const times = new Set(clip.times)
    for (let t = 0; t <= clip.times.at(-1); t += 1/120) times.add(t)
    for (const pin of anchors)
      for (let i = 0; i <= 40; i++) times.add(pin.start + (pin.end - pin.start) * (i/40))
    for (const t of times) {
      const pose = play(t)
      const before = world(src, pose.source), after = world(dst, pose.pose)
      const where = motion.name + ' @ ' + t.toFixed(5)
      assert.ok(pose.pose.every(Number.isFinite), where)
      for (const part of ['arm_L', 'arm_R', 'leg_L', 'leg_R']) {
        const comparison = compareBend(src, before, dst, after, part)
        if (!comparison) continue
        assert.ok(!comparison.reversed && !comparison.locked, where + ' ' + part)
        const [a, b, c] = dst.chains[part]
        for (const [i, j] of [[a, b], [b, c]]) {
          const r = dst.rest[i].pos.distanceTo(dst.rest[j].pos)
          assert.ok(Math.abs(after[i].pos.distanceTo(after[j].pos) - r) < 0.001, where + ' length')
        }
        if (part.startsWith('leg_')) assert.ok(clearance(dst, after, part) >= -0.001, where + ' foot')
      }
      for (const { side, sourceRotations, targetRotations } of tests) {
        const a = fingers(src, before, side), b = fingers(dst, after, side)
        if (!a.length || !b.length) continue
        assert.equal(a.length, b.length)
        a.forEach((axis,i) => assert.ok(axis.dot(b[i]) > 0.99999, where + ' digit ' + i))
        checks += a.length
        if (sourceRotations && targetRotations) {
          const from = sourceRotations(before), to = targetRotations(after)
          from.forEach((q, i) => {
            const error = q.angleTo(to[i])
            assert.ok(error < 1e-4, where + ' ' + side + ' joint ' + i + ' rotation error (rad) ' + error)
          })
          rotations += from.length
        }
      }
      for (const pin of anchors) {
        if (t < pin.start || t > pin.end) continue
        assert.ok(after[pin.node].pos.distanceTo(pin.goal) < 0.001, where + ' wrist drift')
        pins++
      }
      samples++
    }
  }
}
assert.ok(samples && checks && rotations, 'Rebuild previews with current actor profiles before testing')
console.log('PASS paired IK', { samples, checks, rotations, pins, releases })
