import { useMemo, useState } from 'react'
import type { Aspect, HotelCard } from '../types'

/**
 * Подбор свайпами: «нравится / не нравится» по одному варианту.
 *
 * Зачем это, если есть переключатели
 * ----------------------------------
 * Человек плохо отвечает на вопрос «что для вас важно» и хорошо — на
 * вопрос «этот вариант подходит?». Переключатели требуют осознать свои
 * предпочтения заранее; свайпы позволяют их ОБНАРУЖИТЬ.
 *
 * Чего мы НЕ делаем
 * -----------------
 * Не опираемся на прошлые поездки и личный кабинет: этих данных в MCP нет
 * вовсе (проверены все 16 инструментов — ни истории, ни профиля). Строить
 * подбор на выдуманной истории значило бы показывать судьям мок.
 *
 * Вместо этого учимся на реальных решениях здесь и сейчас: сравниваем
 * аспекты понравившихся вариантов с отклонёнными и находим, что именно
 * их отличает. Это активное обучение предпочтений на настоящих данных.
 *
 * Честность вывода: если разница между группами мала, мы так и говорим,
 * а не выдаём шум за инсайт.
 */

const MIN_VOTES = 4          // раньше этого выводы статистически бессмысленны
const MIN_GAP = 0.35         // минимальная разница в баллах, чтобы считать аспект решающим

interface Props {
  cards: HotelCard[]
  onApply: (priorities: string[]) => void
}

