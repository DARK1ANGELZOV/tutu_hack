import type { HotelCard, TripContext } from '../types'
import { EvidencePanel } from './EvidencePanel'
import { SegmentFork } from './SegmentFork'

const money = (m: HotelCard['price']) =>
  m ? `${Math.round(m.amount).toLocaleString('ru-RU')} ₽` : '—'

/**
 * Одна строка «почему такая оценка», видимая всегда.
 *
 * Формулируется из того же расчёта, что и число: слабое звено — это тот
 * аспект, который сильнее всего утянул оценку вниз для ЭТОГО типа поездки.
 * Никакого пересказа моделью: берём поле, которое участвовало в вычислении.
 */
function WhyLine({ a }: { a: NonNullable<HotelCard['analysis']> }) {
  const weak = a.aspects.find((x) => x.aspect === a.weak_link_aspect)
  const risk = a.risks[0]
  if (!weak && !risk) return null

  return (
    <div className="whyline">
      {weak && weak.score != null && (
        <span className="whyline-part">
          <span
            className="whyline-term"
            title={'Слабое звено — худший из важных для вашей поездки аспектов. '
              + 'Именно он вычитается из среднего: одна серьёзная проблема портит '
              + 'поездку, даже если всё остальное отлично.'}
          >
            Слабое звено
          </span>
          {' — '}<b>{weak.label.toLowerCase()}</b>, {weak.score.toFixed(1)}
          {weak.complaint_probability != null && (
            <> · пожалуются ~{Math.round(weak.complaint_probability * 100)}%</>
          )}
        </span>
      )}
      {risk && (!weak || risk.aspect !== weak.aspect) && (
        <span className="whyline-part dim">
          чаще всего жалуются на <b>{risk.label.toLowerCase()}</b>
        </span>
      )}
    </div>
  )
}

export function HotelRow({
  card, open, onToggle, prevRank, rowRef, ctx, inShortlist, onShortlist,
}: {
  card: HotelCard
  open: boolean
  onToggle: () => void
  prevRank?: number
  rowRef: (el: HTMLElement | null) => void
  ctx: TripContext
  inShortlist: boolean
  onShortlist: () => void
}) {
  const a = card.analysis
  const rank = card.rank ?? 0

  // Отель без отзывов: 0.00 в десятибалльной шкале — это отсутствие данных,
  // а не плохая оценка. Показывать его как число значило бы утверждать то,
  // чего мы не знаем.
  const score = (v: number | null | undefined) =>
    v == null || v === 0 ? null : v
  const moved = prevRank && prevRank !== rank ? prevRank - rank : 0

  const delta = score(a?.personal_rating) == null ? null : (a?.delta ?? null)
  const deltaClass = delta == null ? 'flat' : delta > 0.05 ? 'up' : delta < -0.05 ? 'down' : 'flat'
  const changed = delta != null && Math.abs(delta) >= 0.1

  // Жалобы на район показываем прямо в шапке: это единственный риск,
  // который человек хочет видеть ДО того, как откроет карточку.
  const safety = a?.risks.find((r) => r.aspect === 'safety')

  return (
    <div ref={rowRef as (el: HTMLDivElement | null) => void}>
      <div
        className={`card${open ? ' open' : ''}${a?.confidence === 'low' ? ' dim' : ''}`}
        onClick={onToggle}
        role="button"
        tabIndex={0}
        onKeyDown={(e) => e.key === 'Enter' && onToggle()}
      >
        <div className="rank">
          {rank}
          {moved !== 0 && (
            <span className={`moved ${moved > 0 ? 'up' : 'down'}`}>
              {moved > 0 ? `▲${moved}` : `▼${-moved}`}
            </span>
          )}
        </div>

        {card.photos?.[0] ? (
          <img className="thumb" src={card.photos[0]} alt="" loading="lazy" />
        ) : (
          <div className="thumb-empty">нет фото</div>
        )}

        <div className="card-main">
          <h3>{card.name}</h3>
          <div className="card-meta">
            {card.stars ? <span className="stars">{'★'.repeat(card.stars)}</span> : null}
            {card.price && (
              <><span className="sep">·</span><span>{money(card.price)} за поездку</span></>
            )}
            {card.review_count && (
              <><span className="sep">·</span><span>{card.review_count} отзывов</span></>
            )}
            {a && a.twins_count > 0 && (
              <span className="twins">◈ {a.twins_count} похожих гостей</span>
            )}
            {safety && <span className="badge-safety">жалобы на район</span>}
            {a?.confidence === 'low' && <span className="badge-low">мало данных</span>}
            {a?.confidence === 'medium' && (
              <span className="badge-low">оценка ориентировочная</span>
            )}
            {card.error && <span className="badge-low">{card.error}</span>}
          </div>
          <button
            className={`btn-shortlist${inShortlist ? ' on' : ''}`}
            style={{ marginTop: 8 }}
            onClick={(e) => { e.stopPropagation(); onShortlist() }}
          >
            {inShortlist ? '✓ В сравнении' : '+ В сравнение'}
          </button>
        </div>

        <div className="ratings">
          <div className={`rating-public${changed ? '' : ' same'}`}>
            <div className="num">{score(card.public_rating)?.toFixed(2) ?? '—'}</div>
            <div className="cap">для всех</div>
          </div>
          <span className="arrow">→</span>
          <div className="rating-personal">
            <div className="num">{score(a?.personal_rating)?.toFixed(2) ?? '—'}</div>
            <div className="cap">для вас</div>
            {delta != null && (
              <div className={`delta ${deltaClass}`}>
                {delta > 0 ? '+' : ''}{delta.toFixed(2)}
              </div>
            )}
          </div>
        </div>

        {/* Причина оценки — БЕЗ раскрытия карточки.
            Разбор до слагаемых лежал за кнопкой, и половина людей его не
            открывала: они видели число, отличающееся от витрины, и никакого
            основания рядом. Одна строка отвечает на главный вопрос сразу,
            а подробности остаются по клику для тех, кому нужно. */}
        {a && <WhyLine a={a} />}

        {card.fork && card.fork.length > 0 && <SegmentFork fork={card.fork} ctx={ctx} />}
      </div>

      {open && a && (
        <EvidencePanel analysis={a} checkoutUrl={card.checkout_url} photos={card.photos} />
      )}
    </div>
  )
}
