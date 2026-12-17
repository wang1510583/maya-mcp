import { useState, useRef } from 'react'
import { UserPlus, ImagePlus, FileCheck, ScanSearch, X } from 'lucide-react'
import { Btn, Select, Field, bytes } from './Common'
import { post, download, safeName, clearActor } from './api'
import { set, state, refresh, chooseActor, notice, warn, dialog, tick } from './studio'
import './actor-import.css'

const texture = /\.(bmp|png|jpe?g|tga|webp|tiff?|dds)$/i
const scene = /\.(fbx|json|json\.gz|zip)$/i
const maxBytes = 64 * 1024 ** 2
const fileTypes = '.fbx,.zip,.json,.gz,.bmp,.png,.jpg,.jpeg,.tga,.webp,.tif,.tiff,.dds'

export async function actorDownload(actor, original = false, initial = false) {
  try {
    const path = initial ? 'actor-initial' : original ? 'actor-fbx' : 'actor-cache'
    const response = await fetch('/api/' + path + '/' + actor.id)
    if (!response.ok) throw new Error((await response.json()).error || '文件无法下载')
    download(await response.blob(), safeName(actor.name) + (initial ? '_初始姿态_FBX.zip' : original ? '_FBX.zip' : '_角色缓存.zip'))
  } catch (e) { warn(e) }
}

async function bundle(files) {
  const main = files.find(f => scene.test(f.name))
  if (!main) throw new Error('请先选择角色 FBX 或动序角色缓存')
  if (files.some(f => f.size > maxBytes) || files.reduce((n,f)=>n+f.size,0) > 88 * 1024**2)
    throw new Error('单文件上限 64 MB，FBX 和贴图合计上限 88 MB')
  if (files.length === 1) return main
  if (!/\.fbx$/i.test(main.name)) throw new Error('直接选择一个角色 ZIP 或缓存即可')
  const { zipSync } = await import('fflate')
  const entries = Object.create(null)
  for (const file of files) entries[file.name] = new Uint8Array(await file.arrayBuffer())
  const zip = zipSync(entries, { level: 1 })
  if (zip.byteLength > maxBytes) throw new Error('角色与贴图打包后超过 64 MB，请压缩贴图')
  return new File([zip], main.name + '.zip', { type: 'application/zip' })
}

export async function importActor(file, actor, mapping, inspect = false) {
  set({busy: '正在检查角色骨骼、蒙皮和贴图…'})
  try {
    if (!inspect) {
      try {
        const res = await post('actor-upload', {...actor, mapping}, file)
        await refresh()
        chooseActor(res.id)
        tick({time:0,playing:false})
        set({rest:true,view:{...state().view,left:true}})
        dialog(null)
        const status = res.added
          ? '已导入「' + res.name + '」 · ' + res.bones + ' 根骨骼 · ' + res.meshes + ' 个网格'
          : '角色已存在，已选中「' + res.name + '」'
        const current=state().lib.characters.find(a=>a.id===res.id)
        const missing=current?.missingTextures?.length
        if (missing) dialog('actor',{item:current})
        notice(status + (missing ? ' · 缺少 '+missing+' 张贴图，可在角色详情中补充' : '') + (res.jobs.length ? '。正在生成动作预览，可在任务中查看。' : '') +
          (res.warnings?.length ? ' ' + res.warnings[0] : ''), !!missing)
        return
      } catch(e) {
        if (!e.mapping || mapping) throw e
      }
    }
    const info = await post('inspect-actor', null, file)
    dialog('fbxMap',{file, info, actor, remaining:[]})
  } catch(e) { warn(e) }
  finally { set({busy:''}) }
}

