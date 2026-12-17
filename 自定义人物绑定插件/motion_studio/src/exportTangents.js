// The authored FBX and native controller clips remain separate. These are
// interpolation constraints for the NEW skeleton-only FBX, never extra keys.
const budget = 46 * 1024 * 1024
const thirds = [1 / 3, 2 / 3]

export function tangentGuides(clip, model, frames, fps, from, to, play, usedBytes) {
  if (frames < 2 || clip?.solved?.method !== 'human') return
  // Preserve the previous linear behaviour for discontinuous source channels.
  if (clip.times.some((t, i) => i && t - clip.times[i - 1] < 0.000002)) return
  const limit = Math.floor((budget - usedBytes) / (14 * 4 * (frames - 1)))
  const ids = new Set()
  function include(chain) {
    if (!chain?.length) return
    for (let j = chain.at(-1); j >= 0 && !ids.has(j); j = model.bones[j].parent) ids.add(j)
  }
  // Prioritize complete chains on long clips. Keep all prior export sizes valid.
  include(model.chains.leg_L)
  include(model.chains.leg_R)
  for (const part of new Set(clip.handPins?.map((p) => p.part))) include(model.chains[part])
  if (ids.size > limit || !ids.size) return
  let bones = [...ids]
  for (const part of ['arm_L', 'arm_R', 'head']) include(model.chains[part])
  if (ids.size <= limit) bones = [...ids]
  for (const hand of Object.values(model.digits || {})) for (const chain of hand) include(chain)
  if (ids.size <= limit) bones = [...ids]
  const times = Array(frames - 1).fill(thirds)
  // For a partial support interval, bound the cubic's error on the planted
  // side. The two internal roots of a scaled Chebyshev cubic whose third root
  // is the pinned endpoint are at 2√3−3 and twice that distance from it.
  const node = 2 * Math.sqrt(3) - 3
  for (const pin of [...(clip.toePins || []), ...(clip.handPins || [])]) {
    for (const begin of [true, false]) {
      const pos = ((begin ? pin.start : pin.end) - from) * fps
      // For landings exactly on the output grid, also check the last
      // eighth of the approach. Mirror this for the first eighth of release.
      const key = Math.round(pos)
      if (Math.abs(pos - key) < 1e-6) {
        const adjacent = begin ? key - 1 : key
        if (times[adjacent] === thirds) times[adjacent] = begin ? [0.42, 0.875] : [0.125, 0.58]
        continue
      }
      const i = Math.floor(pos)
      if (i < 0 || i >= times.length) continue
      const span = begin ? i + 1 - pos : pos - i
      if (span < 0.25 || span > 0.75) continue
      const reach = node * span
      times[i] = times[i] !== thirds ? [1 / 3, 2 / 3] : begin ? [1 - 2 * reach, 1 - reach] : [reach, 2 * reach]
    }
  }
  const values = new Float32Array(14 * bones.length * times.length)
  return {
    capture(frame) {
      if (frame >= times.length) return
      let offset = frame * 14 * bones.length
      for (const fraction of times[frame]) {
        const pose = play(Math.min(to, from + (frame + fraction) / fps)).pose
        for (const j of bones) {
          values.set(pose.subarray(j * 10, j * 10 + 7), offset)
          offset += 7
        }
      }
    },
    payload(pack) {
      return { bones, times, values: pack(values) }
    },
  }
}
