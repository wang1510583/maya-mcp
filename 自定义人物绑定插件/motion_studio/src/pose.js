import { Quaternion, Vector3, Euler, MathUtils } from 'three'

export const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n))
const v = (a, i) => new Vector3().fromArray(a, 10 * i)
const q = (a, i) => new Quaternion().fromArray(a, 10 * i + 3).normalize()
export const newTuning = () => ({
  mode: 'native',
  hip: 0,
  fitHip: true,
  ground: false,
  root: 1,
  armIK: 1,
  legIK: 1,
  pose: {},
  rules: {},
})
export const labels = {
  body: '躯干',
  head: '头颈',
  root: '根骨骼',
  arm_L: '左臂',
  arm_R: '右臂',
  hand_L: '左手指',
  hand_R: '右手指',
  leg_L: '左腿',
  leg_R: '右腿',
  shoulder_L: '左肩',
  shoulder_R: '右肩',
}
export const shortName = (s) => s.replace(/^(Bip\d+ |Man_\d+ )/, '').replaceAll('FBXASC032', ' ')

export function mixPose(a, b, w, mask) {
  const out = new Float32Array(a)
  for (let i = 0; i < a.length; i += 10) {
    if (mask && !mask[i / 10]) continue
    for (let k of [0, 1, 2, 7, 8, 9]) out[i + k] = a[i + k] + (b[i + k] - a[i + k]) * w
    Quaternion.slerpFlat(out, i + 3, a, i + 3, b, i + 3, w)
  }
  return out
}

export function sample(clip, time, model) {
  const { times, values, boneCount } = clip,
    n = boneCount * 10
  if (time <= times[0] || times.length === 1) return values.slice(0, n)
  if (time >= times.at(-1)) return values.slice(-n)
  let l = 0,
    h = times.length - 1
  while (h > l + 1) {
    const m = (h + l) >> 1
    if (times[m] <= time) l = m
    else h = m
  }
  const alpha = (time - times[l]) / (times[h] - times[l])
  const a = values.subarray(n * l, n * h), b = values.subarray(n * h, n * (h + 1))
  const out = mixPose(a, b, alpha)
  // Interpolating local rotations alone traces an arc through the ground.
  // Preserve the two endpoint clearances only on fitted FBX previews.
  if (model && clip.solved?.method === 'human' && alpha > 1e-7 && alpha < 1 - 1e-7) {
    const toes = clip.toePins?.filter((pin) => times[l] >= pin.start - 1e-7 && times[h] <= pin.end + 1e-7)
    blendFeet(model, a, b, alpha, out, true, toes)
    for (const pin of clip.handPins || []) {
      if (times[l] < pin.start - 1e-7 || times[h] > pin.end + 1e-7) continue
      const chain = model.chains[pin.part]
      if (!chain?.[2]) continue
      const start = world(model, a)[chain[2]], end = world(model, b)[chain[2]]
      solveIK(model, out, chain, start.pos.lerp(end.pos, alpha))
      localWorldRot(model, out, chain[2], start.rot.slerp(end.rot, alpha))
    }
  }
  return out
}

// All translations in the player are centimetres. Y is up and +Z faces camera.
export function world(model, a) {
  const res = []
  for (let i = 0; i < model.bones.length; i++) {
    const p = res[model.bones[i].parent]
    const pos = v(a, i),
      rot = q(a, i),
      scale = new Vector3().fromArray(a, i * 10 + 7)
    if (p) {
      pos.multiply(p.scale).applyQuaternion(p.rot).add(p.pos)
      rot.premultiply(p.rot)
      scale.multiply(p.scale)
    }
    res.push({ pos, rot, scale })
  }
  return res
}

export function setupModel(model) {
  model.base = new Float32Array(model.base)
  model.reference = new Float32Array(model.reference)
  model.rest = world(model, model.reference)
  model.hips = model.chains.body?.[0] ?? 0
  model.head = model.chains.head?.at(-1) ?? model.hips
  const h = model.rest[model.head].pos.y
  const extent = Math.max(
    ...model.meshes.filter((m) => m.visible).map((m) => m.bounds[4]),
    ...model.rest.map((x) => x.pos.y)
  )
  model.height = Math.max(h * 1.09, extent, 10)
  model.roots = model.bones.flatMap((b, i) => (b.parent < 0 ? [i] : []))
  model.footY = Math.min(...['L', 'R'].map((s) => model.rest[model.chains['leg_' + s]?.[2]]?.pos.y ?? Infinity))
  const floors = Object.values(model.soles || {}).flat().map((p) => p.floor).filter(Number.isFinite)
  model.hipHeight = model.rest[model.hips].pos.y - (floors.length ? Math.min(...floors) : 0)
  return model
}

