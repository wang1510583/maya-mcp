import { setupModel } from './pose.js'
import { tangentGuides } from './exportTangents.js'

async function request(url, options) {
  const res = await fetch('/api/' + url, options)
  if (res.status === 401 && typeof window !== 'undefined') {
    window.location.assign('/')
    throw new Error('访问密钥已失效，请重新登录。')
  }
  if (!res.ok) {
    const err = await res.json().catch(() => ({}))
    throw Object.assign(new Error(err.error || '服务请求失败 ' + res.status), { mapping: !!err.mapping })
  }
  return res
}
export const get = (url) => request(url).then((r) => r.json())
export const post = (url, body, file) =>
  request(url, {
    method: 'POST',
    headers: {
      'X-Studio': '1',
      ...(file ? { 'X-Filename': encodeURIComponent(file.name) } : { 'Content-Type': 'application/json' }),
      ...(file && body ? { 'X-FBX-Map': encodeURIComponent(JSON.stringify(body)) } : {}),
    },
    body: file || JSON.stringify(body),
  }).then((r) => r.json())
export const action = (op, params = {}) => post('action', { op, ...params })
export function decode(value, type = Float32Array) {
  if (Uint8Array.fromBase64) return new type(Uint8Array.fromBase64(value).buffer)
  const str = atob(value),
    bytes = new Uint8Array(str.length)
  for (let i = 0; i < str.length; i++) bytes[i] = str.charCodeAt(i)
  return new type(bytes.buffer)
}
export function pack(value) {
  const data = new Uint8Array(value.buffer, value.byteOffset, value.byteLength)
  if (data.toBase64) return data.toBase64()
  let raw = ''
  for (let i = 0; i < data.length; i += 16384) raw += String.fromCharCode(...data.subarray(i, i + 16384))
  return btoa(raw)
}
const cache = new Map()
function once(key, getter) {
  let job = cache.get(key)
  if (!job)
    job = getter().catch((e) => {
      cache.delete(key)
      throw e
    })
  cache.delete(key)
  cache.set(key, job)
  if (cache.size > 80) cache.delete(cache.keys().next().value)
  return job
}
export function clearActor(id) {
  for (const key of cache.keys()) if (key.startsWith(id + ':')) cache.delete(key)
}
export function clearMotion(id) {
  for (const key of cache.keys())
    if (key.endsWith(':' + id) || key.startsWith('standard:' + id + ':')) cache.delete(key)
}
export const modelFor = (a) =>
  once(a.id + ':' + a.revision, async () => {
    const m = setupModel(await get('actor/' + a.id))
    m.id = a.id
    m.revision = a.revision
    return m
  })
export const standardFor = (m) =>
  once('standard:' + m.id + ':' + (m.canonical?.sha256 || ''), async () => {
    const { model, clip } = await get('standard/' + m.id)
    if (clip.boneCount !== model.bones.length) throw new Error('标准骨架与动作不匹配')
    clip.values = decode(clip.values)
    if (clip.values.length !== clip.times.length * clip.boneCount * 10)
      throw new Error('标准动作数据不完整')
    return { model: setupModel({ ...model, id: 'standard' }), clip }
  })
export const clipFor = (a, id) =>
  once(a.id + ':' + a.revision + ':' + id, async () => {
    const data = await get('preview/' + a.id + '/' + id)
    data.values = decode(data.values)
    if (data.values.length !== data.times.length * data.boneCount * 10)
      throw new Error('动作缓存不完整，请重建')
    return data
  })
export async function rigFor(actor, ids) {
  if (!actor?.ready) return null
  const [model, ...data] = await Promise.all([
    modelFor(actor),
    ...ids.map((id) => (actor.clips.includes(id) ? clipFor(actor, id) : null)),
  ])
  const clips = {}
  data.forEach((clip, i) => {
    if (!clip) return
    if (clip.boneCount !== model.bones.length) throw new Error('骨架已改变，请刷新角色缓存')
    clips[ids[i]] = clip
  })
  return { model, clips, missing: ids.filter((id) => !clips[id]) }
}
export const safeName = (s) => (s || '动作').replace(/[\\/:*?"<>|]+/g, '_').slice(0, 165)
export function download(blob, name) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = safeName(name)
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 30000)
}
export const sourceName = (m) => safeName(m.name).slice(0, 154) + (m.fbx ? '.fbx' : '.rigmotion')
export async function sourceFile(m) {
  return new File([await (await request('motion/' + m.id)).blob()], m.original || sourceName(m))
}
export async function original(motions) {
  if (!motions.length) throw new Error('请先选择动作')
  if (motions.length === 1) {
    const m = motions[0]
    download(await (await request('motion/' + m.id)).blob(), sourceName(m))
    return
  }
  const { zipSync } = await import('fflate')
  const items = {}
  for (const m of motions) {
    let path = sourceName(m)
    if (items[path]) path = m.id + '_' + path
    items[path] = new Uint8Array(await (await request('motion/' + m.id)).arrayBuffer())
  }
  download(
    new Blob([zipSync(items, { level: 4 })], { type: 'application/zip' }),
    '原始动作_' + motions.length + '.zip'
  )
}
export async function output(job) {
  download(await (await request('output/' + job.id)).blob(), job.name + '.fbx')
}
export async function exportFBX({ name, actor, rigs, play, fps, from, to, onProgress, clip = rigs.target.clip }) {
  const frames = Math.round((to - from) * fps) + 1,
    stride = rigs.target.model.bones.length * 10
  if (frames > 36001 || frames * stride * 4 > 46 * 1024 * 1024)
    throw new Error('当前骨架的帧数据过大，请分段导出')
  if (!play || !frames || frames < 0) throw new Error('无效的导出范围')
  const values = new Float32Array(stride * frames)
  const guides = tangentGuides(clip, rigs.target.model, frames, fps, from, to, play, values.byteLength)
  for (let i = 0; i < frames; i++) {
    values.set(play(Math.min(to, from + i / fps)).pose, i * stride)
    guides?.capture(i)
    if (i % 100 === 0) {
      onProgress?.(i / frames)
      await new Promise((r) => setTimeout(r, 0))
    }
  }
  return post('fbx', { name, actor, fps, frames, values: pack(values), guides: guides?.payload(pack) })
}

export async function bundle(jobs) {
  if (!jobs.length) return
  const { Zip, ZipPassThrough } = await import('fflate')
  const pieces = [],
    names = new Set()
  const zip = new Zip((err, data) => {
    if (err) throw err
    pieces.push(data)
  })
  for (const job of jobs) {
    let name = safeName(job.name) + '.fbx'
    if (names.has(name.toLowerCase())) name = job.id + '_' + name
    names.add(name.toLowerCase())
    const file = new ZipPassThrough(name)
    zip.add(file)
    const stream = (await request('output/' + job.id)).body.getReader()
    while (true) {
      const { done, value } = await stream.read()
      if (done) break
      file.push(value)
    }
    file.push(new Uint8Array(), true)
  }
  zip.end()
  download(new Blob(pieces, { type: 'application/zip' }), '骨骼动画_' + jobs.length + '.zip')
}
