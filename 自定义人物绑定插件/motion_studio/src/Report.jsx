import { useMemo } from 'react'
import { ArrowRight, Activity } from 'lucide-react'
import { Blank, fmt } from './Common'
import { actorOf, motionOf, sourceOf, set, dialog, seek } from './studio'
import { mapping, world, clearance, sample, labels, compareBend } from './pose'
import { player } from './sequence'

const sides = ['leg_L', 'leg_R']
const chainLength = (model, chain) => {
  const nodes = model?.chains[chain]
  if (!nodes || nodes.length < 3) return null
  const rest = model.rest
  return rest[nodes[0]].pos.distanceTo(rest[nodes[1]].pos) + rest[nodes[1]].pos.distanceTo(rest[nodes[2]].pos)
}
export function diagnose({ target, source }, p, m) {
  const model = target.model,
    clip = target.clips[m.id]
  const play = player({ target, source }, p, 'library', m.id)
  const hands = (clip.handPins || []).map((pin) => {
    const wrist = model.chains[pin.part][2]
    const anchor = world(model, play(pin.start).pose)[wrist].pos
    return { ...pin, wrist, anchor, drift: 0 }
  })
  const count = Math.min(300, Math.max(1, Math.ceil(m.duration * 60)))
  const times = [
    ...new Set([
      ...Array.from({ length: count + 1 }, (_, i) => (i * m.duration) / count),
      ...m.events.map((e) => e.time),
      ...hands.flatMap((pin) => [pin.start, (pin.start + pin.end) / 2, pin.end]),
    ]),
  ].sort((a, b) => a - b)
  const rows = sides
    .filter((part) => model.chains[part]?.length >= 3)
    .map((part) => ({ part, before: Infinity, after: Infinity, at: 0 }))
  const limbs = source?.clips[m.id]
    ? ['arm_L', 'arm_R', ...sides]
        .filter((part) => source.model.chains[part]?.length >= 3 && model.chains[part]?.length >= 3)
        .map((part) => ({ part, locked: [], reversed: [] }))
    : []
  for (const t of times) {
    const pose = play(t)
    const old = world(model, sample(clip, t, model)), now = world(model, pose.pose)
    for (const pin of hands) {
      if (t >= pin.start && t <= pin.end)
        pin.drift = Math.max(pin.drift, now[pin.wrist].pos.distanceTo(pin.anchor))
    }
    if (pose.source && limbs.length) {
      const input = world(source.model, pose.source)
      for (const row of limbs) {
        const check = compareBend(source.model, input, model, now, row.part)
        if (check?.reversed) row.reversed.push(t)
        if (check?.locked) row.locked.push(t)
      }
    }
    for (const row of rows) {
      const before = clearance(model, old, row.part),
        after = clearance(model, now, row.part)
      row.before = Math.min(row.before, before)
      if (after < row.after) {
        row.after = after
        row.at = t
      }
    }
  }
  return { rows, limbs, hands, count: times.length }
}

