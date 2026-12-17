// All indices are original ufbx node IDs. A transform omitted from the
// drawing must not disconnect the joint on either side of it.
export function hierarchy(nodes, extra = []) {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const joints = nodes.filter((n) => n.joint)
  const visible = new Set([
    ...(joints.length ? joints : nodes.filter((n) => n.bone)).map((n) => n.id),
    ...extra,
  ])
  const children = new Map()
  for (const n of nodes) {
    if (!visible.has(n.id)) continue
    let parent = n.parent
    while (parent && !visible.has(parent)) parent = byId.get(parent)?.parent || 0
    if (!children.has(parent)) children.set(parent, [])
    children.get(parent).push({ ...n, up: parent })
  }
  const result = [],
    stack = (children.get(0) || [])
      .slice()
      .reverse()
      .map((n) => [n, 0])
  while (stack.length) {
    const [n, depth] = stack.pop()
    const group = children.get(n.id) || []
    result.push({ ...n, depth, branch: group.length > 0 })
    for (let j = group.length - 1; j >= 0; j--) stack.push([group[j], depth + 1])
  }
  return result
}

export function ancestors(byId, id) {
  const ids = []
  for (let n = byId.get(id); n; n = byId.get(n.parent)) ids.push(n.id)
  return ids
}

export function detectedMap(info, hips) {
  const source =
    info.people?.length > 1
      ? info.people.find((person) => hips && person.roles.hips === hips)
      : (info.detected ?? info)
  if (!source) return null
  return { roles: { ...source.roles }, centerParent: source.centerParent ?? 0 }
}

// Occupancy comes from the assignments themselves. A red candidate in
// markers() can be unassigned, and duplicate entries can exist in old maps.
export function jointConflict(state, slot, id) {
  if (!id) return null
  const assigned = { ...state.roles, centerParent: state.centerParent }
  const elsewhere = (value) => Object.keys(assigned).filter((k) => k !== slot && assigned[k] === value)
  const owners = elsewhere(id)
  if (!owners.length) return null
  const previous = assigned[slot] || 0
  // Swapping the two ordered center slots would immediately undo itself.
  const bothCenters = [slot, owners[0]].every((k) => k === 'hips' || k === 'centerParent')
  const canSwap = !!previous && !bothCenters && owners.length === 1 && !elsewhere(previous).length
  return { slot, id, owners, previous, canSwap }
}

export function withJoint(state, slot, id, byId, resolution) {
  const conflict = jointConflict(state, slot, id)
  const current = slot === 'centerParent' ? state.centerParent : state.roles[slot]
  if (!conflict && (current || 0) === id) return state
  const swap = resolution === 'swap' && conflict?.canSwap
  if (conflict && !swap && resolution !== 'move') return state
  const roles = { ...state.roles }
  let parent = state.centerParent
  function write(key, value) {
    if (key === 'centerParent') parent = value
    else if (value) roles[key] = value
    else delete roles[key]
  }
  for (const old of conflict?.owners || []) write(old, swap ? conflict.previous : 0)
  write(slot, id)
  // Center slots are order-independent. The innermost joint supplies the
  // evaluated pose, which already includes the parent contribution.
  if (
    [slot, ...(conflict?.owners || [])].some((k) => k === 'hips' || k === 'centerParent') &&
    parent &&
    roles.hips &&
    ancestors(byId, parent).includes(roles.hips)
  ) {
    ;[roles.hips, parent] = [parent, roles.hips]
  }
  return { roles, centerParent: parent }
}

export function markers(map, errors, baseline, required) {
  const result = new Map()
  for (const [slot, id] of Object.entries({ ...map.roles, centerParent: map.centerParent })) {
    if (!id) continue
    const before = result.get(id)
    const status = errors[slot] || before?.status === 'error' ? 'error' : 'valid'
    result.set(id, { slot, status, required: required.includes(slot) || slot === 'centerParent' })
  }
  for (const slot of required) {
    const id = baseline[slot]
    if (!map.roles[slot] && id && !result.has(id)) result.set(id, { slot, status: 'missing', required: true })
  }
  return result
}

// Frame the whole take once relative to its horizontal center of motion.
// This preserves the vertical bounce and stops the camera pumping with every stride.
export function takeBounds(nodes, motion, data, centerId, yaw, pitch) {
  if (!motion) return null
  const pivot = motion.ids.indexOf(centerId)
  if (pivot < 0) return null
  const index = new Map(motion.ids.map((id, i) => [id, i]))
  const ids = nodes.map((n) => index.get(n.id))
  if (ids.some((i) => i == null)) return null
  const c = Math.cos(yaw),
    s = Math.sin(yaw),
    cp = Math.cos(pitch),
    sp = Math.sin(pitch)
  let l = Infinity,
    r = -Infinity,
    b = Infinity,
    t = -Infinity
  for (let frame = 0; frame < motion.frames.length; frame++) {
    const base = 3 * frame * motion.ids.length,
      off = base + pivot * 3
    for (const i of ids) {
      const j = base + i * 3
      const x = data[j] - data[off],
        z = data[j + 2] - data[off + 2]
      const u = x * c + z * s,
        v = data[j + 1] * cp + (z * c - x * s) * sp
      l = Math.min(l, u)
      r = Math.max(r, u)
      b = Math.min(b, v)
      t = Math.max(t, v)
    }
  }
  return { l, r, b, t, centerId }
}

export function projection(nodes, positions, camera, fit, framing = nodes) {
  const { yaw, pitch, zoom, x, y } = camera
  const c = Math.cos(yaw),
    s = Math.sin(yaw),
    cp = Math.cos(pitch),
    sp = Math.sin(pitch)
  const center = fit && positions.get(fit.centerId)
  const points = nodes.map((n) => {
    const [px, v, pz] = positions.get(n.id) || n.position
    const u = px - (center?.[0] || 0),
      w = pz - (center?.[2] || 0)
    const z = w * c - u * s
    return { ...n, x: u * c + w * s, y: v * cp + z * sp, z: z * cp - v * sp }
  })
  const frameIds = framing === nodes ? null : new Set(framing.map((n) => n.id))
  const bounds = (key) => {
    const vs = (frameIds ? points.filter((n) => frameIds.has(n.id)) : points).map((p) => p[key])
    return [Math.min(...vs), Math.max(...vs)]
  }
  const [l, r] = fit ? [fit.l, fit.r] : bounds('x'),
    [b, t] = fit ? [fit.b, fit.t] : bounds('y')
  const scale = Math.min(351 / Math.max(r - l, 1e-6), 344 / Math.max(t - b, 1e-6)) * zoom
  for (const p of points) {
    p.x = 200 + x + (p.x - (r + l) / 2) * scale
    p.y = 194 + y - (p.y - (t + b) / 2) * scale
  }
  return points.sort((a, b) => a.z - b.z)
}
