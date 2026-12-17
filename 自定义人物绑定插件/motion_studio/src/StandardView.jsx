import { useEffect, useRef, useState } from 'react'
import { Download, LoaderCircle, Pause, Play, RotateCcw, StepBack, StepForward } from 'lucide-react'
import { Btn, Select, Segments, Blank, fmt } from './Common'
import { exportFBX, rigFor, standardFor } from './api'
import { dialog, notice, refresh, warn, watchJob } from './studio'
import { sample } from './pose'
import { stage } from './render'
import './standard.css'

const rates = [24, 25, 30, 48, 50, 60]
function viewPose(rig, time, rest) {
  return rest ? rig.model.reference : sample(rig.clip, time, rig.model)
}

export default function StandardView({ s }) {
  const m = s.lib.motions.find((x) => x.id === s.modal.item.id) || s.modal.item
  const actors = s.lib.characters.filter((a) => !a.archived && a.ready && a.clips.includes(m.id))
  const [id, choose] = useState(s.project.actor)
  const actor = actors.find((a) => a.id === id)
  const [rig, load] = useState(null)
  const [peer, compare] = useState(null)
  const [error, fail] = useState('')
  const [time, seek] = useState(0)
  const [playing, play] = useState(true)
  const [rest, pose] = useState(false)
  const [fps, rate] = useState(rates.includes(m.fps) ? m.fps : 60)
  const [saving, save] = useState(false)
  const viewport = useRef(null),
    screen = useRef(null)
  const info = m.canonical
  const duration = info?.loopEnd ?? m.duration
  useEffect(() => {
    let active = true
    standardFor(m)
      .then((r) => active && load(r))
      .catch((e) => active && fail(e.message))
    return () => {
      active = false
    }
  }, [m.id, info?.sha256])
  useEffect(() => {
    compare(null)
    if (!actor) return
    let active = true
    rigFor(actor, [m.id])
      .then(({ model, clips }) => {
        if (active && clips[m.id]) compare({ model, clip: clips[m.id] })
      })
      .catch((e) => active && warn(e))
    return () => {
      active = false
    }
  }, [m.id, actor?.id, actor?.revision, s.stamp])
  useEffect(() => {
    if (!rig) return
    let display
    try {
      display = stage(viewport.current)
      screen.current = display
    } catch (e) {
      fail('无法创建三维视图 · ' + e.message)
    }
    return () => {
      display?.dispose()
      screen.current = null
    }
  }, [rig])
  useEffect(() => {
    const stage = screen.current
    if (!stage || !rig) return
    stage.display({
      hidden: {},
      grid: true,
      shadow: false,
      spacing: 124,
      opacity: 1,
      style: 'material',
      selected: -1,
      compare: !!peer,
      sideBySide: true,
      fixed: !!peer,
      follow: !peer,
    })
    stage.setModels(rig.model, peer?.model)
    stage.fit('orbit')
  }, [rig, peer])
  useEffect(() => {
    if (!rig || !screen.current) return
    screen.current.update({
      pose: viewPose(rig, time, rest),
      source: peer && viewPose(peer, time, rest),
    })
  }, [rig, peer, time, rest])
  useEffect(() => {
    if (!rig || rest || !playing || !duration) return
    let last, timer
    function advance(now) {
      const dt = Math.min((now - (last ?? now)) / 1000, 0.15)
      last = now
      seek((t) => (t + dt) % duration)
      timer = requestAnimationFrame(advance)
    }
    timer = requestAnimationFrame(advance)
    return () => cancelAnimationFrame(timer)
  }, [playing, rest, rig, duration])
  const at = (t) => {
    pose(false)
    play(false)
    seek(Math.min(m.duration, Math.max(0, t)))
  }
  const toggle = () => {
    play(rest || !playing)
    pose(false)
  }
  async function exportStandard() {
    save(true)
    play(false)
    try {
      const result = await exportFBX({
        name: rest ? '标准骨架_A1_A_Pose' : m.name + '_标准骨架_A1',
        actor: 'standard',
        rigs: { target: rig },
        fps,
        from: 0,
        to: rest ? 0 : m.duration,
        play: (t) => ({ pose: viewPose(rig, t, rest) }),
      })
      watchJob(result.id)
      dialog('tasks')
      notice('标准骨架 FBX 生成后将自动下载')
      await refresh()
    } catch (e) {
      warn(e)
    } finally {
      save(false)
    }
  }
  if (error) return <Blank icon={RotateCcw} title={error} />
  if (!rig) return <Blank icon={LoaderCircle} title="正在读取标准动作…" />
  return (
    <>
      <div className="row standard-title">
        <strong title={m.name}>{m.name}</strong>
        <span className="grow" />
        <Select aria-label="对照角色" value={actor?.id || ''} onChange={(e) => choose(e.target.value)}>
          <option value="">仅标准骨架</option>
          {actors.map((a) => (
            <option key={a.id} value={a.id}>
              对照 · {a.name}
            </option>
          ))}
        </Select>
        <Segments
          items={{ motion: '动作', rest: 'A Pose' }}
          value={rest ? 'rest' : 'motion'}
          onChange={(v) => pose(v === 'rest')}
        />
      </div>
      <div className="standard-window">
        <div ref={viewport} className="standard-canvas" aria-label="标准骨架三维视图" />
        <div className="standard-legend">
          <span>左侧</span>
          <span>右侧</span>
        </div>
        <div className="row standard-camera">
          {Object.entries({ front: '正面', side: '侧面', orbit: '复位' }).map(([k, v]) => (
            <Btn key={k} onClick={() => screen.current?.fit(k)}>
              {v}
            </Btn>
          ))}
        </div>
        <small className="standard-caption">
          {peer ? '原地对照 · ' + actor?.name + ' 与标准骨架' : '跟随根位移'}
        </small>
      </div>
      <div className="row standard-player">
        <Btn title="上一帧" icon={StepBack} onClick={() => at((Math.ceil(time * m.fps - 1e-6) - 1) / m.fps)} />
        <Btn
          className="mainplay"
          title={playing && !rest ? '暂停标准动作' : '播放标准动作'}
          icon={playing && !rest ? Pause : Play}
          onClick={toggle}
        />
        <Btn
          title="下一帧"
          icon={StepForward}
          onClick={() => at((Math.floor(time * m.fps + 1e-6) + 1) / m.fps)}
        />
        <input
          aria-label="标准动作进度"
          className="grow"
          type="range"
          min="0"
          max={m.duration}
          step="any"
          value={time}
          style={{ '--pct': (100 * time) / m.duration + '%' }}
          onChange={(e) => at(+e.target.value)}
        />
        <output>
          {rest ? 'A Pose' : fmt(time * m.fps + m.start) + ' / ' + fmt(m.start + m.frames) + ' f'}
        </output>
      </div>
      <div className="standard-metrics">
        <span>
          系统 {rig.model.version} · {rig.model.bones.length} 根骨骼
        </span>
        <span>源动作 {m.fps} fps</span>
        <span>{m.fbx.digits} / 10 条指链</span>
        {info && (
          <span>
            脚踝定点 {info.plants} 段 · 前掌支撑 {info.rolls} 段 · 手部定点 {info.holds} 段
          </span>
        )}
      </div>
      {info?.loopEnd != null && (
        <p className="standard-note">
          循环到源文件第 {fmt(m.start + info.loopEnd * m.fps)} 帧。完整导出保留第 {fmt(m.start + m.frames)}{' '}
          帧的重复尾键。
        </p>
      )}
      <div className="modal-actions">
        <Btn className="box" onClick={() => dialog('motion', { item: m })}>
          动作详情
        </Btn>
        <span className="grow" />
        {s.lib.engine ? (
          <>
            <Select aria-label="标准骨架导出帧率" value={fps} onChange={(e) => rate(+e.target.value)}>
              {rates.map((n) => (
                <option key={n} value={n}>
                  {n} fps
                </option>
              ))}
            </Select>
            <Btn className="primary" icon={Download} disabled={saving} onClick={exportStandard}>
              {rest ? '导出 A Pose FBX' : '导出标准骨架 FBX'}
            </Btn>
          </>
        ) : (
          <span>导出 FBX 需要本机 Maya</span>
        )}
      </div>
    </>
  )
}