export function translate(model, pose, offset) {
  for (const i of model.roots)
    v(pose, i)
      .add(offset)
      .toArray(pose, i * 10)
  return pose
}

export function rootPos(model, pose) {
  let i = model.hips,
    pos = v(pose, i)
  while ((i = model.bones[i].parent) >= 0)
    pos
      .multiply(new Vector3().fromArray(pose, i * 10 + 7))
      .applyQuaternion(q(pose, i))
      .add(v(pose, i))
  return pos
}

// Use the world-space hip, even when the travel is on a parent of the hips.
// This is a camera decision only. Neither controller data nor preview poses change.
export function longTravel(model, clip) {
  if (!model || !clip) return false
  const stride = clip.boneCount * 10
  const limit = 0.75 * model.height
  const frames = Math.min(256, clip.times.length)
  for (let i = 0; i < frames; i++) {
    const index = Math.round((i * (clip.times.length - 1)) / Math.max(1, frames - 1))
    const r = rootPos(model, clip.values.subarray(index * stride, (index + 1) * stride))
    if (Math.hypot(r.x, r.z) > limit) return true
  }
  return false
}

// When stride is fitted, two actors covering the same clip can finish metres
// apart. Reserve framing room once, keeping both real world paths visible.
export function comparisonSpan(target, source, id, spacing, scale = 1) {
  const a = target?.clips[id], b = source?.clips[id]
  if (!a || !b) return spacing
  let width = spacing
  const count = Math.min(96, a.times.length)
  for (let i = 0; i < count; i++) {
    const t = a.times[Math.round(i * (a.times.length - 1) / Math.max(1, count - 1))]
    const p = rootPos(target.model, sample(a, t))
    const q = rootPos(source.model, sample(b, t))
    const rest = target.model.rest[target.model.hips].pos
    const x = rest.x + scale * (p.x - rest.x) - q.x + spacing
    const z = rest.z + scale * (p.z - rest.z) - q.z
    width = Math.max(width, Math.hypot(x, z))
  }
  return width
}

export function mapping(src, dst) {
  const map = {}
  if (!src || !dst) return map
  for (const [part, chain] of Object.entries(dst.chains)) {
    const source = src.chains[part]
    if (!source?.length) continue
    // A hand's flat target list is in creation order, sometimes interleaved
    // by phalanx. Match anatomical digits before matching individual joints.
    const from = src.digits?.[part],
      to = dst.digits?.[part]
    if (from && to) {
      to.forEach((digit, d) => {
        if (!from[d]?.length) return
        digit.forEach((joint, i) => {
          const t = digit.length > 1 ? i / (digit.length - 1) : 0
          map[joint] = from[d][Math.round(t * (from[d].length - 1))]
        })
      })
      continue
    }
    chain.forEach((joint, i) => {
      const j = chain.length > 1 ? Math.round((i * (source.length - 1)) / (chain.length - 1)) : 0
      map[joint] = source[j]
    })
  }
  return map
}

function localWorldRot(model, out, i, rot) {
  const p = model.bones[i].parent
  if (p >= 0) rot.premultiply(world(model, out)[p].rot.invert())
  rot.normalize().toArray(out, 10 * i + 3)
}

function bendPlane(model, fk, [a, b, c]) {
  const axis = fk[c].pos.clone().sub(fk[a].pos).normalize()
  const pole = fk[b].pos.clone().sub(fk[a].pos)
  const tolerance = Math.max(1e-10, pole.lengthSq() * 1e-9)
  pole.addScaledVector(axis, -axis.dot(pole))
  if (pole.lengthSq() < tolerance) {
    // Fully extended limbs have no unique plane. Follow the animated upper
    // bone's rotation from neutral instead of using a fixed world pole.
    const rest = model.rest
    const dir = rest[c].pos.clone().sub(rest[a].pos).normalize()
    pole.copy(rest[b].pos).sub(rest[a].pos)
    pole.addScaledVector(dir, -dir.dot(pole))
    pole.applyQuaternion(rest[a].rot.clone().invert()).applyQuaternion(fk[a].rot)
    pole.addScaledVector(axis, -axis.dot(pole))
  }
  if (pole.lengthSq() < tolerance || axis.lengthSq() < 0.5) return null
  return { axis, pole: pole.normalize() }
}