export default function Report({ s, engine }) {
  const a = actorOf(s),
    b = sourceOf(s),
    m = motionOf(s)
  const { target, source } = engine.rigs || {},
    p = s.project
  const dst = target?.model,
    src = source?.model
  const clip = target?.clips[m?.id],
    solved = clip?.solved
  const report = useMemo(() => clip && diagnose({ target, source }, p, m), [clip, target, source, p, m])
  if (!clip || engine.loading) return <Blank icon={Activity} title="请等待预览缓存生成" />
  const joints = Object.keys(mapping(src, dst)).length
  const move = (time) => {
    dialog(null)
    set({ rest: false })
    seek(time)
  }
  return (
    <>
      <div className="row report-head">
        <b className="orange">{b?.name || '未配对'}</b>
        <ArrowRight size={14} />
        <b className="mint">{a.name}</b>
        <span className="grow" />
        <span>
          {m.name} · {m.fps} fps
        </span>
      </div>
      <dl className="facts">
        <div>
          <dt>骨骼配对</dt>
          <dd>
            {joints} 个直接映射 · 目标共 {dst.bones.length} 根骨骼
          </dd>
        </div>
        <div>
          <dt>{m.fbx ? 'FBX 适配' : '绑定求解'}</dt>
          <dd>
            {solved?.source === 'native-preview' ? '使用已有角色缓存适配' : m.fbx ? solved?.method === 'direct'
              ? '同骨架还原 · ' + solved.bones + ' 根骨骼'
              : '步幅比例 ' + fmt(solved?.scale || 1) + '× · ' + (solved?.digits ?? 0) + ' 条指链'
              : '回读 ' + (solved?.curves ?? 0) + ' 条曲线 · 匹配手腕 ' + (solved?.wrists ?? 0) + ' 次'}
          </dd>
        </div>
        <div>
          <dt>工作方式</dt>
          <dd>
            {m.fbx ? '标准骨架 ' + (m.canonical?.skeleton || '') : solved?.source === 'native-preview' ? '缓存重定向' : '原绑定求解'}{p.tuning[a.id]?.mode === 'ik' && ' + IK 链修正'} ·{' '}
            {p.tuning[a.id]?.ground ? '已启用脚底修正' : '原接地高度'}
          </dd>
        </div>
      </dl>
      {clip.notes?.map((t, k) => (
        <p className={m.fbx && !m.fbx.warnings.includes(t) ? '' : 'warning'} key={k}>
          {t}
        </p>
      ))}
      <h4>骨骼链长度</h4>
      <table>
        <thead>
          <tr>
            <th>部位</th>
            <th>源角色</th>
            <th>目标角色</th>
            <th>长度比</th>
          </tr>
        </thead>
        <tbody>
          {['arm_L', 'arm_R', ...sides].map((part) => {
            const l = chainLength(src, part),
              r = chainLength(dst, part)
            return (
              <tr key={part}>
                <td>{labels[part]}</td>
                <td>{l ? fmt(l) + ' cm' : '—'}</td>
                <td>{r ? fmt(r) + ' cm' : '—'}</td>
                <td>{l && r ? (r / l).toFixed(3) + '×' : '—'}</td>
              </tr>
            )
          })}
        </tbody>
      </table>
      {report.limbs.length > 0 && (
        <>
          <h4>肘膝检查</h4>
          <table>
            <thead><tr><th>部位</th><th>弯曲反向</th><th>提前伸直</th></tr></thead>
            <tbody>
              {report.limbs.map(({ part, reversed, locked }) => (
                <tr key={part}>
                  <td>{labels[part]}</td>
                  {[reversed, locked].map((hits, i) => (
                    <td key={i}>
                      {hits.length ? (
                        <button onClick={() => move(hits[0])}>
                          {hits.length} 处 · 首次 {fmt(hits[0] * m.fps)} f
                        </button>
                      ) : <span className="mint">0</span>}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
          <p>对照 {report.count} 个时间点。弯曲方向相差超过 90° 记为反向，接近伸直或完全折叠时忽略方向。源弯曲超过 16°、目标不足 7° 记为提前伸直。</p>
        </>
      )}
      <h4>最低脚底距离</h4>
      <table>
        <thead>
          <tr>
            <th>部位</th>
            <th>绑定结果</th>
            <th>调整后</th>
            <th>定位</th>
          </tr>
        </thead>
        <tbody>
          {report.rows.map((row) => (
            <tr key={row.part}>
              <td>{labels[row.part]}</td>
              <td>{fmt(row.before)} cm</td>
              <td className={row.after < -0.05 ? 'warning' : 'mint'}>{fmt(row.after)} cm</td>
              <td>
                <button onClick={() => move(row.at)}>{fmt(row.at * m.fps)} f</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        按 {report.count} 个时间点检查
        {dst.soles && Object.keys(dst.soles).length ? '跟部和趾端支点' : '脚踝参考高度'}
        。负数表示低于角色的绑定地面。此项不检测鞋面碰撞或水平滑动。
      </p>
      {report.hands.length > 0 && (
        <>
          <h4>手部支撑段</h4>
          {report.hands.map((pin) => (
            <button className="report-event" key={pin.part + pin.start} onClick={() => move(pin.start)}>
              {pin.part === 'arm_L' ? '左手' : '右手'}{pin.ground ? '撑地' : '定点'}{'　'}
              {fmt(pin.start * m.fps)}–{fmt(pin.end * m.fps)} f　手腕最大位移 {fmt(pin.drift)} cm
            </button>
          ))}
        </>
      )}
      {m.events.length > 0 && (
        <>
          <h4>控制器模式切换</h4>
          {m.events.map((e, i) => (
            <button className="report-event" key={i} onClick={() => move(e.time)}>
              {e.key} → {e.value}　{fmt(e.time * m.fps)} f
            </button>
          ))}
        </>
      )}
    </>
  )
}
