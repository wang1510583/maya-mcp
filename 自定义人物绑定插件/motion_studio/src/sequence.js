import { Vector3 } from 'three'
import { clamp, mixPose, sample, rootPos, translate, tune, blendFeet, world } from './pose.js'

export const masks = {
  full: '全身',
  upper: '上半身',
  lower: '下半身',
  arms: '双臂',
  arm_L: '左臂',
  arm_R: '右臂',
  leg_L: '左腿',
  leg_R: '右腿',
  head: '头颈',
  hands: '双手指',
}
// Private HTTP origins may not expose crypto.randomUUID.
export const uid = () => Array.from(crypto.getRandomValues(new Uint8Array(6)), n => n.toString(16).padStart(2, '0')).join('')
export const track = (mask = 'full') => ({ id: uid(), mask, mute: false, weight: 1, clips: [] })
export const fragment = (motion, start = 0) => ({
  id: uid(),
  motion: motion.id,
  start,
  in: 0,
  out: motion.duration || 1,
  rate: 1,
  fadeIn: 0,
  fadeOut: 0,
})
export const length = (c) => Math.max((c.out - c.in) / c.rate, 0)
export const end = (c) => c.start + length(c)
export const duration = (tracks) => Math.max(0, ...tracks.flatMap((t) => t.clips.map(end)))
export const localTime = (c, t) => clamp((t - c.start) * c.rate + c.in, c.in, c.out)
export const snap = (time, fps) => Math.max(0, Math.round(time * fps) / fps)
export function slice(c, t) {
  const at = localTime(c, t)
  if (at <= c.in + 1e-7 || at >= c.out - 1e-7) return null
  return [
    { ...c, out: at, fadeOut: 0 },
    { ...c, id: uid(), start: t, in: at, fadeIn: 0 },
  ]
}
function smooth(x) {
  x = clamp(x, 0, 1)
  return x * x * (3 - 2 * x)
}
export function boneMask(model, type, waist = 1) {
  const body = model.chains.body || []
  const split = body[clamp(waist, 0, body.length - 1)]
  return model.bones.map(({ part }, i) => {
    let up = false,
      arm = '',
      leg = '',
      head = false,
      hand = false
    while (i >= 0) {
      if (i === split) up = true
      part = model.bones[i].part || ''
      if (part.startsWith('arm_') || part.startsWith('shoulder_')) arm = 'arm_' + part.at(-1)
      if (part.startsWith('leg_')) leg = part
      if (part.startsWith('hand_')) hand = true
      if (part === 'head') head = true
      i = model.bones[i].parent
    }
    switch (type) {
      case 'full':
        return true
      case 'upper':
        return up && !leg
      case 'lower':
        return !up || !!leg
      case 'arms':
        return !!arm
      case 'hands':
        return hand
      case 'head':
        return head
      default:
        return arm === type || leg === type
    }
  })
}

// Splitting a strip is an editing operation only. Until the pieces are moved,
// retimed or faded, evaluate them with the same crossfade envelope as before.
export function intervals(clips) {
  const result = [],
    tails = new Map()
  for (const c of clips.slice().sort((a, b) => a.start - b.start)) {
    const k = c.motion + '@' + c.rate
    const prev = tails.get(k)
    if (
      prev &&
      !prev.fadeOut &&
      !c.fadeIn &&
      Math.abs(end(prev) - c.start) < 1e-7 &&
      Math.abs(prev.out - c.in) < 1e-7
    ) {
      prev.out = c.out
      prev.fadeOut = c.fadeOut
    } else {
      const next = { ...c }
      result.push(next)
      tails.set(k, next)
    }
  }
  return result
}