export default function ActorFiles({ s }) {
  const link = s.modal.associate
  const [files, pick] = useState(s.modal.actorFiles || [])
  const [name, rename] = useState(s.modal.actor?.name || s.modal.actorFiles?.find(f=>scene.test(f.name))?.name.replace(/\.(fbx|zip|json(?:\.gz)?)$/i,'').slice(0,140) || '')
  const [group, changeGroup] = useState(s.modal.actor?.group || '我的角色')
  const [pose, changePose] = useState(s.modal.actor?.pose || 'auto')
  const [error, fail] = useState('')
  const ref = useRef(null)
  const main = files.find(f=>scene.test(f.name))
  const photos = files.filter(f=>texture.test(f.name))
  const fbx = main && /\.fbx$/i.test(main.name)
  function select(input) {
    const list = [...input]
    if (!list.length) return
    const mains = list.filter(f=>scene.test(f.name))
    if (mains.length > 1 || list.some(f=>!texture.test(f.name) && !scene.test(f.name))) {
      fail('请选择一个 FBX 和对应贴图，或一个角色缓存。Maya 场景请先导出为带蒙皮的 FBX。')
      return
    }
    const next = mains.length ? (main ? list : [...files,...list]) : files.concat(list)
    if (new Set(next.map(f=>f.name.toLowerCase())).size !== next.length) {
      fail('文件重名，请移除重复的贴图后再选。')
      return
    }
    if (mains.length) {
      const base = mains[0].name.replace(/\.(zip|fbx|json(?:\.gz)?)$/i,'').replace(/\.fbx$/i,'')
      rename(base==='model' ? '' : base.slice(0,140))
    }
    pick(next)
    fail('')
  }
  async function send(inspect=false) {
    fail('')
    try {
      set({busy:'正在打包角色和贴图…'})
      const file=await bundle(files)
      if (link) {
        const data=await post('actor-associate',{actor:link.id},file)
        clearActor(link.id)
        await refresh()
        set({ stamp:state().stamp+1 })
        dialog(null)
        notice('已为「'+link.name+'」关联原始 FBX 和 '+data.textures+' 张贴图。')
      } else {
        await importActor(file,{name:name.trim(),group:group.trim(),pose},null,inspect)
      }
    } catch (e) {fail(e.message)} finally {set({busy:''})}
  }
  const blocked=!main || !!s.busy || (!link && (!name.trim()||!group.trim()))
  return <div className="actor-import" onDragOver={e=>{e.preventDefault();e.stopPropagation()}} onDrop={e=>{e.preventDefault();e.stopPropagation(); select(e.dataTransfer.files)}}>
    {link && <p>为「{link.name}」关联对应的原始 FBX。不会重新绑定角色或覆盖已保存的动画。</p>}
    <input hidden type="file" ref={ref} aria-label="选择角色和贴图" multiple accept={fileTypes}
      onChange={e=>{select(e.target.files);e.target.value=''}}/>
    <button className="import-zone" onClick={()=>ref.current.click()}>
      {main?<FileCheck size={24}/>:<UserPlus size={26}/>}
      <strong>{main?.name || '选择或拖入角色和贴图'}</strong>
      <small>{main?bytes(main.size)+' · 点击重新选择':'带骨骼和蒙皮的 FBX · FBX 与贴图 ZIP'}</small>
      {!main && !link && <small>动序角色缓存 · model.json.gz / model.json / ZIP</small>}
    </button>
    {(fbx || photos.length>0) && <div className="texture-row row">
      <Btn icon={ImagePlus} className="box" onClick={()=>ref.current.click()}>添加贴图</Btn>
      <span className="ellipsis" title={photos.map(f=>f.name).join('\n')}>{photos.length?'已选 '+photos.length+' 张贴图':'自动读取 FBX 内嵌贴图'}</span>
      {photos.length>0 && <Btn title="清空外部贴图" icon={X} onClick={()=>pick(main?[main]:[])}/>}
    </div>}
    {!link && <>
      <Field label="角色名称"><input value={name} maxLength={140} placeholder="给角色命名" onChange={e=>rename(e.target.value)}/></Field>
      <Field label="项目分组"><input value={group} maxLength={90} list="actor-projects" onChange={e=>changeGroup(e.target.value)}/></Field>
      <datalist id="actor-projects">{[...new Set(s.lib.characters.map(a=>a.group))].map(g=><option key={g} value={g}/>)}</datalist>
      <Field label="初始姿态"><Select aria-label="初始姿态" value={pose} onChange={e=>changePose(e.target.value)}>
        <option value="auto">{fbx?'自动适配系统 A Pose':'自动 · FBX 使用系统 A Pose，缓存保留原参考'}</option>
        <option value="standard">系统标准 A Pose</option>
        <option value="bind">原始绑定姿态</option>
        {!fbx && <option value="keep">保留缓存参考姿态</option>}
      </Select></Field>
    </>}
    <p>可同时选择 FBX 和外部贴图，或上传单角色 ZIP。原文件保留用于 Maya，网页显示漫反射贴图。上传上限 64 MB。</p>
    {error && <p className="warning" role="alert">{error}</p>}
    <div className="modal-actions">
      {!link && (fbx || /\.zip$/i.test(main?.name||'')) && <Btn className="box" disabled={blocked} icon={ScanSearch} onClick={()=>send(true)}>骨骼映射</Btn>}
      <span className="grow"/>
      <Btn className="box" onClick={()=>dialog(null)}>取消</Btn>
      <Btn className="primary" icon={UserPlus} disabled={blocked} onClick={()=>send()}>{link?'关联原始 FBX':'确认导入角色'}</Btn>
    </div>
  </div>
}
