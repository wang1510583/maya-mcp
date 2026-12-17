import { useState, useEffect } from 'react'
import {
  UsersRound,
  Send,
  Plus,
  Ellipsis,
  FolderOpen,
  Search,
  Star,
  LayoutGrid,
  List,
  Trash2,
  PanelRightClose,
  PanelLeftClose,
  Box,
  Eye,
  EyeOff,
  Info,
  FolderPlus,
  Clapperboard,
  Check,
  FileInput,
  ArrowDownWideNarrow,
  ChevronDown,
  ChevronRight,
  Play,
  Film,
  X,
  SquareCheckBig,
  Download,
  RefreshCw,
} from 'lucide-react'
import { Btn, Select, Thumb, Blank, bytes, fmt, CheckBox } from './Common'
import {
  sendToMaya,
  useStudio,
  set,
  change,
  actorOf,
  motionOf,
  chooseActor,
  view,
  dialog,
  menu,
  addClip,
  pickMotion,
  mutate,
  warn,
  seek,
  switchMode,
  showsOriginal,
  toggleActorPose,
} from './studio'
import { meshLabel, hiddenByDefault } from './render'
import { action } from './api'

export function Actors({ rigs }) {
  const s = useStudio(),
    a = actorOf(s),
    [group, groupBy] = useState(''),
    [open, expand] = useState(false)
  const list = s.lib.characters.filter((x) => !x.archived)
  const groups = [...new Set(list.map((c) => c.group))]
  useEffect(() => { groupBy('') }, [a?.id])
  const original = showsOriginal(s)
  const model = rigs?.target?.model?.id === a?.id ? rigs?.target?.model : null
  const hidden = model ? s.project.hidden[a?.id] || hiddenByDefault(model) : []
  function hide(arr) {
    if (model && a) change({ hidden: { ...s.project.hidden, [a.id]: arr } })
  }
  return (
    <aside className="side actors">
      <div className="panel-title">
        <UsersRound />
        <h3>角色库</h3>
        <em>{list.length}</em>
        <span className="grow" />
        <Btn title="角色管理" icon={Ellipsis} onClick={() => dialog('actors')} />
        <Btn title="收起角色库" icon={PanelLeftClose} onClick={() => view({ left: false })} />
      </div>
      <div className="pad actorfilter">
        <Select aria-label="筛选角色项目" value={group} onChange={(e) => groupBy(e.target.value)}>
          <option value="">全部项目</option>
          {groups.map((g) => (
            <option key={g}>{g}</option>
          ))}
        </Select>
        <Btn icon={Plus} title="导入角色" onClick={() => dialog('import',{kind:'actor'})} className="box" />
      </div>
      <div className="avatargrid scroll">
        {list
          .filter((x) => !group || x.group === group)
          .map((c) => (
            <button
              className={'avatar ' + (c.id === a?.id ? 'selected' : '')}
              key={c.id}
              onClick={() => chooseActor(c.id)}
              title={c.name + ' · ' + c.scene}
              onContextMenu={(e) => menu(e, 'actor', c)}
            >
              <Thumb actor={c} width={190} height={162} />
              <span className="avatar-name">{c.name}</span>
              {c.id === a?.id && (
                <span className="corner">
                  <Check size={12} strokeWidth={3} />
                </span>
              )}
              {!c.ready && <small>待生成</small>}
            </button>
          ))}
        {!list.length && (
          <button className="add-actor" onClick={() => dialog('import',{kind:'actor'})}>
            <Plus />
            添加角色
          </button>
        )}
      </div>
      {a && (
        <div className={a.ready ? 'actor-meta has-base' : 'actor-meta'}>
          <div>
            <strong>{a.name}</strong>
            <Btn title="角色详情与操作" icon={Ellipsis} onClick={(e) => menu(e, 'actor', a)} />
          </div>
          <p>
            {a.group}
            <span>·</span>
            {model ? model.bones.length + ' 根骨骼' : '准备中'}
            <span>·</span>
            {model ? Math.round(model.height) + ' cm' : ''}
          </p>
          {a.ready && (
            <div className="row quick-actor">
              <Btn className="box grow" data-pose="base" active={original} aria-pressed={original}
                onClick={() => toggleActorPose(true)}>
                {original ? '返回动作' : '原始姿态'}
              </Btn>
              <Btn className="box grow" data-pose="reference" active={s.rest && !original}
                aria-pressed={s.rest && !original} onClick={() => toggleActorPose()}>
                {s.rest && !original ? '返回动作' : '初始姿态'}
              </Btn>
              <Btn className="box grow" onClick={() => dialog('export', { actorExport: true })}>导出角色</Btn>
            </div>
          )}
        </div>
      )}
      {a && (
        <button className="foot-note" type="button" onClick={() => dialog('actor', { item: a })}>
          <span className={'led ' + (a.ready && (!a.stale || s.lib.remote) ? '' : 'warn')} />
          <span>
            {a.stale && !s.lib.remote ? '源场景已变化或离线' : a.ready ? '已缓存 ' + a.clips.length + ' 个动作' : '等待生成缓存'}
          </span>
          <Info size={14} />
        </button>
      )}
      <div className="separate section-head">
        <button type="button" aria-expanded={open} onClick={() => expand(!open)}>
          {open ? <ChevronDown /> : <ChevronRight />}
          <b>模型分件</b>
        </button>
        {open && (
          <>
            <Btn
              title="恢复默认显示"
              icon={RefreshCw}
              size={13}
              disabled={!model}
              onClick={() => hide(hiddenByDefault(model))}
            />
            <Btn
              title={hidden.length ? '全部显示' : '全部隐藏'}
              icon={hidden.length ? Eye : EyeOff}
              size={15}
              disabled={!model}
              onClick={() => hide(hidden.length ? [] : model.meshes.map((_, i) => i))}
            />
          </>
        )}
      </div>
      {open && (
        <div className="meshes scroll">
          {model?.meshes.map((mesh, i) => {
            const off = hidden.includes(i)
            return (
              <button
                className={off ? 'off' : ''}
                title={mesh.name + ' · ' + mesh.vertices + ' 顶点'}
                key={i}
                onClick={() => hide(off ? hidden.filter((v) => v !== i) : hidden.concat(i))}
              >
                <Box size={14} />
                <span>{meshLabel(mesh.name)}</span>
                {off ? <EyeOff size={14} /> : <Eye size={14} />}
              </button>
            )
          })}
          {model && !model.meshes.length && <p>该角色仅含骨架</p>}
        </div>
      )}
    </aside>
  )
}

