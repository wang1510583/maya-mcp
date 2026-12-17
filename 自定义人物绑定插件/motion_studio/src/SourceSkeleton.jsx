import { useMemo, useState, useRef, useEffect } from 'react'
import { RotateCcw, Play, Pause, Minus, Plus, LocateFixed } from 'lucide-react'
import { Btn, Segments, fmt } from './Common'
import { decode } from './api'
import { projection, takeBounds } from './fbxMapData'

const view = { orbit: [-0.63, 0.09], front: [0, 0], side: [-Math.PI / 2, 0], top: [0, Math.PI / 2] }
const cameraFor = (axis) => ({ axis, yaw: view[axis][0], pitch: view[axis][1], zoom: 1, x: 0, y: 0 })
const clamp = (v, a, b) => Math.min(b, Math.max(a, v))
const valid = '#46dc91',
  invalid = '#ff6374'
const color = (m) => (m ? (m.status === 'valid' ? valid : invalid) : '#8194aa')

export default function SourceSkeleton({
  nodes,
  centerId,
  motion,
  marks,
  pick,
  selected,
  hover,
  point,
  fps,
  bind,
  waiting,
}) {
  const [wide,showAll]=useState(false)
  // A prop or a marker on a separate root can swing far beyond the
  // character. Keep all original IDs and chains available, but frame
  // the character by default when a file has independent hierarchies.
  const subject=useMemo(()=>{
    const roots=new Map()
    for(const n of nodes) roots.set(n.id,roots.get(n.up) ?? n.id)
    const root=roots.get(centerId)
    if(!root)return nodes
    const body=nodes.filter(n=>roots.get(n.id)===root)
    return body.length>=13 ? body : nodes
  },[nodes,centerId])
  const framing=wide?nodes:subject
  const [camera, set] = useState(() => cameraFor('orbit'))
  const [pose, setPose] = useState(false),
    [playing, play] = useState(false)
  const [frame, seek] = useState(0)
  const svg = useRef(null),
    drag = useRef(null)
  const data = useMemo(() => motion && decode(motion.values), [motion])
  const index = Math.min(frame, (motion?.frames.length || 1) - 1)
  const moving = motion && !pose
  const positions = useMemo(() => {
    const result = new Map()
    if (moving)
      motion.ids.forEach((id, i) => {
        const j = 3 * (index * motion.ids.length + i)
        result.set(id, data.subarray(j, j + 3))
      })
    return result
  }, [moving, motion, data, index])
  const bounds = useMemo(
    () => (moving ? takeBounds(framing, motion, data, centerId, camera.yaw, camera.pitch) : null),
    [framing, motion, data, centerId, camera.yaw, camera.pitch, moving]
  )
  const points = useMemo(() => projection(nodes, positions, camera, bounds,framing), [nodes, positions, camera, bounds,framing])
  const byId = new Map(points.map((n) => [n.id, n]))
  const chosen = byId.get(selected)
  const focused = byId.get(point) || chosen
  const links = new Set()
  for (let n = focused; n?.up; n = byId.get(n.up)) links.add(n.id)
  // Draw helper joints too, with candidate/main pivots in front of them.
  const priority = (n) => (n.id === selected ? 4 : marks.get(n.id)?.required ? 3 : marks.has(n.id) ? 2 : 1)
  const sorted = [...points].sort((a, b) => priority(a) - priority(b))
  useEffect(() => {
    if (!playing || !moving) return
    const delta = motion.frames[1] - motion.frames[0]
    const timer = setInterval(
      () => seek((i) => (i + 1) % motion.frames.length),
      Math.max(16, (1000 * delta) / fps)
    )
    return () => clearInterval(timer)
  }, [playing, moving, motion, fps])
  function zoom(factor, dx = 0, dy = 0) {
    set((c) => {
      const z = clamp(c.zoom * factor, 0.4, 32)
      return { ...c, zoom: z, x: dx + ((c.x - dx) * z) / c.zoom, y: dy + ((c.y - dy) * z) / c.zoom }
    })
  }
  useEffect(() => {
    const el = svg.current
    function wheel(e) {
      e.preventDefault()
      const local = new DOMPoint(e.clientX, e.clientY).matrixTransform(el.getScreenCTM().inverse())
      zoom(Math.exp(-clamp(e.deltaY, -120, 120) * 0.002), local.x - 200, local.y - 194)
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [])
  function down(e) {
    if (e.button > 2) return
    const id = +e.target.dataset.joint
    drag.current = {
      id,
      pan: e.button !== 0 || e.shiftKey,
      x: e.clientX,
      y: e.clientY,
      camera,
      button: e.button,
    }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  function move(e) {
    const d = drag.current
    if (!d) {
      hover(+e.target.dataset.joint || 0)
      return
    }
    const dx = e.clientX - d.x,
      dy = e.clientY - d.y
    if (!d.moved && Math.hypot(dx, dy) < 4) return
    d.moved = true
    const c = d.camera
    const scale = 1 / svg.current.getScreenCTM().a
    if (d.pan) set({ ...c, x: c.x + dx * scale, y: c.y + dy * scale })
    else
      set({
        ...c,
        axis: '',
        yaw: c.yaw + dx * 0.009,
        pitch: clamp(c.pitch + dy * 0.009, -Math.PI / 2, Math.PI / 2),
      })
  }
  function up(e) {
    const d = drag.current
    drag.current = null
    if (!d || d.moved || d.button !== 0 || !d.id) return
    play(false)
    // Repeated clicks cycle coincident nodes, e.g. COM + pelvis.
    const p = byId.get(d.id)
    if (!p) return
    const group = sorted.filter((n) => Math.hypot(n.x - p.x, n.y - p.y) < 1.4).reverse()
    const idx = group.findIndex((n) => n.id === selected)
    const id = idx < 0 || waiting ? d.id : group[(idx + 1) % group.length].id
    pick(id)
    hover(0)
  }
  function focus() {
    if (!chosen) return
    const z = Math.max(3, camera.zoom)
    set({
      ...camera,
      zoom: z,
      x: ((200 + camera.x - chosen.x) * z) / camera.zoom,
      y: ((194 + camera.y - chosen.y) * z) / camera.zoom,
    })
  }
  return (
    <div className="fbx-diagram">
      <div className="source-head row">
        <b>源骨架</b>
        <span className="grow" />
        {motion ? (
          <Segments
            items={{ motion: '源动作', pose: bind ? '绑定姿势' : '文件姿势' }}
            value={pose ? 'pose' : 'motion'}
            onChange={(k) => {
              play(false)
              setPose(k === 'pose')
              seek(0)
            }}
          />
        ) : (
          <span>{bind ? '绑定姿势' : '文件姿势'}</span>
        )}
      </div>
      <div className="source-space">
        <svg
          ref={svg}
          viewBox="0 0 400 388"
          className="fbx-skeleton"
          aria-label="导入文件的骨架与骨骼链"
          onPointerDown={down}
          onPointerMove={move}
          onPointerUp={up}
          onPointerCancel={() => {
            drag.current = null
          }}
          onPointerLeave={() => hover(0)}
          onContextMenu={(e) => e.preventDefault()}
        >
          {sorted.map((n) => {
            const a = byId.get(n.up)
            if (!a) return null
            const m = marks.get(n.id),
              active = links.has(n.id)
            const dx = n.x - a.x,
              dy = n.y - a.y,
              len = Math.hypot(dx, dy)
            if (len < 0.5) return null
            const w = Math.min(m?.required ? 4 : 2.1, len * 0.115)
            const x = a.x + dx * 0.22,
              y = a.y + dy * 0.22
            return (
              <g key={n.id}>
                <line
                  x1={a.x}
                  x2={n.x}
                  y1={a.y}
                  y2={n.y}
                  stroke="transparent"
                  strokeWidth="9"
                  data-joint={n.id}
                />
                <path
                  d={`M${a.x},${a.y} L${x + (w * dy) / len},${y - (w * dx) / len} ${n.x},${n.y} ${x - (w * dy) / len},${y + (w * dx) / len}Z`}
                  data-link={n.id}
                  data-parent={n.up}
                  data-joint={n.id}
                  fill={m ? color(m) : active ? '#d2ebff' : '#71849a'}
                  opacity={active ? 1 : m?.required ? 0.92 : m ? 0.75 : 0.65}
                  strokeWidth={active ? 1.5 : 0.8}
                  stroke={active ? '#dcf3ff' : m ? color(m) : '#7589a2'}
                />
              </g>
            )
          })}
          {sorted.map((n) => {
            const mark = marks.get(n.id)
            const highlight = selected === n.id || point === n.id
            return (
              <g key={n.id}>
                {highlight && (
                  <circle
                    cx={n.x}
                    cy={n.y}
                    r={9}
                    fill="none"
                    pointerEvents="none"
                    stroke={selected === n.id ? 'white' : '#99d5ff'}
                    strokeWidth={1.7}
                  />
                )}
                <circle
                  cx={n.x}
                  cy={n.y}
                  r={mark?.required ? 5 : highlight ? 4.5 : mark ? 3.4 : 2.3}
                  fill={color(mark)}
                  stroke="#101b25"
                  strokeWidth={mark ? 1.2 : 0.7}
                  data-joint={n.id}
                  data-node={n.id}
                  data-status={mark?.status || 'unused'}
                  aria-label={n.name}
                />
              </g>
            )
          })}
        </svg>
        <div className="fbx-camera">
          {Object.entries({ orbit: '斜视', front: '正面', side: '侧面', top: '俯视' }).map(([k, label]) => (
            <button key={k} className={k === camera.axis ? 'chosen' : ''} onClick={() => set(cameraFor(k))}>
              {label}
            </button>
          ))}
        </div>
        {subject.length<nodes.length&&<button className="fbx-frame-mode" title="独立武器和挂点仍保留在文件层级中" onClick={()=>{showAll(!wide);set(cameraFor(camera.axis||'orbit'))}}>{wide?'聚焦人物':'查看全景'}</button>}
        <div className="fbx-zoom">
          <Btn icon={Plus} title="放大" onClick={() => zoom(1.35)} />
          <Btn icon={Minus} title="缩小" onClick={() => zoom(1 / 1.35)} />
          <Btn icon={LocateFixed} disabled={!chosen} title="聚焦所选骨骼" onClick={focus} />
          <Btn icon={RotateCcw} title="复位视图" onClick={() => set(cameraFor('orbit'))} />
        </div>
        <small className="source-hint">
          {focused ? '#' + focused.id + '  ' + focused.name : '左拖旋转 · 右拖平移 · 滚轮缩放'}
        </small>
      </div>
      {moving ? (
        <div className="row source-scrub">
          <Btn
            icon={playing ? Pause : Play}
            title={playing ? '暂停源动作' : '播放源动作'}
            disabled={motion.frames.length < 2}
            onClick={() => play(!playing)}
          />
          <input
            aria-label="源动作帧"
            style={{ '--pct': (100 * index) / Math.max(1, motion.frames.length - 1) + '%' }}
            type="range"
            min={0}
            max={motion.frames.length - 1}
            value={index}
            onChange={(e) => {
              play(false)
              seek(+e.target.value)
            }}
          />
          <output>
            {fmt(motion.frames[index])} / {fmt(motion.frames.at(-1))} f
          </output>
        </div>
      ) : (
        <div className="source-rest">{bind ? '源文件的蒙皮绑定姿势' : '源文件的默认姿势'}</div>
      )}
    </div>
  )
}
