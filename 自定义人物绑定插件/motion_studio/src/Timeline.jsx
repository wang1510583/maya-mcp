import { useLayoutEffect, useRef, useState, useEffect } from 'react'
import {
  Play,
  Pause,
  Repeat2,
  SkipBack,
  SkipForward,
  StepBack,
  StepForward,
  Scissors,
  Copy,
  ClipboardPaste,
  Plus,
  Layers,
  Trash2,
  ZoomIn,
  ZoomOut,
  Magnet,
  MoveHorizontal,
  Eye,
  EyeOff,
  Settings2,
  Film,
  RotateCcw,
} from 'lucide-react'
import { Btn, Select, fmt, CheckBox } from './Common'
import { clamp } from './pose'
import { masks, length, end, snap, intervals } from './sequence'
import {
  state,
  set,
  useStudio,
  useClock,
  tick,
  seek,
  step,
  clock,
  frameRate,
  clipLength,
  togglePlay,
  change,
  addTrack,
  updateTrack,
  addClip,
  patchClip,
  selectClip,
  cut,
  copyClip,
  pasteClip,
  removeClip,
  currentClip,
  menu,
  dialog,
  motionOf,
} from './studio'

const useWidth = (ref) => {
  const [width, update] = useState(700)
  useLayoutEffect(() => {
    const observe = new ResizeObserver((entries) => update(entries[0].contentRect.width))
    observe.observe(ref.current)
    return () => observe.disconnect()
  }, [])
  return width
}
const rateOptions = [0.1, 0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 3]
const fpsOptions = [24, 25, 30, 48, 50, 60]
function Counter({ fps, len }) {
  const time = useClock((c) => c.time)
  const [text, edit] = useState(null)
  const playing = useClock((c) => c.playing)
  const value = playing ? Math.round(time * fps) : +fmt(time * fps)
  function commit() {
    if (text !== null && Number.isFinite(+text)) seek(clamp(+text / fps, 0, len))
    edit(null)
  }
  return (
    <div className="counter">
      <input
        type="number"
        aria-label="当前帧"
        min={0}
        max={len * fps}
        step="any"
        value={text ?? value}
        onChange={(e) => edit(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') e.target.blur()
        }}
      />
      <span>/</span>
      <span>{fmt(len * fps)} f</span>
      <i className="divider" />
      <span className="mono">{time.toFixed(2)} s</span>
    </div>
  )
}
function Transport({ s, fps, len }) {
  const speed = useClock((c) => c.speed),
    playing = useClock((c) => c.playing),
    loop = useClock((c) => c.loop)
  const m = motionOf(s),
    edit = s.mode === 'edit'
  return (
    <div className="transport">
      <Counter fps={fps} len={len} />
      <div className="transport-center">
        <Btn title="第一帧  Home" icon={SkipBack} onClick={() => seek(0)} />
        <Btn title="上一帧  ←" icon={StepBack} onClick={() => step(-1)} />
        <Btn
          className="play mainplay"
          title={playing ? '暂停  Space' : '播放  Space'}
          icon={playing ? Pause : Play}
          size={17}
          onClick={togglePlay}
        />
        <Btn title="下一帧  →" icon={StepForward} onClick={() => step(1)} />
        <Btn title="最后一帧  End" icon={SkipForward} onClick={() => seek(len)} />
      </div>
      <div className="transport-end row">
        {!edit && m && (
          <span className="transport-keys">
            {m.curves} 条曲线　{m.keys} 个关键帧
          </span>
        )}
        {edit ? (
          <Select aria-label="剪辑帧率" value={fps} onChange={(e) => change({ fps: +e.target.value })}>
            {fpsOptions.map((f) => (
              <option key={f} value={f}>
                {f} fps
              </option>
            ))}
          </Select>
        ) : (
          <span className="rate">{fps} fps</span>
        )}
        <i className="divider" />
        <Select
          aria-label="播放速度"
          className="inline"
          value={speed}
          onChange={(e) => tick({ speed: +e.target.value })}
        >
          {rateOptions.map((v) => (
            <option key={v} value={v}>
              {v}×
            </option>
          ))}
        </Select>
        <Btn title="循环播放" active={loop} icon={Repeat2} size={18} onClick={() => tick({ loop: !loop })} />
      </div>
    </div>
  )
}
function rulerSteps(width, frames) {
  const target = frames / Math.max(1, Math.floor(width / 60))
  const scale = 10 ** Math.floor(Math.log10(Math.max(1, target)))
  return [1, 2, 5, 10].map((k) => scale * k).find((n) => n >= target) || 10 * scale
}
function Ruler({ width, frames }) {
  const step = rulerSteps(width, frames),
    ticks = []
  for (let f = 0; f <= frames + 0.001; f += step) {
    if (f && f < frames && ((frames - f) * width) / frames < 34) continue
    ticks.push(
      <span key={f} style={{ left: (f / frames) * 100 + '%' }}>
        {f}
      </span>
    )
  }
  if (frames % step > 0.001)
    ticks.push(
      <span key="last" style={{ left: '100%' }}>
        {fmt(frames)}
      </span>
    )
  return (
    <div
      className="ruler"
      style={{
        '--tick': Math.max(3, ((step / frames) * width) / (step % 5 === 0 ? 5 : step >= 2 ? 2 : 1)) + 'px',
      }}
    >
      {ticks}
    </div>
  )
}
function Playhead({ len, fps, edit = false }) {
  const t = useClock((c) => c.time)
  const pct = clamp(t / len, 0, 1) * 100
  return (
    <div className={'playhead ' + (edit ? 'edit' : '')} style={{ left: pct + '%' }}>
      <i />
    </div>
  )
}
function scrub(start, ref, len, fps) {
  if (start.button !== 0) return
  const at = (e) => {
    const r = ref.current.getBoundingClientRect()
    const t = clamp(((e.clientX - r.left) / r.width) * len, 0, len)
    seek(Math.min(len, e.altKey || !state().snap ? t : snap(t, fps)))
  }
  at(start)
  const stop = () => {
    window.removeEventListener('pointermove', at)
    window.removeEventListener('pointerup', stop)
    window.removeEventListener('pointercancel', stop)
  }
  window.addEventListener('pointermove', at)
  window.addEventListener('pointerup', stop)
  window.addEventListener('pointercancel', stop)
}
function Scrubber({ m, fps, length }) {
  const ref = useRef(),
    width = useWidth(ref),
    len = length || 1 / fps
  const t = useClock((c) => c.time)
  const events = new Map()
  for (const e of m?.events || []) {
    const key = e.time
    if (!events.has(key)) events.set(key, [])
    events.get(key).push(e.key + ' → ' + e.value)
  }
  return (
    <div className="strip">
      <div className="scrub" ref={ref} onPointerDown={(e) => scrub(e, ref, len, fps)}>
        <Ruler width={width} frames={len * fps} />
        <div className="keyband">
          <div className="played" style={{ width: (t / len) * 100 + '%' }} />
          {m?.times.map((x, i) => (
            <i
              className="key"
              key={i}
              style={{ left: (x / len) * 100 + '%' }}
              title={'原关键帧 ' + fmt(x * fps + m.start)}
            />
          ))}
          {[...events].map(([x, names]) => (
            <button
              className="event"
              key={x}
              style={{ left: (x / len) * 100 + '%' }}
              title={fmt(x * fps) + ' f · ' + names.join('、')}
              aria-label={'模式切换 ' + fmt(x * fps) + ' 帧'}
              onPointerDown={(e) => {
                e.stopPropagation()
                seek(x)
              }}
            />
          ))}
        </div>
        <Playhead len={len} fps={fps} />
      </div>
    </div>
  )
}
function Tools({ s, model }) {
  const c = currentClip(s),
    p = s.project
  const steps = [0.5, 0.75, 1, 1.5, 2, 3, 4, 6, 8, 12]
  function zoom(n) {
    set({ zoom: steps[clamp(steps.indexOf(s.zoom) + n, 0, steps.length - 1)] })
  }
  const body = model?.chains.body || []
  return (
    <div className="edit-tools row">
      <Btn className="small" icon={Layers} onClick={addTrack}>
        加轨
      </Btn>
      <Btn
        className="small accent"
        icon={Plus}
        title="添加当前动作到所选轨道末尾"
        onClick={() => addClip(motionOf(s))}
      >
        添加动作
      </Btn>
      <i className="divider" />
      <Btn title="在播放头切开  C" icon={Scissors} onClick={cut} />
      <Btn
        title="缩放模式，拖动边缘变速  R"
        icon={MoveHorizontal}
        active={s.scale}
        onClick={() => set({ scale: !s.scale })}
      />
      <Btn
        title="吸附到帧，按住 Alt 临时关闭"
        icon={Magnet}
        active={s.snap}
        onClick={() => set({ snap: !s.snap })}
      />
      <i className="divider" />
      <Btn title="复制片段  Ctrl+C" icon={Copy} disabled={!c} onClick={copyClip} />
      <Btn
        title="在播放头粘贴  Ctrl+V"
        icon={ClipboardPaste}
        disabled={!s.clipboard}
        onClick={() => pasteClip()}
      />
      <Btn title="删除所选片段  Delete" icon={Trash2} disabled={!c} onClick={removeClip} />
      <Btn title="片段属性" icon={Settings2} disabled={!c} onClick={() => dialog('clip', { item: c })} />
      <Btn title="清空轨道" icon={RotateCcw} onClick={() => dialog('clear')} />
      <i className="divider" />
      <CheckBox label="延续根位移" value={p.carry} onChange={(carry) => change({ carry })} />
      <CheckBox label="过渡脚部 IK" value={!!p.footIK} onChange={(footIK) => change({ footIK })} />
      {!!body.length && (
        <div className="row waist">
          <span>腰部分界</span>
          <Select
            aria-label="腰部分界"
            className="inline"
            value={Math.min(p.waist, body.length - 1)}
            onChange={(e) => change({ waist: +e.target.value })}
          >
            {body.map((i, k) => (
              <option key={i} value={k}>
                {model.bones[i].name}
              </option>
            ))}
          </Select>
        </div>
      )}
      <span className="grow" />
      <Btn title="缩小时间轴" icon={ZoomOut} onClick={() => zoom(-1)} />
      <button className="zoom" title="时间轴适配窗口" onClick={() => set({ zoom: 1 })}>
        {s.zoom * 100}%
      </button>
      <Btn title="放大时间轴" icon={ZoomIn} onClick={() => zoom(1)} />
    </div>
  )
}
function LaneLabel({ row, index, s }) {
  const label = '轨道 ' + (index + 1)
  return (
    <div
      className={'lane-label ' + (s.trackId === row.id ? 'selected' : '')}
      onClick={() => selectClip(null, row)}
    >
      <div className="row">
        <b>{String(index + 1).padStart(2, '0')}</b>
        <Select
          className="inline"
          aria-label={label + ' 遮罩'}
          value={row.mask}
          onChange={(e) => updateTrack(row.id, { mask: e.target.value })}
        >
          {Object.entries(masks).map(([key, name]) => (
            <option key={key} value={key}>
              {name}
            </option>
          ))}
        </Select>
        <span className="grow" />
        <Btn
          title={row.mute ? '启用轨道' : '禁用轨道'}
          size={14}
          icon={row.mute ? EyeOff : Eye}
          onClick={(e) => {
            e.stopPropagation()
            updateTrack(row.id, { mute: !row.mute })
          }}
        />
        <Btn
          title="移除轨道"
          disabled={s.project.tracks.length === 1}
          size={13}
          icon={Trash2}
          onClick={(e) => {
            e.stopPropagation()
            dialog('track', { item: row })
          }}
        />
      </div>
      <div className="row">
        <input
          type="range"
          min={0}
          max={1}
          step={0.01}
          aria-label={label + ' 权重'}
          value={row.weight}
          onChange={(e) => updateTrack(row.id, { weight: +e.target.value }, 'track' + row.id)}
        />
        <small>{Math.round(row.weight * 100)}%</small>
      </div>
    </div>
  )
}
function dragClip(e, c, row, kind, span, scale, motion) {
  if (e.button !== 0) return
  e.stopPropagation()
  e.preventDefault()
  selectClip(c, row)
  tick({ playing: false })
  const node = e.currentTarget.closest('.timeline-clip'),
    r = node.parentElement.getBoundingClientRect()
  const { fps } = state().project,
    x = e.clientX
  const handleJoin = uidForGesture()
  const min = Math.min(1 / fps, length(c))
  let moved = false
  function move(ev) {
    if (!moved && Math.abs(ev.clientX - x) < 2 && Math.abs(ev.clientY - e.clientY) < 3) return
    moved = true
    const delta = ((ev.clientX - x) * span) / r.width
    const projectTime = (t) => (state().snap && !ev.altKey ? snap(t, fps) : Math.max(0, t))
    if (kind === 'move') {
      const dest = document.elementFromPoint(ev.clientX, ev.clientY)?.closest('[data-lane]')?.dataset.lane
      patchClip(c.id, { start: projectTime(c.start + delta) }, dest || state().trackId, handleJoin)
    } else if (length(c) > 0) {
      const left = kind === 'left'
      const maxLen = scale
        ? (c.out - c.in) / 0.01
        : left
          ? c.out / c.rate
          : ((motion.duration || 1) - c.in) / c.rate
      const want = left ? end(c) - projectTime(c.start + delta) : projectTime(end(c) + delta) - c.start
      const next = clamp(want, scale ? Math.max(min, (c.out - c.in) / 100) : min, maxLen)
      const changes = left ? { start: Math.max(0, end(c) - next) } : {}
      if (scale) changes.rate = (c.out - c.in) / next
      else if (left) changes.in = clamp(c.out - next * c.rate, 0, c.out)
      else changes.out = clamp(c.in + next * c.rate, c.in, motion.duration || 1)
      patchClip(c.id, changes, row.id, handleJoin)
    }
  }
  function finish(ev) {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', finish)
    window.removeEventListener('pointercancel', finish)
    set({ spanLock: null })
    if (!moved && kind === 'move') seek(clamp(((ev.clientX - r.left) * span) / r.width, c.start, end(c)))
    else if (clock().time > clipLength(state())) seek(clipLength(state()))
  }
  set({ spanLock: span * Math.min(1, state().zoom) })
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', finish)
  window.addEventListener('pointercancel', finish)
}
function uidForGesture() {
  return 'drag' + performance.now()
}

