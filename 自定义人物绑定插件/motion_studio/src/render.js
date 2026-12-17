import * as T from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { decode } from './api.js'
import { rootPos, world } from './pose.js'
import { standardDisplay } from './standardDisplay.js'

export const meshLabel = (s) =>
  s
    .replace(/FBXASC(\d{3})/g, (_, v) => String.fromCharCode(+v))
    .replace(/^0\d+_/, '')
    .replace(/001$/, '')
// Numbered facial expression meshes sometimes occupy exactly the same space.
// Display one variant by default, keeping every original mesh selectable.
const defaultHidden = new WeakMap()
export function hiddenByDefault(m) {
  if (defaultHidden.has(m)) return defaultHidden.get(m)
  const seen = new Map()
  const hidden = []
  m.meshes.forEach((mesh,i)=>{
    if (!mesh.visible || /SDW/i.test(mesh.name)) { hidden.push(i);return }
    const part = mesh.name.match(/^(.*(?:face|expression))[_ .-]?\d+$/i)
    if (!part || !mesh.bounds) return
    const [x,y,z,u,v,w] = mesh.bounds
    const kind = part[1].toLowerCase() + '/' + mesh.groups.map(g=>g.material).join()
    const prev = seen.get(kind)
    if (prev && Math.hypot(x+u-prev[0], y+v-prev[1], z+w-prev[2]) < 0.25*Math.max(u-x,v-y,w-z)) hidden.push(i)
    else seen.set(kind,[x+u,y+v,z+w])
  })
  defaultHidden.set(m,hidden)
  return hidden
}
const textureLoader = new T.TextureLoader()
const makeRenderer = (options) => {
  const renderer = new T.WebGLRenderer({
    alpha: true,
    antialias: true,
    powerPreference: 'high-performance',
    ...options,
  })
  renderer.setClearColor(0x000000, 0)
  renderer.outputColorSpace = T.SRGBColorSpace
  return renderer
}
function lights(scene, shadow) {
  const main = new T.DirectionalLight(0xfff1db, 1.88)
  main.position.set(165, 320, 190)
  scene.add(main)
  if (shadow) {
    scene.add(main.target)
    main.castShadow = true
    Object.assign(main.shadow.camera, { left: -300, right: 300, bottom: -280, top: 280, near: 10, far: 1300 })
    main.shadow.mapSize.setScalar(1536)
    main.shadow.bias = -0.00022
    main.shadow.normalBias = 0.17
    main.shadow.radius = 3.5
    main.shadow.blurSamples = 10
  }
  scene.add(new T.HemisphereLight(0xe4f0ff, 0xb5c4db, 1.63))
  const rim = new T.DirectionalLight(0xb5deff, 2.15)
  rim.position.set(-100, 150, -180)
  scene.add(rim)
  const fill = new T.DirectionalLight(0xcadfff, 0.56)
  fill.position.set(-60, 10, 130)
  scene.add(fill)
  return main
}
function material(info, mesh, map) {
  const params = { side: T.DoubleSide, roughness: 0.85, metalness: 0 }
  const m = new T.MeshStandardMaterial(params)
  if (map) {
    m.map = map
    m.alphaTest = 0.45
    m.emissiveMap = map
    m.emissive.setScalar(0.14)
  } else {
    if (info?.color) m.color.fromArray(info.color)
    if (!info || !info.color || Math.max(...info.color) - Math.min(...info.color) < 1e-4) {
      m.color.set(/hair/i.test(mesh.name) ? 0x435367 : 0xa5b6c7)
    }
  }
  return m
}
function vertexGeometry(data) {
  const g = new T.BufferGeometry()
  const buffer = new T.InterleavedBuffer(data, 16)
  for (const [name, n, offset] of [
    ['position', 3, 0],
    ['normal', 3, 3],
    ['uv', 2, 6],
    ['skinIndex', 4, 8],
    ['skinWeight', 4, 12],
  ]) {
    g.setAttribute(name, new T.InterleavedBufferAttribute(buffer, n, offset))
  }
  return g
}
function geometry(mesh) {
  const g = vertexGeometry(decode(mesh.vertex))
  let index = [],
    count = 0
  mesh.groups.forEach(({ index: encoded }, i) => {
    const ids = decode(encoded, Uint32Array)
    g.addGroup(count, ids.length, i)
    count += ids.length
    index.push(ids)
  })
  const combined = new Uint32Array(count)
  count = 0
  for (const ids of index) {
    combined.set(ids, count)
    count += ids.length
  }
  g.setIndex(new T.BufferAttribute(combined, 1))
  return g
}
// Small armour and costume pieces often reuse the same material hundreds
// of times. Share draws only in the viewer. Keep original part IDs, vertex
// seams and a separate inverse bind for every skin slot, even on one joint.
function batches(model) {
  const parts = []
  const byMaterial = new Map()
  model.meshes.forEach((mesh, i) => {
    if (model.meshes.length < 32 || mesh.groups.length !== 1) {
      parts.push([i])
      return
    }
    const id = mesh.groups[0].material
    const hair = !model.materials[id]?.map && /hair/i.test(mesh.name)
    const key = JSON.stringify([id, hair])
    let batch = byMaterial.get(key)
    if (!batch || batch.slots + mesh.joints.length > 1024) {
      batch = { slots: 0, ids: [] }
      byMaterial.set(key, batch)
      parts.push(batch.ids)
    }
    batch.ids.push(i)
    batch.slots += mesh.joints.length
  })
  return parts
}