const sortLabels = { recent: '最近导入', name: '名称排序', duration: '时长优先', size: '文件大小' }
export function Library({ rigs }) {
  const s = useStudio(),
    actor = actorOf(s),
    m = motionOf(s)
  const [search, find] = useState(''),
    [kind, filter] = useState(''),
    [sort, order] = useState('recent')
  const [grid, gridMode] = useState(true),
    [hover, over] = useState(''),
    [batch, batching] = useState(false)
  const [fav, star] = useState(false),
    [arch, trash] = useState(false)
  const ms = s.lib.motions.filter((x) => !!x.archived === arch)
  const categories = s.lib.categories
  const types = [...categories.filter((k) => !k.includes(' / ')), '未分类']
  const main = kind.split(' / ')[0]
  const sub = categories.filter((k) => k.startsWith(main + ' / '))
  const inType = (k, x) => x.category === k || x.category.startsWith(k + ' / ')
  const all = ms
    .filter(
      (x) =>
        (!kind || inType(kind, x)) &&
        (!fav || x.favorite) &&
        [x.name, x.original, x.category, ...x.tags].some((t) =>
          t.toLowerCase().includes(search.trim().toLowerCase())
        )
    )
    .sort((a, b) =>
      sort === 'name'
        ? a.name.localeCompare(b.name, 'zh', { numeric: true })
        : sort === 'duration'
          ? b.duration - a.duration
          : sort === 'size'
            ? b.bytes - a.bytes
            : b.created - a.created
    )
  const selected = s.checked
  function check(x) {
    set({ checked: selected.includes(x.id) ? selected.filter((id) => id !== x.id) : [...selected, x.id] })
  }
  function batchMode() {
    set({ checked: [] })
    batching(!batch)
  }
  useEffect(() => {
    if (kind && kind !== '未分类' && !categories.includes(kind)) filter('')
  }, [s.lib.categories])
  const favorite = (x) => mutate('motion', { id: x.id, favorite: !x.favorite }).catch(warn)
  const activate = (e, x) => {
    if (arch) return dialog('motion', { item: x })
    if (batch || e.ctrlKey || e.metaKey) {
      batching(true)
      check(x)
    } else pickMotion(x.id)
  }
  const preview = (x) => {
    if (s.mode === 'edit') switchMode('library')
    pickMotion(x.id, true)
  }
  return (
    <aside className="side library">
      <div className="panel-title">
        <Clapperboard />
        <h3>动作资产</h3>
        <em>{ms.length}</em>
        <span className="grow" />
        <Btn title="导入动作" className="subtle small" icon={FileInput} onClick={() => dialog('import')}>
          导入
        </Btn>
        <Btn title="收起动作资产" icon={PanelRightClose} onClick={() => view({ right: false })} />
      </div>
      <div className="tools pad">
        <div className="search">
          <Search size={15} />
          <input
            id="motion-search"
            autoComplete="off"
            placeholder="搜索动作、标签…"
            value={search}
            onChange={(e) => find(e.target.value)}
          />
          {search ? <Btn size={13} title="清空搜索" icon={X} onClick={() => find('')} /> : <kbd>Ctrl F</kbd>}
        </div>
        {!s.lib.remote && <Btn
          title="打开本机动作副本目录"
          className="box"
          icon={FolderOpen}
          onClick={() => action('locate').catch(warn)}
        />}
      </div>
      <div className="library-filter pad">
        <Select aria-label="动作分类" value={main} onChange={(e) => filter(e.target.value)}>
          <option value="">全部分类 ({ms.length})</option>
          {types.map((k) => (
            <option key={k} value={k}>
              {k} ({ms.filter((x) => inType(k, x)).length})
            </option>
          ))}
        </Select>
        <Btn title="分类管理" icon={FolderPlus} onClick={() => dialog('categories')} />
        <span className="divider" />
        <Btn active={fav} title="仅收藏" className="fav" icon={Star} onClick={() => star(!fav)} />
        <Btn
          active={arch}
          title="回收站"
          icon={Trash2}
          onClick={() => {
            trash(!arch)
            filter('')
            star(false)
            find('')
            batching(false)
            set({ checked: [] })
          }}
        />
      </div>
      {!!sub.length && (
        <div className="subcats pad">
          {[main, ...sub].map((k) => (
            <button key={k} className={kind === k ? 'chosen' : ''} onClick={() => filter(k)}>
              {k === main ? '全部' : k.split(' / ')[1]} <b>{ms.filter((x) => inType(k, x)).length}</b>
            </button>
          ))}
        </div>
      )}
      <div className="sortbar pad">
        {batch ? (
          <>
            <CheckBox
              label={'已选 ' + selected.length}
              value={!!all.length && all.every((x) => selected.includes(x.id))}
              onChange={(checked) => set({ checked: checked ? all.map((x) => x.id) : [] })}
            />
            <span className="grow" />
            <Btn
              className="small"
              icon={Download}
              disabled={!selected.length}
              onClick={() => dialog('export', { batch: true })}
            >
              批量导出
            </Btn>
            <Btn icon={X} title="退出多选" onClick={batchMode} />
          </>
        ) : (
          <>
            <ArrowDownWideNarrow size={15} />
            <Select className="inline" aria-label="排序" value={sort} onChange={(e) => order(e.target.value)}>
              {Object.entries(sortLabels).map(([k, t]) => (
                <option key={k} value={k}>
                  {t}
                </option>
              ))}
            </Select>
            <span className="grow" />
            {arch ? (
              <Btn
                title="清空回收站"
                icon={Trash2}
                className="small danger"
                size={14}
                disabled={!ms.length}
                onClick={() => dialog('purge', { kind: 'motion', items: ms, all: true })}
              >
                清空回收站
              </Btn>
            ) : (
              <Btn size={14} title="多选动作" icon={SquareCheckBig} onClick={batchMode}>
                多选
              </Btn>
            )}
            <Btn title="缩略图" icon={LayoutGrid} active={grid} onClick={() => gridMode(true)} />
            <Btn title="列表" icon={List} active={!grid} onClick={() => gridMode(false)} />
          </>
        )}
      </div>
      <div className="assets-scroll scroll">
        <div className={grid ? 'asset-grid' : 'asset-list'}>
          {all.map((x) => (
            <div
              key={x.id}
              data-motion={x.name}
              title={
                x.original +
                ' · ' +
                bytes(x.bytes) +
                ' · ' +
                x.duration.toFixed(2) +
                ' 秒\n双击或拖至时间轴加入剪辑'
              }
              tabIndex={0}
              role="button"
              draggable={!arch}
              onDragStart={(e) => {
                e.dataTransfer.effectAllowed = 'copy'
                e.dataTransfer.setData('application/x-motion', x.id)
              }}
              className={'asset ' + ((batch ? selected.includes(x.id) : m?.id === x.id) ? 'selected' : '')}
              onClick={(e) => activate(e, x)}
              onDoubleClick={() => !batch && !arch && addClip(x)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') activate(e, x)
              }}
              onContextMenu={(e) => menu(e, 'motion', x)}
              onMouseEnter={() => over(x.id)}
              onMouseLeave={() => over('')}
            >
              <div className="asset-pic">
                <Thumb actor={actor} motion={x} hover={hover === x.id} width={286} height={194} />
                {!actor?.clips.includes(x.id) && <small className="uncached">待生成</small>}
                {grid && <small className="frames">{x.fbx && 'FBX · '}{fmt(x.frames)} f</small>}
                {batch ? (
                  <span className={'mark ' + (selected.includes(x.id) ? 'checked' : '')}>
                    <Check size={12} />
                  </span>
                ) : (
                  <button
                    aria-label={'收藏 ' + x.name}
                    className={'star ' + (x.favorite ? 'saved' : '')}
                    title={x.favorite ? '取消收藏' : '收藏'}
                    onClick={(e) => {
                      e.stopPropagation()
                      favorite(x)
                    }}
                    onDoubleClick={(e) => e.stopPropagation()}
                  >
                    <Star size={15} />
                  </button>
                )}
                {!batch && !arch && (
                  <div className="asset-actions" onDoubleClick={(e) => e.stopPropagation()}>
                    <Btn
                      className="inset"
                      title={'播放 ' + x.name}
                      icon={Play}
                      size={13}
                      onClick={(e) => {
                        e.stopPropagation()
                        preview(x)
                      }}
                    />
                    <Btn
                      className="inset"
                      title={'加入剪辑 ' + x.name}
                      icon={Plus}
                      size={14}
                      onClick={(e) => {
                        e.stopPropagation()
                        addClip(x)
                      }}
                    />
                  </div>
                )}
              </div>
              <div className="asset-label">
                <div>
                  <b title={x.name}>{x.name}</b>
                  {!grid && (
                    <small>
                      {x.fbx && 'FBX · '}{x.category} · {fmt(x.frames)} f · {bytes(x.bytes)}
                    </small>
                  )}
                </div>
                <Btn icon={Ellipsis} title={'操作 ' + x.name} size={14} onClick={(e) => menu(e, 'motion', x)} />
              </div>
            </div>
          ))}
        </div>
        {!all.length && (
          <Blank
            icon={arch ? Trash2 : Film}
            title={arch && !ms.length ? '回收站为空' : !ms.length ? '导入你的第一个动作' : '没有匹配的动作'}
          >
            {!arch && (
              <Btn
                className="box"
                onClick={() => {
                  if (!ms.length) dialog('import')
                  else {
                    find('')
                    star(false)
                    filter('')
                  }
                }}
              >
                {!ms.length ? '导入动作' : '清空筛选'}
              </Btn>
            )}
          </Blank>
        )}
      </div>
      {m && !arch && (
        <div className="asset-detail">
          <div className="row">
            <Film size={14} />
            <strong>{m.name}</strong>
            <span className="grow" />
            {!m.archived && <Btn icon={Send} size={15} title="发送到 Maya" onClick={() => sendToMaya(m).catch(warn)} />}
            <Btn icon={Info} size={15} title="动作详情和标签" onClick={() => dialog('motion', { item: m })} />
            <Btn
              title="添加到剪辑轨道"
              className="small accent"
              size={14}
              icon={Plus}
              onClick={() => addClip(m)}
            >
              加入剪辑
            </Btn>
          </div>
          <div className="data-row">
            {m.fbx && <button className="mint standard-link" onClick={() => dialog('standard', { item: m })}>标准骨架</button>}
            <span>{m.fps} fps</span>
            <span>{m.duration.toFixed(2)} 秒</span>
            <span>{bytes(m.bytes)}</span>
          </div>
          <div className="tag-row">
            {m.fbx && <button className="special" onClick={() => dialog('motion', { item: m })}>{m.fbx.methodLabel}</button>}
            <span>{m.category}</span>
            {m.tags.map((t) => (
              <button key={t} onClick={() => find(t)}>
                #{t}
              </button>
            ))}
            {m.events.length > 0 && (
              <button
                className="special"
                onClick={() => {
                  if (s.mode === 'edit') switchMode('library')
                  seek(m.events[0].time)
                }}
              >
                {m.events.length} 次模式切换
              </button>
            )}
          </div>
        </div>
      )}
    </aside>
  )
}
