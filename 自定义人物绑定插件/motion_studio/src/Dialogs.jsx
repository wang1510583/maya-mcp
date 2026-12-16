import { useState, useEffect, useRef, useLayoutEffect } from 'react'
import {
  Activity,
  Save,
  FilePlus,
  Trash2,
  Upload,
  Download,
  Settings2,
  FolderOpen,
  UserPlus,
  RefreshCw,
  Copy,
  ClipboardPaste,
  Layers,
  Plus,
  Edit3,
  Star,
  ArchiveRestore,
  Check,
  CheckCircle2,
  X,
  TriangleAlert,
  FolderSync,
  LoaderCircle,
  Info,
  Film,
  PlusSquare,
  Scissors,
  Play,
} from 'lucide-react'
import { Btn, Select, Segments, Field, Thumb, Blank, bytes, date, fmt } from './Common'
import {
  actorOf,
  motionOf,
  state,
  set,
  dialog,
  notice,
  warn,
  obtain,
  mutate,
  upload,
  addClip,
  pickMotion,
  save,
  newProject,
  open,
  loadProject,
  pending,
  copyClip,
  pasteClip,
  removeClip,
  cut,
  change,
  patchClip,
  tick,
  seek,
  switchMode,
  clipLength,
  frameRate,
  watchJob,
  watchBatch,
  refresh,
  clock,
  chooseActor,
} from './studio'
import { action, original, output, download, bundle, rigFor, exportFBX } from './api'
import { duration, length, track, player, validateProject } from './sequence'

import Report from './Report'
const close = () => dialog(null)
const names = {
  report: '骨架匹配与接地报告',
  register: '添加绑定角色',
  actors: '角色管理',
  actor: '角色详情',
  motion: '动作详情',
  tasks: '后台任务',
  import: '导入动作',
  projects: '工程管理',
  categories: '分类管理',
  clip: '片段属性',
  save: '保存工程',
  export: '导出',
  clear: '清空剪辑',
  track: '移除轨道',
  remove: '移到回收站',
  help: '使用帮助',
  replace: '切换工程',
  removeProject: '删除工程',
  removeCategory: '删除分类',
}
export function ContextMenu({ ctx }) {
  const ref = useRef(null),
    { item: x, type } = ctx
  useLayoutEffect(() => {
    const el = ref.current,
      box = el.getBoundingClientRect()
    el.style.left = Math.max(8, Math.min(innerWidth - box.width - 8, ctx.x)) + 'px'
    el.style.top = Math.max(8, Math.min(innerHeight - box.height - 8, ctx.y)) + 'px'
    const onDown = (e) => {
      if (!el.contains(e.target)) set({ context: null })
    }
    window.addEventListener('pointerdown', onDown, true)
    return () => window.removeEventListener('pointerdown', onDown, true)
  }, [ctx])
  const edit = () => dialog(type, { item: x })
  const del = () => dialog('remove', { item: x, kind: type })
  const restore = () => mutate(type, { id: x.id, archived: false }, '已恢复')
  const isM = type === 'motion'
  const list =
    type === 'clip'
      ? [
          [Settings2, '片段属性', edit],
          [Scissors, '在播放头切开', cut],
          [Copy, '复制', copyClip],
          [ClipboardPaste, '创建副本', () => pasteClip(true)],
          [Trash2, '删除片段', removeClip, 'danger'],
        ]
      : x.archived
        ? [
            [ArchiveRestore, '恢复', restore],
            [Info, '详情', edit],
          ]
        : isM
          ? [
              [
                Play,
                '预览动作',
                () => {
                  if (state().mode === 'edit') switchMode('library')
                  pickMotion(x.id, true)
                },
              ],
              [PlusSquare, '加入剪辑', () => addClip(x)],
              [
                Star,
                x.favorite ? '取消收藏' : '收藏',
                () => mutate('motion', { id: x.id, favorite: !x.favorite }),
              ],
              [Edit3, '重命名与标签', edit],
              [FolderOpen, '定位动作副本', () => action('locate', { id: x.id })],
              [Download, '下载原始动作', () => original([x])],
              [
                RefreshCw,
                '重建当前角色预览',
                () => mutate('cache', { id: state().project.actor, motion: x.id }, '已提交缓存任务'),
              ],
              [Trash2, '移到回收站', del, 'danger'],
            ]
          : [
              [Check, '设为目标角色', () => chooseActor(x.id)],
              [Edit3, '角色详情与命名', edit],
              [
                RefreshCw,
                '重新载入绑定文件',
                () => mutate('cache', { id: x.id, refresh: true }, '已提交角色更新任务'),
              ],
              [Trash2, '移到回收站', del, 'danger'],
            ]
  return (
    <div className="context" ref={ref} onContextMenu={(e) => e.preventDefault()}>
      {list.map(([Icon, label, fn, cls]) => (
        <button
          key={label}
          className={cls}
          onClick={() => {
            set({ context: null })
            Promise.resolve().then(fn).catch(warn)
          }}
        >
          <Icon size={15} />
          {label}
        </button>
      ))}
    </div>
  )
}