function transport(plane, axis) {
  const turn = new Quaternion().setFromUnitVectors(plane.axis, axis)
  const pole = plane.pole.clone().applyQuaternion(turn)
  return pole.addScaledVector(axis, -axis.dot(pole))
}

export function solveIK(model, out, chain, goal, weight = 1, hint = null) {
  if (!chain || chain.length < 3 || weight <= 0) return
  const [a, b, c] = chain,
    initial = world(model, out)
  const start = initial[a].pos,
    mid = initial[b].pos,
    end = initial[c].pos
  const lenA = mid.distanceTo(start),
    lenB = end.distanceTo(mid)
  const delta = goal.clone().sub(start)
  if (lenA < 1e-6 || lenB < 1e-6 || delta.lengthSq() < 1e-9) return
  // Matching endpoints do not imply matching elbows or knees.
  if (!hint && goal.distanceToSquared(end) < 1e-9) return
  const d = clamp(delta.length(), Math.abs(lenA - lenB) + 1e-6, lenA + lenB - 1e-6)
  const axis = delta.normalize()
  const plane = hint || bendPlane(model, initial, chain)
  const pole = plane ? transport(plane, axis) : new Vector3()
  if (pole.lengthSq() < 1e-8) {
    pole.set(Math.abs(axis.z) > 0.95 ? 1 : 0, 0, Math.abs(axis.z) > 0.95 ? 0 : 1)
    pole.addScaledVector(axis, -axis.dot(pole))
  }
  const along = (lenA * lenA - lenB * lenB + d * d) / (2 * d)
  const desired = axis
    .clone()
    .multiplyScalar(along)
    .addScaledVector(pole.normalize(), Math.sqrt(Math.max(0, lenA * lenA - along * along)))
  const rotA = new Quaternion().setFromUnitVectors(
    mid.clone().sub(start).normalize(),
    desired.clone().normalize()
  )
  const rotB = new Quaternion().setFromUnitVectors(
    end.clone().sub(mid).normalize(),
    axis.clone().multiplyScalar(d).sub(desired).normalize()
  )
  const saved = weight < 1 ? out.slice() : null
  localWorldRot(model, out, a, rotA.multiply(initial[a].rot))
  localWorldRot(model, out, b, rotB.multiply(initial[b].rot))
  if (saved) {
    for (const id of [a, b])
      q(saved, id)
        .slerp(q(out, id), weight)
        .toArray(out, id * 10 + 3)
  }
  localWorldRot(model, out, c, initial[c].rot)
}

function heading(model) {
  const p = model.chains.arm_L?.[0] ?? model.chains.leg_L?.[0],
    r = model.chains.arm_R?.[0] ?? model.chains.leg_R?.[0]
  if (r == null || p == null) return 0
  const vec = model.rest[p].pos.clone().sub(model.rest[r].pos)
  return Math.atan2(-vec.z, vec.x)
}

// Compare in the two characters' facing frames. Inside the straight-limb
// singularity a tiny change of position can reverse a computed plane.
export function compareBend(src, input, dst, result, part) {
  const from = src.chains[part], to = dst.chains[part]
  if (!(from?.length >= 3 && to?.length >= 3)) return null
  const flex = (fk, [a, b, c]) => {
    const upper = fk[b].pos.clone().sub(fk[a].pos)
    const lower = fk[c].pos.clone().sub(fk[b].pos)
    if (upper.lengthSq() < 1e-10 || lower.lengthSq() < 1e-10) return NaN
    return MathUtils.radToDeg(upper.angleTo(lower))
  }
  const original = flex(input, from)
  const fitted = flex(result, to)
  if (!Number.isFinite(original + fitted)) return null
  let reversed = false
  if (Math.min(original, fitted, 180 - original, 180 - fitted) > 3) {
    const a = bendPlane(src, input, from), b = bendPlane(dst, result, to)
    if (a && b) {
      const turn = new Quaternion().setFromAxisAngle(new Vector3(0, 1, 0), heading(dst) - heading(src))
      a.axis.applyQuaternion(turn)
      a.pole.applyQuaternion(turn)
      reversed = transport(a, b.axis).dot(b.pole) < 0
    }
  }
  return { original, fitted, reversed, locked: original > 16 && fitted < 7 }
}