// Compile one immutable project snapshot. Re-evaluating the playhead is stateless,
// including when scrubbing backwards or exporting a non-zero frame range.
export function compileTrack(model, clips, track, carry, waist, baseTrack, footIK = false) {
  const ordered = intervals(track.clips.filter((c) => clips[c.motion]))
  const mask = boneMask(model, track.mask, waist)
  const parts = []
  for (const c of ordered) {
    const start = c.start,
      stop = end(c)
    const previous = parts.at(-1)
    const offset = new Vector3()
    if (carry && previous) {
      const before = previous.at(start),
        after = sample(clips[c.motion], c.in, model)
      offset.copy(rootPos(model, before)).sub(rootPos(model, after))
      offset.y = 0
    }
    const at = (t) => translate(model, sample(clips[c.motion], localTime(c, t), model), offset)
    parts.push({ c, start, stop, at })
  }
  return (base, t) => {
    if (track.mute || !parts.length || !track.weight) return base
    let layer,
      last,
      coverage = 0
    for (const p of parts) {
      if (p.start > t + 1e-7) break
      if (p.stop < t - 1e-7) {
        if (!last || last.stop <= p.stop) last = p
        continue
      }
      const { c } = p,
        pose = p.at(t)
      let alpha = 1
      if (c.fadeIn > 0) alpha *= smooth((t - p.start) / c.fadeIn)
      if (c.fadeOut > 0) alpha *= smooth((p.stop - t) / c.fadeOut)
      if (!layer) {
        layer = pose
        coverage = alpha
      } else {
        const overlap = Math.min(last.stop, p.stop) - p.start
        // If the overlay is contained inside another clip, ease back into it.
        let w = overlap <= 1e-7 ? 1 : smooth((t - p.start) / overlap)
        if (last.stop > p.stop + 1e-7 && overlap > 0)
          w = smooth(1 - Math.abs(((t - p.start) / overlap) * 2 - 1))
        const mixed = mixPose(layer, pose, w * alpha)
        layer =
          footIK && ['full', 'lower', 'leg_L', 'leg_R'].includes(track.mask)
            ? blendFeet(model, layer, pose, w * alpha, mixed)
            : mixed
        coverage = Math.max(coverage, alpha)
      }
      last = p
    }
    if (!layer) {
      if (!baseTrack || !last || last.c.fadeOut) return base
      layer = last.at(last.stop)
      coverage = 1
    }
    return mixPose(base, layer, track.weight * coverage, mask)
  }
}

export function compile(rig, project, mode, selected) {
  const { model, clips } = rig
  if (mode === 'edit') {
    const layers = project.tracks.map((t, i) =>
      compileTrack(model, clips, t, project.carry, project.waist, i === 0, project.footIK)
    )
    return (time) => layers.reduce((base, apply) => apply(base, time), model.reference.slice())
  }
  const clip = clips[selected]
  return (time) => (clip ? sample(clip, time, model) : model.reference.slice())
}

// Use the fitted wrist at the first stationary IK key as a world anchor.
// During a cut, carry or crossfade the native track already owns its offsets.
function handSupports({ model, clips }, project, mode, selected, source = false) {
  const spans = []
  function include(clip, fragment, mask) {
    for (const pin of clip?.handPins || []) {
      const wrist = model.chains[pin.part]?.[2]
      if (wrist == null || (mask && !mask[wrist])) continue
      const settings = source ? null : project.tuning[project.actor]
      const at = (t) => {
        const fk = world(model, sample(clip, t, model))
        const { pos, rot } = fk[wrist]
        const factor = (settings?.root ?? 1) - 1
        const offset = fk[model.hips].pos.clone().sub(model.rest[model.hips].pos)
        pos.x += factor * offset.x
        pos.z += factor * offset.z
        return { pos, rot }
      }
      const { pos, rot } = at(pin.start)
      // Only freeze orientation if it is constant. An animated wrist roll
      // about a stationary grip must still pass through.
      const stable = clip.times.every((t, i) => {
        if (t < pin.start || t > pin.end) return true
        const offset = i * clip.boneCount * 10
        const frame = clip.values.subarray(offset, offset + clip.boneCount * 10)
        return rot.angleTo(world(model, frame)[wrist].rot) < 1e-5
      })
      // The pre-switch sample has a different local basis. Interpolating
      // shoulder, elbow and wrist separately can push the palm through the
      // floor. Blend only the gap with no authored keys, in world space.
      const bridge = !fragment && stable && pin.ground && pin.release > pin.end &&
        !settings?.hip && !Object.keys(settings?.pose || {}).length && !Object.keys(settings?.rules || {}).length
      spans.push({ ...pin, fragment, pos, rot: stable && rot, exit: bridge && at(pin.release) })
    }
  }
  if (mode === 'edit') {
    for (const track of project.tracks) {
      if (track.mute || !track.weight) continue
      const mask = boneMask(model, track.mask, project.waist)
      for (const c of track.clips) include(clips[c.motion], c, mask)
    }
  } else include(clips[selected])
  if (!spans.length) return null
  return (time) => {
    const active = {}
    for (const pin of spans) {
      const c = pin.fragment
      if (c && (time < c.start || time > end(c))) continue
      const t = c ? localTime(c, time) : time
      const d = Math.max(pin.start - t, t - pin.end - 1 / 60, 0)
      const weight = smooth(clamp(1 - d * 15, 0, 1))
      if (!weight || weight <= (active[pin.part]?.weight || 0)) continue
      const fixed = !c && t >= pin.start - 1e-7 && t <= pin.end + 1e-7
      let pos = fixed && pin.pos, rot = fixed && pin.rot
      if (pin.exit && t > pin.end && t < pin.release) {
        const u = (t - pin.end) / (pin.release - pin.end)
        pos = pin.pos.clone().lerp(pin.exit.pos, u)
        rot = pin.rot.clone().slerp(pin.exit.rot, u)
      }
      active[pin.part] = { weight, ground: pin.ground, pos, rot }
    }
    return active
  }
}

