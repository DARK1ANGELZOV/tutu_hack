import { ScoreBreakdown } from './ScoreBreakdown'
import type { Analysis, Aspect, PublicGap, Quote } from '../types'

const pct = (v: number) => `${Math.round(v * 100)}%`

function QuoteBlock({ q }: { q: Quote }) {
  return (
    <div className="quote">
      «{q.text}»
      <span className="who">
        — {q.author}, <b>{q.segment_label}</b>
        {q.date && `, ${q.date}`}
        {q.source && q.source !== 'Туту' && ` · ${q.source}`}
      </span>
    </div>
  )
}

function EvidenceItem({ a, tone }: { a: Aspect; tone: 'risk' | 'good' }) {
  const gap = a.neg_share - a.other_neg_share
  const share = tone === 'risk' ? a.neg_share : 1 - a.neg_share
  return (
    <div className="ev-item">
      <div className="ev-item-top">
        <span className="ev-label">{a.label}</span>
        {a.is_derived && <span className="ev-derived">нет у Туту</span>}
        {a.validated && (
          <span
            className={`ev-validated${a.beats_rating ? ' strong' : ''}`}
            title={`Проверено на отложенной выборке: ρ=${a.validated.rho}, p=${a.validated.p}. `
              + `Публичный рейтинг на той же задаче: ρ=${a.validated.public_rho}`}
          >
            {a.beats_rating ? 'точнее рейтинга' : 'проверено'}
          </span>
        )}
        <span className="ev-stat">{pct(share)} упоминаний у похожих гостей</span>
        {tone === 'risk' && a.complaint_probability != null && (
          <span
            className="ev-prob"
            title={'Калибровано логистической регрессией на 170 парах '
              + '«балл аспекта → доля жалоб в последующих отзывах». '
              + 'Средняя ошибка 0.128 против 0.188 у постоянного прогноза.'}
          >
            ~{Math.round(a.complaint_probability * 100)}% гостей пожалуются
          </span>
        )}
        {tone === 'risk' && gap > 0.05 && (
          <span className="ev-gap">+{Math.round(gap * 100)} п.п. к остальным</span>
        )}
      </div>
      {a.quotes.map((q, i) => <QuoteBlock key={i} q={q} />)}
    </div>
  )
}

/**
 * Контраст «витрина ↔ гости»: где наша оценка сильнее всего расходится
 * с тем, что Туту показывает на карточке отеля.
 *
 * Сравниваются только аспекты, у которых есть публичная оценка Туту —
 * производный аспект сравнивать не с чем, и выдумывать ему «публичное
 * значение» было бы подлогом.
 */
function PublicGaps({ gaps }: { gaps: PublicGap[] }) {
  if (!gaps.length) return null
  return (
    <div className="gaps">
      <div className="ev-head" style={{ color: 'var(--kite-text-primary)' }}>
        Витрина Туту ↔ что говорят похожие гости
      </div>
      {gaps.map((g) => (
        <div className="gap-row" key={g.aspect}>
          <span className="gap-name">{g.label}</span>
          <span className="gap-pair">
            <span className="gap-pub">Туту {g.public.toFixed(1)}</span>
            <span>→</span>
            <span className={`gap-val ${g.gap < 0 ? 'down' : 'up'}`}>
              для вас {g.personal.toFixed(1)}
            </span>
          </span>
          <span className="ev-stat">
            {g.gap > 0 ? 'лучше' : 'хуже'} на {Math.abs(g.gap).toFixed(1)}
          </span>
        </div>
      ))}
    </div>
  )
}

/**
 * Признаки, которые касаются всего корпуса отзывов, а не отдельного аспекта:
 * подозрение на накрутку и скачок качества.
 *
 * Показываем ОБА направления дрейфа. Соблазн показывать только ухудшение
 * велик — «отель испортился» звучит полезнее, — но односторонний фильтр
 * превращает инструмент в генератор тревоги. Отель, который починился,
 * человеку знать так же важно: старые плохие отзывы тянут его рейтинг вниз
 * незаслуженно.
 */
function CorpusFlags({ analysis }: { analysis: Analysis }) {
  const fraud = analysis.fraud
  const drift = analysis.drift
  const suspicious = fraud?.is_suspicious
  const shifted = drift && drift.direction !== 'stable' && drift.breakpoint

  if (!suspicious && !shifted) return null

  return (
    <div className="corpus-flags">
      {suspicious && (
        <div className="flag warn">
          <b>Отзывы выглядят неестественно.</b>{' '}
          {fraud!.reasons.join('; ')}. Это не обвинение и не приговор —
          повод читать оценки осторожнее.
        </div>
      )}
      {shifted && (
        <div className={`flag ${drift!.direction === 'improved' ? 'good' : 'warn'}`}>
          <b>
            Качество {drift!.direction === 'improved' ? 'выросло' : 'упало'}{' '}
            около {drift!.breakpoint}.
          </b>{' '}
          Было {drift!.before?.toFixed(1)} → стало {drift!.after?.toFixed(1)}.
          Средний рейтинг этого не показывает: он смешивает годы в одно число.
        </div>
      )}
    </div>
  )
}

