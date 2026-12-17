import { create } from 'zustand'
import { action, get, post, clearActor, clearMotion, output, bundle, sourceFile } from './api.js'
import { blank, track, fragment, uid, validateProject, slice, duration, end, snap } from './sequence.js'
import { newTuning, clamp } from './pose.js'

export const useClock = create(() => ({ time: 0, playing: false, loop: true, speed: 1 }))
export const clock = useClock.getState
export const tick = useClock.setState
export const seek = (time, pause = true) =>
  tick({ time: Math.max(0, time), ...(pause ? { playing: false } : {}) })
export const useStudio = create(() => ({
  lib: null,
  project: blank(),
  file: { name: '未命名工程' },
  dirty: false,
  mode: 'library',
  focus: '',
  trackId: '',
  clipboard: null,
  rest: false,
  originalPose: false,
  bone: 0,
  view: {
    compare: true,
    spacing: 135,
    opacity: 1,
    grid: true,
    bones: false,
    shadow: true,
    fixed: false,
    style: 'material',
    left: true,
    right: true,
  },
  history: [],
  future: [],
  modal: null,
  msg: null,
  context: null,
  stamp: 0,
  checked: [],
  busy: '',
  pick: '',
  fault: '',
  snap: true,
  scale: false,
  zoom: 1,
}))
export const state = useStudio.getState
// Pose inspection belongs to the viewport, independent of the current actor.
// Explicit playback, Escape and reference editing still exit the original pose.
export const set = (patch) =>
  useStudio.setState(Object.hasOwn(patch, 'rest') ? { originalPose: false, ...patch } : patch)
export const view = (options) => set((s) => ({ view: { ...s.view, ...options } }))
export const dialog = (type, props = {}) =>
  set({ modal: type ? { type, ...props } : null, context: null, ...(type ? { msg: null } : {}) })
export const menu = (event, type, item) => {
  event.stopPropagation()
  event.preventDefault()
  set({ context: { type, item, x: event.clientX, y: event.clientY } })
}
export const warn = (e) => notice(e?.message || String(e), true)
let hide
export function notice(text, error = false) {
  clearTimeout(hide)
  set({ msg: { text, error } })
  hide = setTimeout(() => set({ msg: null }), error ? 8200 : 3300)
}
export async function sendToMaya(motion) {
  await post('maya/send', { id: motion.id })
  notice('已发送「' + motion.name + '」。在 Maya 的「动序」面板确认导入。')
}
export const motionOf = (s) => s.lib?.motions.find((m) => m.id === s.project.selected)
export const actorOf = (s) => s.lib?.characters.find((a) => a.id === s.project.actor)
export const sourceOf = (s) => s.lib?.characters.find((a) => a.id === s.project.source)
export const currentClip = (s) => s.project.tracks.flatMap((t) => t.clips).find((c) => c.id === s.focus)
export const clipLength = (s) => (s.mode === 'edit' ? duration(s.project.tracks) : motionOf(s)?.duration || 0)
export const frameRate = (s) => (s.mode === 'edit' ? s.project.fps : motionOf(s)?.fps || s.project.fps)
export const showsOriginal = (s) =>
  s.rest && s.originalPose && s.mode !== 'retarget' && !!actorOf(s)?.ready

export function toggleActorPose(original = false) {
  const s = state()
  const actor = actorOf(s)
  if (!actor?.ready) return
  const showing = original ? showsOriginal(s) : s.rest && !showsOriginal(s)
  tick({ playing: false })
  set({ rest: !showing, originalPose: original && !showing })
}

export function togglePlay() {
  const s = state()
  if (s.rest) set({ rest: false })
  if (clock().playing) tick({ playing: false })
  else if (clipLength(s) > 0)
    tick({ time: clock().time >= clipLength(s) - 1e-6 ? 0 : clock().time, playing: true })
  else notice(s.mode === 'edit' ? '先将动作拖到轨道或点击「添加动作」' : '请选择有动画的动作')
}
export function step(n) {
  const s = state(),
    fps = frameRate(s)
  const frame = clock().time * fps
  const first = n < 0 ? Math.ceil(frame - 1e-7) : Math.floor(frame + 1e-7)
  seek(clamp((first + n) / fps, 0, clipLength(s)))
}
let raf = 0
export function playLoop() {
  let prev = 0
  const animate = (stamp) => {
    raf = requestAnimationFrame(animate)
    const { playing, time, speed, loop } = clock()
    const s = state()
    const end = loop && s.mode !== 'edit' ? motionOf(s)?.canonical?.loopEnd : null
    const len = playing ? (end ?? clipLength(s)) : 0
    if (playing && prev) {
      const t = time + Math.min(0.25, (stamp - prev) / 1000) * speed
      if (t > len) len && loop ? tick({ time: t % len }) : seek(len)
      else tick({ time: t })
    }
    prev = stamp
  }
  raf = requestAnimationFrame(animate)
  return () => cancelAnimationFrame(raf)
}

