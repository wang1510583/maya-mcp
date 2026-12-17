import test from 'node:test'
import assert from 'node:assert/strict'
import { Vector3 } from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { stage } from '../src/render.js'

const close = (a, b) => assert.ok(a.distanceTo(b) < 1e-7, a.toArray() + ' vs ' + b.toArray())
const pose = (x, y, z) => [x, y, z, 0, 0, 0, 1, 1, 1, 1]
const actor = (height, id) => ({
  height, id, hips: 0, head: 0, meshes: [], bones: [{ parent: -1 }],
  reference: pose(0, height / 2, 0), rest: [{ pos: new Vector3(0, height / 2, 0) }],
})
const options = { hidden: {}, compare: false, fixed: false, follow: false, key: 'run', spacing: 135 }

// Use real Three.js camera and orbit controls. Replace only browser canvas and rendering.
function viewport(t) {
  const element = Object.assign(new EventTarget(), {
    style: {}, getRootNode() { return this }, clientWidth: 800, clientHeight: 640,
    remove() {}, append() {},
  })
  const renderer = { domElement: element, shadowMap: {}, setSize() {}, setPixelRatio() {}, render() {}, dispose() {} }
  let controls, draw
  const connect = OrbitControls.prototype.connect
  t.mock.method(OrbitControls.prototype, 'connect', function (dom) {
    controls = this
    return connect.call(this, dom)
  })
  Object.assign(globalThis, {
    window: { devicePixelRatio: 1 },
    ResizeObserver: class { observe() {} disconnect() {} },
    requestAnimationFrame: fn => { draw = fn },
    cancelAnimationFrame() {},
  })
  const scene = stage(element, null, null, renderer)
  t.after(() => {
    scene.dispose()
    for (const k of ['window', 'ResizeObserver', 'requestAnimationFrame', 'cancelAnimationFrame']) delete globalThis[k]
  })
  const camera = controls.object
  function display(target, root, extra = {}, source) {
    scene.setModels(target, source)
    scene.display({ ...options, ...extra })
    if (target) scene.update({ pose: pose(...root), source: source?.reference })
    draw()
  }
  function manual(pivot, eye) {
    controls.target.set(...pivot)
    camera.position.set(...eye)
    draw()
  }
  return { scene, controls, camera, manual, display, draw }
}

test('preserve orbit, close zoom and pan across tenfold actor scale and a temporary missing model', t => {
  const { scene, controls, camera, manual, display, draw } = viewport(t)
  const tall = actor(190, 'A'), small = actor(19, 'B')
  display(tall, [0, 100, 0])
  manual([30, 130, -40], [60, 90, -20])
  const angle = camera.quaternion.clone()
  display(null)
  display(small, [5, 10, 4])
  close(controls.target, new Vector3(8, 13, 0))
  close(camera.position, new Vector3(11, 9, 2))
  assert.ok(angle.angleTo(camera.quaternion) < 1e-7)
  display(tall, [0, 100, 0])
  close(controls.target, new Vector3(30, 130, -40))
  close(camera.position, new Vector3(60, 90, -20))
  scene.fit('side')
  draw()
  close(camera.position.clone().sub(controls.target).normalize(), new Vector3(1,0,0))
})

test('follow uses the new frame only once and continues from its actual hip travel', t => {
  const { scene, controls, camera, manual, display, draw } = viewport(t)
  const follow = { follow: true }
  display(actor(100, 'A'), [200, 80, 300], follow)
  manual([210, 90, 290], [350, 190, 150])
  display(actor(200, 'B'), [-500, 150, 100], follow)
  close(controls.target, new Vector3(-480, 170, 80))
  close(camera.position, new Vector3(-200, 370, -200))
  scene.update({pose: pose(-493, 152, 95)})
  draw()
  close(controls.target, new Vector3(-473, 172, 75))
  close(camera.position, new Vector3(-193, 372, -205))
})

test('automatic follow change and source swap preserve the current orbit', t => {
  const { controls, camera, manual, display } = viewport(t)
  const a = actor(100, 'A'), b = actor(100, 'B')
  display(a, [0, 50, 0])
  manual([5, 71, -10], [225, 30, 150])
  display(b, [100, 50, 10], { follow: true })
  close(controls.target, new Vector3(105, 71, 0))
  close(camera.position, new Vector3(325, 30, 160))
  display(a, [0, 50, 0], { compare: true }, b)
  manual([5, 71, -10], [225, 30, 150])
  display(b, [0, 50, 0], { compare: true }, a)
  close(controls.target, new Vector3(5, 71, -10))
  close(camera.position, new Vector3(225, 30, 150))
})