function Actions({ ok = '确定', onOk, cancel = '取消', danger = false, disabled, children }) {
  const [pending, wait] = useState(false)
  async function run() {
    wait(true)
    try {
      await onOk()
    } catch (e) {
      warn(e)
    } finally {
      wait(false)
    }
  }
  return (
    <div className="modal-actions">
      {children}
      <span className="grow" />
      {cancel && (
        <Btn className="box" onClick={close}>
          {cancel}
        </Btn>
      )}
      {onOk && (
        <Btn
          disabled={disabled || pending}
          icon={pending ? LoaderCircle : null}
          className={danger ? 'danger-btn' : 'primary'}
          onClick={run}
        >
          {pending ? '处理中…' : ok}
        </Btn>
      )}
    </div>
  )
}
function Confirm({ s }) {
  const { type, item: x, kind } = s.modal
  let title, description, fn, ok
  if (type === 'clear') {
    title = '清空所有剪辑轨道？'
    description = '动作库和已保存的工程不受影响，可以用撤销恢复。'
    fn = () => {
      const row = track()
      change({ tracks: [row] })
      set({ focus: '', trackId: row.id })
      seek(0)
    }
    ok = '清空轨道'
  } else if (type === 'track') {
    title = '移除包含 ' + x.clips.length + ' 个片段的轨道？'
    description = '其他轨道保留，可撤销。'
    fn = () => {
      const tracks = s.project.tracks.filter((t) => t.id !== x.id)
      change({ tracks })
      set({ focus: '', trackId: tracks[0].id })
      seek(Math.min(clock().time, duration(tracks)))
    }
    ok = '移除'
  } else if (type === 'remove') {
    title = '将「' + x.name + '」移到回收站？'
    description =
      '保留磁盘原文件、动作副本和缓存。可在' + (kind === 'actor' ? '角色管理' : '动作回收站') + '中恢复。'
    fn = () => mutate(kind, { id: x.id, archived: true }, '已移到回收站')
    ok = '移到回收站'
  } else if (type === 'replace') {
    title = '当前工程有未保存的更改'
    description = '继续切换会替换浏览器草稿。可先取消并按 Ctrl+S 保存。'
    fn = s.modal.fn
    ok = '放弃更改并切换'
  } else if (type === 'removeCategory') {
    title = '删除分类「' + x + '」？'
    description = x.includes(' / ')
      ? '分类内的动作保留并移回上级分类。'
      : '其下所有子分类将一并移除，动作保留并移到「未分类」。'
    fn = () => mutate('removeCategory', { name: x }, '分类已删除')
    ok = '删除分类'
  } else {
    title = '删除工程「' + x.name + '」？'
    description = '仅将工程文件移入本机 projects/trash 目录。'
    fn = async () => {
      await mutate('deleteProject', { id: x.id, rev: x.rev }, '已删除工程')
      if (x.id === s.file.id) set({ file: { name: s.file.name }, dirty: true })
    }
    ok = '删除工程'
  }
  return (
    <>
      <h3>{title}</h3>
      <p>{description}</p>
      <Actions
        danger
        ok={ok}
        onOk={async () => {
          await fn()
          close()
        }}
      />
    </>
  )
}
function Import({ s }) {
  const ref = useRef(null)
  return (
    <>
      <button className="import-zone" disabled={!!s.busy} onClick={() => ref.current.click()}>
        <Upload size={27} />
        <strong>选择或拖入动作文件</strong>
        <small>支持多个 .rigmotion · 单个不超过 64 MB</small>
      </button>
      <input
        hidden
        ref={ref}
        type="file"
        accept=".rigmotion"
        multiple
        onChange={(e) => {
          upload([...e.target.files])
          e.target.value = ''
        }}
      />
      <div className="import-options">
        <Btn className="box" icon={FolderSync} disabled={!!s.busy} onClick={() => obtain('sync')}>
          扫描 Maya 动作库
        </Btn>
        <Btn className="box" icon={FolderOpen} disabled={!!s.busy} onClick={() => obtain('folder')}>
          选择本机目录
        </Btn>
      </div>
      <p>按文件内容去重，原始曲线、切线和模式通道完整保留。新动作会依次生成各角色的预览缓存。</p>
    </>
  )
}
function Register({ s }) {
  return (
    <>
      <div className="callout row">
        <UserPlus />
        <strong>自定义人物绑定 · 单角色场景</strong>
      </div>
      <p>
        选择本机可信的 .ma 或 .mb 文件。场景内应有一套完整的自定义绑定、骨骼与蒙皮。请先在 Maya
        中保存需要的版本。
      </p>
      <p>
        系统会另开 Maya 后台进程读取已保存的文件，禁用场景脚本节点并跳过外部引用。不会保存改动到你的场景中。
      </p>
      {!s.lib.engine && <p className="warning">没有找到可用的 Maya，请配置本机后台程序。</p>}
      <Actions disabled={!s.lib.engine || !!s.busy} ok="选择角色文件" onOk={() => obtain('register')} />
    </>
  )
}
function Actors({ s }) {
  return (
    <>
      <div className="manage-list">
        {s.lib.characters.map((a) => (
          <div className="row" key={a.id}>
            <Thumb actor={a} width={110} height={96} />
            <div className="grow ellipsis">
              <b>{a.name}</b>
              <small>
                {a.group} · {a.archived ? '已移除' : a.ready ? a.clips.length + ' 个动作' : '等待生成'}
              </small>
            </div>
            {a.archived ? (
              <Btn
                icon={ArchiveRestore}
                onClick={() => mutate('actor', { id: a.id, archived: false }, '角色已恢复').catch(warn)}
              >
                恢复
              </Btn>
            ) : (
              <>
                <Btn icon={Edit3} title="角色详情" onClick={() => dialog('actor', { item: a })} />
                <Btn
                  icon={Trash2}
                  title="移除角色"
                  onClick={() => dialog('remove', { item: a, kind: 'actor' })}
                />
              </>
            )}
          </div>
        ))}
      </div>
      <Actions ok="添加角色" cancel="关闭" onOk={() => dialog('register')} />
    </>
  )
}
function Meta({ s, engine }) {
  const { type, item: x } = s.modal,
    isM = type === 'motion',
    a = actorOf(s)
  const [name, rename] = useState(x.name),
    [group, groupBy] = useState(isM ? x.category : x.group),
    [tags, tag] = useState(x.tags?.join(' ') || '')
  const [detail, info] = useState(null)
  useEffect(() => {
    let live = true
    const actor = isM ? a : x
    if (actor?.ready)
      rigFor(actor, isM ? [x.id] : [])
        .then((r) => {
          if (live) info(r)
        })
        .catch(warn)
    return () => {
      live = false
    }
  }, [])
  const model = detail?.model
  const facts = isM
    ? [
        ['源文件', x.original],
        ['帧范围', fmt(x.start) + ' – ' + fmt(x.start + x.frames) + ' f · ' + x.fps + ' fps'],
        ['原始数据', x.curves + ' 条曲线 · ' + x.keys + ' 个键 · ' + bytes(x.bytes)],
        [
          '切换帧',
          x.events.map((e) => fmt(e.time * x.fps + x.start) + ' f ' + e.key + ' → ' + e.value).join('，') ||
            '无',
        ],
        ['参考姿势', x.standard ? '系统标准姿势' : '文件记录的参考姿势'],
      ]
    : [
        ['源场景', x.scene],
        ['绑定版本', model?.version || '—'],
        [
          '模型',
          model
            ? model.bones.length +
              ' 根骨骼 · ' +
              model.meshes.length +
              ' 个模型 · ' +
              model.meshes.reduce((n, m) => n + m.triangles, 0) +
              ' 三角面'
            : '准备中',
        ],
        ['缓存', x.clips.length + ' 个动作 · 修订 ' + x.revision],
      ]
  const messages = isM ? detail?.clips[x.id]?.notes : model?.warnings
  async function submit() {
    const params = isM ? { category: group, tags: tags.split(/[\s，,]+/).filter(Boolean) } : { group }
    await mutate(type, { id: x.id, name, ...params }, '已保存修改')
    close()
  }
  return (
    <>
      <div className="row detail-form">
        <Thumb actor={isM ? a : x} motion={isM ? x : null} width={190} height={158} />
        <div className="grow">
          <Field label={isM ? '动作名称' : '角色名称'}>
            <input
              autoFocus
              maxLength={160}
              value={name}
              onChange={(e) => rename(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') submit().catch(warn)
              }}
            />
          </Field>
          <Field label={isM ? '分类' : '所属项目'}>
            {isM ? (
              <Select value={group} onChange={(e) => groupBy(e.target.value)}>
                {[
                  ...s.lib.categories
                    .filter((k) => !k.includes(' / '))
                    .flatMap((k) => [k, ...s.lib.categories.filter((c) => c.startsWith(k + ' / '))]),
                  '未分类',
                ].map((t) => (
                  <option key={t}>{t}</option>
                ))}
              </Select>
            ) : (
              <input maxLength={90} value={group} onChange={(e) => groupBy(e.target.value)} />
            )}
          </Field>
        </div>
      </div>
      {isM && (
        <Field label="标签">
          <input value={tags} onChange={(e) => tag(e.target.value)} placeholder="用空格分隔，例如 剧情 站立" />
        </Field>
      )}
      <dl className="facts">
        {facts.map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
      {!isM && x.stale && (
        <p className="warning">
          源场景已变化或不在原位置，仍可使用已有缓存。重新载入已修改的场景后，旧骨骼偏移和模型分件设置会重置。
        </p>
      )}
      {!!messages?.length && (
        <p className="warning">{Array.isArray(messages) ? messages.join(' / ') : String(messages)}</p>
      )}
      <Actions ok="保存修改" disabled={!name.trim() || !group.trim()} onOk={submit}>
        {x.archived ? (
          <Btn
            icon={ArchiveRestore}
            onClick={() => mutate(type, { id: x.id, archived: false }, '已恢复').then(close).catch(warn)}
          >
            恢复
          </Btn>
        ) : (
          <Btn icon={Trash2} className="danger" onClick={() => dialog('remove', { item: x, kind: type })}>
            移除
          </Btn>
        )}
        {!isM && !x.archived && (
          <Btn
            icon={RefreshCw}
            onClick={() => mutate('cache', { id: x.id, refresh: true }, '已提交更新').then(close).catch(warn)}
          >
            重载
          </Btn>
        )}
      </Actions>
    </>
  )
}

function Categories({ s }) {
  const [name, rename] = useState(''),
    [parent, group] = useState('')
  const tops = s.lib.categories.filter((k) => !k.includes(' / '))
  const sorted = tops.flatMap((k) => [k, ...s.lib.categories.filter((c) => c.startsWith(k + ' / '))])
  async function add() {
    await mutate('category', { name, parent })
    rename('')
  }
  return (
    <>
      <Field label="上级分类">
        <Select value={parent} onChange={(e) => group(e.target.value)}>
          <option value="">无 · 创建一级分类</option>
          {tops.map((k) => (
            <option key={k}>{k}</option>
          ))}
        </Select>
      </Field>
      <div className="row">
        <input
          autoFocus
          value={name}
          maxLength={44}
          placeholder="新的动作分类"
          onChange={(e) => rename(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') add().catch(warn)
          }}
        />
        <Btn className="primary" icon={Plus} disabled={!name.trim()} onClick={() => add().catch(warn)}>
          新建
        </Btn>
      </div>
      <div className="manage-list">
        {sorted.map((k) => (
          <div key={k} className={'row ' + (k.includes(' / ') ? 'sub' : '')}>
            <FolderOpen size={16} />
            <span className="grow">{k.split(' / ').at(-1)}</span>
            <span className="muted">
              {
                s.lib.motions.filter(
                  (x) => (x.category === k || x.category.startsWith(k + ' / ')) && !x.archived
                ).length
              }
            </span>
            <Btn icon={Trash2} title={'删除 ' + k} onClick={() => dialog('removeCategory', { item: k })} />
          </div>
        ))}
      </div>
    </>
  )
}
function Tasks({ s }) {
  const outputs = s.lib.jobs.filter((j) => j.kind === 'fbx' && j.status === 'done')
  return (
    <>
      <div className="row">
        <span className={'led ' + (s.lib.engine ? '' : 'warn')} />
        <b>{s.lib.engine ? '本机 Maya 后台可用' : '仅缓存浏览'}</b>
        <span className="grow" />
        {outputs.length > 1 && (
          <Btn className="box" icon={Download} onClick={() => bundle(outputs).catch(warn)}>
            打包已完成 FBX
          </Btn>
        )}
        <Btn icon={RefreshCw} title="刷新后台任务" onClick={() => refresh().catch(warn)} />
      </div>
      {!s.lib.jobs.length && <Blank icon={Activity} title="暂无后台任务" />}
      <div className="manage-list tasks">
        {s.lib.jobs.map((j) => (
          <div key={j.id}>
            <div className="row">
              {pending(j) ? (
                <LoaderCircle className="spin" size={17} />
              ) : j.status === 'failed' ? (
                <TriangleAlert size={17} className="warning" />
              ) : (
                <CheckCircle2 size={17} className="mint" />
              )}
              <b className="ellipsis grow">{j.name}</b>
              <span>{j.kind === 'preview' ? '预览' : 'FBX'}</span>
              <small>
                {{ done: '完成', running: '生成中', queued: '排队中', failed: '失败' }[j.status]} ·{' '}
                {Math.min(j.progress, j.total)}/{j.total}
              </small>
              {j.kind === 'fbx' && j.status === 'done' && (
                <Btn title={'下载 ' + j.name} icon={Download} onClick={() => output(j).catch(warn)} />
              )}
            </div>
            {pending(j) && <progress max={j.total} value={j.progress} />}
            {j.error && <p className="warning">{j.error}</p>}
          </div>
        ))}
      </div>
    </>
  )
}
function Projects({ s }) {
  const ref = useRef(null)
  const request = (fn) => (s.dirty ? dialog('replace', { fn }) : Promise.resolve().then(fn).catch(warn))
  async function importProject(file) {
    if (!file) return
    try {
      if (file.size > 8 * 1024 * 1024) throw new Error('工程文件过大')
      const doc = JSON.parse(await file.text())
      const p = validateProject(doc.data || doc, s.lib)
      request(() =>
        loadProject(
          p,
          { name: String(doc.name || file.name).slice(0, 90) },
          duration(p.tracks) ? 'edit' : 'library',
          true
        )
      )
    } catch (e) {
      warn(e)
    }
    ref.current && (ref.current.value = '')
  }
  return (
    <>
      <div className="row">
        <Btn icon={FilePlus} className="box" onClick={() => request(newProject)}>
          新建工程
        </Btn>
        <Btn icon={Upload} className="box" onClick={() => ref.current.click()}>
          导入工程
        </Btn>
        <input hidden ref={ref} type="file" accept=".json" onChange={(e) => importProject(e.target.files[0])} />
        <span className="grow" />
        <Btn icon={Save} className="primary" onClick={() => dialog('save', { copy: true })}>
          另存为
        </Btn>
      </div>
      <div className="manage-list projects">
        {s.lib.projects.map((x) => (
          <div className="row" key={x.id}>
            <button className="row grow" onClick={() => request(() => open(x.id))}>
              <Layers size={19} />
              <div className="grow ellipsis">
                <b>{x.name}</b>
                <small>
                  版本 {x.rev} · {date(x.updated)}
                </small>
              </div>
              {x.id === s.file.id && <small className="mint">当前</small>}
            </button>
            <Btn
              icon={Trash2}
              title={'删除工程 ' + x.name}
              onClick={() => dialog('removeProject', { item: x })}
            />
          </div>
        ))}
        {!s.lib.projects.length && (
          <Blank icon={FolderOpen} title="还没有已保存的工程">
            <small>按 Ctrl+S 将草稿保存到本机</small>
          </Blank>
        )}
      </div>
    </>
  )
}
function SaveDialog({ s }) {
  const [name, rename] = useState(
    s.modal.copy && s.file.id ? (s.file.name + ' 副本').slice(0, 90) : s.file.name
  )
  const submit = () => save(name, s.modal.copy)
  return (
    <>
      <Field label="工程名称">
        <input
          autoFocus
          maxLength={90}
          value={name}
          onFocus={(e) => e.target.select()}
          onChange={(e) => rename(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && name.trim()) submit()
          }}
        />
      </Field>
      <p>保存角色配对、重定向设置、模型显示和剪辑轨道。原始动作不会被改写。</p>
      <Actions ok="保存工程" disabled={!name.trim()} onOk={submit} />
    </>
  )
}
function Clip({ s }) {
  const c = s.modal.item,
    fps = s.project.fps,
    m = s.lib.motions.find((x) => x.id === c.motion)
  const [v, edit] = useState({
    start: +fmt(c.start * fps),
    in: +fmt(c.in * m.fps),
    out: +fmt(c.out * m.fps),
    rate: c.rate,
    fadeIn: +fmt(c.fadeIn * fps),
    fadeOut: +fmt(c.fadeOut * fps),
  })
  const fields = {
    start: '起始帧',
    rate: '播放倍率',
    in: '素材入点',
    out: '素材出点',
    fadeIn: '淡入帧数',
    fadeOut: '淡出帧数',
  }
  function submit() {
    if (
      Object.values(v).some((n) => n === '' || !Number.isFinite(+n) || +n < 0) ||
      +v.rate < 0.01 ||
      +v.rate > 100 ||
      +v.in >= +v.out ||
      +v.out > (m.frames || m.fps) + 0.01 ||
      +v.start > 1e6
    )
      throw new Error('请检查素材范围、起始帧和倍率')
    const next = {
      start: +v.start / fps,
      in: +v.in / m.fps,
      out: Math.min(m.duration || 1, +v.out / m.fps),
      rate: +v.rate,
      fadeIn: +v.fadeIn / fps,
      fadeOut: +v.fadeOut / fps,
    }
    if (next.fadeIn + next.fadeOut > length(next) + 1e-5) throw new Error('淡入和淡出合计超过片段时长')
    patchClip(c.id, next)
    seek(next.start)
    close()
  }
  return (
    <>
      <h3>{m.name}</h3>
      <p>
        素材入点与出点按源帧率 {m.fps} fps 计算，范围 0 – {fmt(m.frames || m.fps)} 帧。其余时间使用工程帧率{' '}
        {fps} fps。
      </p>
      <div className="clip-properties">
        {Object.entries(fields).map(([k, title]) => (
          <Field key={k} label={title}>
            <input
              type="number"
              min={k === 'rate' ? 0.01 : 0}
              step={k === 'rate' ? 0.05 : 1}
              value={v[k]}
              onChange={(e) => edit({ ...v, [k]: e.target.value })}
            />
          </Field>
        ))}
      </div>
      <Actions ok="应用修改" onOk={submit}>
        <Btn
          icon={Copy}
          onClick={() => {
            pasteClip(true)
            close()
          }}
        >
          创建副本
        </Btn>
      </Actions>
    </>
  )
}
function Export({ s, engine }) {
  const batch = s.modal.batch,
    edit = s.mode === 'edit',
    p = s.project,
    a = actorOf(s),
    m = motionOf(s)
  const selected = batch
    ? s.lib.motions.filter((m) => s.checked.includes(m.id))
    : edit
      ? s.lib.motions.filter((m) => p.tracks.some((t) => t.clips.some((c) => c.motion === m.id)))
      : m
        ? [m]
        : []
  const [format, select] = useState(edit && !batch ? 'project' : 'source')
  const [scope, range] = useState('motion')
  const [fps, rate] = useState([24, 25, 30, 48, 50, 60].includes(frameRate(s)) ? frameRate(s) : 60)
  const [from, start] = useState(0),
    [to, stop] = useState(Math.round(clipLength(s) * fps))
  const [name, rename] = useState((edit ? s.file.name : m?.name || '动作') + '_' + (a?.name || ''))
  const [busy, status] = useState('')
  const options = { source: '原始动作', ...(!batch ? { project: '剪辑工程' } : {}), fbx: '骨骼 FBX' }
  const limit = Math.round(clipLength(s) * fps)
  const notes = {
    source:
      '下载原始 .rigmotion，保留控制器关键帧、切线和模式通道。多动作将打包为 ZIP。该选项不包含网页剪辑和重定向调整。',
    project:
      '下载 .motion.json 工程文件，记录轨道、混合、目标角色和重定向设置。重新打开时需要同一库内的角色与原动作。',
    fbx: '仅导出当前目标角色的骨骼动画，按所选帧率采样。包含网页调整，不带蒙皮或控制器。请用「原始动作」保留可编辑曲线。',
  }
  async function submit() {
    if (format === 'source') {
      await original(selected)
      close()
      return
    }
    if (format === 'project') {
      download(
        new Blob([JSON.stringify({ name: s.file.name, data: p }, null, 2)], { type: 'application/json' }),
        s.file.name + '.motion.json'
      )
      close()
      return
    }
    if (!a?.ready || !s.lib.engine) throw new Error('FBX 需要本机 Maya 和已就绪的目标角色')
    if (
      !batch &&
      (!name.trim() ||
        from === '' ||
        to === '' ||
        +from > +to ||
        +to > limit ||
        +from < 0 ||
        !Number.isInteger(+from) ||
        !Number.isInteger(+to))
    )
      throw new Error('检查名称和帧范围')
    if (!selected.length && scope === 'motion') throw new Error('缺少要导出的片段')
    if (!batch && (engine.loading || !engine.rigs?.target)) throw new Error('请等待缓存加载完成')
    const src = s.lib.characters.find((b) => b.id === p.source)
    const cfg = p.tuning[a.id],
      required = cfg?.mode === 'ik' || Object.values(cfg?.rules || {}).some((r) => r !== 'skeleton')
    const check = (rigs) => {
      if (
        !rigs?.target ||
        rigs.target.missing.length ||
        (required && (!rigs.source || rigs.source.missing.length))
      )
        throw new Error('存在尚未生成缓存的动作或角色，请先完成缓存任务')
    }
    if (!batch && scope !== 'bind') check(engine.rigs)
    const jobs = []
    try {
      for (const item of batch ? selected : [m]) {
        const rigs = batch
          ? { target: await rigFor(a, [item.id]), source: required ? await rigFor(src, [item.id]) : null }
          : engine.rigs
        if (scope !== 'bind') check(rigs)
        const play =
          scope === 'bind'
            ? () => ({ pose: rigs.target.model.reference })
            : scope === 'pose'
              ? () => engine.play(clock().time)
              : player(rigs, p, batch ? 'library' : s.mode, item?.id)
        const title = batch
          ? (item.name + '_' + a.name).slice(0, 196)
          : name.trim() + (scope === 'motion' ? '' : scope === 'bind' ? '_参考骨架' : '_单帧')
        const result = await exportFBX({
          name: title,
          actor: a.id,
          rigs,
          play,
          fps,
          from: batch || scope !== 'motion' ? 0 : +from / fps,
          to: scope !== 'motion' ? 0 : batch ? item.duration : Math.min(+to / fps, clipLength(s)),
          onProgress: (n) => status('整理骨骼 ' + Math.round(n * 100) + '%'),
        })
        jobs.push(result.id)
      }
      if (jobs.length === 1) watchJob(jobs[0])
      else watchBatch(jobs)
      dialog('tasks')
      notice(
        jobs.length === 1
          ? '已提交 FBX，完成后自动下载'
          : '已提交 ' + jobs.length + ' 个 FBX，完成后自动下载 ZIP'
      )
    } finally {
      status('')
      await refresh()
    }
  }
  return (
    <>
      <Segments items={options} value={format} onChange={select} />
      <div className="export-summary">
        <div className="row">
          <Film size={18} />
          <strong className="ellipsis">
            {format === 'project'
              ? s.file.name
              : batch || (format === 'source' && edit)
                ? selected.length + ' 个原始动作'
                : edit
                  ? s.file.name
                  : m?.name || '未选择动作'}
          </strong>
          <span className="grow" />
          {format === 'fbx' && <span>{a?.name}</span>}
        </div>
        {format === 'source' && <p>{selected.map((x) => x.name + '.rigmotion').join('　')}</p>}
        {format === 'project' && (
          <p>
            {p.tracks.length} 条轨道 · {p.tracks.flatMap((t) => t.clips).length} 个片段 ·{' '}
            {duration(p.tracks).toFixed(2)} 秒
          </p>
        )}
      </div>
      {format === 'fbx' && (
        <>
          {!batch && (
            <Field label="文件名">
              <input value={name} maxLength={160} onChange={(e) => rename(e.target.value)} />
            </Field>
          )}
          {!batch && (
            <Field label="导出内容">
              <Select
                value={scope}
                onChange={(e) => {
                  range(e.target.value)
                  start(0)
                  stop(limit)
                }}
              >
                <option value="motion">完整动画或指定帧段</option>
                <option value="pose">当前姿势 · 单帧</option>
                <option value="bind">主骨架 · 系统参考姿势</option>
              </Select>
            </Field>
          )}
          {scope === 'motion' && (
            <Field label="采样帧率">
              <Select
                value={fps}
                onChange={(e) => {
                  rate(+e.target.value)
                  start(0)
                  stop(Math.round(clipLength(s) * +e.target.value))
                }}
              >
                {[24, 25, 30, 48, 50, 60].map((f) => (
                  <option key={f} value={f}>
                    {f} fps
                  </option>
                ))}
              </Select>
            </Field>
          )}
          {!batch && scope === 'motion' && (
            <Field label="导出范围">
              <div className="row grow">
                <input
                  aria-label="导出起点"
                  type="number"
                  min={0}
                  max={limit}
                  value={from}
                  onChange={(e) => start(e.target.value)}
                />
                至
                <input
                  aria-label="导出终点"
                  type="number"
                  min={0}
                  max={limit}
                  value={to}
                  onChange={(e) => stop(e.target.value)}
                />
                <small>共 {limit + 1} 帧</small>
              </div>
            </Field>
          )}
        </>
      )}
      <p className={format === 'fbx' ? 'warning' : ''}>
        {format === 'fbx' && scope !== 'motion'
          ? '导出目标角色的静态骨架，单位厘米。参考姿势不含项目内的偏移调整。'
          : notes[format]}
      </p>
      {busy && <p>{busy}</p>}
      <Actions
        ok={format === 'fbx' ? '生成 FBX' : '下载' + options[format]}
        onOk={submit}
        disabled={format !== 'project' && !(format === 'fbx' && scope !== 'motion') && !selected.length}
      />
    </>
  )
}

