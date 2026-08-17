import { useEffect, useRef, useState } from 'react'

/**
 * Поле города с подсказками.
 *
 * Печатать «Петропавловск-Камчатский» целиком — плохой способ начать
 * знакомство с продуктом. Подсказки идут с бэкенда: там же лежат синонимы
 * («Питер», «Екб»), чтобы разбор свободного текста и это поле понимали
 * город одинаково.
 *
 * Никакого запроса на каждое нажатие в Туту: справочник статический,
 * фильтрация мгновенная. Итоговое разрешение города всё равно за Туту —
 * он возвращает `meta.resolved_geo` с тем, что понял.
 */
export function CityInput({
  value, onChange,
}: { value: string; onChange: (v: string) => void }) {
  const [items, setItems] = useState<string[]>([])
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(0)
  const box = useRef<HTMLDivElement>(null)

  useEffect(() => {
    let cancelled = false
    fetch(`/api/cities?q=${encodeURIComponent(value)}`)
      .then((r) => r.json())
      .then((d) => { if (!cancelled) setItems(d.cities ?? []) })
      .catch(() => { if (!cancelled) setItems([]) })
    return () => { cancelled = true }
  }, [value])

  // Клик мимо — закрыть. Без этого список висит поверх выдачи.
  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (box.current && !box.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDocClick)
    return () => document.removeEventListener('mousedown', onDocClick)
  }, [])

  const pick = (city: string) => { onChange(city); setOpen(false) }

  return (
    <div className="city-box" ref={box}>
      <input
        className="field"
        value={value}
        placeholder="Город"
        autoComplete="off"
        onChange={(e) => { onChange(e.target.value); setOpen(true); setActive(0) }}
        onFocus={() => setOpen(true)}
        onKeyDown={(e) => {
          if (!open || items.length === 0) return
          if (e.key === 'ArrowDown') { e.preventDefault(); setActive((i) => (i + 1) % items.length) }
          else if (e.key === 'ArrowUp') { e.preventDefault(); setActive((i) => (i - 1 + items.length) % items.length) }
          else if (e.key === 'Enter') { e.preventDefault(); pick(items[active]) }
          else if (e.key === 'Escape') setOpen(false)
        }}
      />
      {open && items.length > 0 && (
        <ul className="city-list" role="listbox">
          {items.map((c, i) => (
            <li
              key={c}
              role="option"
              aria-selected={i === active}
              className={i === active ? 'active' : ''}
              onMouseEnter={() => setActive(i)}
              onMouseDown={(e) => { e.preventDefault(); pick(c) }}
            >
              {c}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