export function clearance(model, fk, part) {
  const anchors = model.soles?.[part]
  if (anchors?.length)
    return Math.min(
      ...anchors.map(({ index, point, floor }) => {
        const { pos, rot, scale } = fk[index]
        return new Vector3(...point).multiply(scale).applyQuaternion(rot).y + pos.y - floor
      })
    )
  const foot = model.chains[part]?.[2]
  return foot == null ? Infinity : fk[foot].pos.y - model.rest[foot].pos.y
}
const legs = ['leg_L', 'leg_R']
function solveContact(model, out, part, worldPoint, height, constraint) {
  const chain = model.chains[part]
  if (!chain?.[2]) return
  const fk = world(model, out)
  const desired = worldPoint.clone()
  desired.y = fk[chain[2]].pos.y + height - clearance(model, fk, part)
  if (constraint) fitStride(fk[chain[0]].pos, desired, constraint.limit, constraint.inner)
  solveIK(model, out, chain, desired, 1, constraint?.hint)
}

// For a crossfade, preserve the contact heights of the two original poses
// instead of letting a rotation interpolation swing a planted foot in an arc.
export function blendFeet(model, a, b, w, out, contactOnly = false, toes) {
  if (w <= 0 || w >= 1) return out
  const left = world(model, a),
    right = world(model, b)
  for (const part of legs) {
    const foot = model.chains[part]?.[2]
    if (foot == null) continue
    const start = clearance(model, left, part),
      end = clearance(model, right, part)
    if (contactOnly && Math.min(start, end) > model.hipHeight * 0.03 &&
        left[foot].pos.distanceTo(right[foot].pos) > model.hipHeight * .0002) continue
    const goal = left[foot].pos.clone().lerp(right[foot].pos, w)
    if (toes?.some((pin) => pin.part === part)) {
      // During push-off the heel moves in an arc around a planted toe.
      // Interpolate the ground contact, then recover the ankle from it.
      const toe = model.soles?.[part]?.find((v) => v.role === 'toe_end')
      if (toe) {
        const point = (fk) => {
          const p = fk[toe.index]
          return new Vector3(...toe.point).multiply(p.scale).applyQuaternion(p.rot).add(p.pos)
        }
        const fk = world(model, out)
        goal.copy(point(left)).lerp(point(right), w).sub(point(fk)).add(fk[foot].pos)
      }
    }
    const height = start * (1 - w) + end * w
    let constraint
    if (contactOnly) {
      const [upper, knee] = model.chains[part]
      const thigh = left[upper].pos.distanceTo(left[knee].pos)
      const calf = left[knee].pos.distanceTo(left[foot].pos)
      constraint = {limit: thigh + calf, inner: Math.abs(thigh - calf)}
    }
    solveContact(model, out, part, goal, height, constraint)
  }
  return out
}

// Preserve the source bend with the target's own two segment lengths. A
// length ratio alone cannot reproduce the bend if thigh/shin ratios differ.
function limbGoal(src, input, from, base, to, turn) {
  const [a, b, c] = from.map((i) => input[i].pos)
  const [start, mid, end] = to.map((i) => base[i].pos)
  const upper = b.clone().sub(a), lower = c.clone().sub(b)
  const l1 = start.distanceTo(mid), l2 = mid.distanceTo(end)
  if (Math.min(l1, l2, upper.length(), lower.length()) < 1e-6) return null
  const ratio = (l1 + l2) / (upper.length() + lower.length())
  const cosine = clamp(upper.normalize().dot(lower.normalize()), -1, 1)
  const reach = Math.sqrt(Math.max(0, l1 * l1 + l2 * l2 + 2 * l1 * l2 * cosine))
  const hint = bendPlane(src, input, from)
  if (hint) {
    hint.axis.applyQuaternion(turn)
    hint.pole.applyQuaternion(turn)
  }
  const direction = c.clone().sub(a).applyQuaternion(turn)
  if (direction.lengthSq() < 1e-9) direction.copy(end).sub(start)
  const goal = direction.setLength(Math.max(1e-4, reach)).add(start)
  // Leave some room to plant the heel without taking out the knee bend.
  const limit = reach + 0.25 * (l1 + l2 - reach)
  return { start, goal, hint, ratio, limit }
}

