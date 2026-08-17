import { useEffect, useState } from 'react'
import { CityInput } from './CityInput'
import type { TripContext } from '../types'

/**
 * Подбор транспорта под контекст поездки.
 *
 * Важное отличие от отелей, которое видно и в интерфейсе: здесь НЕ
 * «персональный рейтинг». У транспортных офферов Туту отдаёт только
 * агрегат отзывов — рейтинг и количество, без текстов и без типа поездки
 * автора. Двойников там построить не из чего.
 *
 * Поэтому мы взвешиваем объективные параметры рейса и честно показываем
 * каждый фактор с его весом: пользователь видит, почему вариант наверху,
 * и может не согласиться. Подпись об ограничении стоит прямо в блоке,
 * а не спрятана в документации.
 */

export type TransportMode = 'rail' | 'avia' | 'bus' | 'etrain'

const MODE_LABEL: Record<TransportMode, string> = {
  rail: 'Ж/Д билеты', avia: 'Авиабилеты', bus: 'Автобусы', etrain: 'Электрички',
}

interface Factor {
  factor: string
  label: string
  weight: number
  score: number
  note: string
}

interface RouteLeg {
  from: string
  to: string
  departure_at: string
  arrival_at: string
  duration_text: string
  voyage_no: string | null
  carrier: string | null
}

interface Fit {
  offer_id: string
  carrier: string
  fit: number
  price: number | null
  currency: string
  duration_text: string
  transfers: number
  departure_at: string
  arrival_at: string
  carrier_rating: number | null
  carrier_reviews: number | null
  route: RouteLeg[]
  factors: Factor[]
  verdict: string
  checkout_url: string | null
  search_url: string | null
}

const time = (iso: string) =>
  iso ? new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '—'
const date = (iso: string) =>
  iso ? new Date(iso).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' }) : ''