function skinGeometry(model, ids) {
  const mesh = model.meshes[ids[0]]
  if (ids.length === 1) {
    return {
      geo: geometry(mesh),
      joints: mesh.joints,
      inverse: decode(mesh.inverse),
      visible: (hidden) => !hidden.has(ids[0]),
    }
  }
  const joints = [], blocks = []
  let size = 0, count = 0
  for (const id of ids) {
    const part = model.meshes[id]
    const data = decode(part.vertex)
    const indices = decode(part.groups[0].index, Uint32Array)
    for (let v = 8; v < data.length; v += 16)
      for (let k = v; k < v + 4; k++) data[k] += joints.length
    for (let j = 0; j < indices.length; j++) indices[j] += size / 16
    blocks.push({ id, data, indices, size, jointOffset: joints.length })
    joints.push(...part.joints)
    size += data.length
    count += indices.length
  }
  const vertex = new Float32Array(size)
  const inverse = new Float32Array(joints.length * 16)
  for (const block of blocks) {
    vertex.set(block.data, block.size)
    inverse.set(decode(model.meshes[block.id].inverse), block.jointOffset * 16)
  }
  const geo = vertexGeometry(vertex)
  geo.setIndex(new T.BufferAttribute(new Uint32Array(count), 1))
  geo.addGroup(0, count, 0)
  // Only touch triangle indices on visibility changes, never per frame.
  const ranges = blocks.map(({ id, indices }) => ({ id, indices }))
  function visible(hidden) {
    let n = 0
    for (const { id, indices } of ranges) {
      if (hidden.has(id)) continue
      geo.index.array.set(indices, n)
      n += indices.length
    }
    geo.index.needsUpdate = true
    geo.setDrawRange(0, n)
    return n > 0
  }
  return { geo, joints, inverse, visible }
}

