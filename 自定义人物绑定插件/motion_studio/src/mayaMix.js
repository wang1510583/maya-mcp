import { pack, rigFor } from './api.js'
import { duration, end, intervals, player } from './sequence.js'

const ticks = 6000

// Map the authored times through cuts and speed changes. Include blend
// boundaries and interior weights even for a fade between two held poses.
export function mixKeys(project, motions, clips) {
  const limit = duration(project.tracks)
  if (!(limit > 0 && limit <= 3600)) throw new Error('剪辑为空或时长超过一小时')
  const stamps = new Map()
  const add = (time) => {
    if (time < 0 || time > limit) return
    stamps.set(Math.round(time * ticks), time)
    if (stamps.size > 36001) throw new Error('剪辑关键时刻过多，请分段导出')
  }
  function blend(a, b) {
    if (b <= a) return
    for (let i = 0; i <= 4; i++) add(a + ((b - a) * i) / 4)
  }
  for (const track of project.tracks) {
    if (track.mute || !track.weight) continue
    const parts = intervals(track.clips)
    for (let i = 0; i < parts.length; i++) {
      const c = parts[i]
      const stop = end(c)
      const source = motions.get(c.motion)
      if (!source || !clips[c.motion]) throw new Error('动作缓存不完整，请刷新并检查当前工程')
      add(c.start)
      add(stop)
      for (const t of source.times) {
        if (t > c.in && t < c.out) add(c.start + (t - c.in) / c.rate)
      }
      // Keep the one-tick sample just before an authored space switch.
      for (const event of source.events || []) {
        const t = event.time - 1 / ticks
        if (t > c.in && t < c.out) add(c.start + (t - c.in) / c.rate)
      }
      blend(c.start, Math.min(stop, c.start + c.fadeIn))
      blend(Math.max(c.start, stop - c.fadeOut), stop)
      for (let j = i - 1; j >= 0; j--) {
        const prior = end(parts[j])
        if (prior > c.start) {
          blend(c.start, Math.min(prior, stop))
          break
        }
      }
    }
  }
  if (!stamps.size) throw new Error('没有启用的轨道或动作片段')
  add(0)
  add(limit)
  return Array.from(stamps.values()).sort((a, b) => a - b)
}

export async function composeMix(s, name, progress) {
  const p = s.project
  const actor = s.lib.characters.find((a) => a.id === p.actor)
  const config = p.tuning[p.actor]
  const needSource = config?.mode === 'ik' || Object.values(config?.rules || {}).some((r) => r !== 'skeleton')
  const src = needSource ? s.lib.characters.find((a) => a.id === p.source) : null
  const ids = [...new Set(p.tracks.flatMap((t) => (t.mute || !t.weight ? [] : t.clips.map((c) => c.motion))))]
  if (!ids.length) throw new Error('没有启用的轨道或动作片段')
  const [target, source] = await Promise.all([rigFor(actor, ids), rigFor(src, ids)])
  if (!target || target.missing.length) throw new Error('请先选好网页预览角色并生成所用动作的缓存')
  const play = player({ target, source }, p, 'edit')
  const anchors = mixKeys(p, new Map(s.lib.motions.map((m) => [m.id, m])), target.clips)
  const keys = []
  const times = []
  const stride = target.model.bones.length * 10
  // Separate tangent samples from actual controller keys. Guard cuts where
  // playback switches immediately to another clip, instead of easing across a gap.
  const put = (t) => {
    const last = times.at(-1)
    if (last != null && Math.round(last * ticks) >= Math.round(t * ticks)) return
    if (last != null && t - last > 1.5 / ticks) times.push((t + last) / 2)
    keys.push(times.length)
    times.push(t)
  }
  const cuts = new Set()
  for (const track of p.tracks) {
    if (track.mute || !track.weight) continue
    for (const c of intervals(track.clips)) {
      cuts.add(c.start)
      cuts.add(end(c))
    }
  }
  const discontinuity = (a, b) => {
    const left = play(a).pose
    const right = play(b).pose
    for (let i = 0; i < left.length; i += 10) {
      if (Math.hypot(left[i] - right[i], left[i + 1] - right[i + 1], left[i + 2] - right[i + 2]) > 0.5) return true
      let dot = 0
      for (let j = 3; j < 7; j++) dot += left[i + j] * right[i + j]
      if (Math.abs(dot) < 0.99985) return true
    }
    return false
  }
  for (const t of anchors) {
    if (cuts.has(t) && t >= 1 / ticks && discontinuity(t - 1 / ticks, t)) put(t - 1 / ticks)
    put(t)
    if (cuts.has(t) && t + 1 / ticks <= anchors.at(-1) && discontinuity(t, t + 1 / ticks)) put(t + 1 / ticks)
  }
  if (keys.length > 36001 || times.length * stride * 4 > 46 * 1024 * 1024)
    throw new Error('混合动作数据过大，请缩短剪辑后再试')
  const values = new Float32Array(stride * times.length)
  for (let i = 0; i < times.length; i++) {
    values.set(play(times[i]).pose, i * stride)
    if (!(i % 60)) {
      progress(Math.round((i / times.length) * 100))
      await new Promise((resolve) => setTimeout(resolve, 0))
    }
  }
  return { name, actor: actor.id, revision: actor.revision, keys, times, values: pack(values) }
}
