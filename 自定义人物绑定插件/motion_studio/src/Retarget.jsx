import { useState, useMemo } from 'react'
import { Quaternion, Euler, MathUtils } from 'three'
import { post, clearActor } from './api'
import {
  ClipboardList,
  Blend,
  ArrowLeftRight,
  GitMerge,
  ChevronRight,
  ChevronDown,
  Minus,
  Link2,
  PanelLeftClose,
  PanelRightClose,
  RotateCcw,
  Bone,
  Crosshair,
  Settings2,
  Move3d,
  Info,
  Search,
} from 'lucide-react'
import { Btn, Select, Segments, Range, Switch, Field, Thumb, Blank } from './Common'
import {
  set,
  useStudio,
  actorOf,
  sourceOf,
  chooseActor,
  view,
  pickMotion,
  motionOf,
  tick,
  dialog,
  tuning,
  notice, refresh, warn, state,
} from './studio'
import { shortName, labels, mapping, newTuning, clamp, alignLimbs } from './pose'

export const rules = {
  native: '绑定默认',
  animation: '动画位移',
  scaled: '按骨长缩放',
  skeleton: '目标骨架',
  relative: '相对参考姿势',
}
const chainName = (key) => labels[key] || key.replace('generic_', '通用部件 ')
function Role({ source = false }) {
  const s = useStudio(),
    a = (source ? sourceOf : actorOf)(s)
  return (
    <div className="role">
      <Thumb actor={a} width={116} height={110} />
      <div>
        <small className={source ? 'orange' : 'mint'}>{source ? '源角色' : '目标角色'}</small>
        <Select
          aria-label={source ? '源角色' : '目标角色'}
          value={a?.id || ''}
          onChange={(e) => chooseActor(e.target.value, source)}
        >
          {!a && <option value="">请选择角色</option>}
          {s.lib.characters
            .filter((r) => !r.archived)
            .map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
        </Select>
      </div>
    </div>
  )
}
function pickBone(i) {
  set({ bone: i })
  view({ bones: true })
}
export function Pairing({ rigs }) {
  const s = useStudio(),
    src = rigs?.source?.model,
    dst = rigs?.target?.model
  const [tab, choose] = useState('chain'),
    [search, find] = useState(''),
    [folded, fold] = useState([])
  const map = useMemo(() => mapping(src, dst), [src, dst])
  const selection = s.bone,
    filter = search.trim().toLowerCase()
  const nodes = useMemo(() => {
    if (!dst) return []
    const rows = []
    function walk(parent, depth) {
      dst.bones.forEach(({ name, parent: p }, i) => {
        if (p !== parent) return
        const show = !filter || name.toLowerCase().includes(filter)
        if (show) rows.push({ i, name, depth, branch: dst.bones.some((b) => b.parent === i) })
        if (filter || !folded.includes(i)) walk(i, depth + 1)
      })
    }
    walk(-1, 0)
    return rows
  }, [dst, filter, folded])
  return (
    <aside className="side pairing">
      <div className="panel-title">
        <GitMerge />
        <h3>角色配对</h3>
        <span className="grow" />
        <Btn title="收起角色配对" icon={PanelLeftClose} onClick={() => view({ left: false })} />
      </div>
      <div className="pair">
        <Role source />
        <Btn
          className="swap"
          disabled={!src}
          title="互换源角色与目标角色"
          icon={ArrowLeftRight}
          onClick={() => chooseActor(s.project.source)}
        />
        <Role />
      </div>
      {!src && (
        <Btn className="box inset-margin" onClick={() => dialog('register')}>
          添加第二个角色
        </Btn>
      )}
      <div className="pad">
        <Segments items={{ chain: '骨骼链', tree: '骨骼树' }} value={tab} onChange={choose} />
      </div>
      {tab === 'tree' && (
        <div className="pad">
          <div className="search">
            <Search size={14} />
            <input placeholder="查找目标骨骼" value={search} onChange={(e) => find(e.target.value)} />
          </div>
        </div>
      )}
      {dst && (
        <div className="scroll chains">
          {tab === 'chain' ? (
            <>
              <div className="row caption">
                <span>部位</span>
                <span>源 → 目标</span>
              </div>
              {Object.entries(dst.chains).map(([k, ids]) => {
                const source = src?.chains[k] || []
                return (
                  <button
                    key={k}
                    disabled={!ids.length}
                    title={ids.map((i) => shortName(dst.bones[i].name)).join(' → ')}
                    className={ids.includes(selection) ? 'chosen' : ''}
                    onClick={() => {
                      pickBone(ids[0])
                      choose('tree')
                      fold([])
                      find('')
                    }}
                  >
                    {source.length && ids.length ? <Link2 size={14} className="mint" /> : <Minus size={14} />}
                    <span>{chainName(k)}</span>
                    <small>
                      {source.length} → {ids.length}
                    </small>
                    <ChevronRight size={13} />
                  </button>
                )
              })}
            </>
          ) : (
            nodes.map(({ i, name, depth, branch }) => (
              <button
                key={i}
                title={name}
                onClick={() => pickBone(i)}
                style={{ paddingLeft: filter ? 6 : Math.min(depth * 9, 82) + 4 }}
                className={i === selection ? 'chosen' : ''}
              >
                {branch ? (
                  <i
                    onClick={(e) => {
                      e.stopPropagation()
                      fold(folded.includes(i) ? folded.filter((v) => v !== i) : [...folded, i])
                    }}
                  >
                    {folded.includes(i) ? <ChevronRight size={13} /> : <ChevronDown size={13} />}
                  </i>
                ) : (
                  <Bone size={13} />
                )}
                <span>{shortName(name)}</span>
                {map[i] != null && <Link2 size={12} className="mint" />}
              </button>
            ))
          )}
        </div>
      )}
      {dst && (
        <div className="foot-note">
          <Bone size={14} />
          <span>
            {Object.keys(map).length} 个映射关节 · 共 {dst.bones.length} 根骨骼
          </span>
        </div>
      )}
    </aside>
  )
}

export function Tuner({ rigs }) {
  const s = useStudio(),
    p = s.project,
    m = motionOf(s)
  const cfg = p.tuning[p.actor] || newTuning()
  const dst = rigs?.target?.model,
    src = rigs?.source?.model
  const i = dst?.bones[s.bone] ? s.bone : 0
  const j = mapping(src, dst)[i]
  const rot = cfg.pose[i] || [0, 0, 0]
  const pendingPose = s.lib.jobs.some(j => j.actor === p.actor && ['queued','running'].includes(j.status))
  const [tab, select] = useState('global')
  const [scope, applyTo] = useState('one')
  function setRot(axis, val) {
    const xyz = rot.slice()
    xyz[axis] = clamp(val, -360, 360)
    tuning({ pose: { ...cfg.pose, [i]: xyz } }, 'rot' + i + axis)
  }
  async function saveInitial(reset) {
    const actor=actorOf(s)
    const offsets = {}
    if (!reset) for (const [k,r] of Object.entries(cfg.pose)) {
      offsets[k]=new Quaternion().setFromEuler(new Euler(...r.map(MathUtils.degToRad))).toArray()
    }
    if(!window.confirm((reset?'恢复「'+actor.name+'」导入时的初始姿态？':'将当前骨骼旋转调整保存为「'+actor.name+'」的初始姿态？')+'\n将更新此角色的动作预览，原始 FBX 不变。')) return
    set({busy:'正在保存角色初始姿态…'})
    try {
      await post('actor-pose',{id:actor.id,revision:actor.revision,offsets,reset})
      clearActor(actor.id)
      await refresh()
      tuning({pose:{}})
      set({rest:true,stamp:state().stamp+1})
      notice('初始姿态已更新，正在重新生成预览。')
    } catch(e){ warn(e) } finally {set({busy:''})}
  }
  const adjust = (key, value) => tuning({ [key]: value }, key)
  function resetBone() {
    const r = { ...cfg.rules },
      v = { ...cfg.pose }
    delete r[i]
    delete v[i]
    tuning({ rules: r, pose: v })
  }
  const names = Object.entries(rules)
  return (
    <aside className="side tuner">
      <div className="panel-title">
        <Settings2 />
        <h3>重定向设置</h3>
        <span className="grow" />
        <Btn title="还原目标角色所有调整" icon={RotateCcw} size={15} onClick={() => tuning(newTuning())}>
          重置
        </Btn>
        <Btn title="收起重定向设置" icon={PanelRightClose} onClick={() => view({ right: false })} />
      </div>
      <div className="pad row">
        <span className="muted">动作</span>
        <Select aria-label="对比动作" value={m?.id || ''} onChange={(e) => pickMotion(e.target.value)}>
          {s.lib.motions
            .filter((x) => !x.archived)
            .map((x) => (
              <option key={x.id} value={x.id}>
                {x.name}
              </option>
            ))}
        </Select>
        <Btn icon={Info} disabled={!m} title="动作详情" onClick={() => dialog('motion', { item: m })} />
      </div>
      <div className="pad">
        <Segments items={{ global: '整体调整', joint: '骨骼与姿势' }} value={tab} onChange={select} />
      </div>
      {dst ? (
        <div className="scroll settings">
          {tab === 'global' ? (
            <>
              <section>
                <h4>求解方式</h4>
                <Segments
                  items={{ native: m?.fbx ? 'FBX 自动适配' : '原绑定求解', ik: 'IK 链修正' }}
                  value={cfg.mode}
                  onChange={(mode) => (src || mode === 'native' ? tuning({ mode }) : notice('请先选择源角色'))}
                />
                <p className="explain">
                  {cfg.mode === 'native'
                    ? m?.fbx
                      ? '跨角色从标准骨架动画适配步幅、手指和支撑点。同骨架保留原始关节变换。'
                      : '使用各角色的绑定解算结果，保留原动作的模式切换。'
                    : '跟随源角色肘膝弯曲方向，按腿长收放步幅，保留腕踝朝向。'}
                </p>
                {cfg.mode === 'ik' && (
                  <>
                      <Switch label="按胯高比例适配起伏" checked={!!cfg.fitHip} onChange={(v) => adjust('fitHip', v)} />
                    <Range
                      label="手部强度"
                      min={0}
                      max={1}
                      step={0.01}
                      value={cfg.armIK}
                      ratio={100}
                      unit="%"
                      onChange={(v) => adjust('armIK', v)}
                    />
                    <Range
                      label="脚部强度"
                      min={0}
                      max={1}
                      step={0.01}
                      value={cfg.legIK}
                      ratio={100}
                      unit="%"
                      onChange={(v) => adjust('legIK', v)}
                    />
                  </>
                )}
              </section>
              <section>
                <h4>根骨骼与地面</h4>
                <Range
                  label="水平位移"
                  min={0}
                  max={2}
                  step={0.01}
                  value={cfg.root}
                  ratio={100}
                  unit="%"
                  onChange={(v) => adjust('root', v)}
                />
                <Range
                  label="胯部高度"
                  min={-35}
                  max={35}
                  step={0.1}
                  value={cfg.hip}
                  unit=" cm"
                  onChange={(v) => adjust('hip', v)}
                />
                <Switch label="脚底贴地修正" checked={cfg.ground} onChange={(v) => adjust('ground', v)} />
              </section>
              <section>
                <div className="row">
                  <h4>对比显示</h4>
                  <span className="grow" />
                  <Btn
                    icon={Blend}
                    className="small"
                    disabled={!src}
                    active={s.view.compare && !s.view.spacing}
                    onClick={() =>
                      view(
                        s.view.compare && !s.view.spacing
                          ? { spacing: 135, opacity: 1 }
                          : { compare: true, spacing: 0, opacity: 0.38 }
                      )
                    }
                  >
                    {s.view.compare && !s.view.spacing ? '并排' : '叠影'}
                  </Btn>
                </div>
                <Switch
                  label="显示源角色"
                  disabled={!src}
                  checked={!!src && s.view.compare}
                  onChange={(compare) => view({ compare })}
                />
                <Range
                  label="角色间距"
                  disabled={!s.view.compare}
                  min={0}
                  max={260}
                  value={s.view.spacing}
                  unit=" cm"
                  onChange={(spacing) => view({ spacing })}
                />
                <Range
                  label="源不透明度"
                  disabled={!s.view.compare}
                  min={0.05}
                  max={1}
                  value={s.view.opacity}
                  step={0.05}
                  ratio={100}
                  unit="%"
                  onChange={(opacity) => view({ opacity })}
                />
              </section>
              <section>
                <Btn className="box full" icon={ClipboardList} onClick={() => dialog('report')}>
                  骨架匹配与接地报告
                </Btn>
              </section>
            </>
          ) : (
            <>
              <section>
                <h4>参考姿势</h4>
                <div className="row">
                  <Btn
                    className="box grow"
                    title="切换到系统参考姿势"
                    icon={Move3d}
                    active={s.rest}
                    onClick={() => {
                      tick({ playing: false })
                      set({ rest: !s.rest })
                    }}
                  >
                    {s.rest ? '返回动作' : '查看 A Pose'}
                  </Btn>
                  <Btn
                    className="box grow"
                    icon={Crosshair}
                    title="按参考骨骼方向对齐四肢"
                    disabled={!src}
                    onClick={() => {
                      tuning({ pose: alignLimbs(dst, src, cfg.pose) })
                      tick({ playing: false })
                      set({ rest: true })
                    }}
                  >
                    对齐四肢
                  </Btn>
                </div>
                {actorOf(s)?.sourceFormat && <div className="actor-actions">
                  <Btn className="box" disabled={pendingPose || !s.rest || !Object.keys(cfg.pose).length} title="在 A Pose 下调整目标骨骼旋转，再保存到角色" onClick={()=>saveInitial(false)}>保存为初始姿态</Btn>
                  {actorOf(s)?.customPose && <Btn className="box" disabled={pendingPose} onClick={()=>saveInitial(true)}>还原初始姿态</Btn>}
                </div>}
                {actorOf(s)?.sourceFormat && <p className="explain">{pendingPose ? '正在生成角色预览，请完成后再保存。' : '在 A Pose 下调整骨骼旋转后，可保存为该角色共用的初始姿态。'}</p>}
              </section>
              <section>
                <div className="row">
                  <h4>目标骨骼</h4>
                  <span className="grow" />
                  <Btn size={14} title="重置当前骨骼" icon={RotateCcw} onClick={resetBone} />
                </div>
                <Select aria-label="目标骨骼" value={i} onChange={(e) => pickBone(+e.target.value)}>
                  {dst.bones.map((b, k) => (
                    <option key={k} value={k}>
                      {b.name}
                    </option>
                  ))}
                </Select>
                <p className="explain">来源　{j == null ? '无直接映射，沿用目标绑定' : src.bones[j].name}</p>
                <Field label="作用范围">
                  <Select value={scope} onChange={(e) => applyTo(e.target.value)}>
                    <option value="one">当前骨骼</option>
                    <option value="chain">同一部位</option>
                    <option value="below">当前与下级骨骼</option>
                    <option value="all">全部已映射骨骼</option>
                  </Select>
                </Field>
                <Field label="位移规则">
                  <Select
                    value={cfg.rules[i] || 'native'}
                    onChange={(e) => {
                      const next = { ...cfg.rules },
                        rule = e.target.value,
                        links = mapping(src, dst)
                      dst.bones.forEach((b, id) => {
                        let parent = id
                        while (parent >= 0 && parent !== i) parent = dst.bones[parent].parent
                        if (
                          (scope === 'one' && id !== i) ||
                          (scope === 'chain' && b.part !== dst.bones[i].part) ||
                          (scope === 'below' && parent < 0) ||
                          (scope === 'all' && links[id] == null)
                        )
                          return
                        if (rule === 'native') delete next[id]
                        else if (links[id] != null || rule === 'skeleton') next[id] = rule
                      })
                      tuning({ rules: next })
                    }}
                  >
                    {names.map(([r, label]) => (
                      <option
                        key={r}
                        value={r}
                        disabled={scope === 'one' && j == null && !['skeleton', 'native'].includes(r)}
                      >
                        {label}
                      </option>
                    ))}
                  </Select>
                </Field>
              </section>
              <section>
                <h4>局部旋转偏移</h4>
                {['X', 'Y', 'Z'].map((k, n) => (
                  <div className={'axisrow axis' + k} key={k}>
                    <b>{k}</b>
                    <input
                      type="range"
                      min={-180}
                      max={180}
                      step={0.1}
                      value={rot[n]}
                      onChange={(e) => setRot(n, +e.target.value)}
                    />
                    <input
                      aria-label={k + ' 旋转偏移'}
                      type="number"
                      step={0.1}
                      value={rot[n]}
                      onChange={(e) => setRot(n, +e.target.value)}
                    />
                    °
                  </div>
                ))}
                <p className="explain">偏移应用于该目标角色的所有片段。保存工程后可继续调整。</p>
              </section>
            </>
          )}
        </div>
      ) : (
        <Blank icon={Bone} title="等待目标角色" />
      )}
      {tab === 'global' && dst && (
        <button className="foot-note" onClick={() => select('joint')}>
          <Bone size={15} />
          <span>
            {shortName(dst.bones[i].name)} · {rules[cfg.rules[i] || 'native']}
          </span>
          <ChevronRight size={14} />
        </button>
      )}
    </aside>
  )
}
