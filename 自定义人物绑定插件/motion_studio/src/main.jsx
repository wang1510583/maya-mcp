import React, { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  GitCompareArrows,
  Clapperboard,
  Layers,
  FolderOpen,
  Save,
  Undo2,
  Redo2,
  Download,
  Package,
  LoaderCircle,
  ChevronDown,
  CheckCircle2,
  HelpCircle,
  AlertTriangle,
  X,
  FileUp,
} from 'lucide-react'
import { Actors, Library } from './Library'
import { Pairing, Tuner } from './Retarget'
import { Viewport, useEngine, focus } from './Viewport'
import Timeline from './Timeline'
import { Btn } from './Common'
import { Dialogs, ContextMenu } from './Dialogs'
import {
  state,
  useStudio,
  set,
  pending,
  refresh,
  dialog,
  switchMode,
  playLoop,
  restoreHistory,
  togglePlay,
  step,
  view,
  cut,
  save,
  seek,
  clipLength,
  copyClip,
  pasteClip,
  removeClip,
  upload,
  stash,
  addClip,
  pickMotion,
} from './studio'
import './style.css'

function Header({ s }) {
  const { file, dirty, lib, mode } = s
  const busy = lib.jobs.filter(pending)
  const failure = lib.jobs.some((j) => j.status === 'failed')
  return (
    <header className="header">
      <div className="brand">
        <img src="/mark.svg" alt="" />
        <b>动序</b>
        <span>
          MOTION
          <br />
          STUDIO
        </span>
      </div>
      <div className="project-controls row">
        <button className="project" title="工程管理" onClick={() => dialog('projects')}>
          <FolderOpen size={16} />
          <span>{file.name}</span>
          {dirty && <i />}
          <ChevronDown size={13} />
        </button>
        <Btn title="保存工程  Ctrl+S" icon={Save} onClick={() => save()} />
        <i className="divider" />
        <Btn
          title="撤销  Ctrl+Z"
          icon={Undo2}
          disabled={!s.history.length}
          onClick={() => restoreHistory(true)}
        />
        <Btn
          title="重做  Ctrl+Y"
          icon={Redo2}
          disabled={!s.future.length}
          onClick={() => restoreHistory(false)}
        />
      </div>
      <nav>
        {[
          ['library', '动作库', Clapperboard],
          ['retarget', '重定向', GitCompareArrows],
          ['edit', '剪辑混合', Layers],
        ].map(([id, label, Icon]) => (
          <button
            key={id}
            data-tab={id}
            className={mode === id ? 'current' : ''}
            onClick={() => switchMode(id)}
          >
            <Icon size={17} />
            {label}
          </button>
        ))}
      </nav>
      <div className="header-end row">
        {lib.remote && (
          <a
            className="btn box rig-download"
            href="/api/client-download"
            download="集成角色绑定_1.35.0.zip"
            aria-label="下载集成角色绑定"
            title="下载集成角色绑定 1.35.0 完整插件（含动序）"
          >
            <Package size={15} aria-hidden="true" />
            <span>下载集成角色绑定</span>
          </a>
        )}
        <button
          className={'jobs ' + (busy.length ? 'running' : '')}
          onClick={() => dialog('tasks')}
          title="查看后台任务"
        >
          {busy.length ? (
            <LoaderCircle size={15} className="spin" />
          ) : (
            <i className={'led ' + ((!lib.engine && !lib.remote) || failure ? 'warn' : '')} />
          )}
          <span>
            {busy.length
              ? busy.length + ' 个任务'
              : lib.remote ? '远程在线' : !lib.engine
                ? '缓存模式'
                : failure
                  ? '任务提示'
                  : '本机在线'}
          </span>
        </button>
        <Btn title="使用帮助与快捷键" icon={HelpCircle} size={18} onClick={() => dialog('help')} />
        <Btn title="导出" icon={Download} className="primary export" onClick={() => dialog('export')}>
          导出
        </Btn>
      </div>
    </header>
  )
}
function bindKeys(e) {
  const s = state(),
    key = e.key.toLowerCase()
  if (!s.lib) return
  if (key === 'escape') {
    if (s.context) set({ context: null })
    else if (s.modal) dialog(null)
    else if (s.rest) set({ rest: false })
    else if (window.innerWidth <= 965) view({ left: false, right: false })
    else if (!s.view.left && !s.view.right) view({ left: true, right: true })
    else set({ focus: '' })
    return
  }
  const ctrl = e.ctrlKey || e.metaKey
  if (s.modal || s.context || e.target.matches('input,textarea,select,[contenteditable]')) return
  let fn
  if (ctrl) {
    fn = {
      s: () => (e.shiftKey ? dialog('save', { copy: true }) : save()),
      z: () => restoreHistory(!e.shiftKey),
      y: () => restoreHistory(false),
      f: () => {
        if (s.mode === 'retarget') switchMode('library')
        view({ right: true })
        requestAnimationFrame(() => document.getElementById('motion-search')?.focus())
      },
    }[key]
    if (s.mode === 'edit') fn ??= { c: copyClip, v: () => pasteClip(), d: () => pasteClip(true) }[key]
  } else {
    fn = {
      ' ': togglePlay,
      f: () => focus(),
      b: () => view({ bones: !s.view.bones }),
      arrowleft: () => step(-1),
      arrowright: () => step(1),
      home: () => seek(0),
      end: () => seek(clipLength(s)),
      '?': () => dialog('help'),
    }[key]
    if (s.mode === 'edit')
      fn ??= { c: cut, r: () => set({ scale: !s.scale }), delete: removeClip, backspace: removeClip }[key]
  }
  if (typeof fn === 'function') {
    e.preventDefault()
    fn()
  }
}
function Workspace() {
  const s = useStudio(),
    engine = useEngine(s)
  const [drag, setDrag] = useState(false)
  const retarget = s.mode === 'retarget'
  useEffect(() => {
    const narrow = window.matchMedia('(max-width:965px)')
    const adapt = () => view({ left: !narrow.matches, right: !narrow.matches })
    adapt()
    narrow.addEventListener('change', adapt)
    const onKey = (e) => bindKeys(e)
    window.addEventListener('keydown', onKey)
    const stop = playLoop()
    window.addEventListener('pagehide', stash)
    return () => {
      stop()
      narrow.removeEventListener('change', adapt)
      window.removeEventListener('keydown', onKey)
      window.removeEventListener('pagehide', stash)
    }
  }, [])
  const drop = (e) => {
    e.preventDefault()
    setDrag(false)
    if (e.dataTransfer.files.length) {
      const files=Array.from(e.dataTransfer.files)
      if (s.modal?.kind==='actor'||e.target.closest('.side.actors')||files.some(f=>/\.(zip|json|gz|png|jpe?g|bmp|dds|tiff?|tga|webp)$/i.test(f.name)))
        dialog('import',{kind:'actor',actorFiles:files})
      else upload(files)
    }
    else if (!e.target.closest('.lane')) {
      const m = s.lib.motions.find((m) => m.id === e.dataTransfer.getData('application/x-motion'))
      if (m && !e.target.closest('.library')) {
        if (s.mode === 'edit' || e.target.closest('.bottom,[data-tab="edit"]')) addClip(m)
        else pickMotion(m.id, true)
      }
    }
  }
  return (
    <div
      className={'app ' + s.mode + '-mode'}
      onDragOver={(e) => {
        e.preventDefault()
        if (e.dataTransfer.types.includes('Files') && !s.modal) setDrag(true)
      }}
      onDrop={drop}
      onDragLeave={(e) => {
        if (!e.relatedTarget) setDrag(false)
      }}
    >
      <Header s={s} />
      <div className="workspace">
        {s.view.left && (retarget ? <Pairing rigs={engine.rigs} /> : <Actors rigs={engine.rigs} />)}
        <Viewport engine={engine} />
        {s.view.right && (retarget ? <Tuner rigs={engine.rigs} /> : <Library rigs={engine.rigs} />)}
      </div>
      <Timeline rigs={engine.rigs} />
      {s.context && <ContextMenu ctx={s.context} />}
      {s.modal && <Dialogs key={s.modal.type} s={s} engine={engine} />}
      {s.busy && (
        <div className="busy">
          <LoaderCircle className="spin" size={16} />
          {s.busy}
        </div>
      )}
      {drag && (
        <div className="drag-over">
          <FileUp size={34} />
            拖到左侧角色库导入角色，拖到动作库导入动作
        </div>
      )}
    </div>
  )
}
function App() {
  const lib = useStudio((s) => s.lib),
    fault = useStudio((s) => s.fault),
    msg = useStudio((s) => s.msg)
  useEffect(() => {
    let live = true,
      timer
    async function poll() {
      try {
        await refresh(!state().lib)
      } catch {
        set({ fault: '动序服务未连接，正在重试…' })
      } finally {
        clearTimeout(timer)
        if (live) timer = setTimeout(poll, state().lib?.jobs.some(pending) || state().fault ? 1400 : 10000)
      }
    }
    const unsubscribe = useStudio.subscribe((current, before) => {
      if (current.lib?.jobs.some(pending) && !before.lib?.jobs.some(pending)) {
        clearTimeout(timer)
        timer = setTimeout(poll, 1250)
      }
    })
    poll()
    return () => {
      live = false
      clearTimeout(timer)
      unsubscribe()
    }
  }, [])
  return (
    <>
      {lib ? (
        <Workspace />
      ) : (
        <div className="splash">
          <img src="/mark.svg" />
          <h2>动序</h2>
          <LoaderCircle className="spin" />
        </div>
      )}
      {(msg || fault) && (
        <div role="status" className={'toast ' + (msg?.error || fault ? 'error' : '')}>
          {msg?.error || fault ? <AlertTriangle size={17} /> : <CheckCircle2 size={17} />}
          <span>{fault || msg?.text}</span>
          <Btn icon={X} size={14} title="关闭提示" onClick={() => set({ msg: null, fault: '' })} />
        </div>
      )}
    </>
  )
}
class Catch extends React.Component {
  state = { error: '' }
  static getDerivedStateFromError(e) {
    return { error: e.message }
  }
  render() {
    return this.state.error ? (
      <div className="splash">
        <h2>工作区显示异常</h2>
        <p>{this.state.error}</p>
        <Btn className="primary" onClick={() => location.reload()}>
          重新载入
        </Btn>
      </div>
    ) : (
      this.props.children
    )
  }
}
createRoot(document.getElementById('root')).render(
  <Catch>
    <App />
  </Catch>
)