function hierarchy(model, color) {
  const lines = new T.BufferGeometry(),
    points = new T.BufferGeometry()
  const count = model.bones.length
  const seg = new T.BufferAttribute(new Float32Array(count * 6), 3)
  const dots = new T.BufferAttribute(new Float32Array(count * 3), 3)
  lines.setAttribute('position', seg)
  points.setAttribute('position', dots)
  const ink = { depthTest: false, depthWrite: false, transparent: true }
  const l = new T.LineSegments(lines, new T.LineBasicMaterial({ ...ink, color, opacity: 0.92 }))
  const p = new T.Points(
    points,
    new T.PointsMaterial({ ...ink, color: 0xf9fcff, size: 3.4, sizeAttenuation: false })
  )
  const mark = new T.Mesh(
    new T.SphereGeometry(2.2, 12, 8),
    new T.MeshBasicMaterial({ ...ink, color: 0xffac42 })
  )
  const group = new T.Group()
  group.add(l, p, mark)
  ;[l, p, mark].forEach((o, i) => {
    o.renderOrder = 10 + i
    o.frustumCulled = false
  })
  function set(pose, selected = -1) {
    const w = world(model, pose)
    for (let i = 0; i < count; i++) {
      const pos = w[i].pos
      pos.toArray(dots.array, i * 3)
      pos.toArray(seg.array, i * 6)
      ;(w[model.bones[i].parent]?.pos || pos).toArray(seg.array, i * 6 + 3)
    }
    mark.visible = !!w[selected]
    if (w[selected]) mark.position.copy(w[selected].pos)
    dots.needsUpdate = seg.needsUpdate = true
  }
  return { group, set }
}
export function makeActor(model, notify = () => {}, source = false) {
  const group = new T.Group(),
    bones = model.bones.map(() => new T.Bone())
  bones.forEach((b, i) => (bones[model.bones[i].parent] || group).add(b))
  const pending = []
  const textures = new Map()
  function texture(url) {
    if (!url) return null
    if (!textures.has(url)) {
      let ready
      pending.push(new Promise((resolve) => { ready = resolve }))
      const done = () => { ready(); notify() }
      const map = textureLoader.load(url, done, undefined, done)
      map.colorSpace = T.SRGBColorSpace
      map.wrapS = map.wrapT = T.RepeatWrapping
      map.anisotropy = 4
      textures.set(url, map)
    }
    return textures.get(url)
  }
  const skins = batches(model).map((ids) => {
    const m = model.meshes[ids[0]]
    const mats = m.groups.map((g) => {
      const info = model.materials[g.material]
      return material(info, m, texture(info?.map))
    })
    const { geo, joints, inverse, visible } = skinGeometry(model, ids)
    const mesh = new T.SkinnedMesh(geo, mats)
    const skeleton = new T.Skeleton(
      joints.map((i) => bones[i]),
      joints.map((_, i) => new T.Matrix4().fromArray(inverse, i * 16))
    )
    mesh.bind(skeleton, new T.Matrix4())
    mesh.frustumCulled = false
    mesh.castShadow = true
    group.add(mesh)
    return { mesh, visible }
  })
  const skeleton = model.id === 'standard' ? standardDisplay(model) : hierarchy(model, source ? 0xffbf7c : 0x28ffe0)
  group.add(skeleton.group)
  let prev = ''
  function set(
    pose,
    {
      hidden = hiddenByDefault(model),
      fixed = false,
      bones: show = false,
      style = 'material',
      selected = -1,
      opacity = 1,
    } = {}
  ) {
    const key = JSON.stringify([hidden, style, opacity])
    if (key !== prev) {
      const excluded = new Set(hidden)
      skins.forEach(({ mesh, visible }) => {
        mesh.visible = style !== 'rig' && visible(excluded)
        mesh.material.forEach((material, j) => {
          if (!material.userData.saved)
            material.userData.saved = { map: material.map, color: material.color.clone() }
          const saved = material.userData.saved
          material.wireframe = style === 'wire'
          material.transparent = opacity < 1
          material.opacity = opacity
          material.depthWrite = opacity >= 1
          material.flatShading = style === 'flat'
          material.map = style === 'material' ? saved.map : null
          material.emissiveMap = material.map
          material.emissive.setScalar(material.map ? 0.14 : 0)
          if (style !== 'material') material.color.set(source ? 0xeaca9f : 0x9cbbcd)
          else material.color.copy(saved.color)
          material.needsUpdate = true
        })
      })
      prev = key
    }
    for (let i = 0; i < bones.length; i++) {
      const b = bones[i],
        off = 10 * i
      b.position.fromArray(pose, off)
      b.quaternion.fromArray(pose, off + 3).normalize()
      b.scale.fromArray(pose, off + 7)
    }
    skeleton.group.visible = show || style === 'rig' || !skins.length
    if (skeleton.group.visible) skeleton.set(pose, selected)
    const offset = fixed ? model.rest[model.hips].pos.clone().sub(rootPos(model, pose)) : new T.Vector3()
    offset.y = 0
    group.position.copy(offset)
  }
  function dispose() {
    group.removeFromParent()
    for (const { mesh } of skins) mesh.skeleton.dispose()
    for (const map of textures.values()) map.dispose()
    textures.clear()
    disposeObjects(group)
  }
  set(model.reference)
  return { group, set, dispose, model, loaded: Promise.all(pending) }
}

