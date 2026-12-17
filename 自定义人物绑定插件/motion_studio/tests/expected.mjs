// Reconstruct the same timeline outside the UI for numerical FBX re-import checks.
import fs from 'node:fs/promises'
import path from 'node:path'
import { gunzipSync } from 'node:zlib'
import { setupModel } from '../src/pose.js'
import { player, duration, validateProject } from '../src/sequence.js'
import { decode, pack } from '../src/api.js'
const root = process.env.MOTION_STUDIO_TEST
if (!root) throw new Error('Expected a disposable catalog')
const read = async (file, gzip = false) => {
  const bytes = await fs.readFile(path.join(root, file))
  return JSON.parse(gzip ? gunzipSync(bytes) : bytes)
}
const db = await read('library.json')
const lib = { motions: Object.values(db.motions), characters: Object.values(db.characters) }
const { data } = await read('project.json')
validateProject(data, lib)
async function make(key) {
  const r = db.characters[key]
  if (!r) return null
  const base = 'actors/' + r.id + '/' + r.revision + '/'
  const model = setupModel(await read(base + 'model.json.gz', true))
  const clips = {}
  for (const c of data.tracks.flatMap((t) => t.clips)) {
    const meta = db.motions[c.motion].canonical
    const suffix = meta?.rotationRepairs ? '.' + meta.sha256.slice(0, 16) : ''
    const clip = await read(base + c.motion + (meta ? '.' + meta.format + '.stride3' + suffix : '') + '.gz', true)
    clip.values = decode(clip.values)
    clips[c.motion] = clip
  }
  return { model, clips }
}
const target = await make(data.actor),
  source = await make(data.source)
const play = player({ target, source }, data, 'edit')
const len = duration(data.tracks)
const stride = target.model.bones.length * 10
const fps = data.fps,
  frames = Math.round(len * fps) + 1
const values = new Float32Array(frames * stride)
for (let i = 0; i < frames; i++) values.set(play(Math.min(i / fps, len)).pose, i * stride)
await fs.writeFile(
  path.join(root, 'expected.json'),
  JSON.stringify({ bones: target.model.bones, fps, frames, values: pack(values) })
)
console.log(frames, 'frames', stride / 10, 'bones', len.toFixed(3), 'seconds')