// Preserve the vertical contact constraint first. Shorten a long horizontal
// stride before it can force a bent leg against the IK extension limit.
function fitStride(start, goal, limit, inner = 0) {
  const dx = goal.x - start.x, dz = goal.z - start.z
  const distance = Math.hypot(dx, dz)
  const radius = Math.sqrt(Math.max(0, limit * limit - (goal.y - start.y) ** 2))
  if (distance > radius) {
    goal.x = start.x + dx * (radius / distance)
    goal.z = start.z + dz * (radius / distance)
  } else if (inner > 0) {
    const minRadius = Math.sqrt(Math.max(0, inner * inner - (goal.y - start.y) ** 2))
    if (distance < minRadius) {
      goal.x = start.x + (distance ? dx * minRadius / distance : 0)
      goal.z = start.z + (distance ? dz * minRadius / distance : minRadius)
    }
  }
  return goal
}

export function tune(dst, out, settings, src, source, supports) {
  if (!settings && !supports) return out
  settings = settings || newTuning()
  const { mode, hip, ground, root, pose, rules } = settings
  const before = ground ? world(dst, out) : null
  const canMap = !!(src && source)
  const map = canMap && Object.keys(rules).length && mapping(src, dst)
  // Native rig caches already contain the fitted A pose and space matches.
  // Optional per-joint translation rules operate in a common rest basis.
  for (const [key, rule] of Object.entries(rules)) {
    const i = Number(key),
      j = map?.[i]
    if (!dst.bones[i]) continue
    let pos
    if (rule === 'skeleton') pos = v(dst.reference, i)
    else if (canMap && j != null) {
      const from = v(src.reference, j),
        to = v(dst.reference, i)
      pos = v(source, j)
      const ps = src.bones[j].parent,
        pd = dst.bones[i].parent
      if (rule === 'relative') pos.sub(from)
      if (ps >= 0) pos.applyQuaternion(src.rest[ps].rot)
      if (pd >= 0) pos.applyQuaternion(dst.rest[pd].rot.clone().invert())
      if (rule === 'relative') pos.add(to)
      if (rule === 'scaled' && from.length() > 0.001) pos.multiplyScalar(to.length() / from.length())
    }
    if (pos) pos.toArray(out, i * 10)
  }
  for (const [key, degs] of Object.entries(pose)) {
    const i = Number(key)
    if (dst.bones[i])
      q(out, i)
        .multiply(new Quaternion().setFromEuler(new Euler(...degs.map(MathUtils.degToRad))))
        .normalize()
        .toArray(out, 10 * i + 3)
  }
  // Derive the desired excursion from the source, never scale an already
  // proportioned Maya cache a second time.
  const fitHip = settings.fitHip && mode === 'ik' && canMap && src.hipHeight > 0 && dst.hipHeight > 0
  // Maya has already lowered the body to let a shorter arm reach a planted
  // palm. Preserve that solution over the hold and fade out at release.
  const supportWeight = Math.max(0, ...Object.values(supports || {}).map((p) => p.ground ? p.weight : 0))
  if (root !== 1 || hip || fitHip) {
    const delta = rootPos(dst, out).sub(dst.rest[dst.hips].pos)
    const lift = fitHip
      ? (rootPos(src, source).y - src.rest[src.hips].pos.y) * dst.hipHeight / src.hipHeight - delta.y
      : 0
    delta.multiplyScalar(root - 1)
    delta.y = hip + lift * (1 - supportWeight)
    translate(dst, out, delta)
  }
  const constraints = {}
  if (canMap && mode === 'ik') {
    const base = world(dst, out),
      input = world(src, source)
    const turn = new Quaternion().setFromAxisAngle(new Vector3(0, 1, 0), heading(dst) - heading(src))
    let lower = 0
    for (const side of ['L', 'R'])
      for (const limb of ['arm', 'leg']) {
        const part = limb + '_' + side,
          from = src.chains[part],
          to = dst.chains[part]
        if (!(from?.length >= 3 && to?.length >= 3)) continue
        const plan = limbGoal(src, input, from, base, to, turn)
        if (!plan) continue
        const { start, goal, hint, ratio, limit } = plan
        if (limb === 'arm') {
          const support = supports?.[part]
          if (support) goal.lerp(support.pos || base[to[2]].pos, support.weight)
          solveIK(dst, out, to, goal, settings.armIK, hint)
          continue
        }
        if (settings.legIK <= 0) continue
        if (ground) {
          const reference = clearance(src, input, part)
          const floor = base[to[2]].pos.y - clearance(dst, base, part)
          // Airborne legs keep the same bend as the source. Blend in the
          // floor constraint smoothly only as the heel / toe approaches it.
          const lift = MathUtils.smoothstep(reference * ratio, 0.1, Math.max(1.5, dst.height * 0.035))
          plan.contact = reference * ratio
          goal.y = MathUtils.lerp(floor + Math.max(0, plan.contact), goal.y, lift)
          if (fitHip && settings.legIK === 1 && reference < 1.3)
            lower = Math.max(lower, start.y - goal.y - limit)
        } else {
          goal.y = dst.rest[to[2]].pos.y + (input[from[2]].pos.y - src.rest[from[2]].pos.y) * ratio
        }
        constraints[part] = plan
      }
    if (lower > 0) translate(dst, out, new Vector3(0, -lower, 0))
    for (const [part, plan] of Object.entries(constraints)) {
      const { start, goal, hint, limit } = plan
      start.y -= lower
      if (Math.abs(goal.y - start.y) > limit) {
        goal.y = start.y + Math.sign(goal.y - start.y) * limit
      }
      solveIK(dst, out, dst.chains[part], fitStride(start, goal, limit), settings.legIK, hint)
    }
  }
  if (before && isFinite(dst.footY)) {
    const fk = world(dst, out)
    for (const part of legs) {
      const foot = dst.chains[part]?.[2]
      if (foot == null) continue
      const oldHeight = constraints[part]?.contact ?? clearance(dst, before, part),
        height = clearance(dst, fk, part)
      // A low support threshold and a smooth release protect jumps and rolls.
      const contact = clamp(1 - Math.max(0, oldHeight - 0.06) / 1.25, 0, 1)
      const desired = Math.max(0, height) * (1 - contact * contact * (3 - 2 * contact))
      if (Math.abs(desired - height) > 0.0001)
        solveContact(dst, out, part, fk[foot].pos, desired, settings.legIK === 1 && constraints[part])
    }
    const solved = world(dst, out)
    const gap = Math.min(...legs.map((part) => clearance(dst, solved, part)))
    if (gap < -0.0001) translate(dst, out, new Vector3(0, -gap, 0))
  }
  // Even interpolated preview frames keep a static IK hand in world space.
  // Let real wrist rotations play through, correcting only numerical drift.
  for (const [part, support] of Object.entries(supports || {})) {
    if (!support.pos) continue
    const chain = dst.chains[part]
    solveIK(dst, out, chain, support.pos)
    const end = chain[2]
    if (support.rot && !Object.keys(pose).length)
      localWorldRot(dst, out, end, support.rot.clone())
  }
  return out
}

