import { useMemo, useState, useEffect, useRef } from 'react'
import {
  ArrowLeftRight,
  Check,
  AlertCircle,
  ArrowRight,
  ScanSearch,
  CheckCircle2,
  Plus,
  X,
  RotateCcw,
  Undo2,
  Search,
  ChevronRight,
} from 'lucide-react'
import { Btn, CheckBox, Select, Segments } from './Common'
import { dialog, upload, mapFBX, warn } from './studio'
import SourceSkeleton from './SourceSkeleton'
import { post } from './api'
import { hierarchy, ancestors, detectedMap, markers, jointConflict, withJoint } from './fbxMapData'
import './fbx.css'
import { importActor } from './ActorFiles'

const middle = { hips: '骨盆', chest: '胸部', neck: '颈部', head: '头部' }
const paired = {
  clavicle: '锁骨',
  upperarm: '上臂',
  forearm: '前臂',
  wrist: '手腕',
  thigh: '大腿',
  calf: '小腿',
  foot: '脚踝',
  toe: '脚趾',
  thumb: '拇指',
  index: '食指',
  middle: '中指',
  ring: '无名指',
  pinky: '小指',
}
const names = { ...middle, hips: '骨盆质心', centerParent: '质心上级' }
for (const [k, name] of Object.entries(paired)) {
  names[k + '_L'] = '左' + name
  names[k + '_R'] = '右' + name
}
const methodLabel = {
  names: '已按名称与层级匹配',
  hierarchy: '已按层级与位置推断，请核对左右',
  multiple: '存在多个人形，请指定同一个角色的关节',
  incomplete: '请补全人形关节',
  preset: '已加载保存的映射',
}
const basisLabel = {
  auto: '自动选择参考姿势',
  bind: '蒙皮绑定姿势',
  rest: '文件默认姿势',
  zero: '关节预旋转',
  first: '首个关键帧',
  frame: '指定参考帧',
}

function OccupiedJoint({ conflict, nodes, map, resolve, recommended }) {
  const ref = useRef(null)
  const { id, slot, owners, canSwap } = conflict
  const bone = (n) => '#' + n + ' · ' + nodes.get(n)?.name
  const assigned = owners.map((k) => '「' + names[k] + '」').join('、')
  function changes(action) {
    // Show the actual result, including any automatic COM pair reordering.
    const next = withJoint(map, slot, id, nodes, action)
    const before = { ...map.roles, centerParent: map.centerParent }
    const after = { ...next.roles, centerParent: next.centerParent }
    const keys = new Set([slot, ...owners, 'hips', 'centerParent'])
    return [...keys]
      .filter((k) => before[k] !== after[k])
      .map((k) => '「' + names[k] + '」' + (after[k] ? '使用 ' + bone(after[k]) : '将留空'))
      .join('，')
  }
  useEffect(() => {
    const dialog = ref.current
    dialog.showModal()
    return () => dialog.close()
  }, [])
  return (
    <dialog
      className="map-conflict"
      aria-labelledby="map-conflict-title"
      aria-describedby="map-conflict-summary"
      ref={ref}
      onKeyDown={(e) => {
        if (e.key === 'Escape') e.stopPropagation()
      }}
      onCancel={(e) => {
        e.preventDefault()
        resolve('cancel')
      }}
    >
      <h3 id="map-conflict-title">这根骨骼已有映射</h3>
      <p id="map-conflict-summary">
        <b>{bone(id)}</b> 已用于{assigned}。一根源骨骼只能对应一个模板部位。
      </p>
      {recommended && recommended !== id && (
        <p>
          「{names[slot]}」自动匹配的是 <b>{bone(recommended)}</b>。若只是核对，请点「取消」。
        </p>
      )}
      <p>
        <b>改绑</b>后，{changes('move')}。
      </p>
      {canSwap && (
        <p>
          <b>互换</b>后，{changes('swap')}。
        </p>
      )}
      <div className="map-resolutions">
        <Btn className="box map-cancel" onClick={() => resolve('cancel')}>
          取消
        </Btn>
        <span className="grow" />
        <Btn className="box map-move" onClick={() => resolve('move')}>
          改绑
        </Btn>
        {canSwap && (
          <Btn icon={ArrowLeftRight} className="box map-swap" onClick={() => resolve('swap')}>
            互换
          </Btn>
        )}
      </div>
    </dialog>
  )
}