function Help() {
  return (
    <>
      <h3>动序 · Motion Studio 1.0</h3>
      <p>
        添加自定义绑定的 Maya 单角色场景，导入
        .rigmotion。单击动作切换预览，双击加入剪辑，右键管理资产。橙色菱形代表肢体模式切换。
      </p>
      <p>
        重定向页左侧选择源和目标。原绑定求解独立读取每个角色的动画。手动重定向参数仅影响当前目标。原地显示与透明度只影响视口。
      </p>
      <p>
        将动作拖到同一轨道，重叠部分自动混合。上方第一轨铺底，下方轨道按遮罩和权重覆盖。拖动两端裁切，开启缩放后拖动两端变速。双击片段可精确输入帧数。
      </p>
      <dl className="facts">
        {[
          ['视图', '左键旋转 · 右键或中键平移 · 滚轮缩放'],
          ['F / B', '聚焦整段 / 显示骨骼'],
          ['Space / ← →', '播放暂停 / 逐帧'],
          ['Home / End', '跳到首帧 / 末帧'],
          ['Ctrl F / S', '搜索动作 / 保存工程'],
          ['Ctrl Z / Y', '撤销 / 重做'],
          ['C / R', '切开片段 / 切换变速模式'],
          ['Ctrl C / V / D', '复制 / 粘贴 / 创建副本'],
          ['Delete / Alt', '删除片段 / 拖动时临时关闭吸附'],
        ].map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{v}</dd>
          </div>
        ))}
      </dl>
    </>
  )
}
const pages = {
  report: Report,
  register: Register,
  actors: Actors,
  actor: Meta,
  motion: Meta,
  tasks: Tasks,
  import: Import,
  projects: Projects,
  categories: Categories,
  clip: Clip,
  save: SaveDialog,
  export: Export,
  help: Help,
}
export function Dialogs({ s, engine }) {
  const type = s.modal.type,
    Body = pages[type] || Confirm
  useEffect(() => {
    tick({ playing: false })
  }, [])
  return (
    <div
      className="backdrop"
      onPointerDown={(e) => {
        if (e.target === e.currentTarget && !s.busy) close()
      }}
    >
      <div role="dialog" aria-modal="true" aria-label={names[type]} className={'modal ' + type}>
        <div className="modal-head">
          <h2>{names[type]}</h2>
          <Btn title="关闭" icon={X} onClick={close} />
        </div>
        <div className="modal-body">
          <Body s={s} engine={engine} />
        </div>
      </div>
    </div>
  )
}