// Align directions in world space but store only local rotation offsets.
// The target's original bone lengths and Maya bind transforms remain untouched.
export function alignLimbs(dst, src, pose = {}) {
  const result = { ...pose },
    out = dst.reference.slice()
  const yaw = heading(dst) - heading(src)
  const parts = ['arm_L', 'arm_R', 'leg_L', 'leg_R']
  const reset = new Set(parts.flatMap((k) => (dst.chains[k] || []).slice(0, 2)))
  for (const [key, rot] of Object.entries(pose)) {
    const i = Number(key)
    if (!reset.has(i) && dst.bones[i])
      q(out, i)
        .multiply(new Quaternion().setFromEuler(new Euler(...rot.map(MathUtils.degToRad))))
        .toArray(out, 10 * i + 3)
  }
  for (const part of parts) {
    const a = dst.chains[part],
      b = src.chains[part]
    if (!a || !b) continue
    for (let k = 0; k < Math.min(2, a.length - 1, b.length - 1); k++) {
      const w = world(dst, out),
        id = a[k]
      const aim = src.rest[b[k + 1]].pos
        .clone()
        .sub(src.rest[b[k]].pos)
        .normalize()
        .applyAxisAngle(new Vector3(0, 1, 0), yaw)
      const before = w[a[k + 1]].pos.clone().sub(w[id].pos).normalize()
      if (!aim.lengthSq() || !before.lengthSq()) continue
      const rot = new Quaternion().setFromUnitVectors(before, aim).multiply(w[id].rot)
      localWorldRot(dst, out, id, rot)
      const offset = q(dst.reference, id).invert().multiply(q(out, id))
      const xyz = new Euler().setFromQuaternion(offset)
      result[id] = [xyz.x, xyz.y, xyz.z].map((r) => +MathUtils.radToDeg(r).toFixed(3))
    }
  }
  return result
}
