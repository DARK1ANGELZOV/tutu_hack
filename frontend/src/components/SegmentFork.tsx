import type { ForkItem, TripContext } from '../types'

/**
 * Вилка по сегментам — самое прямое доказательство продуктового тезиса.
 *
 * Одна карточка, один и тот же корпус отзывов — и пять разных чисел.
 * Переключать контекст, чтобы увидеть разницу, не нужно: она видна сразу,
 * и это снимает главное возражение «а вы точно не пересобираете рейтинг
 * Туту под другим соусом».
 *
 * Лучший и худший сегменты подсвечены — глаз находит разброс мгновенно.
 */
/** Ниже этого разброса вилка ничего не сообщает — только занимает место. */
const MIN_INFORMATIVE_SPREAD = 0.15

export function SegmentFork({ fork, ctx }: { fork: ForkItem[]; ctx: TripContext }) {
  const scores = fork.map((f) => f.score ?? 0)
  const best = Math.max(...scores)
  const worst = Math.min(...scores)
  const spread = best - worst

  // У отеля с десятком отзывов оценка почти не двигается между сегментами:
  // сжатие к публичному рейтингу — защита от шума, и работает она правильно.
  // Но нарисованная в таком случае вилка из пяти одинаковых чисел выглядит
  // как поломка и обещает знание, которого у нас нет. Молчим честнее.
  const confident = fork.some((f) => f.confidence === 'high')
  if (!confident || spread < MIN_INFORMATIVE_SPREAD) return null

  return (
    <div className="fork">
      <span className="fork-label">
        Один отель · разные люди
        {spread >= 0.3 && <> · разброс {spread.toFixed(1)}</>}
      </span>
      {fork.map((f) => {
        const active = f.kind === ctx.kind && f.lineup === ctx.lineup
        const mark =
          spread < 0.3 ? '' : f.score === best ? ' best' : f.score === worst ? ' worst' : ''
        return (
          <div
            key={`${f.kind}-${f.lineup}`}
            className={`fork-item${active ? ' active' : ''}${mark}`}
            title={f.weak_link ? `Слабое звено: ${f.weak_link}` : undefined}
          >
            <span className="fv">{f.score?.toFixed(1) ?? '—'}</span>
            <span className="fl">{f.label}</span>
          </div>
        )
      })}
    </div>
  )
}