function Lane({ row, index, span, s }) {
  const ref = useRef(null),
    [target, hover] = useState(null)
  const fps = s.project.fps
  const at = (e) => {
    const r = ref.current.getBoundingClientRect()
    return Math.max(0, ((e.clientX - r.left) / r.width) * span)
  }
  const over = (e) => {
    if (!e.dataTransfer.types.includes('application/x-motion')) return
    e.preventDefault()
    e.dataTransfer.dropEffect = 'copy'
    hover(at(e))
  }
  const drop = (e) => {
    const m = s.lib.motions.find((m) => m.id === e.dataTransfer.getData('application/x-motion'))
    hover(null)
    if (m) {
      e.preventDefault()
      addClip(m, at(e), row.id)
    }
  }
  const regions = intervals(row.clips)
  const sorted = row.clips.slice().sort((a, b) => a.start - b.start)
  return (
    <div
      data-lane={row.id}
      className={'lane ' + (row.mute ? 'muted-lane ' : '') + (target != null ? 'over' : '')}
      ref={ref}
      style={{ '--step': (100 / (span * fps)) * 10 + '%' }}
      onDragOver={over}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget)) hover(null)
      }}
      onDrop={drop}
      onPointerDown={(e) => {
        selectClip(null, row)
        scrub(e, ref, span, fps)
      }}
    >
      {target != null && <b className="insertion" style={{ left: (target / span) * 100 + '%' }} />}
      {!row.clips.length && target === null && <span className="lane-help">拖入动作</span>}
      {sorted.map((c, k) => {
        const m = s.lib.motions.find((x) => x.id === c.motion)
        const active = s.focus === c.id
        const mouse = (kind) => (e) => dragClip(e, c, row, kind, span, s.scale, m)
        const color = (s.lib.motions.indexOf(m) + index + 1) % 5
        return (
          <div
            key={c.id}
            data-clip={m.name}
            title={
              m.name + ' · ' + fmt(c.start * fps) + ' – ' + fmt(end(c) * fps) + ' f · ' + fmt(c.rate) + '×'
            }
            style={{
              left: (c.start / span) * 100 + '%',
              width: Math.max(0.05, (length(c) / span) * 100) + '%',
              zIndex: active ? 110 : Math.min(k + 1, 100),
            }}
            className={'timeline-clip tint' + color + (active ? ' current' : '') + (s.scale ? ' scaling' : '')}
            onPointerDown={mouse('move')}
            onDoubleClick={() => dialog('clip', { item: c })}
            onContextMenu={(e) => {
              selectClip(c, row)
              menu(e, 'clip', c)
            }}
          >
            <div className="row">
              <Film size={13} />
              <b>{m.name}</b>
              <span>{fmt(length(c) * fps)} f</span>
              {c.rate !== 1 && <span>{fmt(c.rate)}×</span>}
            </div>
            {c.fadeIn > 0 && (
              <i className="fadeL" style={{ width: Math.min(100, (c.fadeIn / length(c)) * 100) + '%' }} />
            )}
            {c.fadeOut > 0 && (
              <i className="fadeR" style={{ width: Math.min(100, (c.fadeOut / length(c)) * 100) + '%' }} />
            )}
            {m.events
              .filter((evt) => evt.time >= c.in && evt.time <= c.out)
              .map((evt, i) => (
                <b
                  className="clip-event"
                  key={i}
                  style={{ left: ((evt.time - c.in) / (c.out - c.in)) * 100 + '%' }}
                />
              ))}
            <span
              className="handle start"
              title={s.scale ? '变速' : '裁切开头'}
              onPointerDown={mouse('left')}
            />
            <span className="handle end" title={s.scale ? '变速' : '裁切结尾'} onPointerDown={mouse('right')} />
          </div>
        )
      })}
      {regions.slice(1).map((c, i) => {
        const prev = regions[i],
          overlap = Math.min(length(c), Math.max(0, end(prev) - c.start))
        return (
          overlap > 1e-7 && (
            <span
              key={c.id}
              className="crossfade"
              style={{ left: (c.start / span) * 100 + '%', width: (overlap / span) * 100 + '%' }}
            />
          )
        )
      })}
    </div>
  )
}
function Editor({ s, len, fps, model }) {
  const scroll = useRef(null),
    ruler = useRef(null),
    labels = useRef(null)
  const width = useWidth(scroll)
  const rows = s.project.tracks
  const span = s.spanLock || Math.max(2, (Math.ceil((len * 1.15 * fps) / 10) * 10) / fps)
  const px = Math.max(1, width * Math.max(1, s.zoom))
  const extent = s.zoom < 1 ? span / s.zoom : span
  const oldHeight = useRef(rows.length)
  useEffect(() => {
    if (rows.length > oldHeight.current) scroll.current.scrollTop = scroll.current.scrollHeight
    oldHeight.current = rows.length
  }, [rows.length])
  useEffect(() => {
    const el = scroll.current
    if (!el) return
    const follow = (time) => {
      const x = (time * px) / extent
      if (x > el.scrollLeft + el.clientWidth || x < el.scrollLeft) el.scrollLeft = Math.max(0, x - 40)
    }
    follow(clock().time)
    return useClock.subscribe((c) => {
      if (c.playing) follow(c.time)
    })
  }, [extent, px])
  return (
    <div className="editor">
      <Tools s={s} model={model} />
      <div className="timeline-body">
        <div className="lane-legend">
          <div className="lane-caption">
            <span>轨道 / 权重</span>
            <span>{rows.length}</span>
          </div>
          <div ref={labels}>
            {rows.map((row, i) => (
              <LaneLabel key={row.id} row={row} index={i} s={s} />
            ))}
          </div>
        </div>
        <div
          className="timeline-scroll"
          ref={scroll}
          onScroll={(e) => {
            labels.current.style.transform = 'translateY(' + -e.currentTarget.scrollTop + 'px)'
          }}
        >
          <div className="timeline-canvas" style={{ width: px }}>
            <div className="ruler-stick" ref={ruler} onPointerDown={(e) => scrub(e, ruler, extent, fps)}>
              <Ruler width={px} frames={extent * fps} />
            </div>
            {rows.map((row, i) => (
              <Lane key={row.id} row={row} index={i} span={extent} s={s} />
            ))}
            <Playhead len={extent} fps={fps} edit />
          </div>
        </div>
      </div>
    </div>
  )
}
export default function Timeline({ rigs }) {
  const s = useStudio(),
    m = motionOf(s),
    fps = frameRate(s),
    len = clipLength(s)
  return (
    <footer className={'bottom ' + (s.mode === 'edit' ? 'expanded' : '')}>
      <Transport s={s} fps={fps} len={len} />
      {s.mode === 'edit' ? (
        <Editor s={s} len={len} fps={fps} model={rigs?.target?.model} />
      ) : (
        <Scrubber m={m} length={len} fps={fps} />
      )}
    </footer>
  )
}
