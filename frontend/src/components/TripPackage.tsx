import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { HotelRow } from './HotelRow'
import type { HotelCard, TripContext } from '../types'

/**
 * «Поездка целиком»: дорога туда, отель, дорога обратно.
 *
 * Почему этот раздел выглядит именно так
 * --------------------------------------
 * На сайте Туту есть вкладка «Туры». В MCP её нет: на живом сервере
 * шестнадцать инструментов, поиска туров среди них нет вовсе (проверено
 * вызовом `tools/list`).
 *
 * Можно было подмешать туры со стороны и показать как данные Туту. Мы так
 * не делаем — это выдумка, и на вопрос «откуда цена» ответить было бы
 * нечем. Вместо этого поездка собирается из того, что в MCP ЕСТЬ, и прямо
 * здесь написано, что это композиция, а не готовый тур.
 *
 * Оказалось, что так даже лучше: у готового тура нельзя спросить, почему
 * в нём этот отель. Здесь можно — каждый элемент прошёл через свой
 * механизм и раскрывается до цитат из отзывов.
 */

interface Leg {
  carrier: string | null
  departure: string | null
  arrival: string | null
  duration_min: number | null
  transfers: number
  // У транспорта цена приходит числом и валютой отдельным полем, у
  // отелей — объектом. Разные формы данных Туту, не наша прихоть.
  price: number | null
  currency: string | null
  fit: number
  verdict: string
}

interface JourneyLink {
  kind: string
  label: string
  name: string
  score: number | null
  basis: string
  why: string
}

interface Journey {
  score: number | null
  weakest: string | null
  weakest_label: string | null
  headline: string
  advice: string | null
  links: JourneyLink[]
}

interface TripResult {
  session_id: string | null
  journey: Journey
  route: { origin: string; destination: string; depart: string; back: string; mode: string }
  there: Leg[]
  back: Leg[]
  hotels: HotelCard[]
  total: {
    amount: number
    currency: string
    breakdown: {
      tickets: { one_way: number; return: number; passengers: number; sum: number; note: string }
      hotel: { sum: number; basis: string; note: string }
    }
  } | null
  total_note: string | null
  how_built: string
}

const money = (m: { amount: number; currency: string } | number | null) => {
  const amount = typeof m === 'number' ? m : m?.amount
  return amount ? `${Math.round(amount).toLocaleString('ru-RU')} ₽` : '—'
}

const clock = (iso: string | null) =>
  iso ? new Date(iso).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }) : '—'

function LegCard({ leg, title }: { leg: Leg | undefined; title: string }) {
  if (!leg) {
    return (
      <div className="leg-card empty">
        <div className="leg-title">{title}</div>
        <div className="ev-stat">Туту не вернул вариантов на эту дату.</div>
      </div>
    )
  }
  return (
    <div className="leg-card">
      <div className="leg-title">{title}</div>
      <div className="leg-time">
        <b>{clock(leg.departure)}</b> → <b>{clock(leg.arrival)}</b>
        {leg.duration_min != null && (
          <span className="ev-stat">
            {' '}· {Math.floor(leg.duration_min / 60)} ч {leg.duration_min % 60} мин
          </span>
        )}
      </div>
      <div className="leg-carrier">{leg.carrier ?? 'перевозчик не указан'}</div>
      <div className="leg-bottom">
        <span className="leg-price">{money(leg.price)}</span>
        <span className="ev-stat">подходит на {leg.fit.toFixed(1)}/10</span>
      </div>
      <div className="bd-why">{leg.verdict}</div>
    </div>
  )
}

/**
 * Оценка поездки целиком — по самому слабому звену.
 *
 * Это главная мысль продукта, применённая на уровень выше отеля:
 * среднее прощает провал, а человек нет. Прекрасный отель не спасёт
 * прибытие в 4:40 утра с детьми.
 *
 * Оценки звеньев получены РАЗНЫМИ способами (отель — по отзывам, рейс —
 * по параметрам), поэтому мы их не усредняем и подписываем каждую тем,
 * чем она измерена. Слабое звено такого смешения не требует: оно
 * отвечает на вопрос «что здесь испортит поездку».
 */
function Journey({ j }: { j: Journey }) {
  if (!j || j.score === null) return null
  return (
    <div className="journey">
      <div className="journey-top">
        <div>
          <div className="journey-score">{j.score.toFixed(1)}</div>
          <div className="card-label">поездка целиком</div>
        </div>
        <div className="journey-say">
          <b>{j.headline}</b>
          {j.advice && <div className="bd-why">{j.advice}</div>}
        </div>
      </div>
      <div className="journey-links">
        {j.links.map((l) => (
          <div
            className={`journey-link${l.kind === j.weakest ? ' weak' : ''}`}
            key={l.kind}
          >
            <div className="journey-link-top">
              <span className="journey-link-label">{l.label}</span>
              <span className="journey-link-score">
                {l.score === null ? '—' : l.score.toFixed(1)}
              </span>
            </div>
            <div className="journey-link-name">{l.name}</div>
            {/* Чем измерено — обязательная подпись: у отеля и у рейса это
                принципиально разные основания, и делать вид, что они
                однородны, нельзя. */}
            <div className="micro-basis">{l.basis}</div>
            {l.kind === j.weakest && <span className="journey-flag">слабое звено</span>}
          </div>
        ))}
      </div>
    </div>
  )
}

