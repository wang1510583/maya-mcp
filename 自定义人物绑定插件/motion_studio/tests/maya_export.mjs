// Run with MOTION_STUDIO_TEST pointing to an isolated catalog on port 8792.
// Only the simulated receivers below may be online. Never connect to Maya.
import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import { setTimeout as wait } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'
import { decode } from '../src/api.js'
import { setupModel } from '../src/pose.js'
import { player, end, duration } from '../src/sequence.js'

const server = 'http://127.0.0.1:8792'
assert.ok(process.env.MOTION_STUDIO_TEST, 'Expected a disposable catalog')
const root = await fs.realpath(process.env.MOTION_STUDIO_TEST)
const live = fileURLToPath(new URL('../.local', import.meta.url))
assert.notEqual(root.toLowerCase(), (await fs.realpath(live).catch(() => live)).toLowerCase())
const service = JSON.parse(await fs.readFile(path.join(root, 'service.json')))
assert.equal(service.port, 8792)
async function request(route, data) {
  const res = await fetch(server + '/api/' + route, {
    redirect: 'error',
    ...(data && {
      method: 'POST',
      headers: { 'X-Studio': '1', 'Content-Type': 'application/json' },
      body: JSON.stringify(data),
    }),
  })
  const result = await res.json()
  assert.ok(res.ok, route + ' ' + result.error)
  return result
}
assert.equal((await request('health')).pid, service.pid)
const targets = async () => (await request('maya/targets')).sessions
assert.deepEqual(await targets(), [], 'Use an empty, isolated server without real receivers')
const lib = await request('library')
const original = lib.motions.find((m) => m.name === '02' && !m.archived)
assert.ok(original && !original.fbx, 'Expected the native 02 fixture')

const token = () => randomBytes(16).toString('hex')
function receiver(name, pid) {
  const rigs = ['left', 'right'].map((s) => ({ id: token(), name: name + '_' + s + ':character_rig' }))
  return {
    client: token(), pid, version: '1.32.0', scene: name + '.mb', rigs, selected: rigs[0].id, busy: false,
  }
}
const a = receiver('QA_A', 18801)
const b = receiver('QA_B', 18802)
const heartbeat = (info) => request('maya/heartbeat', info)
const browser = await chromium.launch({
  executablePath: process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe',
  headless: true,
  args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--disable-gpu-sandbox'],
})
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' })
const errors = []
page.on('pageerror', (e) => errors.push(e.message))
await page.route('**/*', (route) => {
  const url = new URL(route.request().url())
  if (url.origin === server || ['blob:', 'data:'].includes(url.protocol)) return route.continue()
  errors.push('External request ' + url.origin)
  return route.abort()
})
page.setDefaultTimeout(15000)
const modal = page.locator('.modal.export')
const submit = modal.locator('.modal-actions').getByRole('button', { name: '导出到 Maya', exact: true })
const field = (label) => modal.getByLabel(label, { exact: true })
async function openExport() {
  if (await modal.isVisible()) await modal.getByTitle('关闭', { exact: true }).click()
  await page.locator('.loading').waitFor({ state: 'hidden' })
  await page.getByTitle('导出', { exact: true }).click()
  await modal.locator('.segments').getByText('导出到 Maya', { exact: true }).click()
}
async function select(label, text) {
  const control = field(label)
  const option = control.locator('option').filter({ hasText: text }).first()
  await option.waitFor({ state: 'attached' })
  await control.selectOption(await option.getAttribute('value'))
}
async function send(kind, status, message) {
  const scene = (await heartbeat(b)).session
  const rig = b.rigs[1].id
  await select('Maya 场景', b.scene)
  await select('目标绑定', b.rigs[1].name)
  assert.equal(await field('传递内容').inputValue(), kind)
  await field('起始位置').selectOption('current')
  await page.screenshot({ path: path.join(root, 'maya_' + kind + '.png') })
  const sessions = await targets()
  assert.ok(sessions.every((s) => [a.scene, b.scene].includes(s.scene)))
  const response = page.waitForResponse(server + '/api/maya/deliver')
  let confirmation
  page.once('dialog', async (d) => {
    confirmation = d.message()
    await d.accept()
  })
  await submit.click()
  const res = await response
  assert.ok(confirmation, 'Missing overwrite confirmation')
  const body = res.request().postDataJSON()
  assert.equal(body.session, scene)
  assert.equal(body.rig, rig)
  assert.equal(body.kind, kind)
  assert.equal(body.start, 'current')
  const ack = await res.json()
  assert.equal(ack.status, 'queued', ack.error)
  assert.ok(!(await heartbeat(a)).job, 'Wrong Maya instance received the task')
  const { job } = await heartbeat(b)
  assert.equal(job.id, ack.id)
  assert.equal(job.rig, rig)
  assert.equal(job.kind, kind)
  assert.equal(job.start, 'current')
  const id = job.id
  const client = b.client
  await request('maya/claim', { client, id, rig })
  assert.ok(!(await heartbeat(b)).job, 'Claimed task delivered twice')
  await request('maya/complete', { client, id, status, message })
  await page.getByText(message, { exact: false }).first().waitFor()
  assert.equal((await request('maya/delivery/' + id)).status, status)
  if (kind === 'original') {
    assert.equal(job.motion, original.id)
    assert.equal(body.motion, original.id)
    assert.ok(!body.mix)
  } else {
    assert.deepEqual(job.times, body.mix.keys.map((i) => body.mix.times[i]))
    await fs.writeFile(path.join(root, 'mix_request.json'), JSON.stringify(body.mix))
    await fs.writeFile(path.join(root, 'maya_delivery.json'), JSON.stringify(body))
  }
  return body
}