function AspectBars({ aspects }: { aspects: Aspect[] }) {
  const shown = aspects
    .filter((a) => a.weight > 0 && a.score !== null)
    .sort((a, b) => b.weight - a.weight)
    .slice(0, 9)

  return (
    <div className="bars">
      <div className="panel-title">
        Аспекты · ✓ — предсказательная сила проверена на отложенной выборке
      </div>
      {shown.map((a) => {
        const score = a.score ?? 0
        const color =
          score >= 8.5
            ? 'var(--kite-text-positive)'
            : score >= 7
            ? 'var(--kite-border-warning)'
            : 'var(--kite-text-negative)'
        return (
          <div className="bar-row" key={a.aspect}>
            <span className="bar-name">
              {a.label}
              {a.beats_rating && <span className="bar-check" title="Предсказывает жалобы точнее публичного рейтинга (docs/14)">✓</span>}
              <span className="bar-w">×{a.weight.toFixed(1)}</span>
            </span>
            <span className="bar-track">
              <span className="bar-fill" style={{ width: `${score * 10}%`, background: color }} />
              {a.public_score != null && (
                <span className="bar-public" style={{ left: `${a.public_score * 10}%` }} />
              )}
            </span>
            <span className="bar-val">{score.toFixed(1)}</span>
          </div>
        )
      })}
    </div>
  )
}

/**
 * Реальные фотографии отеля из ответа Туту.
 *
 * Намеренно НЕ подписываем их под конкретные жалобы («вот то самое окно»):
 * связи между фото и отзывом в данных нет, и утверждать её означало бы
 * выдумывать факт — ровно то, чего этот продукт себе не позволяет.
 * Генерировать изображения номера тем более нельзя: человек приедет
 * и увидит другую комнату.
 */
function Photos({ photos }: { photos: string[] }) {
  const shots = photos.slice(0, 4)
  if (!shots.length) return null
  return (
    <div className="bars">
      <div className="panel-title">Фотографии отеля · из ответа Туту, без обработки</div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
        {shots.map((src, i) => (
          <img
            key={i}
            src={src}
            alt=""
            loading="lazy"
            style={{
              width: 150, height: 108, objectFit: 'cover',
              borderRadius: 'var(--radius-sm)', background: 'var(--kite-bg-page)',
            }}
          />
        ))}
      </div>
    </div>
  )
}

export function EvidencePanel({
  analysis, checkoutUrl, photos,
}: { analysis: Analysis; checkoutUrl: string | null; photos: string[] }) {
  return (
    <div className="evidence">
      <div className="verdict">{analysis.verdict}</div>

      {analysis.breakdown && <ScoreBreakdown b={analysis.breakdown} />}
      <CorpusFlags analysis={analysis} />

      <PublicGaps gaps={analysis.public_gaps} />

      <div className="ev-grid">
        <div>
          {/* Главные проблемы — по реальной частоте жалоб всего корпуса.
              Holdout-проверка показала, что частотный отбор надёжнее
              «специфичного для вас»: он покрывает 65% реальных жалоб
              гостя против 51%. Подробности — docs/13. */}
          <div className="ev-head risk">На что жалуются в этом отеле</div>
          {analysis.risks.length === 0 && (
            <div className="ev-stat">Систематических жалоб в отзывах не нашлось.</div>
          )}
          {analysis.risks.map((a) => <EvidenceItem key={a.aspect} a={a} tone="risk" />)}

          {analysis.personal_risks?.length > 0 && (
            <div className="personal-risk-block">
              <div className="ev-head" style={{ color: 'var(--kite-text-brand)' }}>
                Заденет вас сильнее, чем остальных
              </div>
              {analysis.personal_risks.map((a) => (
                <EvidenceItem key={a.aspect} a={a} tone="risk" />
              ))}
            </div>
          )}
        </div>
        <div>
          <div className="ev-head good">Что понравится</div>
          {analysis.highlights.length === 0 && (
            <div className="ev-stat">Недостаточно отзывов для уверенных плюсов.</div>
          )}
          {analysis.highlights.map((a) => <EvidenceItem key={a.aspect} a={a} tone="good" />)}
        </div>
      </div>

      <AspectBars aspects={analysis.aspects} />
      <Photos photos={photos} />

      <div className="footer-note">
        Проанализировано <b>{analysis.reviews_analysed}</b> отзывов, из них похожих
        на вашу поездку — <b>{analysis.twins_count}</b> (эффективный вес{' '}
        {analysis.n_effective}). Все цитаты приведены дословно из ответа Туту MCP.
      </div>

      {checkoutUrl && (
        <a className="link-out" href={checkoutUrl} target="_blank" rel="noreferrer">
          Открыть на Туту →
        </a>
      )}
    </div>
  )
}
