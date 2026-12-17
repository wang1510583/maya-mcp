import { useEffect, useState } from 'react'
import { LoaderCircle, Trash2, TriangleAlert } from 'lucide-react'
import { Btn } from './Common'
import { action } from './api'
import { dialog, notice, refresh, state } from './studio'
import './purge.css'

export default function Purge({ s }) {
  const { kind, items, all } = s.modal
  const [request] = useState(() => {
    const ids = items.map((item) => item.id)
    const refs = new Set(s.project.tracks.flatMap(t => t.clips.map(c => c.motion)))
    return { kind, ids, used: kind === 'motion' ? ids.filter(id => refs.has(id)) : [] }
  })
  const [plan, review] = useState(null)
  const [error, fail] = useState('')
  const [pending, wait] = useState(false)
  const noun = kind === 'motion' ? '个动作' : '个角色'
  useEffect(() => {
    let alive = true
    action('purgeReview', request)
      .then(result => { if (alive) review(result) })
      .catch(e => { if (alive) fail(e.message) })
    return () => { alive = false }
  }, [request])

  async function confirm() {
    if (!plan?.eligible.length || pending) return
    wait(true)
    try {
      const result = await action('purge', { ...request, token: plan.token })
      if (state().modal === s.modal) dialog(kind === 'actor' ? 'actors' : null)
      const n = result.blocked.length
      notice(result.warning || ('已永久删除 ' + result.deleted.length + ' ' + noun +
        (n ? '，保留 ' + n + ' ' + noun : '')), !!result.warning)
    } catch (e) {
      fail(e.message)
    } finally {
      wait(false)
      refresh().catch(() => notice('请刷新页面核对回收站。', true))
    }
  }

  const blocked = new Map(plan?.blocked.map(x => [x.id, x.reason]))
  const count = plan?.eligible.length || 0
  return (
    <>
      {!error && !plan && <p>正在检查工程引用和后台任务…</p>}
      {error && <p role="alert" className="warning">{error}</p>}
      {plan && !error && <>
        <h3>{count ? '永久删除 ' + count + ' ' + noun + '？' : '所选内容仍在使用'}</h3>
        {all && kind === 'motion' && <p>本次清空包含动作回收站中的全部 {items.length} 个动作，不受搜索或分类筛选影响。</p>}
        {count > 0 && <p>将删除库内副本及相关缓存，无法从回收站恢复。保留共享文件和电脑上的源文件。</p>}
        {blocked.size > 0 && <p className="warning">以下标有原因的 {blocked.size} {noun} 将保留。请先解除引用或等待任务结束。</p>}
        <ul className="purge-list scroll">
          {items.map(x => (
            <li key={x.id}>
              {blocked.has(x.id) ? <TriangleAlert className="orange" size={15} /> : <Trash2 size={15} />}
              <div>{x.name}{blocked.has(x.id) && <small>保留 · {blocked.get(x.id)}</small>}</div>
            </li>
          ))}
        </ul>
      </>}
      <div className="modal-actions">
        <span className="grow" />
        <Btn className="box" disabled={pending} onClick={() => dialog(kind === 'actor' ? 'actors' : null)}>
          {error || (plan && !count) ? '关闭' : '取消'}
        </Btn>
        {count > 0 && !error && <Btn className="danger-btn" disabled={pending}
          icon={pending ? LoaderCircle : Trash2} onClick={confirm}>
          {pending ? '正在删除…' : '永久删除'}
        </Btn>}
      </div>
    </>
  )
}