const draftKey = 'motionstudio.v1.draft'
let timer,
  group = null
export function stash() {
  const { project, file, mode, dirty } = state()
  if (!state().lib) return
  try {
    localStorage.setItem(draftKey, JSON.stringify({ project, file, mode, dirty }))
  } catch {
    notice('浏览器草稿空间不足，请保存到本机工程', true)
  }
}
function schedule() {
  clearTimeout(timer)
  timer = setTimeout(stash, 300)
}
export function change(patch, join = '') {
  const s = state(),
    old = s.project
  const next = typeof patch === 'function' ? patch(old) : { ...old, ...patch }
  if (old === next) return
  if (next.hidden !== old.hidden || next.tuning !== old.tuning) {
    const actor = actorOf(s)
    if (actor) next.revisions = { ...old.revisions, [actor.id]: actor.revision }
  }
  const merge = join && group?.join === join && performance.now() - group.time < 550
  group = { join, time: performance.now() }
  set({ project: next, history: merge ? s.history : [...s.history.slice(-68), old], future: [], dirty: true })
  schedule()
}
export function restoreHistory(undo = true) {
  const s = state(),
    from = undo ? 'history' : 'future',
    to = undo ? 'future' : 'history'
  if (!s[from].length) return
  const project = s[from].at(-1)
  group = null
  set({
    project,
    [from]: s[from].slice(0, -1),
    [to]: [...s[to], s.project],
    dirty: true,
    rest: false,
    focus: '',
  })
  seek(Math.min(clock().time, clipLength(state())))
  schedule()
}
export function tuning(patch, join = '') {
  const { actor, tuning } = state().project
  if (!actor) return
  const t = tuning[actor] || newTuning()
  change({ tuning: { ...tuning, [actor]: { ...t, ...patch } } }, join)
}
export function chooseActor(id, src = false) {
  const { project: p } = state()
  if ((src && p.actor === id) || (!src && p.source === id)) change({ actor: p.source, source: p.actor })
  else change({ [src ? 'source' : 'actor']: id })
  set({ bone: 0, context: null })
}
export function switchMode(mode) {
  const s = state()
  if (s.mode === mode) return
  const edit = mode === 'edit' || s.mode === 'edit'
  set({ mode, context: null, rest: false })
  if (edit) seek(0)
  schedule()
}
export function pickMotion(id, play = false) {
  const s = state()
  set({ project: { ...s.project, selected: id }, rest: false, context: null })
  if (s.mode !== 'edit') {
    if (play && window.innerWidth <= 965) view({ right: false })
    tick({ time: 0, playing: play || clock().playing })
  }
  schedule()
}
export function newProject() {
  const s = state()
  const p = blank(s.project.actor, s.project.source, s.project.selected)
  loadProject(p, { name: '未命名工程' }, 'library', false)
}
function checkActorEdits(project, lib) {
  // Mesh and joint overrides are indexed by the geometry revision. Never
  // replay old indices onto a different skeleton after a file replacement.
  let out = project
  const changed = []
  for (const actor of lib.characters) {
    const id = actor.id,
      old = out.revisions?.[id]
    if (!old || old === actor.revision) continue
    const hidden = { ...out.hidden },
      tuning = { ...out.tuning }
    delete hidden[id]
    if (tuning[id]) tuning[id] = { ...tuning[id], rules: {}, pose: {} }
    out = { ...out, hidden, tuning, revisions: { ...out.revisions, [id]: actor.revision } }
    changed.push(actor.name)
  }
  if (changed.length) notice(changed.join('、') + ' 的绑定文件已更新，本次打开已重置旧骨骼和分件设置。', true)
  return out
}
export function loadProject(p, file, mode = 'edit', dirty = false) {
  validateProject(p, state().lib)
  const checked = checkActorEdits(p, state().lib)
  if (checked !== p) {
    p = checked
    dirty = true
  }
  group = null
  set({
    project: p,
    file,
    dirty,
    mode,
    focus: '',
    trackId: p.tracks[0].id,
    rest: false,
    bone: 0,
    modal: null,
    context: null,
    history: [],
    future: [],
    zoom: 1,
    checked: [],
    clipboard: null,
  })
  seek(0)
  schedule()
}
let saving = false
export async function save(name, copy = false) {
  const { project, file } = state()
  if (!file.id && !name) return dialog('save')
  if (saving) return
  saving = true
  try {
    const result = await action('save', { ...(!copy ? file : {}), name: name || file.name, data: project })
    if (state().file === file) {
      set({ file: result, dirty: state().project !== project, modal: null })
      stash()
    }
    await refresh()
    notice('已保存「' + result.name + '」 · 版本 ' + result.rev)
  } catch (e) {
    warn(e)
  } finally {
    saving = false
  }
}
export async function open(id) {
  const { data, ...file } = await get('project/' + id)
  loadProject(data, file, duration(data.tracks) ? 'edit' : 'library')
}
export const pending = (j) => j.status === 'queued' || j.status === 'running'
let seq = 0
const auto = new Set(),
  batches = new Set()
