import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Film, LoaderCircle, Monitor, Send, TriangleAlert } from 'lucide-react'
import { Btn, Field, Select, Segments, Thumb } from './Common'
import { actorDownload } from './ActorFiles'
import { get, post } from './api'
import { composeMix } from './mayaMix'
import { duration } from './sequence'
import { actorOf, currentClip, motionOf, notice, dialog, showsOriginal } from './studio'

const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const firstRig = (scene) => scene.selected || (scene.rigs.length === 1 ? scene.rigs[0].id : '')

export default function MayaExport({ s }) {
  const edit = s.mode === 'edit'
  const [mode, setMode] = useState(s.modal.actorExport ? 'actor' : 'motion')
  const actor = actorOf(s)
  const character = mode === 'actor'
  const [pose, setPose] = useState(s.rest && !showsOriginal(s) ? 'initial' : 'original')
  const initial = pose === 'initial'
  const poseName = initial ? '初始姿态' : '原始姿态'
  const [kind, setKind] = useState(edit ? 'mix' : 'original')
  const [start, setStart] = useState('source')
  const [sessions, update] = useState(null)
  const [session, choose] = useState('')
  const [rig, bind] = useState('')
  const [feedback, show] = useState(null)
  const [offline, disconnect] = useState(false)
  const mounted = useRef(false)
  const panel = sessions?.find((item) => item.session === session)
  const target = panel?.rigs.find((item) => item.id === rig)
  const clips = s.project.tracks.flatMap((t) => (t.mute || !t.weight ? [] : t.clips))
  const focus = edit && currentClip(s)
  const motion = (focus && s.lib.motions.find((m) => m.id === focus.motion)) || motionOf(s)
  const mix = kind === 'mix'
  const title = mix ? s.file.name || '剪辑混合' : motion?.name
  const pending = feedback?.status === 'busy'
  const available = mix ? clips.length && actorOf(s)?.ready : motion && !motion.archived

  useEffect(() => {
    mounted.current = true
    let stopped = false
    let timer
    async function refresh() {
      try {
        const { sessions: list } = await get('maya/targets')
        if (stopped) return
        disconnect(false)
        update(list)
        if (!session && list.length === 1) {
          choose(list[0].session)
          bind(firstRig(list[0]))
        } else {
          const same = list.find((item) => item.session === session)
          if (same && !rig && firstRig(same)) bind(firstRig(same))
        }
      } catch {
        if (!stopped) {
          update([])
          disconnect(true)
        }
      }
      if (!stopped) timer = setTimeout(refresh, 1300)
    }
    refresh()
    return () => {
      mounted.current = false
      stopped = true
      clearTimeout(timer)
    }
  }, [session, rig])

  const busy = (message) => show({ status: 'busy', message })
  async function transfer() {
    if (!panel || panel.busy || pending || (character ? !actor?.originalFBX || !panel.sceneToken : !target || !available)) return
    const when = start === 'current' ? 'Maya 当前帧' : mix ? '第 0 帧' : '动作原始起点'
    const info = character ? '' : '将「' + title + '」从' + when + '导入 ' + panel.scene + ' 的 ' + target.name + '？'
    if (!window.confirm(character ?
      '将「' + actor.name + '」的' + poseName + ' FBX 和随附贴图导入 ' + panel.scene + '？\n' + (initial ? '将导出已保存的静态初始姿态，不含动作。' : '将保留原始文件及其动画。') + '不会重新绑定。FBX 导入可能无法完整撤销，请先保存场景，并只导入可信文件。' : info + '\n\n会替换对应控制器的整条曲线和静态值，包括播放范围外的键。可在 Maya 按 Ctrl+Z 撤销。')) return
    let submitted = false
    try {
      busy(character ? '正在准备' + poseName + ' FBX…' : '正在准备动作…')
      const request = { session, rig, kind, start }
      if (character) Object.assign(request,{kind:'character',rig:panel.sceneToken,start:'source',actor:actor.id,pose})
      else if (mix) request.mix = await composeMix(s, title, (p) => busy('正在计算剪辑混合 · ' + p + '%'))
      else request.motion = motion.id
      if (!mounted.current) return
      busy('等待 Maya 接收…')
      submitted = true
      const { id } = await post('maya/deliver', request)
      let result
      do {
        await delay(550)
        result = await get('maya/delivery/' + id)
        if (mounted.current) busy(result.message)
      } while (result.status === 'queued' || result.status === 'running')
      if (mounted.current) show(result)
      else notice(result.message, result.status !== 'done')
    } catch (e) {
      const message = e.message + (submitted && e instanceof TypeError ? '。请先检查 Maya 的导入结果再重试。' : '')
      if (mounted.current) show({ status: 'failed', message })
      else notice(message, true)
    }
  }

  const reason = offline ? '无法连接动序服务，请检查服务版本和登录状态。'
    : !sessions?.length ? s.lib.remote ? '未检测到这台电脑上的 Maya。请打开「动序 → 连接设置」，选择远程动作库，连接到当前网页地址。' : '未检测到 Maya。请在 Maya 中打开「动序」面板，连接后这里会自动更新。'
    : !panel ? '请选择已连接的 Maya 场景。'
    : character ? (!actor?.originalFBX ? '当前角色只有动序缓存。请关联该角色的原始 FBX 后再导出。' : !panel.sceneToken ?
      '当前插件只能接收动作。请在网页顶栏下载集成角色绑定，或直接下载所选姿态的 FBX 和贴图。' : panel.busy ? 'Maya 正忙，请稍后再试。' : '')
    : !panel.rigs.length ? '当前场景没有集成角色绑定。创建或打开绑定后将自动更新。'
    : !target ? '请选择要接收动作的绑定。'
    : panel.busy ? 'Maya 正在播放或处理其他操作，请稍后再试。'
    : !available ? mix ? '请检查剪辑轨道和预览角色缓存。' : '请先在动作库选择一条动作。'
    : ''
  const Icon = pending ? LoaderCircle : feedback?.status === 'done' ? CheckCircle2 : TriangleAlert
  return (
    <div className="maya-transfer">
      <Segments items={{motion:'导出动作',actor:'导出角色'}} value={mode} onChange={v=>{if(!pending){setMode(v);show(null)}}}/>
      {character ? <div className="actor-export">
        <div className="export-summary row">
          {actor && <Thumb actor={actor} width={148} height={120}/>}
          <div className="grow">
            <strong className="ellipsis">{actor?.name || '请先在角色库选择角色'}</strong>
            <p>{actor?.originalFBX ? actor.originalFBX+' · '+actor.textureCount+' 张贴图' : '仅有角色预览缓存'}</p>
          </div>
        </div>
        {!!actor?.missingTextures?.length && <details className="actor-source"><summary>缺少 {actor.missingTextures.length} 张贴图</summary>{actor.missingTextures.join('、')}</details>}
        {actor?.originalFBX && (
          <Field label="导出姿态">
            <Select aria-label="导出姿态" value={pose} disabled={pending}
              onChange={(e) => {setPose(e.target.value);show(null)}}>
              <option value="original">原始姿态 · 原始 FBX</option>
              <option value="initial">初始姿态 · 已保存的参考姿势</option>
            </Select>
          </Field>
        )}
        <div className="download-row">
          {actor?.originalFBX && <Btn className="box" disabled={pending} onClick={()=>actorDownload(actor,true,initial)}>{initial ? '下载初始姿态 FBX 和贴图' : '下载原始 FBX 和贴图'}</Btn>}
          {actor && <Btn className="box" disabled={pending} onClick={()=>dialog('import',{kind:'actor',associate:actor})}>{actor.originalFBX?'补充贴图':'关联原始 FBX'}</Btn>}
        </div>
      </div> : <>
      <div className="export-summary">
        <div className="row">
          <Film size={18} />
          <strong className="ellipsis">{title || '未选择动作'}</strong>
          <span className="grow" />
          <span>{mix ? clips.length + ' 个片段' : motion?.fbx ? 'FBX' : '控制器'}</span>
        </div>
        {mix && <p>{actorOf(s)?.name} · {duration(s.project.tracks).toFixed(2)} 秒 · 含当前未保存的剪辑和重定向调整</p>}
      </div>
      <Field label="传递内容">
        <Select aria-label="传递内容" disabled={pending} value={kind} onChange={(e) => { setKind(e.target.value); show(null) }}>
          <option value="original" disabled={!motion}>原始动作{motion && ' · ' + motion.name}</option>
          <option value="mix" disabled={!clips.length}>剪辑混合 · 当前时间线</option>
        </Select>
      </Field>
      </>}
      <div className={'maya-link row' + (sessions?.length ? ' online' : '')}>
        <Monitor size={15} />{sessions === null ? '正在检测 Maya…' : sessions.length ? '已连接 ' + sessions.length + ' 个 Maya 场景' : 'Maya 未连接'}
        <span className="grow" />{panel && '绑定插件 v' + panel.version}
      </div>
      <Field label="Maya 场景">
        <Select aria-label="Maya 场景" disabled={!sessions?.length || pending} value={panel?.session || ''} onChange={(e) => {
          const scene = sessions.find((p) => p.session === e.target.value)
          choose(scene.session)
          bind(firstRig(scene))
          show(null)
        }}>
          <option value="" disabled>选择已连接的 Maya 场景</option>
          {sessions?.map((p) => <option key={p.session} value={p.session}>{p.scene} · PID {p.pid}</option>)}
        </Select>
      </Field>
      {character ? <>
        <p>{initial ? '按角色已保存的初始姿态导出静态 FBX，保留骨骼、蒙皮和贴图，不带动画。' : '原样导出入库时的 FBX，保留文件内的骨骼、蒙皮、贴图和动画。'}无需预先选择 Maya 绑定。</p>
      </> : <>
      <Field label="目标绑定">
        <Select aria-label="目标绑定" disabled={!panel?.rigs.length || pending} value={target?.id || ''} onChange={(e) => {bind(e.target.value);show(null)}}>
          <option value="" disabled>选择目标角色</option>
          {panel?.rigs.map((r) => <option key={r.id} value={r.id}>{r.name}</option>)}
        </Select>
      </Field>
      <Field label="起始位置">
        <Select aria-label="起始位置" disabled={pending} value={start} onChange={(e) => {setStart(e.target.value);show(null)}}>
          <option value="source">{mix ? '剪辑起点 · 第 0 帧' : '保留原动作起始时间'}</option>
          <option value="current">Maya 当前帧</option>
        </Select>
      </Field>
      <p>{mix ? '按片段关键时刻和混合区间生成可编辑控制器曲线。' :
        motion?.fbx ? '按原始 FBX 的关键时刻求解目标控制器。' : '保留原生曲线、切线和模式切换键，沿用 Maya 面板的「仅人物」和落地设置。'}
        {(mix || motion?.fbx) && '使用手臂 FK 和腿部 IK，不包含原生模式切换。'}导入会替换对应通道的全部动画。</p>
      </>}
      {feedback ? <div role="status" className={'maya-result ' + feedback.status}><Icon size={16}/>{feedback.message}</div>
        : reason && <p className="maya-reason">{reason}</p>}
      <div className="modal-actions">
        <span className="grow" />
        <Btn className="box" onClick={() => dialog(null)}>关闭</Btn>
        <Btn className="primary" icon={Send} disabled={pending || !!reason} onClick={transfer}>{character ? '导出角色到 Maya':'导出到 Maya'}</Btn>
      </div>
    </div>
  )
}