function disposeObjects(group) {
  group.traverse((o) => {
    if (o.isInstancedMesh) o.dispose()
    o.geometry?.dispose()
    if (o.material) for (const mat of [o.material].flat()) mat.dispose()
  })
}

function ground() {
  const grid = new T.Mesh(
    new T.PlaneGeometry(5000, 5000),
    new T.ShaderMaterial({
      transparent: true,
      depthWrite: false,
      side: T.DoubleSide,
      vertexShader:
        'varying vec3 vPos; varying vec2 vLocal; void main(){vLocal=position.xy;vPos=(modelMatrix*vec4(position,1.)).xyz;gl_Position=projectionMatrix*viewMatrix*vec4(vPos,1.);}',
      fragmentShader: [
        'varying vec3 vPos; varying vec2 vLocal;',
        'float line(vec2 p){vec2 gr=abs(fract(p-0.5)-0.5)/fwidth(p); return 1.-min(min(gr.x,gr.y),1.);}',
        'void main(){vec2 p=vPos.xz; float fade=1.-smoothstep(65.,490.,length(vLocal));',
        'float a=line(p/20.)*.155+line(p/100.)*.13;',
        'vec2 axis=1.-min(abs(p)/fwidth(p),vec2(1.));',
        'vec3 color=mix(vec3(.64,.74,.85),vec3(.43,.69,.98),axis.x);color=mix(color,vec3(.95,.56,.56),axis.y);',
        'gl_FragColor=vec4(color,fade*(a+max(axis.x,axis.y)*.21));}',
      ].join('\n'),
    })
  )
  grid.rotation.x = -Math.PI / 2
  const plane = new T.Mesh(
    new T.PlaneGeometry(3000, 3000),
    new T.ShadowMaterial({ opacity: 0.29, depthWrite: false })
  )
  plane.rotation.x = -Math.PI / 2
  plane.position.y = 0.01
  plane.receiveShadow = true
  plane.renderOrder = 1
  return { grid, plane }
}