export function watchBatch(ids) {
  batches.add(ids)
}
export function watchJob(id) {
  auto.add(id)
}
export async function refresh(boot = false) {
  const n = ++seq
  const lib = await get('library')
  if (n !== seq) return
  const old = state()
  if (boot || !old.lib) {
    const active = lib.characters.filter((a) => !a.archived)
    const actor = active.find((a) => a.ready) || active[0]
    const other = active.find((a) => a.id !== actor?.id)
    const m = lib.motions.filter((m) => !m.archived).sort((a, b) => b.duration - a.duration)[0]
    const project = blank(actor?.id, other?.id, m?.id)
    set({ lib, project, fault: '', trackId: project.tracks[0].id })
    try {
      const d = JSON.parse(localStorage.getItem(draftKey))
      if (d?.project) {
        validateProject(d.project, lib)
        if (d.file?.id && !d.dirty) {
          const fresh = lib.projects.find((f) => f.id === d.file.id)
          if (!fresh) throw new Error('工程已移至回收站')
          if (fresh.rev !== d.file.rev) d.project = (await get('project/' + fresh.id)).data
          d.file = fresh
        }
        loadProject(
          d.project,
          d.file,
          ['edit', 'library', 'retarget'].includes(d.mode) ? d.mode : 'library',
          d.dirty
        )
        if (d.dirty) notice('已恢复上次未保存的草稿')
      }
    } catch (e) {
      notice('上次草稿无法恢复 · ' + e.message, true)
    }
    return
  }
  let stamp = old.stamp
  for (const job of lib.jobs) {
    const before = old.lib.jobs.find((x) => x.id === job.id)
    if (pending(job)) continue
    if (job.kind === 'preview' && (!before || pending(before))) {
      clearActor(job.actor)
      stamp++
      if (job.status === 'done') notice('已生成「' + job.name + '」的角色预览')
    }
    if (job.status === 'failed' && (!before || pending(before)))
      notice(job.name + ' 处理失败，请查看任务列表', true)
    if (auto.delete(job.id) && job.status === 'done') output(job).catch(warn)
  }
  for (const ids of batches) {
    const group = ids.map((id) => lib.jobs.find((j) => j.id === id))
    if (group.some((j) => j && pending(j))) continue
    batches.delete(ids)
    const files = group.filter((j) => j?.status === 'done')
    if (files.length < ids.length) notice('部分导出失败，请打开后台任务查看', true)
    if (files.length) bundle(files).catch(warn)
  }
  // Purged content can be reimported under the same ID. Invalidate only
  // affected previews and undo entries, including changes from other tabs.
  const removedMotions = new Set(old.lib.motions.map(x => x.id))
  const removedActors = new Set(old.lib.characters.map(x => x.id))
  for (const x of lib.motions) removedMotions.delete(x.id)
  for (const x of lib.characters) removedActors.delete(x.id)
  const purged = removedMotions.size || removedActors.size
  for (const id of removedMotions) clearMotion(id)
  for (const id of removedActors) clearActor(id)
  const valid = p => !removedActors.has(p.actor) && !removedActors.has(p.source) &&
    !removedMotions.has(p.selected) && !p.tracks.some(t => t.clips.some(c => removedMotions.has(c.motion)))
  const a = lib.characters.filter((a) => !a.archived),
    project = old.project
  const next = { ...project }
  if (!a.some((x) => x.id === project.actor)) next.actor = a[0]?.id || ''
  if (!a.some((x) => x.id === project.source && x.id !== next.actor))
    next.source = a.find((x) => x.id !== next.actor)?.id || ''
  if (!lib.motions.some((x) => x.id === project.selected && !x.archived))
    next.selected = lib.motions.find((m) => !m.archived)?.id || ''
  const changed = ['actor', 'source', 'selected'].some((k) => next[k] !== project[k])
  if (!next.actor && old.rest) set({ rest: false })
  if (removedActors.size) {
    for (const key of ['hidden', 'tuning', 'revisions']) {
      if (!next[key]) continue
      next[key] = { ...next[key] }
      for (const id of removedActors) delete next[key][id]
    }
  }
  const current = changed || removedActors.size ? next : project
  const validated = checkActorEdits(current, lib)
  const replaced = validated !== current
  set({
    lib,
    stamp,
    project: validated,
    fault: '',
    ...(purged ? {
      history: old.history.filter(valid),
      future: old.future.filter(valid),
      checked: old.checked.filter(id => !removedMotions.has(id)),
      clipboard: removedMotions.has(old.clipboard?.motion) ? null : old.clipboard,
    } : {}),
    ...(replaced ? { dirty: true, bone: 0, history: [], future: [] } : {}),
  })
  if (replaced || changed || purged) schedule()
}
export async function mutate(op, params = {}, msg = '') {
  const res = await action(op, params)
  await refresh()
  if (!res.cancelled && msg) notice(msg)
  return res
}
export async function obtain(op) {
  set({
    busy:
      op === 'sync'
        ? '正在扫描 Maya 动作库…'
        : '请在本机文件窗口中选择' + (op === 'register' ? '绑定场景' : '动作目录') + '…',
  })
  try {
    const res = await mutate(op)
    if (res.cancelled) return
    if (op === 'register') {
      chooseActor(res.id)
      notice('角色已登记，后台将生成模型和动作缓存')
    } else {
      notice(
        '新增 ' + res.added + ' 个动作' + (res.warnings.length ? ' · ' + res.warnings.join(' / ') : ''),
        !!res.warnings.length
      )
    }
    dialog(null)
  } catch (e) {
    warn(e)
  } finally {
    set({ busy: '' })
  }
}
export async function mapFBX(files, record) {
  try {
    set({ busy: '正在读取 FBX 骨架…' })
    const file = record ? await sourceFile(record) : files[0]
    if (!file) return
    if (file.size > 64 * 1024 * 1024) throw new Error('单文件不能超过 64 MB')
    const info = await post('inspect-fbx', record ? { take: record.fbx.take } : null, file)
    dialog('fbxMap', { file, info, record, remaining: files.slice(1) })
  } catch (e) {
    warn(e)
  } finally {
    set({ busy: '' })
  }
}
export async function upload(files, mapping = null) {
  let added = 0,
    skipped = 0,
    issues = [],
    pending = [],
    first
  if (!files.length) return
  try {
    set({ busy: '正在读取动作…' })
    for (const file of files) {
      try {
        if (!/\.(rigmotion|fbx)$/i.test(file.name)) throw new Error('请选择 .rigmotion 或 .fbx 文件')
        if (file.size > 64 * 1024 * 1024) throw new Error('单文件不能超过 64 MB')
        set({ busy: (/\.fbx$/i.test(file.name) ? '正在转换为标准骨架动画 · ' : '正在读取动作 · ') + file.name })
        const res = await post('upload', mapping, file)
        if (res.added) added += res.count ?? 1
        else skipped++
        first ??= res.id
      } catch (e) {
        if (!mapping && e.mapping) pending.push(file)
        else issues.push(file.name + ' · ' + e.message)
      }
    }
    if (first) await post('prepare', {})
    await refresh()
    if (first) pickMotion(first)
    if (pending.length) await mapFBX(pending)
    else if (!issues.length) dialog(null)
    notice(
      '新增 ' +
        added +
        ' 个动作' +
        (skipped ? ' · ' + skipped + ' 个文件已存在' : '') +
        (pending.length ? ' · ' + pending.length + ' 个 FBX 需要指定骨骼' : '') +
        (issues.length ? ' / ' + issues.slice(0, 2).join(' / ') : ''),
      !!issues.length
    )
    return !issues.length
  } catch (e) {
    warn(e)
  } finally {
    set({ busy: '' })
  }
}