export function player({ target, source }, project, mode, selected, rest = false, original = false) {
  if (!target) return null
  // A bind-pose inspection must not apply A-pose alignment, retarget tuning,
  // timeline blending or contact corrections. Do not expose the stored buffer.
  if (original) return () => ({ pose: target.model.base.slice(), source: null })
  const a = compile(target, project, mode, selected)
  // A still A pose is not a substitute for a missing source clip. Keep the
  // target's native solution until a complete source preview is available.
  const ready = source && (mode === 'edit'
    ? project.tracks.every((track) => track.mute || track.clips.every((c) => source.clips[c.motion]))
    : source.clips[selected])
  const b = ready && compile(source, project, mode, selected)
  const settings = project.tuning[project.actor]
  const supports = !rest && handSupports(target, project, mode, selected)
  const sourceSupports = !rest && ready && handSupports(source, project, mode, selected, true)
  return (time) => {
    const src = source && (rest ? source.model.reference.slice() : b && b(time))
    if (sourceSupports) tune(source.model, src, null, null, null, sourceSupports(time))
    const pose = rest ? target.model.reference.slice() : a(time)
    return { pose: tune(target.model, pose, settings, source?.model, src, supports && supports(time)), source: src }
  }
}
export const format = 'motion-studio-project-1'
export const blank = (actor = '', source = '', selected = '') => ({
  format,
  actor,
  source,
  selected,
  fps: 60,
  tracks: [track()],
  carry: true,
  footIK: true,
  waist: 1,
  tuning: {},
  hidden: {},
})

export function validateProject(p, lib) {
  const fail = (reason) => {
    throw new Error(reason)
  }
  const check = (n, lo, hi) => {
    if (!Number.isFinite(n) || n < lo || n > hi) fail('工程参数越界或无效')
  }
  const findMotion = (id) => lib.motions.find((m) => m.id === id)
  if (!p || p.format !== format || !Array.isArray(p.tracks) || !p.tracks.length || p.tracks.length > 64)
    fail('请选择 Motion Studio 工程文件')
  if (![24, 25, 30, 48, 50, 60].includes(p.fps)) fail('工程帧率无效')
  if ([p.actor, p.source].some((id) => id && !lib.characters.some((a) => a.id === id)))
    fail('找不到工程引用的绑定，请先添加原角色')
  if (p.selected && !findMotion(p.selected)) fail('请先导入工程引用的原始动作')
  check(p.waist, 0, 1024)
  const ids = new Set()
  function unique(id) {
    if (typeof id !== 'string' || !id || ids.has(id)) fail('片段编号重复')
    ids.add(id)
  }
  for (const row of p.tracks) {
    unique(row.id)
    if (!Object.hasOwn(masks, row.mask) || !Array.isArray(row.clips)) fail('轨道无效')
    check(row.weight, 0, 1)
    for (const c of row.clips) {
      unique(c.id)
      const m = findMotion(c.motion)
      if (!m) fail('缺少源动作 ' + c.motion + '，请先导入')
      check(c.start, 0, 1e6)
      check(c.in, 0, (m.duration || 1) + 1e-6)
      check(c.out, c.in, (m.duration || 1) + 1e-6)
      if (c.out <= c.in) fail('片段时长必须大于零')
      check(c.rate, 0.01, 100)
      for (const prop of ['fadeIn', 'fadeOut']) check(c[prop], 0, 1e6)
    }
  }
  if (ids.size > 5000) fail('工程片段过多')
  if (!p.tuning || !p.hidden) fail('缺少角色参数')
  for (const t of Object.values(p.tuning)) {
    if (!['ik', 'native'].includes(t.mode)) fail('无效的重定向模式')
    check(t.hip, -100, 100)
    if (t.fitHip !== undefined && typeof t.fitHip !== 'boolean') fail('胯高适配选项无效')
    check(t.root, 0, 4)
    check(t.armIK, 0, 1)
    check(t.legIK, 0, 1)
    for (const [index, rot] of Object.entries(t.pose)) {
      check(Number(index), 0, 1e4)
      if (!Array.isArray(rot) || rot.length !== 3) fail('骨骼旋转偏移无效')
      rot.forEach((v) => check(v, -360, 360))
    }
    for (const rule of Object.values(t.rules))
      if (!['animation', 'relative', 'scaled', 'skeleton'].includes(rule)) fail('无效的骨骼规则')
  }
  for (const v of Object.values(p.hidden)) if (!Array.isArray(v)) fail('模型显示参数无效')
  return p
}
