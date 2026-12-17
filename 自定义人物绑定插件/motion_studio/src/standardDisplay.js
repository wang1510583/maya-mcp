import * as T from 'three'
import { world } from './pose.js'

// A schematic view of the actual standard joints. Geometry is display only.
// Its colours distinguish the character's own left and right when orbiting.
export function standardDisplay(model) {
  const group = new T.Group()
  const count = model.bones.length
  const links = new T.InstancedMesh(
    new T.CylinderGeometry(0.32, 1, 1, 7),
    new T.MeshStandardMaterial({ roughness: 0.68, flatShading: true }),
    count
  )
  const joints = new T.InstancedMesh(
    new T.SphereGeometry(1, 12, 10),
    new T.MeshStandardMaterial({ color: 0xd6ecf4, roughness: 0.58 }),
    count
  )
  const up = new T.Vector3(0, 1, 0),
    space = new T.Object3D()
  const crown = new T.Mesh(
    new T.IcosahedronGeometry(1, 1),
    new T.MeshStandardMaterial({ color: 0xa7c5dd, roughness: 0.7, flatShading: true })
  )
  crown.scale.set(7.5, 10.3, 8.6)
  const nose = new T.Mesh(new T.ConeGeometry(2.3, 4.6, 5), new T.MeshStandardMaterial({ color: 0x72a5c8 }))
  nose.rotation.x = Math.PI / 2
  const root = new T.Mesh(
    new T.RingGeometry(8.4, 9.2, 36),
    new T.MeshBasicMaterial({ color: 0x80b6df, side: T.DoubleSide })
  )
  root.rotation.x = -Math.PI / 2
  const face = new T.Group()
  face.add(crown, nose)
  crown.position.set(0, 6.7, 0)
  nose.position.set(0, 6.5, 9.4)
  group.add(links, joints, face, root)
  for (const mesh of [links, joints]) {
    mesh.frustumCulled = false
    mesh.instanceMatrix.setUsage(T.DynamicDrawUsage)
  }
  const sizes = model.bones.map(({ part, parent }, i) => {
    const color = part.endsWith('_L') ? 0x37e3bb : part.endsWith('_R') ? 0xffb055 : 0x8bbce5
    links.setColorAt(i, new T.Color(color))
    if (parent < 0 || i === model.hips) return [0, i === model.hips ? 3.2 : 0]
    if (part.startsWith('hand_')) return [0.54, 0.55]
    if (part === 'head' || part === 'body') return [2.65, 1.55]
    return part.startsWith('leg_') ? [3.65, 2.35] : [2.65, 1.85]
  })
  function set(pose) {
    const values = world(model, pose)
    values.forEach(({ pos }, i) => {
      const [width, radius] = sizes[i]
      const a = values[model.bones[i].parent]?.pos || pos
      const dir = pos.clone().sub(a)
      space.position.copy(a).lerp(pos, 0.5)
      space.scale.set(width, width ? dir.length() : 0, width)
      if (width) space.quaternion.setFromUnitVectors(up, dir.normalize())
      space.updateMatrix()
      links.setMatrixAt(i, space.matrix)
      space.position.copy(pos)
      space.scale.setScalar(radius)
      space.updateMatrix()
      joints.setMatrixAt(i, space.matrix)
    })
    root.position.copy(values[0].pos)
    root.position.y += 0.1
    face.position.copy(values[model.head].pos)
    face.quaternion.copy(values[model.head].rot)
    links.instanceMatrix.needsUpdate = joints.instanceMatrix.needsUpdate = true
  }
  return { group, set }
}
