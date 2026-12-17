import { useEffect, useRef, useState } from 'react'
import { LoaderCircle, UserRound, Film, Check, ChevronDown } from 'lucide-react'
import { modelFor, clipFor } from './api'
import { thumbnail } from './render'
import { sample } from './pose'

export function Btn({ icon: Icon, children, title, active, className = '', size = 16, ...props }) {
  return (
    <button
      title={title}
      aria-label={title || (typeof children === 'string' ? children : undefined)}
      type="button"
      className={'btn ' + (active ? 'active ' : '') + (!children ? 'icon ' : '') + className}
      {...props}
    >
      {Icon && <Icon size={size} strokeWidth={1.75} />}
      {children}
    </button>
  )
}
export function Switch({ checked, onChange, label, disabled = false }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="switch"
    >
      <span>{label}</span>
      <i className={checked ? 'on' : ''} />
    </button>
  )
}
export function Range({ label, unit = '', min, max, step = 1, value, onChange, disabled, ratio = 1 }) {
  return (
    <label className={'range' + (disabled ? ' dim' : '')}>
      <span>{label}</span>
      <input
        disabled={disabled}
        type="range"
        value={value}
        min={min}
        max={max}
        step={step}
        style={{ '--pct': ((value - min) / (max - min)) * 100 + '%' }}
        onChange={(e) => onChange(+e.target.value)}
      />
      <b>
        {Number((value * ratio).toFixed(2))}
        {unit}
      </b>
    </label>
  )
}
export function Select({ children, className = '', ...props }) {
  return (
    <span className={'select ' + className}>
      <select {...props}>{children}</select>
      <ChevronDown size={13} />
    </span>
  )
}
export function CheckBox({ label, value, onChange }) {
  return (
    <button
      type="button"
      className="checkbox"
      role="checkbox"
      aria-checked={value}
      onClick={() => onChange(!value)}
    >
      <span>{value && <Check size={12} strokeWidth={3} />}</span>
      {label}
    </button>
  )
}
export function Thumb({ actor, motion, hover = false, className = '', width = 260, height = 177 }) {
  const ref = useRef(null),
    [failed, fail] = useState(false),
    [loaded, ready] = useState(false),
    [visible, see] = useState(false)
  const can = actor?.ready && (!motion || actor.clips.includes(motion.id))
  useEffect(() => {
    const observer = new IntersectionObserver(([entry]) => see(entry.isIntersecting), { rootMargin: '100px' })
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [])
  useEffect(() => {
    ready(false)
    fail(false)
  }, [actor?.id, actor?.revision, motion?.id, can])
  useEffect(() => {
    if (!can || !visible) return
    let alive = true,
      timer = 0
    Promise.all([modelFor(actor), motion ? clipFor(actor, motion.id) : null])
      .then(async ([m, c]) => {
        const begin = performance.now()
        const paint = async () => {
          if (!alive) return
          let at = 0
          if (c && motion.duration)
            at = hover ? ((performance.now() - begin) / 1000) % motion.duration : motion.duration * 0.63
          await thumbnail(m, c ? sample(c, at, m) : m.reference, ref.current, !motion, () => alive)
          if (!alive) return
          ready(true)
          if (hover && c) timer = setTimeout(paint, 70)
        }
        await paint()
      })
      .catch(() => {
        if (alive) fail(true)
      })
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [actor?.id, actor?.revision, motion?.id, hover, can, visible])
  const Fallback = failed || !can ? (motion ? Film : UserRound) : LoaderCircle
  return (
    <div className={'thumb ' + className}>
      <canvas width={width} height={height} ref={ref} style={{ opacity: loaded ? 1 : 0 }} />
      {!loaded && <Fallback className={failed || !can ? '' : 'spin'} size={21} />}
    </div>
  )
}
export const fmt = (n) => String(+n.toFixed(2))
export const bytes = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.round(n / 1024) + ' KB')
export const date = (t) =>
  new Date(t).toLocaleString('zh-CN', {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })
export function Blank({ icon: Icon, title, children }) {
  return (
    <div className="empty">
      <Icon size={32} strokeWidth={1.35} />
      <strong>{title}</strong>
      {children}
    </div>
  )
}
export function Field({ label, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
    </label>
  )
}
export function Segments({ items, value, onChange }) {
  return (
    <div className="segments">
      {Object.entries(items).map(([key, label]) => (
        <button type="button" className={key === value ? 'sel' : ''} key={key} onClick={() => onChange(key)}>
          {label}
        </button>
      ))}
    </div>
  )
}