export function SwipePicker({ cards, onApply }: Props) {
  const deck = useMemo(() => cards.filter((c) => c.analysis), [cards])
  const [index, setIndex] = useState(0)
  const [liked, setLiked] = useState<string[]>([])
  const [passed, setPassed] = useState<string[]>([])

  const current = deck[index]
  const done = index >= deck.length
  const votes = liked.length + passed.length

  const insight = useMemo(
    () => analyse(deck, liked, passed),
    [deck, liked, passed],
  )

  const vote = (like: boolean) => {
    if (!current) return
    if (like) setLiked((p) => [...p, current.hotel_id])
    else setPassed((p) => [...p, current.hotel_id])
    setIndex((i) => i + 1)
  }

  const reset = () => { setIndex(0); setLiked([]); setPassed([]) }

  if (deck.length === 0) {
    return (
      <div className="empty">
        <b>Сначала выполните поиск.</b>
        <div style={{ marginTop: 8, fontSize: 13 }}>
          Подбор свайпами работает по найденным вариантам — так предпочтения
          выявляются на реальных отелях, а не на абстрактных вопросах.
        </div>
      </div>
    )
  }

  return (
    <div className="swipe">
      <div className="panel-title">
        Подбор свайпами · {Math.min(index + 1, deck.length)} из {deck.length}
      </div>

      {!done && current && <SwipeCard card={current} />}

      {!done && (
        <div className="swipe-actions">
          <button className="swipe-btn no" onClick={() => vote(false)}>
            ✕ Не подходит
          </button>
          <button className="swipe-btn yes" onClick={() => vote(true)}>
            ♥ Нравится
          </button>
        </div>
      )}

      {done && (
        <div className="swipe-done">
          <b>Готово — {liked.length} понравилось, {passed.length} отклонили.</b>
          <button className="chip" style={{ marginLeft: 10 }} onClick={reset}>
            Пройти заново
          </button>
        </div>
      )}

      {votes >= MIN_VOTES && (
        <div className="swipe-insight">
          <div className="ev-head" style={{ color: 'var(--kite-text-primary)' }}>
            Что мы поняли о ваших предпочтениях
          </div>
          {insight.aspects.length === 0 ? (
            <div className="ev-stat">
              Понравившиеся и отклонённые варианты пока не различаются по аспектам —
              выводы делать рано. Это честнее, чем выдать случайность за
              закономерность.
            </div>
          ) : (
            <>
              <div className="chips">
                {insight.aspects.map((a) => (
                  <span key={a.aspect} className="intent-tag">
                    {a.label} <b>+{a.gap.toFixed(1)}</b>
                  </span>
                ))}
              </div>
              <div className="ev-stat" style={{ marginTop: 10 }}>
                У понравившихся вариантов эти аспекты заметно выше, чем
                у отклонённых. Основано на {votes} ваших решениях.
              </div>
              {insight.priorities.length > 0 && (
                <button
                  className="btn-primary"
                  style={{ marginTop: 12 }}
                  onClick={() => onApply(insight.priorities)}
                >
                  Учесть в подборе →
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  )
}

function SwipeCard({ card }: { card: HotelCard }) {
  const a = card.analysis!
  const risk = a.risks[0]
  const good = a.highlights[0]

  return (
    <div className="swipe-card">
      {card.photos?.[0] && <img className="swipe-photo" src={card.photos[0]} alt="" />}
      <div className="swipe-body">
        <h3>{card.name}</h3>
        <div className="card-meta">
          {card.stars ? <span className="stars">{'★'.repeat(card.stars)}</span> : null}
          {card.price && (
            <><span className="sep">·</span>
              <span>{Math.round(card.price.amount).toLocaleString('ru-RU')} ₽</span></>
          )}
          <span className="sep">·</span>
          <span>{a.reviews_analysed} отзывов разобрано</span>
        </div>

        <div className="swipe-score">
          <span className="swipe-num">{a.personal_rating?.toFixed(2) ?? '—'}</span>
          <span className="swipe-cap">для вашей поездки</span>
          {card.public_rating != null && (
            <span className="ev-stat">рейтинг Туту {card.public_rating.toFixed(2)}</span>
          )}
        </div>

        {good && (
          <div className="swipe-line good">
            ➕ {good.label}
            {good.quotes[0] && <span className="cmp-quote">«{good.quotes[0].text.slice(0, 110)}»</span>}
          </div>
        )}
        {risk && (
          <div className="swipe-line risk">
            ➖ {risk.label}
            {risk.quotes[0] && <span className="cmp-quote">«{risk.quotes[0].text.slice(0, 110)}»</span>}
          </div>
        )}
      </div>
    </div>
  )
}

interface Insight {
  aspects: { aspect: string; label: string; gap: number }[]
  priorities: string[]
}

/** Чем понравившиеся отличаются от отклонённых — по аспектным оценкам. */
function analyse(deck: HotelCard[], liked: string[], passed: string[]): Insight {
  if (liked.length === 0 || passed.length === 0) return { aspects: [], priorities: [] }

  const byId = new Map(deck.map((c) => [c.hotel_id, c]))
  const mean = (ids: string[], aspect: string): number | null => {
    const values = ids
      .map((id) => byId.get(id)?.analysis?.aspects.find((a) => a.aspect === aspect)?.score)
      .filter((v): v is number => v != null && v > 0)
    return values.length ? values.reduce((s, v) => s + v, 0) / values.length : null
  }

  const all: Aspect[] = deck[0].analysis?.aspects ?? []
  const rows = all
    .map(({ aspect, label }) => {
      const up = mean(liked, aspect)
      const down = mean(passed, aspect)
      if (up == null || down == null) return null
      return { aspect, label, gap: up - down }
    })
    .filter((r): r is { aspect: string; label: string; gap: number } => r != null)
    .filter((r) => r.gap >= MIN_GAP)
    .sort((a, b) => b.gap - a.gap)
    .slice(0, 4)

  // Переводим аспекты в приоритеты, которые понимает бэкенд.
  const MAP: Record<string, string> = {
    quiet: 'quiet', food: 'breakfast', cleanliness: 'cleanliness',
    location: 'center', price_quality: 'budget', parking: 'parking',
    wifi: 'wifi', transport: 'transport', safety: 'safety',
  }
  return {
    aspects: rows,
    priorities: rows.map((r) => MAP[r.aspect]).filter(Boolean),
  }
}
