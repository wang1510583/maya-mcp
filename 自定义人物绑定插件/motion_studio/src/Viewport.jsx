import { useRef, useEffect, useLayoutEffect, useState, useMemo } from 'react'
import { Vector3 } from 'three'
import {
  Scan,
  PanelRightOpen,
  PanelLeftOpen,
  Grid2X2,
  Bone,
  SunMedium,
  Focus,
  UserRound,
  Orbit,
  Crosshair,
  Camera,
  AlertCircle,
  RefreshCw,
  LoaderCircle,
  Plus,
  ArrowRight,
  Expand,
  Shrink,
} from 'lucide-react'
import { Btn, Blank, Select } from './Common'
import {
  useStudio,
  useClock,
  clock,
  view,
  actorOf,
  sourceOf,
  showsOriginal,
  motionOf,
  state,
  clipLength,
  dialog,
  set,
  mutate,
  warn,
  pending,
} from './studio'
import { rigFor } from './api'
import { stage } from './render'
import { player } from './sequence'
import { comparisonSpan, longTravel } from './pose'

const viewKey = (s) => s.mode === 'edit' ? 'edit' : s.project.selected

export function useEngine(s) {
  const [data, loaded] = useState({ rigs: null, error: '', key: '' })
  const a = actorOf(s),
    b = sourceOf(s),
    p = s.project
  const ids = [
    ...new Set(
      s.mode === 'edit' ? p.tracks.flatMap((t) => t.clips.map((c) => c.motion)) : [p.selected].filter(Boolean)
    ),
  ]
  const cfg = p.tuning[a?.id]
  const needSource =
    s.mode === 'retarget' || cfg?.mode === 'ik' || Object.values(cfg?.rules || {}).some((r) => r !== 'skeleton')
  const src = needSource ? b : null
  const key = JSON.stringify([
    s.stamp,
    ids,
    ...[a, src].map((x) => [x?.id, x?.ready, x?.revision, ids.map((id) => x?.clips.includes(id))]),
  ])
  useEffect(() => {
    let live = true
    Promise.all([rigFor(a, ids), rigFor(src, ids)])
      .then(([target, source]) => {
        if (live) loaded({ rigs: { target, source }, error: '', key })
      })
      .catch((e) => {
        if (live) loaded({ rigs: null, error: e.message, key })
      })
    return () => {
      live = false
    }
  }, [key])
  const rigs = data.rigs
  const original = showsOriginal(s)
  const play = useMemo(
    () => (data.key === key && rigs ? player(rigs, p, s.mode, p.selected, s.rest, original) : null),
    [rigs, key, p, s.mode, s.rest, original]
  )
  return { rigs, play, error: data.key === key ? data.error : '', loading: data.key !== key }
}
export function focus(view = 'all') {
  window.dispatchEvent(new CustomEvent('studio-frame', { detail: view }))
}
const axes = [new Vector3(1, 0, 0), new Vector3(0, 1, 0), new Vector3(0, 0, 1)]
const axisNames = ['X', 'Y', 'Z']
const colors = ['#fe8885', '#92e0b3', '#82bcff']
function compass(svg, quat) {
  const inv = quat.clone().invert()
  axes.forEach((axis, i) => {
    const v = axis.clone().applyQuaternion(inv)
    const [line, circle, text] = svg.children[i].children
    line.setAttribute('x2', 36 + v.x * 24)
    line.setAttribute('y2', 36 - v.y * 24)
    for (const el of [circle, text]) {
      el.setAttribute(el === circle ? 'cx' : 'x', 36 + v.x * 24)
      el.setAttribute(el === circle ? 'cy' : 'y', 36 - v.y * 24)
    }
  })
}
export function Viewport({ engine }) {
  const s = useStudio(),
    a = actorOf(s),
    b = sourceOf(s),
    m = motionOf(s),
    v = s.view
  const ref = useRef(),
    axis = useRef(),
    viewer = useRef(),
    evaluate = useRef()
  const [fail, fault] = useState('')
  const { rigs, play, loading, error } = engine
  const original = showsOriginal(s)
  const lastBase = useRef(false)
  const compare = !!(v.compare && s.mode === 'retarget' && rigs?.source)
  const key = viewKey(s)
  const auto = useMemo(() => longTravel(rigs?.target?.model, rigs?.target?.clips[key]), [rigs, key])
  const follow = !v.fixed && !s.rest && (v.tracking?.key === key ? v.tracking.on : auto)
  const rootScale = s.project.tuning[s.project.actor]?.root
  const span = useMemo(
    () => compare && follow
      ? comparisonSpan(rigs?.target, rigs?.source, key, v.spacing, rootScale)
      : v.spacing,
    [compare, follow, rigs, key, v.spacing, rootScale]
  )
  const options = useMemo(
    () => ({
      ...v,
      compare,
      fixed: !original && v.fixed,
      span,
      follow,
      key,
      opacity: compare ? v.opacity : 1,
      hidden: s.project.hidden,
      selected: s.mode === 'retarget' ? s.bone : -1,
    }),
    [v, compare, span, follow, key, s.project.hidden, s.mode, s.bone, original]
  )
  useLayoutEffect(() => {
    let scene
    try {
      scene = stage(
        ref.current,
        (q) => axis.current && compass(axis.current, q),
        (bone) => set({ bone })
      )
    } catch {
      fault('无法初始化 WebGL 2，请在浏览器中开启硬件加速')
      return
    }
    viewer.current = scene
    const onFocus = (e) => {
      if (e.detail === 'all') {
        view({ tracking: { key: viewKey(state()), on: false } })
        scene.frameAll(evaluate.current, clipLength(state()))
      } else scene.fit(e.detail, e.detail === 'current')
    }
    const lost = (e) => {
      e.preventDefault()
      fault('图形设备已断开，请刷新网页。')
    }
    const canvas = ref.current.querySelector('canvas')
    canvas.addEventListener('webglcontextlost', lost)
    window.addEventListener('studio-frame', onFocus)
    return () => {
      window.removeEventListener('studio-frame', onFocus)
      canvas.removeEventListener('webglcontextlost', lost)
      scene.dispose()
    }
  }, [])
  useLayoutEffect(() => {
    const scene = viewer.current
    if (!scene) return
    evaluate.current = play
    // Keep the current camera until models and display settings belong
    // to the same selection. The engine retains old rigs while loading.
    if (loading) return
    const switching = scene.setModels(rigs?.target?.model, rigs?.source?.model)
    scene.display(options)
    if (!play) return
    const draw = () => scene.update(play(clock().time))
    draw()
    if (lastBase.current !== original) {
      // The unmodified FBX bind can be far from the animated root.
      if (!switching && !follow) scene.fit('current', true)
      lastBase.current = original
    }
    return useClock.subscribe(draw)
  }, [rigs, play, options, original, follow, loading])
  const openSide = (left) =>
    view(window.innerWidth <= 965 ? { left, right: !left } : left ? { left: true } : { right: true })
  const activeJobs = s.lib.jobs.filter(pending)
  const missing = rigs?.target?.missing?.length ? a : rigs?.source?.missing?.length ? b : null
  const waiting = (a && !a.ready) || missing
  const which = missing || a
  const working = activeJobs.some((j) => j.actor === which?.id && j.kind === 'preview')
  function maximize() {
    if (v.left || v.right) view({ left: false, right: false })
    else view(window.innerWidth <= 965 ? { left: false, right: true } : { left: true, right: true })
  }
  return (
    <main className="viewer">
      <div ref={ref} className="stage" />
      <div className="view-top">
        {!v.left && (
          <Btn className="glass" icon={PanelLeftOpen} title="展开左面板" onClick={() => openSide(true)} />
        )}
        <div className="row viewname">
          {compare && (
            <>
              <i className="dot src" />
              <strong>{b?.name}</strong>
              <ArrowRight size={13} />
            </>
          )}
          <i className="dot" />
          <strong>{a?.name || '未选择角色'}</strong>
          <span className="slash">/</span>
          <span>{original ? '原始姿态' : s.rest ? '初始姿态' : s.mode === 'edit' ? s.file.name : m?.name || '参考姿势'}</span>
        </div>
        <span className="grow" />
        <div className="glass view-choice row">
          <Select aria-label="切换视角" className="inline" value="" onChange={(e) => focus(e.target.value)}>
            <option value="" disabled>
              视角
            </option>
            <option value="orbit">透视</option>
            <option value="front">正面</option>
            <option value="side">右侧</option>
            <option value="back">背面</option>
            <option value="top">俯视</option>
          </Select>
          <span className="divider" />
          <Select
            aria-label="显示模式"
            className="inline"
            value={v.style}
            onChange={(e) => view({ style: e.target.value })}
          >
            <option value="material">材质</option>
            <option value="flat">平面</option>
            <option value="wire">线框</option>
            <option value="rig">骨架</option>
          </Select>
        </div>
        <Btn
          icon={v.left || v.right ? Expand : Shrink}
          title="切换大视图"
          className="glass"
          onClick={maximize}
        />
        {!v.right && (
          <Btn className="glass" icon={PanelRightOpen} title="展开右面板" onClick={() => openSide(false)} />
        )}
      </div>
      <div className="view-tools glass">
        <Btn title="聚焦整段  F" icon={Scan} onClick={() => focus()} />
        <Btn title="聚焦当前姿势" icon={Focus} onClick={() => focus('current')} />
        <Btn title="恢复初始视角" icon={Orbit} onClick={() => focus('orbit')} />
        <Btn
          title="镜头跟随角色，保留根位移"
          icon={Camera}
          active={follow}
          aria-pressed={follow}
          disabled={s.rest}
          onClick={() => view({ fixed: false, tracking: { key, on: !follow } })}
        />
        <span />
        <Btn title="显示地面网格" icon={Grid2X2} active={v.grid} onClick={() => view({ grid: !v.grid })} />
        <Btn title="显示骨骼  B" icon={Bone} active={v.bones} onClick={() => view({ bones: !v.bones })} />
        <Btn title="地面阴影" icon={SunMedium} active={v.shadow} onClick={() => view({ shadow: !v.shadow })} />
        <span />
        <Btn
          title="固定模型水平位置，仅影响显示"
          icon={Crosshair}
          active={options.fixed}
          disabled={original}
          onClick={() => view({ fixed: !v.fixed })}
        />
      </div>
      <svg className="axes" ref={axis} viewBox="0 0 72 72">
        {axisNames.map((k, i) => (
          <g key={k}>
            <line x1="36" y1="36" stroke={colors[i]} strokeWidth="1.5" />
            <circle r="7.3" fill={colors[i]} />
            <text fill="#1e2838" textAnchor="middle" dominantBaseline="central">
              {k}
            </text>
          </g>
        ))}
      </svg>
      {(fail || error || !a || !a.ready) && !loading ? (
        <div className="view-msg">
          <Blank
            icon={fail || error ? AlertCircle : working ? RefreshCw : UserRound}
            title={
              fail ||
              error ||
              (!a ? m?.fbx ? '已生成标准骨架动画' : '添加你的自定义绑定角色' : working ? '后台正在生成角色…' : '尚未生成角色预览')
            }
          >
            {!fail && m?.fbx && (
              <Btn className="box" icon={Bone} onClick={() => dialog('standard', { item: m })}>
                查看标准骨架
              </Btn>
            )}
            {!fail && !a && (
              <Btn className="primary" icon={Plus} onClick={() => dialog('register')}>
                添加角色
              </Btn>
            )}
          </Blank>
        </div>
      ) : null}
      {s.mode === 'edit' && !s.project.tracks.some((t) => t.clips.length) && !loading && a?.ready && (
        <div className="edit-tip glass">将右侧动作拖到轨道，或双击动作加入剪辑</div>
      )}
      {loading && (
        <div className="loading glass row">
          <LoaderCircle className="spin" size={16} />
          读取缓存…
        </div>
      )}
      {!!waiting && !loading && !fail && !original && (
        <button
          className="loading glass row"
          onClick={() =>
            working
              ? dialog('tasks')
              : mutate(
                  'cache',
                  { id: which.id, motion: s.mode === 'edit' ? undefined : m?.id },
                  '已提交缓存任务'
                ).catch(warn)
          }
        >
          <RefreshCw className={working ? 'spin' : ''} size={15} />
          {which?.name}
          {working ? ' · 正在生成预览' : ' · 点击生成缺失预览'}
        </button>
      )}
      <div className="view-bottom">
        <span>{original ? 'BIND POSE' : s.rest ? 'A POSE' : s.mode === 'edit' ? 'SEQUENCE' : 'PREVIEW'}</span>
        <i />
        {original ? '原始朝向' : v.fixed ? '原地显示' : follow ? '镜头跟随' : '根位移'}
        <i />
        {original ? 'FBX 绑定姿态' : s.project.tuning[a?.id]?.mode === 'ik' ? 'IK 链修正' : m?.fbx ? 'FBX 自动适配' : '原绑定求解'}
      </div>
    </main>
  )
}