export function stage(element, onAngle, onBone, renderer = makeRenderer()) {
  renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1))
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = T.PCFSoftShadowMap
  element.append(renderer.domElement)
  const scene = new T.Scene()
  const sun = lights(scene, true)
  const cam = new T.PerspectiveCamera(30, 1, 1, 10000)
  const ctrl = new OrbitControls(cam, renderer.domElement)
  ctrl.enableDamping = true
  ctrl.dampingFactor = 0.16
  ctrl.minDistance = 12
  ctrl.maxDistance = 3500
  ctrl.maxPolarAngle = Math.PI * 0.93
  ctrl.mouseButtons = { LEFT: T.MOUSE.ROTATE, MIDDLE: T.MOUSE.PAN, RIGHT: T.MOUSE.PAN }
  const { grid, plane } = ground()
  scene.add(grid, plane)
  const tracked = new T.Vector3()
  const lightOffset = sun.position.clone()
  let actors = [],
    options = {},
    dirty = true,
    destroyed = false,
    lastPose,
    previousFrame,
    frameId = 0
  let down = null
  function mouseDown(e) {
    down = e.button === 0 ? [e.clientX, e.clientY] : null
  }
  function mouseUp(e) {
    if (!down || !lastPose || options.selected < 0 || !actors[0] || !onBone) return
    if ((!options.bones && options.style !== 'rig') || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4)
      return
    const rect = element.getBoundingClientRect()
    const x = e.clientX - rect.left,
      y = e.clientY - rect.top
    const fk = world(actors[0].model, lastPose.pose)
    let dist = 13,
      pick = -1
    for (let i = 0; i < fk.length; i++) {
      const pt = fk[i].pos.add(actors[0].group.position).project(cam)
      const d = Math.hypot(((pt.x + 1) * rect.width) / 2 - x, ((1 - pt.y) * rect.height) / 2 - y)
      if (d <= dist && Math.abs(pt.z) < 1) {
        dist = d
        pick = i
      }
    }
    if (pick >= 0) onBone(pick)
  }
  element.addEventListener('pointerdown', mouseDown)
  element.addEventListener('pointerup', mouseUp)
  function refresh() {
    dirty = true
  }
  ctrl.addEventListener('change', refresh)
  function resize() {
    const { clientWidth: w, clientHeight: h } = element
    if (!w || !h) return
    cam.aspect = w / h
    cam.updateProjectionMatrix()
    renderer.setSize(w, h)
    refresh()
  }
  const observer = new ResizeObserver(resize)
  observer.observe(element)
  resize()
  // A fixed comparison must stay side by side even in a side view.
  const sideOffset = new T.Vector3()
  function arrangePair() {
    if (!options.sideBySide || !options.compare || !lastPose?.source || !actors[1]) return
    sideOffset.set(1, 0, 0).applyQuaternion(cam.quaternion).multiplyScalar(options.spacing / 2)
    actors.forEach((actor, i) => {
      const pos = actor.group.position, base = actor.group.userData.center
      if (!base) return
      pos.copy(base).addScaledVector(sideOffset, i ? -1 : 1)
    })
  }
  function draw() {
    if (destroyed) return
    frameId = requestAnimationFrame(draw)
    ctrl.update()
    if (dirty) {
      dirty = false
      arrangePair()
      renderer.render(scene, cam)
      onAngle?.(cam.quaternion)
    }
  }
  function motionCenter() {
    const m = actors[0].model
    const target = rootPos(m, lastPose.pose).add(actors[0].group.position)
    if (options.compare && actors[1] && lastPose.source) {
      const other = rootPos(actors[1].model, lastPose.source).add(actors[1].group.position)
      target.lerp(other, 0.5)
    }
    return target
  }
  function sceneHeight() {
    return Math.max(
      10,
      ...actors.filter((a, i) => a && (!i || options.compare)).map((a) => a.model.height)
    )
  }
  function frameSize() {
    // In a comparison, the gap can be wider than both actors combined.
    return Math.max(sceneHeight(), options.compare ? options.span ?? options.spacing : 0)
  }
  function track() {
    if (!lastPose || !actors[0]) return
    const center = motionCenter()
    const x = center.x, z = center.z
    // The grid fades near the action, but its lines use world coordinates.
    grid.position.set(x, 0, z)
    plane.position.set(x, 0.01, z)
    sun.target.position.set(x, 0, z)
    sun.position.copy(lightOffset).add(sun.target.position)
    if (previousFrame) {
      // Preserve both the pivot and the eye relative to the displayed hips.
      // Only the first evaluated pose knows the new root travel and offsets.
      const ratio = frameSize() / previousFrame.size
      for (const point of [ctrl.target, cam.position]) {
        point.sub(previousFrame.center).multiplyScalar(ratio).add(center)
      }
      const distance = cam.position.distanceTo(ctrl.target)
      ctrl.minDistance = Math.min(12, sceneHeight() * 0.06, distance)
      ctrl.maxDistance = Math.max(3500, distance * 1.5)
      cam.near = Math.min(1, sceneHeight() / 160)
      cam.far = Math.max(10000, distance * 4)
      cam.updateProjectionMatrix()
      // Motion through this frame is already included in the adjustment.
      tracked.copy(center)
      tracked.y = Math.max(0, center.y - actors[0].model.height * 0.66)
      previousFrame = null
    }
    if (!options.follow) return
    // Move the camera and orbit pivot together, keeping manual pan, zoom
    // and viewing angle intact. Absolute tracking also handles jumps and loops.
    center.y = Math.max(0, center.y - actors[0].model.height * 0.66)
    const delta = center.clone().sub(tracked)
    cam.position.add(delta)
    ctrl.target.add(delta)
    tracked.copy(center)
  }
  function fit(view = 'orbit', current = false) {
    previousFrame = null
    const tall = sceneHeight()
    ctrl.minDistance = Math.min(12, tall * 0.06)
    cam.near = Math.min(1, tall / 160)
    cam.updateProjectionMatrix()
    const width = tall * (options.follow ? 1.05 : 0.86) + (options.compare ? options.span ?? options.spacing : 0)
    const dist =
      (Math.max(tall * (options.follow ? 1.44 : 1.25), (width / cam.aspect) * 1.06) * 0.5) / Math.tan(T.MathUtils.degToRad(cam.fov * 0.5))
    const focus = current && actors[0] && lastPose ? motionCenter() : new T.Vector3(0, tall * 0.48, 0)
    const normal = {
      front: [0, 0, 1],
      side: [1, 0, 0],
      back: [0, 0, -1],
      top: [0, 1, 0.001],
      orbit: [0.37, 0.18, 1],
    }[view]
    const axis = normal ? new T.Vector3(...normal) : cam.position.clone().sub(ctrl.target)
    ctrl.target.copy(focus)
    cam.position.copy(axis.normalize().multiplyScalar(dist).add(focus))
    if (!current) {
      tracked.set(0, 0, 0)
      track()
    }
    ctrl.update()
    refresh()
  }
  function setModels(target, source) {
    const models = [target, source]
    if (models.every((m, i) => actors[i]?.model === m)) return false
    if (actors[0] && lastPose) previousFrame = { center: motionCenter(), size: frameSize() }
    lastPose = null
    for (let i = 0; i < 2; i++) {
      if (actors[i]?.model === models[i]) continue
      actors[i]?.dispose()
      actors[i] = models[i] ? makeActor(models[i], refresh, i === 1) : null
      if (actors[i]) scene.add(actors[i].group)
    }
    if (target && !previousFrame) fit()
    refresh()
    return !!previousFrame
  }
  function frameAll(evaluate, duration) {
    if (!evaluate || !actors[0]) return fit()
    const area = new T.Box3()
    const steps = Math.max(1, Math.min(120, Math.ceil(duration * 30)))
    for (let step = 0; step <= steps; step++) {
      const p = evaluate((duration * step) / steps)
      for (let i = 0; i < 2; i++) {
        if (!actors[i] || (i && !options.compare)) continue
        const model = actors[i].model,
          pose = i ? p.source : p.pose
        if (!pose) continue
        const fk = world(model, pose)
        const offset = options.fixed
          ? model.rest[model.hips].pos.clone().sub(fk[model.hips].pos)
          : new T.Vector3()
        offset.y = 0
        if (options.compare) offset.x += ((i ? -1 : 1) * options.spacing) / 2
        for (const { pos } of fk) area.expandByPoint(pos.add(offset))
        const head = fk[model.head]
        if (head) area.expandByPoint(head.pos.clone().add(new T.Vector3(0, model.height * 0.16, 0)))
      }
    }
    if (area.isEmpty()) return
    const center = area.getCenter(new T.Vector3())
    const size = area.getSize(new T.Vector3()).multiplyScalar(0.5)
    const dir = cam.position.clone().sub(ctrl.target).normalize()
    const inv = cam.quaternion.clone().invert(),
      tan = Math.tan(T.MathUtils.degToRad(cam.fov * 0.5))
    let dist = 30
    for (const x of [-1, 1])
      for (const y of [-1, 1])
        for (const z of [-1, 1]) {
          const corner = new T.Vector3(x * size.x, y * size.y, z * size.z).applyQuaternion(inv)
          dist = Math.max(
            dist,
            corner.z + (1.18 * Math.max(Math.abs(corner.x) / cam.aspect, Math.abs(corner.y))) / tan
          )
        }
    ctrl.maxDistance = Math.max(3500, dist * 1.5)
    cam.far = Math.max(10000, dist * 4)
    cam.updateProjectionMatrix()
    ctrl.target.copy(center)
    cam.position.copy(dir.multiplyScalar(dist).add(center))
    ctrl.update()
    refresh()
  }
  function display(opt) {
    const compare = opt.compare !== options.compare
    const reset = opt.fixed !== options.fixed || (opt.follow && !options.follow) ||
      (opt.key !== options.key && (options.follow || options.tracking?.key === options.key))
    options = opt
    grid.visible = opt.grid
    plane.visible = opt.shadow
    renderer.shadowMap.enabled = opt.shadow
    if (actors[1]) actors[1].group.visible = opt.compare
    if (compare || (reset && !previousFrame)) fit()
    refresh()
  }
  function update(p) {
    if (!actors[0] || !p) return
    lastPose = p
    const { compare, spacing, opacity, hidden } = options
    actors[0].set(p.pose, { ...options, opacity: 1, hidden: hidden[actors[0].model.id] })
    if (actors[1]) actors[1].group.visible = !!(compare && p.source)
    if (compare && p.source && actors[1]) {
      actors[1].set(p.source, { ...options, opacity, hidden: hidden[actors[1].model.id], selected: -1 })
      if (options.sideBySide) {
        for (const actor of actors) actor.group.userData.center = actor.group.position.clone()
        arrangePair()
      } else {
        actors[0].group.position.x += spacing / 2
        actors[1].group.position.x -= spacing / 2
      }
    }
    track()
    refresh()
  }
  function dispose() {
    destroyed = true
    element.removeEventListener('pointerdown', mouseDown)
    element.removeEventListener('pointerup', mouseUp)
    observer.disconnect()
    cancelAnimationFrame(frameId)
    ctrl.dispose()
    actors.forEach((a) => a?.dispose())
    disposeObjects(scene)
    sun.shadow.dispose()
    renderer.dispose()
    renderer.domElement.remove()
  }
  fit()
  draw()
  return { display, update, setModels, fit, frameAll, dispose }
}