export default function FBXMap({ s }) {
  const { file, info, record, remaining, actor } = s.modal
  const initial = useMemo(
    () => ({
      roles: record?.fbx.roles ?? info.roles,
      centerParent: record?.fbx.centerParent ?? info.centerParent ?? 0,
    }),
    [info, record]
  )
  const [map, update] = useState(initial)
  const [history, setHistory] = useState([])
  const [conflict, ask] = useState(null)
  const [take, setTake] = useState(record?.fbx.take ?? -1)
  const [basis, setBasis] = useState(record?.fbx.basis ?? info.basis)
  const [frame, setFrame] = useState(
    record?.fbx.poseTime != null
      ? String(+(record.fbx.poseTime * info.fps).toFixed(6))
      : String(info.takes[0]?.start ?? 0)
  )
  const [remember, setRemember] = useState(info.method === 'preset')
  const [filter, setFilter] = useState('')
  const [selected, select] = useState(0)
  const [hovered, hover] = useState(0)
  const [waiting, wait] = useState('')
  const [tab, change] = useState('core')
  const [fold, collapse] = useState(new Set())
  const [response, check] = useState(null)
  const [focusSlot, highlight] = useState('')
  const [extra, showExtra] = useState(false)
  const [motion, setMotion] = useState(info.motion)
  const [tip, setTip] = useState('')
  const treeRef = useRef(null)
  const slotRef = useRef(null)
  const range = info.takes.filter((t) => take < 0 || t.id === take)
  const low = Math.max(...range.map((t) => t.start)),
    high = Math.min(...range.map((t) => t.end))
  const frameError = basis === 'frame' && (!frame.trim() || +frame < low || +frame > high)
  const nodes = useMemo(() => new Map(info.nodes.map((n) => [n.id, n])), [info])
  const tree = useMemo(() => info.nodes.map((n) => [n.parent, n.name, n.joint, n.position]), [info])
  const originalCount = info.nodes.filter((n) => n.joint).length
  const retained = Object.values({
    ...initial.roles,
    centerParent: initial.centerParent,
    ...map.roles,
    extra: map.centerParent,
  }).filter(Boolean)
  const hidden = retained.filter((i) => !nodes.get(i)?.joint)
  const visible = useMemo(
    () => hierarchy(info.nodes, extra ? info.nodes.map((n) => n.id) : hidden),
    [info, extra, hidden.join(',')]
  )
  const viewed = range[0]?.id
  useEffect(() => {
    if (viewed == null || viewed === info.motion?.take || (!info.motion && viewed === info.takes[0]?.id)) {
      setMotion(info.motion)
      return
    }
    let active = true
    setMotion(null)
    post('inspect-fbx', { take: viewed }, file)
      .then((v) => active && setMotion(v.motion))
      .catch(warn)
    return () => {
      active = false
    }
  }, [info, file, viewed])
  useEffect(() => {
    let active = true
    post('validate-fbx', { tree, ...map })
      .then((v) => {
        if (active) check({ map, errors: v.errors })
      })
      .catch((e) => {
        if (active) check({ map, errors: {}, fault: e.message })
      })
    return () => {
      active = false
    }
  }, [map, tree])
  const checking = response?.map !== map
  const errors = checking ? {} : response.errors
  const blocked = checking || response?.fault || Object.keys(errors).length || frameError
  const errorList = Object.keys(errors)
  const ok = info.required.filter((k) => map.roles[k] && !errors[k]).length
  const optional = Object.keys(names).filter((k) => !info.required.includes(k) && k !== 'centerParent')
  const all = { ...map.roles, centerParent: map.centerParent }
  const marks = markers(map, errors, initial.roles, info.required)
  const requiredSlots = ['hips', 'centerParent', ...info.required.filter((k) => k !== 'hips')]
  const detected =
    info.people?.length > 1 ? info.people.find((p) => p.roles.hips === map.roles.hips) : info.detected
  const recommended = (k) => (k === 'centerParent' ? detected?.centerParent : detected?.roles[k])
  const active = nodes.get(selected)
  const path = ancestors(nodes, selected)
  const slotPage = (k) => (optional.includes(k) ? 'more' : 'core')
  const present = tab === 'more' ? optional : requiredSlots
  const named = marks.get(selected)
  function reveal(id) {
    select(id)
    scrollToBone(id)
  }
  function scrollToBone(id) {
    if (id) {
      const chain = ancestors(nodes, id)
      collapse((prev) => new Set([...prev].filter((i) => !chain.slice(1).includes(i))))
      setFilter('')
      requestAnimationFrame(() =>
        treeRef.current?.querySelector('[data-id="' + id + '"]')?.scrollIntoView({ block: 'nearest' })
      )
    }
  }
  function jump(k) {
    change(slotPage(k))
    highlight(k)
    requestAnimationFrame(() =>
      slotRef.current?.querySelector('[data-slot="' + k + '"]')?.scrollIntoView({ block: 'nearest' })
    )
  }
  function clearSelection() {
    select(0)
    wait('')
    highlight('')
    setTip('')
  }
  function commit(next) {
    if (next !== map) {
      setHistory((steps) => [...steps.slice(-49), map])
      update(next)
    }
    clearSelection()
  }
  function undo() {
    if (!history.length || conflict) return
    update(history.at(-1))
    setHistory((steps) => steps.slice(0, -1))
    clearSelection()
    setTip('已撤销上一步。')
  }
  function put(k, id, resolution) {
    if (!resolution) {
      const occupied = jointConflict(map, k, id)
      if (occupied) {
        ask(occupied)
        return
      }
    }
    const next = withJoint(map, k, id, nodes, resolution)
    commit(next)
    highlight(k)
    if (!id) {
      setTip('已清除' + names[k] + '，请选择源骨骼重新指定。')
      return
    }
    const owner = Object.keys(next.roles).find((key) => next.roles[key] === id) || 'centerParent'
    const note = resolution === 'swap' ? '已互换 · ' : resolution === 'move' ? '已改绑 · ' : ''
    setTip(note + nodes.get(id).name + ' → ' + names[owner])
  }
  function resolve(action) {
    ask(null)
    if (action === 'cancel') clearSelection()
    else put(conflict.slot, conflict.id, action)
  }
  function choose(id) {
    if (waiting) {
      put(waiting, id)
      return
    }
    reveal(id)
    setTip('')
    const mapped = marks.get(id)
    if (mapped) jump(mapped.slot)
    else highlight('')
  }
  function slotClick(k) {
    if (selected) {
      put(k, selected)
      return
    }
    if (waiting === k) {
      wait('')
      highlight('')
      return
    }
    wait(k)
    highlight(k)
    scrollToBone(all[k] || recommended(k))
    setFilter('')
    setTip('')
  }
  function replaceMap(next) {
    commit(next)
    setFilter('')
    change('core')
  }
  function detect() {
    const next = detectedMap(info, map.roles.hips)
    if (!next) {
      clearSelection()
      setTip('文件中有多个角色，请先在「选择源角色」中选一个角色。')
      document.getElementById('fbx-person')?.focus()
      return
    }
    replaceMap(next)
    setTip('已重新识别。绿色部位无需再选，确认左右侧后即可导入。')
  }
  function swap() {
    const roles = {}
    for (const [k, id] of Object.entries(map.roles)) {
      roles[k.endsWith('_L') ? k.slice(0, -1) + 'R' : k.endsWith('_R') ? k.slice(0, -1) + 'L' : k] = id
    }
    replaceMap({ ...map, roles })
  }
  async function submit() {
    if (blocked || conflict || s.busy) return
    if (actor) return importActor(file, actor, {skeleton:info.skeleton, ...map})
    const result = await upload([file], {
      skeleton: info.skeleton,
      ...map,
      basis,
      take,
      remember,
      frame: +frame,
    })
    if (result && remaining.length) await mapFBX(remaining)
  }
  function slot(k) {
    const n = nodes.get(all[k])
    const required = info.required.includes(k)
    const error = errors[k]
    const status = error ? 'error' : n ? 'valid' : required ? 'error' : 'unassigned'
    return (
      <div
        key={k}
        className={'map-slot ' + status + (focusSlot === k ? ' focus' : '')}
        data-slot={k}
        data-status={status}
      >
        <button
          type="button"
          className="map-choice"
          aria-label={names[k]}
          aria-pressed={waiting === k}
          title={error || n?.name || names[k]}
          onClick={() => slotClick(k)}
        >
          <span className="slot-name">
            {status === 'valid' ? (
              <CheckCircle2 size={14} />
            ) : status === 'error' ? (
              <AlertCircle size={14} />
            ) : (
              <Plus size={14} />
            )}
            {names[k]}
          </span>
          <span className="slot-bone">
            {n?.name.split(':').at(-1) ||
              (k === 'centerParent' ? '可选 · 追加一根' : required ? '未指定' : '可选')}
          </span>
        </button>
        {n && (
          <button
            className="slot-remove"
            title={'清除' + names[k]}
            aria-label={'清除' + names[k]}
            onClick={() => put(k, 0)}
          >
            <X size={13} />
          </button>
        )}
      </div>
    )
  }
  let skip = Infinity
  const search = filter.trim().toLowerCase()
  const shown = visible.filter((n) => {
    if (search) return (n.name + ' #' + n.id).toLowerCase().includes(search)
    if (n.depth > skip) return false
    skip = fold.has(n.id) ? n.depth : Infinity
    return true
  })
  const firstError = errors[focusSlot] ? focusSlot : errorList[0]
  return (
    <>
      <div className="row fbx-summary">
        <strong title={file.name}>{file.name}</strong>
        <span>
          {actor ? '角色绑定姿态' : info.fps+' fps'} · {originalCount || visible.length} {originalCount ? '根源骨骼' : '个层级节点'}
        </span>
        <span className="grow" />
        <span className="status-key valid">
          <i />
          已指定
        </span>
        <span className="status-key error">
          <i />
          未指定或错误
        </span>
        <b className={blocked ? 'error' : 'valid'}>
          {checking ? '校验中…' : response?.fault ? '校验失败' : '必选 ' + ok + ' / ' + info.required.length}
        </b>
      </div>
      <div className="fbx-toolbar">
        {!actor && <><Select aria-label="动画段" value={take} onChange={(e) => setTake(+e.target.value)}>
          <option value="-1">全部动画段（{info.takes.length}）</option>
          {info.takes.map((t) => (
            <option key={t.id} value={t.id}>
              {t.name}
            </option>
          ))}
        </Select>
        <Select aria-label="FBX 参考姿势" value={basis} onChange={(e) => setBasis(e.target.value)}>
          {Object.entries(basisLabel).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </Select></>}
        <Btn className="box map-detect" icon={ScanSearch} onClick={detect}>
          自动识别
        </Btn>
        <Btn className="box" icon={ArrowLeftRight} onClick={swap}>
          互换左右
        </Btn>
        <Btn className="box" title="清空所有映射" onClick={() => replaceMap({ roles: {}, centerParent: 0 })}>
          清空
        </Btn>
        <Btn className="box" icon={RotateCcw} title="恢复刚打开时的映射" onClick={() => replaceMap(initial)}>
          恢复
        </Btn>
      </div>
      {info.people?.length > 1 && (
        <div className="row fbx-reference">
          <label htmlFor="fbx-person">选择源角色</label>
          <Select
            id="fbx-person"
            value={map.roles.hips || ''}
            onChange={(e) => {
              const p = info.people.find((v) => v.roles.hips === +e.target.value)
              if (p) replaceMap({ roles: p.roles, centerParent: p.centerParent })
            }}
          >
            <option value="" disabled>
              手动选择
            </option>
            {info.people.map((p, i) => (
              <option key={p.roles.hips} value={p.roles.hips}>
                {i + 1} · {p.name} {!p.active && '（无动作）'}
              </option>
            ))}
          </Select>
        </div>
      )}
      {basis === 'frame' && (
        <div className="row fbx-reference">
          <label htmlFor="fbx-frame">源文件参考帧</label>
          <input
            id="fbx-frame"
            type="number"
            step="any"
            value={frame}
            onChange={(e) => setFrame(e.target.value)}
          />
          <span className={frameError ? 'error' : ''}>
            {low > high
              ? '请先选择一个动画段'
              : '范围 ' + low + ' – ' + high + ' f，建议选双脚着地、身体直立的姿势'}
          </span>
        </div>
      )}
      <div className="map-guide row">
        {active ? (
          <>
            <b>
              已选 #{active.id} · {active.name}
            </b>
            <ArrowRight size={15} />
            点击右侧模板部位指定
            {named && named.status !== 'missing' ? '（当前为' + names[named.slot] + '）' : ''}
          </>
        ) : waiting ? (
          <>
            <b>指定{names[waiting]}</b>
            {recommended(waiting)
              ? '建议选择 #' + recommended(waiting) + ' · ' + nodes.get(recommended(waiting))?.name
              : '点击源骨架或左侧层级中的骨骼'}
            {waiting === 'centerParent' ? '，上级位移和旋转只合并一次' : ''}
          </>
        ) : (
          <>
            {tip ||
              (map === initial ? methodLabel[info.method] + '。' : '') +
                (!blocked ? '全部必选部位已配好，可以直接确认导入。' : '绿色部位已指定，只需修正红色部位。')}
          </>
        )}
        <span className="grow" />
        {selected || waiting ? <button onClick={clearSelection}>取消选择</button> : null}
        {!!history.length && (
          <button className="map-undo" onClick={undo}>
            <Undo2 size={14} /> 撤销上一步
          </button>
        )}
      </div>
      <div className="fbx-grid">
        <div className="fbx-nodes">
          <div className="row source-head">
            <b>文件层级</b>
            <span className="grow" />
            {originalCount > 0 && (
              <button className="node-filter" onClick={() => showExtra(!extra)}>
                {extra ? '只看骨骼' : '全部节点'}
              </button>
            )}
          </div>
          <div className="search">
            <Search size={14} />
            <input placeholder="搜索骨名或编号" value={filter} onChange={(e) => setFilter(e.target.value)} />
            {filter && <Btn title="清空骨骼搜索" icon={X} onClick={() => setFilter('')} />}
          </div>
          <div className="fbx-list" ref={treeRef} onPointerLeave={() => hover(0)}>
            {shown.map((n) => {
              const marker = marks.get(n.id)
              return (
                <div
                  className={
                    'tree-line ' +
                    (selected === n.id
                      ? 'current'
                      : hovered === n.id
                        ? 'lit'
                        : path.includes(n.id)
                          ? 'ancestry'
                          : '')
                  }
                  key={n.id}
                  data-id={n.id}
                  style={{ paddingLeft: search ? 4 : 4 + Math.min(8, n.depth) * 10 }}
                  onPointerEnter={() => hover(n.id)}
                >
                  {n.branch && !search ? (
                    <button
                      aria-label={(fold.has(n.id) ? '展开' : '折叠') + n.name}
                      className="expander"
                      onClick={() => {
                        const a = new Set(fold)
                        if (a.has(n.id)) a.delete(n.id)
                        else a.add(n.id)
                        collapse(a)
                      }}
                    >
                      <ChevronRight
                        size={12}
                        style={{ transform: fold.has(n.id) ? 'none' : 'rotate(90deg)' }}
                      />
                    </button>
                  ) : (
                    <span className="expander" />
                  )}
                  <button
                    className="tree-name"
                    onClick={() => choose(n.id)}
                    title={
                      '#' +
                      n.id +
                      '  ' +
                      ancestors(nodes, n.id)
                        .reverse()
                        .map((i) => nodes.get(i).name)
                        .join(' / ')
                    }
                    aria-pressed={selected === n.id}
                  >
                    <i className={marker?.status === 'valid' ? 'valid' : marker ? 'error' : 'unused'} />
                    <span>{n.name}</span>
                    {marker && (
                      <small className={marker.status === 'valid' ? 'valid' : 'error'}>
                        {names[marker.slot]}
                      </small>
                    )}
                  </button>
                </div>
              )
            })}
            {!shown.length && <div className="tree-none">未找到骨骼</div>}
          </div>
        </div>
        <SourceSkeleton
          key={viewed}
          nodes={visible}
          centerId={detected?.roles.hips || initial.roles.hips || map.roles.hips}
          marks={marks}
          motion={motion?.take === viewed ? motion : null}
          selected={selected}
          point={hovered || (waiting && (all[waiting] || info.roles[waiting]))}
          pick={choose}
          hover={hover}
          waiting={waiting}
          fps={info.fps}
          bind={info.nodes.some((n) => n.bound)}
        />
        <div className="fbx-roles">
          <div className="row source-head">
            <b>模板部位</b>
            <span className="grow" />
            <Segments
              items={{ core: '必选', more: '选填' + (optional.some((k) => errors[k]) ? ' !' : '') }}
              value={tab}
              onChange={change}
            />
          </div>
          <div className="map-slots" ref={slotRef}>
            {present.map((k) => (
              <div key={k}>{slot(k)}</div>
            ))}
          </div>
        </div>
      </div>
      <div className="map-feedback" aria-live="polite">
        {response?.fault ? (
          <span className="error">{response.fault}</span>
        ) : firstError ? (
          <button className="error" onClick={() => jump(firstError)}>
            <AlertCircle size={14} />
            {names[firstError]} · {errors[firstError]}
            {errorList.length > 1 ? '（共 ' + errorList.length + ' 项待处理）' : ''}
          </button>
        ) : (
          <span>
            {map.centerParent
              ? '双骨骼质心 · 上级与骨盆的运动合并一次。'
              : '双骨骼质心可在「质心上级」追加骨盆的父级。'}
            {record ? '更改映射会另存动作，原工程不变。' : '手指只需指定指根。'}
          </span>
        )}
      </div>
      <div className="modal-actions">
        {actor ? <span>角色 · {actor.name}</span> : <CheckBox label="记住这套骨架的映射" value={remember} onChange={setRemember} />}
        <span className="grow" />
        <Btn
          className="box"
          disabled={!!s.busy}
          onClick={() => actor ? dialog('import',{kind:'actor',actor,actorFiles:[file]}) : (remaining.length ? mapFBX(remaining) : dialog(null))}
        >
          {remaining.length ? '跳过此文件' : '取消'}
        </Btn>
        <Btn icon={Check} className="primary" disabled={!!s.busy || !!conflict || !!blocked} onClick={submit}>
          {actor ? '确认导入角色' : remaining.length ? '导入并继续' : '确认导入'}
        </Btn>
      </div>
      {conflict && (
        <OccupiedJoint
          conflict={conflict}
          nodes={nodes}
          map={map}
          resolve={resolve}
          recommended={recommended(conflict.slot)}
        />
      )}
    </>
  )
}
