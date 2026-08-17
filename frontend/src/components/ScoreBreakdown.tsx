import { useState } from 'react'
import type { Breakdown } from '../types'

/**
 * «Откуда взялась эта оценка» — разбор до слагаемых.
 *
 * Зачем это вообще нужно
 * ----------------------
 * Продукт показывает человеку число, отличающееся от того, что написано
 * на витрине Туту. Требовать доверия к такому числу, не показывая его
 * вывода, — это ровно та болезнь, которую мы лечим у обычных рейтингов.
 *
 * Поэтому здесь не пересказ («мы учли ваши приоритеты»), а сама
 * арифметика: слагаемые приходят с бэкенда в том виде, в каком
 * участвовали в расчёте, и их сумма сходится с показанной оценкой.
 * Проверку сходимости считает сервер (`total.matches_shown_value`), и
 * если она не сошлась — мы это ПОКАЗЫВАЕМ, а не прячем.
 *
 * Тот же разбор отдаётся агенту через MCP-инструмент `explain_score`.
 * Источник один, поэтому человек и агент видят одно и то же объяснение.
 */
export function ScoreBreakdown({ b }: { b: Breakdown }) {
  const [open, setOpen] = useState(false)

  const sign = (v: number | null) =>
    v === null ? '' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}`

  return (
    <div className="breakdown">
      <button className="breakdown-toggle" onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} Откуда взялась оценка{' '}
        <b>{b.personal_rating?.toFixed(2) ?? '—'}</b>
        {b.public_rating != null && (
          <span className="breakdown-hint">
            {' '}· на витрине Туту {b.public_rating.toFixed(2)}
          </span>
        )}
      </button>

      {open && (
        <div className="breakdown-body">
          {b.steps.map((st) => (
            <div className="bd-step" key={st.step}>
              <div className="bd-step-head">
                <span className="bd-step-name">{st.name}</span>
                <span
                  className={
                    'bd-step-val' +
                    (st.value === null ? '' : st.value < 0 ? ' down' : ' up')
                  }
                >
                  {st.step === 2 ? st.value?.toFixed(2) : sign(st.value)}
                </span>
              </div>
              {st.formula && <div className="bd-formula">{st.formula}</div>}
              <div className="bd-why">{st.explain}</div>
              {st.weakest_aspect && (
                <div className="bd-extra">
                  Самое слабое из важного для вас — <b>{st.weakest_aspect}</b>.{' '}
                  {st.direction}
                  {st.weak_link_size != null && st.typical_weak_link != null && (
                    <> ({st.weak_link_size.toFixed(2)} против типичных{' '}
                    {st.typical_weak_link.toFixed(2)})</>
                  )}
                </div>
              )}
              {st.twins_found != null && (
                <div className="bd-extra">
                  Похожих гостей найдено: <b>{st.twins_found}</b>
                  {st.peer_score_after_shrinkage != null && (
                    <> · их оценка после усадки {st.peer_score_after_shrinkage.toFixed(2)}</>
                  )}
                </div>
              )}
            </div>
          ))}

          <div className={`bd-total${b.total.matches_shown_value ? '' : ' broken'}`}>
            <span>Итого</span>
            <span>
              {b.total.before_clipping?.toFixed(3)} → <b>{b.total.result?.toFixed(2)}</b>
            </span>
            <span className="bd-check">
              {b.total.matches_shown_value
                ? '✓ сходится с показанным числом'
                : '✗ РАСХОЖДЕНИЕ С ПОКАЗАННЫМ ЧИСЛОМ'}
            </span>
          </div>

          {/* Сумма шагов может превысить десятку — тогда в итоге стоит
              меньшее число, и это обязательно объяснить здесь же. Иначе
              «10.136 → 9.81» выглядит как подгонка ровно на том экране,
              который доказывает, что подгонки нет. */}
          {b.total.soft_ceiling_note &&
            b.total.before_clipping != null &&
            b.total.before_clipping > 9 && (
            <div className="bd-softcap">{b.total.soft_ceiling_note}</div>
          )}

          <ul className="bd-caveats">
            {b.caveats.map((c, i) => <li key={i}>{c}</li>)}
          </ul>
        </div>
      )}
    </div>
  )
}