export function updateTrack(id, patch, group = '') {
  change((p) => ({ ...p, tracks: p.tracks.map((t) => (t.id === id ? { ...t, ...patch } : t)) }), group)
}
export function addTrack() {
  if (state().project.tracks.length >= 64) return notice('最多 64 条轨道')
  const row = track('upper')
  change((p) => ({ ...p, tracks: [...p.tracks, row] }))
  set({ trackId: row.id, focus: '' })
}
export function addClip(m, at, trackId) {
  if (!m) return notice('请先选择一个动作')
  const s = state(),
    p = s.project
  const row = p.tracks.find((t) => t.id === (trackId || s.trackId)) || p.tracks[0]
  const last = Math.max(0, ...row.clips.map(end))
  const time = at == null ? last : s.snap ? snap(at, p.fps) : Math.max(0, at)
  const c = fragment(m, time)
  const tracks = p.tracks.map((t) => (t !== row ? t : { ...t, clips: [...t.clips, c] }))
  change({ tracks, selected: m.id })
  set({ mode: 'edit', trackId: row.id, focus: c.id, rest: false, context: null })
  if (window.innerWidth <= 965) view({ right: false, left: false })
  seek(time)
}
export function selectClip(c, row) {
  set((s) => ({
    focus: c?.id || '',
    trackId: row.id,
    project: c ? { ...s.project, selected: c.motion } : s.project,
  }))
}
export function patchClip(id, patch, rowId, join = '') {
  const p = state().project
  const from = p.tracks.find((t) => t.clips.some((c) => c.id === id))
  if (!from) return
  const dest = p.tracks.find((t) => t.id === rowId) || from
  const c = from.clips.find((c) => c.id === id),
    next = { ...c, ...patch }
  change(
    {
      tracks: p.tracks.map((t) => {
        if (t === from && t === dest) return { ...t, clips: t.clips.map((v) => (v === c ? next : v)) }
        if (t === from) return { ...t, clips: t.clips.filter((v) => v !== c) }
        if (t === dest) return { ...t, clips: [...t.clips, next] }
        return t
      }),
    },
    join
  )
  if (from !== dest) set({ trackId: dest.id })
}
export function cut() {
  const s = state(),
    p = s.project,
    t = s.snap ? snap(clock().time, p.fps) : clock().time
  const cs = p.tracks
    .flatMap((row) => row.clips.map((c) => ({ row, c })))
    .filter(({ c }) => c.start < t && t < end(c))
  const { row, c } = cs.find((x) => x.c.id === s.focus) || cs.find((x) => x.row.id === s.trackId) || cs[0] || {}
  const pieces = c && slice(c, t)
  if (!pieces) return notice('请把播放头放在待切片段内部')
  updateTrack(row.id, { clips: row.clips.flatMap((o) => (o.id === c.id ? pieces : [o])) })
  set({ focus: pieces[1].id, trackId: row.id })
  seek(t)
}
export function removeClip() {
  const s = state()
  if (!currentClip(s)) return
  change({ tracks: s.project.tracks.map((t) => ({ ...t, clips: t.clips.filter((c) => c.id !== s.focus) })) })
  set({ focus: '', context: null })
  seek(Math.min(clock().time, clipLength(state())))
}
export function copyClip() {
  const c = currentClip(state())
  if (c) {
    set({ clipboard: c })
    notice('已复制片段，可在播放头位置粘贴')
  }
}
export function pasteClip(duplicate = false) {
  const s = state(),
    c = duplicate ? currentClip(s) : s.clipboard
  if (!c) return
  const row = s.project.tracks.find((t) => t.id === s.trackId) || s.project.tracks[0]
  const pos = duplicate ? end(c) : clock().time
  const next = { ...c, id: uid(), start: s.snap ? snap(pos, s.project.fps) : pos }
  updateTrack(row.id, { clips: [...row.clips, next] })
  selectClip(next, row)
  seek(next.start)
}