export function TripPackage({
  ctx, initial,
}: {
  ctx: TripContext
  /** Предзаполнение от Штурмана — родитель меняет `key`, чтобы значения
      реально подхватились при монтировании. */
  initial?: { origin?: string; destination?: string
             mode?: 'rail' | 'avia' | 'bus' }
}) {
  const [origin, setOrigin] = useState(initial?.origin ?? 'Москва')
  const [destination, setDestination] = useState(initial?.destination ?? 'Казань')
  const [depart, setDepart] = useState('2026-09-12')
  const [back, setBack] = useState('2026-09-14')
  const [mode, setMode] = useState<'rail' | 'avia' | 'bus'>(initial?.mode ?? 'rail')
  const [data, setData] = useState<TripResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)

  // Штурман передаёт готовый маршрут — тогда собираем поездку сразу.
  useEffect(() => {
    if (initial?.origin || initial?.destination) void run()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const run = async () => {
    setLoading(true); setError(null); setData(null)
    try {
      setData(await api.trip({
        origin, destination, depart, back, mode, adults: 2, context: ctx, hotels: 5,
      }))
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось собрать поездку')
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <section className="hero">
        <h2>Поездка целиком — <em>и видно, почему именно такая</em>.</h2>
        <p>
          Дорога туда, отель, дорога обратно. Каждый элемент прошёл через свой
          механизм: отель разобран по отзывам похожих гостей, рейс подобран по
          параметрам под этот тип поездки. У готового тура нельзя спросить,
          почему в нём этот отель. Здесь — можно, вплоть до цитат.
        </p>
      </section>

      <div className="panel">
        <div className="panel-title">Маршрут</div>
        <div className="control-row">
          <div className="control-group">
            <label className="lbl">Откуда</label>
            <input className="field" value={origin} onChange={(e) => setOrigin(e.target.value)} />
          </div>
          <div className="control-group">
            <label className="lbl">Куда</label>
            <input className="field" value={destination}
                   onChange={(e) => setDestination(e.target.value)} />
          </div>
          <div className="control-group">
            <label className="lbl">Туда</label>
            <input className="field" type="date" value={depart}
                   onChange={(e) => setDepart(e.target.value)} />
          </div>
          <div className="control-group">
            <label className="lbl">Обратно</label>
            <input className="field" type="date" value={back}
                   onChange={(e) => setBack(e.target.value)} />
          </div>
          <div className="control-group">
            <label className="lbl">Чем</label>
            <div className="seg">
              {(['rail', 'avia', 'bus'] as const).map((m) => (
                <button key={m} aria-pressed={mode === m} onClick={() => setMode(m)}>
                  {m === 'rail' ? 'Поезд' : m === 'avia' ? 'Самолёт' : 'Автобус'}
                </button>
              ))}
            </div>
          </div>
          <div className="control-group" style={{ justifyContent: 'flex-end' }}>
            <label className="lbl">&nbsp;</label>
            <button className="btn-primary" onClick={run} disabled={loading}>
              {loading ? 'Собираем поездку…' : 'Собрать поездку'}
            </button>
          </div>
        </div>
      </div>

      {error && <div className="error">{error}</div>}

      {data && (
        <>
          <div className="trip-summary">
            <div className="trip-legs">
              <LegCard leg={data.there[0]} title={`${data.route.origin} → ${data.route.destination}`} />
              <LegCard leg={data.back[0]} title={`${data.route.destination} → ${data.route.origin}`} />
              <div className="leg-card total">
                <div className="leg-title">Поездка целиком</div>
                {data.total ? (
                  <>
                    <div className="trip-total">{money(data.total)}</div>
                    {/* Складываются величины с РАЗНОЙ семантикой: билет у Туту
                        стоит «за пассажира», номер — за весь срок целиком.
                        Молча сложить их — показать сумму меньше настоящей,
                        поэтому состав расписан прямо здесь. */}
                    <div className="ev-stat">
                      {data.total.breakdown.tickets.passengers} × билеты туда-обратно{' '}
                      {money(data.total.breakdown.tickets.sum)} + номер{' '}
                      {money(data.total.breakdown.hotel.sum)} за весь срок
                    </div>
                  </>
                ) : (
                  <div className="bd-why">{data.total_note}</div>
                )}
              </div>
            </div>
            <Journey j={data.journey} />
            <div className="trip-built">{data.how_built}</div>
          </div>

          <div className="panel-title" style={{ marginTop: 18 }}>
            Отели в {data.route.destination} — пересчитаны под вашу поездку
          </div>
          {data.hotels.map((card, i) => (
            <HotelRow
              key={card.hotel_id}
              card={{ ...card, rank: i + 1 }}
              open={openId === card.hotel_id}
              onToggle={() => setOpenId(openId === card.hotel_id ? null : card.hotel_id)}
              rowRef={() => {}}
              ctx={ctx}
              inShortlist={false}
              onShortlist={() => {}}
            />
          ))}
        </>
      )}
    </>
  )
}
