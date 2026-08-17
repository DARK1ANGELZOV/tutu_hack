import { useState } from 'react'
import { api } from '../lib/api'
import type { NavigatorResult } from '../types'

/**
 * Штурман: один запрос — и мы сами решаем, какой раздел Туту нужен.
 *
 * «Своими словами» на вкладке отелей понимает контекст поездки, но
 * предполагает, что отель уже выбранная цель. Штурман шире: сам решает,
 * отель это, авиабилет, поезд, автобус или поездка целиком — правилами
 * там, где формулировка прямая («хочу самолётом»), локальной моделью там,
 * где она косвенная («нужно побыстрее долететь»). Тот же приём, что и в
 * разборе приоритетов (docs/20), применённый к выбору продукта, а не
 * пожеланий.
 *
 * Ничего не бронирует и не ищет сам — только разбирает и передаёт
 * управление разделу, где уже есть механизм для этого продукта.
 */

const PRODUCT_LABEL: Record<string, string> = {
  hotels: 'Отели', avia: 'Авиабилеты', rail: 'Ж/Д билеты',
  bus: 'Автобусы', trip: 'Поездка целиком',
}

const EXAMPLES = [
  'хочу долететь из Москвы в Сочи на неделю',
  'нужен поезд до Казани, вдвоём, важна тишина',
  'собрать всю поездку в Питер — дорогу и отель',
  'ищу отель в Казани с ребёнком',
]

export function Navigator({ onResolved }: { onResolved: (r: NavigatorResult) => void }) {
  const [text, setText] = useState('')
  const [result, setResult] = useState<NavigatorResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showDetail, setShowDetail] = useState(false)

  const run = async (query?: string) => {
    const q = (query ?? text).trim()
    if (!q) return
    setBusy(true); setError(null); setResult(null)
    try {
      const r = await api.navigate(q)
      setResult(r)
      if (query) setText(query)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось разобрать запрос')
    } finally {
      setBusy(false)
    }
  }

  const confident = result && result.product_confidence >= 0.5

  return (
    <>
      <section className="hero">
        <h2>Одна фраза — <em>и мы сами найдём, что вам нужно</em>.</h2>
        <p>
          Отель, самолёт, поезд, автобус или вся поездка сразу — не выбирайте
          раздел заранее, просто опишите, что хотите. Штурман поймёт запрос
          и откроет нужный механизм с уже заполненными полями.
        </p>
      </section>

      <div className="panel">
        <div className="panel-title">Куда и чем</div>
        <textarea
          className="intent-input"
          rows={2}
          placeholder="Например: хочу долететь из Москвы в Сочи вдвоём, важна тишина"
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); void run() } }}
        />
        <div className="intent-actions">
          <button className="btn-primary" onClick={() => run()} disabled={busy || !text.trim()}>
            {busy ? 'Прокладываем курс…' : 'Проложить курс'}
          </button>
        </div>
        {!result && (
          <div className="intent-examples">
            {EXAMPLES.map((e) => (
              <button key={e} className="chip" onClick={() => run(e)}>{e}</button>
            ))}
          </div>
        )}
      </div>

      {error && <div className="error" style={{ marginTop: 14 }}>{error}</div>}

      {result && (
        <div className="panel" style={{ marginTop: 16 }}>
          <div className="nav-result">
            <div className="nav-result-badge">{PRODUCT_LABEL[result.product] ?? result.product}</div>
            <div className="nav-result-summary">{result.summary}</div>
          </div>

          {!confident && (
            <div className="flag warn" style={{ marginTop: 10 }}>
              Не до конца уверены, какой раздел нужен (уверенность{' '}
              {Math.round(result.product_confidence * 100)}%). Проверьте перед тем,
              как продолжить, — при желании допишите запрос точнее.
            </div>
          )}

          {result.origin_guessed && ['avia', 'rail', 'bus', 'trip'].includes(result.product) && (
            <div className="micro" style={{ marginTop: 8 }}>
              Город отправления не назван — подставим Москву, поменяете на месте.
            </div>
          )}

          <div className="intent-actions" style={{ marginTop: 14 }}>
            <button className="btn-primary" onClick={() => onResolved(result)}>
              Открыть →
            </button>
            <button className="chip" onClick={() => setShowDetail((v) => !v)}>
              {showDetail ? 'Скрыть разбор' : 'Как поняли'}
            </button>
          </div>

          {showDetail && (
            <div className="breakdown-body" style={{ paddingLeft: 0, paddingRight: 0 }}>
              <div className="bd-step">
                <div className="bd-step-name">Продукт</div>
                <div className="bd-why">
                  правила: {result.product_evidence.rules ?? '—'} · модель:{' '}
                  {result.product_evidence.model ?? '—'} · уверенность{' '}
                  {Math.round(result.product_confidence * 100)}%
                </div>
              </div>
              {result.understood_by.added_by_model.length > 0 && (
                <div className="bd-step">
                  <div className="bd-step-name">Модель поняла сверх правил</div>
                  <div className="bd-why">
                    {result.understood_by.added_by_model.join(', ')} — вы не называли эти
                    слова напрямую, локальная модель сопоставила смысл.
                  </div>
                </div>
              )}
              {result.evidence.length > 0 && (
                <div className="bd-step">
                  <div className="bd-step-name">Контекст поездки</div>
                  <div className="bd-why">{result.evidence.join(' · ')}</div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </>
  )
}
