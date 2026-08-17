import type { HotelCard, TripContext } from '../types'

/**
 * Сравнение шортлиста — экран, ради которого человек обычно открывает
 * двенадцать вкладок.
 *
 * Здесь важен один принцип: сравниваем не «характеристики вообще», а
 * аспекты, взвешенные под ЭТУ поездку. Строки отсортированы по весу, так
 * что сверху то, что для этого человека решает, а не то, что принято
 * показывать в таблицах отелей.
 *
 * Лучшее значение в строке подсвечено, худшее помечено. Это единственный
 * способ читать таблицу за секунды, а не сравнивать числа глазами.
 */

const money = (m: HotelCard['price']) =>
  m ? `${Math.round(m.amount).toLocaleString('ru-RU')} ₽` : '—'

interface Props {
  cards: HotelCard[]
  ctx: TripContext
  onRemove: (id: string) => void
  onClear: () => void
}

export function Comparison({ cards, ctx, onRemove, onClear }: Props) {
  if (cards.length === 0) {
    return (
      <div className="empty">
        <b>Шортлист пуст.</b>
        <div style={{ marginTop: 8, fontSize: 13 }}>
          Отметьте варианты кнопкой «В сравнение» на карточках — здесь появится
          таблица по аспектам, важным именно для вашей поездки.
        </div>
      </div>
    )
  }

  // Аспекты берём из первой карточки, но упорядочиваем по весу: сверху то,
  // что важно этой поездке.
  const aspects = (cards[0].analysis?.aspects ?? [])
    .filter((a) => a.weight > 0)
    .sort((a, b) => b.weight - a.weight)
    .slice(0, 9)

  // 0.00 — это «нет данных», а не оценка; в таблице показываем прочерк.
  const clean = (v: number | null | undefined) => (v == null || v === 0 ? null : v)

  const scoreOf = (c: HotelCard, id: string) =>
    clean(c.analysis?.aspects.find((a) => a.aspect === id)?.score)

  // Победитель по персональной оценке — но только если ему можно доверять.
  const trusted = cards.filter((c) => c.analysis?.confidence !== 'low')
  const winner = (trusted.length ? trusted : cards).reduce((best, c) =>
    (c.analysis?.personal_rating ?? 0) > (best.analysis?.personal_rating ?? 0) ? c : best,
  )
  const cheapest = cards.reduce((best, c) =>
    (c.price?.amount ?? Infinity) < (best.price?.amount ?? Infinity) ? c : best,
  )

  return (
    <div className="cmp">
      <div className="cmp-head">
        <div>
          <h3>Сравнение · {cards.length} вариант{cards.length > 1 ? 'а' : ''}</h3>
          <span className="ev-stat">
            Аспекты отсортированы по важности для вашей поездки
          </span>
        </div>
        <button className="chip" onClick={onClear}>Очистить</button>
      </div>

      {/* Вывод — до таблицы: человек должен получить ответ, а не данные */}
      <div className="cmp-verdict">
        <b>{winner.name}</b> — лучший для вашей поездки
        {winner.analysis?.personal_rating != null && (
          <> ({winner.analysis.personal_rating.toFixed(2)})</>
        )}
        {winner.analysis?.weak_link_aspect && (
          <>. Слабое место — {aspectLabel(winner, winner.analysis.weak_link_aspect)}</>
        )}
        {cheapest.hotel_id !== winner.hotel_id && (
          <>. Дешевле всех — {cheapest.name} ({money(cheapest.price)}), но по вашим
            приоритетам он ниже</>
        )}
        .
      </div>

      <div className="cmp-scroll">
        <table className="cmp-table">
          <thead>
            <tr>
              <th className="cmp-rowhead">Показатель</th>
              {cards.map((c) => (
                <th key={c.hotel_id}>
                  <div className="cmp-hotel">
                    {c.photos?.[0] && <img src={c.photos[0]} alt="" loading="lazy" />}
                    <span className="cmp-name">{c.name}</span>
                    <button
                      className="cmp-remove"
                      onClick={() => onRemove(c.hotel_id)}
                      title="Убрать из сравнения"
                    >
                      ✕
                    </button>
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            <Row
              label="Для вас"
              cards={cards}
              value={(c) => clean(c.analysis?.personal_rating)}
              strong
            />
            <Row
              label="Рейтинг Туту"
              cards={cards}
              value={(c) => clean(c.public_rating)}
              muted
            />
            <tr className="cmp-sep">
              <td colSpan={cards.length + 1}>Важно для вашей поездки</td>
            </tr>
            {aspects.map((a) => (
              <Row
                key={a.aspect}
                label={a.label}
                weight={a.weight}
                derived={a.is_derived}
                cards={cards}
                value={(c) => scoreOf(c, a.aspect)}
              />
            ))}
            <tr className="cmp-sep">
              <td colSpan={cards.length + 1}>Прочее</td>
            </tr>
            <tr>
              <td className="cmp-rowhead">Цена за поездку</td>
              {cards.map((c) => (
                <td key={c.hotel_id}>
                  <span className={c.hotel_id === cheapest.hotel_id ? 'cmp-best' : ''}>
                    {money(c.price)}
                  </span>
                </td>
              ))}
            </tr>
            <tr>
              <td className="cmp-rowhead">Похожих гостей</td>
              {cards.map((c) => (
                <td key={c.hotel_id}>
                  {c.analysis?.twins_count ?? 0}
                  {c.analysis?.confidence === 'low' && (
                    <span className="badge-low" style={{ marginLeft: 6 }}>мало</span>
                  )}
                </td>
              ))}
            </tr>
            <tr>
              <td className="cmp-rowhead">Главный риск</td>
              {cards.map((c) => {
                const risk = c.analysis?.risks[0]
                return (
                  <td key={c.hotel_id} className="cmp-risk">
                    {risk ? risk.label : '—'}
                    {risk?.quotes[0] && (
                      <span className="cmp-quote">«{risk.quotes[0].text.slice(0, 90)}»</span>
                    )}
                  </td>
                )
              })}
            </tr>
            <tr>
              <td className="cmp-rowhead" />
              {cards.map((c) => (
                <td key={c.hotel_id}>
                  {c.checkout_url && (
                    <a className="link-out" href={c.checkout_url} target="_blank" rel="noreferrer">
                      Забронировать
                    </a>
                  )}
                </td>
              ))}
            </tr>
          </tbody>
        </table>
      </div>

      <div className="footer-note">
        Оценки пересчитаны под контекст: {labelKind(ctx.kind)}, {labelLineup(ctx.lineup)}
        {ctx.priorities.length > 0 && <>, важно: {ctx.priorities.join(', ')}</>}.
        Измените контекст выше — таблица пересчитается.
      </div>
    </div>
  )
}

function Row({
  label, cards, value, weight, derived, strong, muted,
}: {
  label: string
  cards: HotelCard[]
  value: (c: HotelCard) => number | null
  weight?: number
  derived?: boolean
  strong?: boolean
  muted?: boolean
}) {
  const values = cards.map(value)
  const known = values.filter((v): v is number => v != null)
  const best = known.length > 1 ? Math.max(...known) : null
  const worst = known.length > 1 ? Math.min(...known) : null

  return (
    <tr>
      <td className="cmp-rowhead">
        {label}
        {weight != null && <span className="bar-w"> ×{weight.toFixed(1)}</span>}
        {derived && <span className="ev-derived" style={{ marginLeft: 6 }}>нет у Туту</span>}
      </td>
      {cards.map((c, i) => {
        const v = values[i]
        const cls = [
          strong ? 'cmp-strong' : '',
          muted ? 'cmp-muted' : '',
          v != null && best != null && v === best && best !== worst ? 'cmp-best' : '',
          v != null && worst != null && v === worst && best !== worst ? 'cmp-worst' : '',
        ].filter(Boolean).join(' ')
        return (
          <td key={c.hotel_id}>
            <span className={cls}>{v != null ? v.toFixed(2) : '—'}</span>
          </td>
        )
      })}
    </tr>
  )
}

function aspectLabel(card: HotelCard, aspectId: string): string {
  return card.analysis?.aspects.find((a) => a.aspect === aspectId)?.label ?? aspectId
}

const labelKind = (k: string) => (k === 'business' ? 'командировка' : 'отдых')
const labelLineup = (l: string) =>
  ({ solo: 'один', couple: 'вдвоём', family_kids: 'с детьми', group: 'компанией' }[l] ?? l)