// Check the transmitted samples against playback of the unsaved project,
// including times inside the overlap, before any Maya-side retargeting.
async function checkMix(mix, project) {
  assert.equal(mix.actor, project.actor)
  const cached = (path) => page.evaluate(async (url) => (await fetch('/api/' + url)).json(), path)
  const model = setupModel(await cached('actor/' + project.actor))
  const [first, second] = project.tracks[0].clips
  assert.ok(second.start > first.start && second.start < end(first))
  const clips = {}
  for (const id of [first.motion, second.motion]) {
    const clip = await cached('preview/' + project.actor + '/' + id)
    clips[id] = { ...clip, values: decode(clip.values) }
  }
  const sample = player({ target: { model, clips } }, project, 'edit')
  const values = decode(mix.values)
  const stride = model.bones.length * 10
  assert.equal(values.length, stride * mix.times.length)
  assert.equal(mix.times[0], 0)
  assert.ok(Math.abs(mix.times.at(-1) - duration(project.tracks)) < 1e-5)
  let blended = 0
  let worst = 0
  for (const [i, time] of mix.times.entries()) {
    if (time > second.start && time < Math.min(end(first), end(second))) blended++
    const { pose } = sample(time)
    for (let j = 0; j < stride; j++) worst = Math.max(worst, Math.abs(values[i * stride + j] - pose[j]))
  }
  assert.ok(blended > 0 && worst < 1e-5, JSON.stringify({ blended, worst }))
  console.log('PASS mixed preview', { samples: mix.times.length, keys: mix.keys.length, blended, worst })
}
let active = false
let loop
try {
  await page.goto(server)
  await page.locator('.asset[data-motion="02"]').click()
  await page.locator('.asset.selected[data-motion="02"]').waitFor()
  await openExport()
  await submit.waitFor()
  assert.ok(await submit.isDisabled())
  assert.match(await modal.innerText(), /未检测|未连接|未发现|打开.*动序/)
  await page.screenshot({ path: path.join(root, 'maya_offline.png') })
  active = true
  loop = (async () => {
    while (active) {
      await Promise.all([heartbeat(a), heartbeat(b)])
      await wait(800)
    }
  })().catch((e) => errors.push(e.message))
  await send('original', 'failed', 'QA 模拟绑定失效')
  console.log('PASS offline, discovery, routing, native clip and failure')
  if (await modal.isVisible()) await modal.getByTitle('关闭', { exact: true }).click()
  await page.locator('[data-tab="edit"]').click()
  await page.getByText('添加动作', { exact: true }).click()
  const first = page.locator('[data-clip="02"]')
  await first.waitFor()
  const x = Math.round((await first.boundingBox()).width * 0.62)
  await page.locator('.asset[data-motion="03"]').dragTo(page.locator('.lane').first(), {
    targetPosition: { x, y: 25 },
  })
  await page.locator('.crossfade').waitFor()
  await page.waitForFunction(() => JSON.parse(localStorage.getItem('motionstudio.v1.draft'))?.project.tracks[0].clips.length === 2)
  const { project } = await page.evaluate(() => JSON.parse(localStorage.getItem('motionstudio.v1.draft')))
  await openExport()
  const { mix } = await send('mix', 'done', 'QA 模拟剪辑已导入')
  await checkMix(mix, project)
  assert.deepEqual(errors, [])
} catch (error) {
  await page.screenshot({ path: path.join(root, 'maya_error.png') }).catch(() => {})
  console.error(await modal.innerText({ timeout: 500 }).catch(() => ''), errors)
  throw error
} finally {
  active = false
  await loop
  await Promise.allSettled([a, b].map(({ client }) => request('maya/bye', { client })))
  await browser.close()
}