let thumbRenderer, thumbScene, thumbCamera
const portraits = new Map()
export async function thumbnail(model, pose, canvas, portrait = false, valid = () => true) {
  if (!thumbRenderer) {
    thumbRenderer = makeRenderer({ preserveDrawingBuffer: true })
    thumbScene = new T.Scene()
    lights(thumbScene, false)
    thumbCamera = new T.PerspectiveCamera(22, 1, 0.5, 4000)
  }
  let actor = portraits.get(model)
  if (!actor) {
    actor = makeActor(model)
    portraits.set(model, actor)
    if (portraits.size > 5) {
      const old = portraits.keys().next().value
      portraits.get(old).dispose()
      portraits.delete(old)
    }
  }
  await actor.loaded
  if (!valid() || !portraits.has(model)) return
  actor.set(pose)
  thumbScene.add(actor.group)
  const { width: w, height: h } = canvas
  const cam = thumbCamera
  cam.aspect = w / h
  cam.updateProjectionMatrix()
  const points = world(model, pose)
  const head = points[model.head].pos
  const mid = points[model.hips].pos.clone(),
    H = model.height
  let center = mid.clone()
  if (portrait) {
    center.copy(head)
    center.y += H * 0.008
  } else {
    center.y = (Math.min(...points.map((p) => p.pos.y)) + head.y + H * 0.15) / 2
  }
  const dist =
    ((portrait ? 0.37 : Math.max(0.78, (head.y + H * 0.18 - Math.min(...points.map((p) => p.pos.y))) / H)) *
      H) /
    2 /
    Math.tan((11 * Math.PI) / 180)
  cam.position
    .copy(center)
    .add(new T.Vector3(portrait ? 0.23 : 0.45, portrait ? 0.06 : 0.12, 1).normalize().multiplyScalar(dist))
  cam.lookAt(center)
  thumbRenderer.setSize(w, h, false)
  thumbRenderer.render(thumbScene, cam)
  thumbScene.remove(actor.group)
  const ctx = canvas.getContext('2d')
  ctx.clearRect(0, 0, w, h)
  ctx.drawImage(thumbRenderer.domElement, 0, 0)
}