export function TransportTab({
  mode, ctx, initial,
}: {
  mode: TransportMode; ctx: TripContext
  /** Предзаполнение от Штурмана. Родитель обязан менять `key`, чтобы эти
      значения реально подхватились — useState читает initial только при
      первом монтировании. */
  initial?: { origin?: string; destination?: string; date?: string }
}) {
  const [from, setFrom] = useState(initial?.origin ?? 'Москва')
  const [to, setTo] = useState(initial?.destination ?? 'Казань')
  const [day, setDay] = useState(initial?.date ?? '2026-09-12')
  const [rows, setRows] = useState<Fit[] | null>(null)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)

  // Штурман передаёт готовый маршрут — тогда результат нужен сразу,
  // а не только заполненные поля. Обычный переход по навбару initial
  // не передаёт, и это поведение не трогает.
  useEffect(() => {
    if (initial?.origin || initial?.destination) void search()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const search = async () => {
    setBusy(true); setError(null); setRows(null)
    try {
      const res = await fetch('/api/transport', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          origin: from, destination: to, date: day,
          mode, adults: 2, limit: 8, context: ctx,
        }),
      })
      if (!res.ok) throw new Error((await res.json()).detail ?? 'Ошибка поиска')
      const data = await res.json()
      setRows(data.results); setNote(data.note)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось выполнить поиск')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="panel">
      <div className="panel-title">{MODE_LABEL[mode]} · подбор под вашу поездку</div>

      <div className="control-row">
        <div className="control-group">
          <label className="lbl">Откуда</label>
          <CityInput value={from} onChange={setFrom} />
        </div>
        <div className="control-group">
          <label className="lbl">Куда</label>
          <CityInput value={to} onChange={setTo} />
        </div>
        <div className="control-group">
          <label className="lbl">Дата</label>
          <input className="field" type="date" value={day} onChange={(e) => setDay(e.target.value)} />
        </div>
        <div className="control-group">
          <label className="lbl">&nbsp;</label>
          <button className="btn-primary" onClick={search} disabled={busy}>
            {busy ? 'Ищем…' : 'Подобрать'}
          </button>
        </div>
      </div>

      {error && <div className="error" style={{ marginTop: 14 }}>{error}</div>}

      {rows && rows.length === 0 && (
        <div className="empty" style={{ marginTop: 14 }}>
          Туту не вернул вариантов на эту дату и направление.
        </div>
      )}

      {rows && rows.length > 0 && (
        <div style={{ marginTop: 16 }}>
          <div className="list">
            {rows.map((r, i) => (
              <div key={r.offer_id || i}>
                <div
                  className={`tr-card${openId === r.offer_id ? ' open' : ''}`}
                  onClick={() => setOpenId(openId === r.offer_id ? null : r.offer_id)}
                >
                  <div className="tr-time">
                    <b>{time(r.departure_at)}</b>
                    <span className="tr-dash" />
                    <b>{time(r.arrival_at)}</b>
                    <span className="ev-stat">{date(r.arrival_at)}</span>
                  </div>

                  <div className="tr-main">
                    <div className="tr-carrier">{r.carrier}</div>
                    <div className="card-meta">
                      <span>{r.duration_text}</span>
                      <span className="sep">·</span>
                      <span>{r.transfers === 0 ? 'без пересадок' : `пересадок: ${r.transfers}`}</span>
                      {r.carrier_rating != null && (
                        <>
                          <span className="sep">·</span>
                          <span>★ {r.carrier_rating.toFixed(1)}
                            {r.carrier_reviews ? ` (${r.carrier_reviews.toLocaleString('ru-RU')})` : ''}
                          </span>
                        </>
                      )}
                    </div>
                    <div className="tr-verdict">{r.verdict}</div>
                  </div>

                  <div className="tr-right">
                    <div className="tr-fit">{r.fit.toFixed(1)}</div>
                    <div className="cap">подходит вам</div>
                    {r.price != null && (
                      <div className="tr-price">
                        {Math.round(r.price).toLocaleString('ru-RU')} ₽
                      </div>
                    )}
                  </div>
                </div>

                {openId === r.offer_id && (
                  <div className="evidence">
                    <div className="ev-head" style={{ color: 'var(--kite-text-primary)' }}>
                      Маршрут
                    </div>
                    {r.route.map((leg, k) => (
                      <div className="tr-leg" key={k}>
                        <div className="tr-leg-line">
                          <span className="tr-dot" />
                          <div>
                            <b>{time(leg.departure_at)}</b> {leg.from}
                          </div>
                        </div>
                        <div className="tr-leg-mid">
                          {leg.duration_text}
                          {leg.voyage_no && ` · рейс ${leg.voyage_no}`}
                          {leg.carrier && ` · ${leg.carrier}`}
                        </div>
                        <div className="tr-leg-line">
                          <span className="tr-dot end" />
                          <div>
                            <b>{time(leg.arrival_at)}</b> {leg.to}
                          </div>
                        </div>
                      </div>
                    ))}

                    <div className="bars">
                      <div className="panel-title">
                        Из чего сложилась оценка · вес показывает, что важно для вашей поездки
                      </div>
                      {[...r.factors]
                        .filter((f) => f.weight > 0)
                        .sort((a, b) => b.weight - a.weight)
                        .map((f) => (
                          <div className="bar-row" key={f.factor}>
                            <span className="bar-name">
                              {f.label}<span className="bar-w">×{f.weight.toFixed(1)}</span>
                            </span>
                            <span className="bar-track">
                              <span
                                className="bar-fill"
                                style={{
                                  width: `${f.score * 10}%`,
                                  background: f.score >= 8.5 ? 'var(--kite-text-positive)'
                                    : f.score >= 6.5 ? 'var(--kite-border-warning)'
                                    : 'var(--kite-text-negative)',
                                }}
                              />
                            </span>
                            <span className="bar-val">{f.score.toFixed(1)}</span>
                          </div>
                        ))}
                      {[...r.factors].sort((a, b) => b.weight - a.weight).slice(0, 3).map((f) => (
                        <div className="ev-stat" key={f.factor} style={{ marginTop: 4 }}>
                          {f.label}: {f.note}
                        </div>
                      ))}
                    </div>

                    {(r.checkout_url || r.search_url) && (
                      <a className="link-out" target="_blank" rel="noreferrer"
                         href={r.checkout_url ?? r.search_url ?? '#'}>
                        Выбрать на Туту →
                      </a>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>

          {note && <div className="footer-note">{note}</div>}
        </div>
      )}
    </div>
  )
}
