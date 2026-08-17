import { useState } from 'react'
import type { TripContext } from '../types'

/**
 * Свободное описание поездки: «еду с женой на годовщину, хочется тихо».
 *
 * Переключатели честны, но неестественны — человек не думает категориями.
 * Здесь он пишет как думает, а мы показываем, ЧТО именно поняли, отдельными
 * плашками. Это принципиально: не «мы всё поняли, доверьтесь», а «вот как
 * ваши слова стали фильтрами, поправьте, если мы ошиблись».
 *
 * Разбор идёт на правилах — мгновенно, офлайн и предсказуемо. Здесь они
 * надёжны: текст пишет сам пользователь про себя и пишет прямо, в отличие
 * от чужих отзывов, где тот же подход провалился (docs/06-measurements.md).
 */

const EXAMPLES = [
  'Еду с женой в Казань на годовщину, хочется тихо и чтобы завтрак нормальный, до 15 тысяч',
  'Командировка в Екатеринбург, нужен интернет и выспаться перед встречей',
  'С ребёнком 2 года в Сочи на 5 ночей, важна чистота и парковка',
  'Один в Питер, лишь бы было тихо и район спокойный',
]

export interface ParsedIntent {
  kind: string | null
  lineup: string | null
  priorities: string[]
  budget: number | null
  city: string | null
  nights: number | null
  evidence: string[]
  /** Что понял каждый из двух разборов — правила и локальная модель. */
  understood_by?: {
    rules: string[]
    model: string[]
    added_by_model: string[]
  }
  /** Близость запроса к приоритетам по версии модели, 0..1. */
  similarity?: { priority: string; similarity: number }[]
  model_enabled?: boolean
}

const PRIORITY_RU: Record<string, string> = {
  quiet: 'тишина', safety: 'безопасный район', honesty: 'соответствие описанию',
  breakfast: 'завтрак', cleanliness: 'чистота', center: 'центр',
  budget: 'бюджет', parking: 'парковка', wifi: 'интернет', transport: 'транспорт',
}

/**
 * Что поняла локальная модель и насколько уверенно.
 *
 * Показывается, только когда модель добавила что-то СВЕРХ правил. Это тот
 * самый случай, ради которого она и стоит: человек написал «чутко сплю»,
 * ни одного словарного слова, и правила промолчали бы.
 *
 * Уверенность показываем числом, а не словом. Продукт нигде не просит
 * верить на слово, и разбор запроса — не исключение: если мы поняли фразу
 * не так, человек должен увидеть это сразу и снять лишнее одним щелчком.
 */
function ModelInsight({ p }: { p: ParsedIntent }) {
  const added = p.understood_by?.added_by_model ?? []
  if (!p.model_enabled || added.length === 0) return null

  const sims = new Map((p.similarity ?? []).map((s) => [s.priority, s.similarity]))

  return (
    <div className="intent-model">
      <div className="intent-model-head">
        Локальная модель поняла то, чего нет в словаре
      </div>
      <div className="intent-model-list">
        {added.map((id) => (
          <span className="intent-model-item" key={id}>
            <b>{PRIORITY_RU[id] ?? id}</b>
            {sims.has(id) && (
              <span className="intent-model-sim">
                близость {sims.get(id)!.toFixed(2)}
              </span>
            )}
          </span>
        ))}
      </div>
      <div className="intent-model-note">
        {/* Числа обязаны совпадать с scripts/eval_intent.py и docs/20.
            Один раз уже разъехались: здесь стояло «18 запросов, 90%», когда
            замер давал 22 и 95%. Сверяется тестом. */}
        Вы не назвали эти слова — модель сопоставила смысл. Замер на 22 запросах:
        правила понимают 65%, модель 95%, вместе 100%. Всё считается на вашем
        компьютере, без интернета и без ключей.
      </div>
    </div>
  )
}

export function TripIntent({
  onApply,
}: {
  onApply: (p: ParsedIntent) => void
}) {
  const [text, setText] = useState('')
  const [parsed, setParsed] = useState<ParsedIntent | null>(null)
  const [busy, setBusy] = useState(false)

  const analyse = async (value: string) => {
    const trimmed = value.trim()
    if (!trimmed) { setParsed(null); return }
    setBusy(true)
    try {
      const res = await fetch('/api/parse-intent', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: trimmed }),
      })
      setParsed(await res.json())
    } catch {
      setParsed(null)
    } finally {
      setBusy(false)
    }
  }

  const nothingFound = parsed && parsed.evidence.length === 0

  return (
    <div className="intent">
      <div className="panel-title">Расскажите про поездку своими словами</div>

      <textarea
        className="intent-input"
        rows={3}
        placeholder="Например: еду с женой в Казань на годовщину, хочется тихо и чтобы завтрак нормальный, до 15 тысяч"
        value={text}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => analyse(text)}
      />

      <div className="intent-actions">
        <button className="btn-primary" onClick={() => analyse(text)} disabled={busy || !text.trim()}>
          {busy ? 'Разбираем…' : 'Понять запрос'}
        </button>
        {parsed && parsed.evidence.length > 0 && (
          <button className="chip" onClick={() => onApply(parsed)}>
            Применить и найти →
          </button>
        )}
      </div>

      {!parsed && (
        <div className="intent-examples">
          {EXAMPLES.map((e) => (
            <button key={e} className="chip" onClick={() => { setText(e); analyse(e) }}>
              {e.slice(0, 46)}…
            </button>
          ))}
        </div>
      )}

      {parsed && <ModelInsight p={parsed} />}

      {nothingFound && (
        <div className="intent-empty">
          Не нашли ни одного признака поездки. Попробуйте написать, с кем едете
          и что для вас важно — например «вдвоём, важна тишина».
          <br />
          <span className="ev-stat">
            Мы намеренно ничего не додумываем: пустой разбор честнее выдуманного.
          </span>
        </div>
      )}

      {parsed && parsed.evidence.length > 0 && (
        <div className="intent-result">
          <div className="ev-head" style={{ color: 'var(--kite-text-primary)' }}>
            Что мы поняли
          </div>
          <div className="chips">
            {parsed.evidence.map((e, i) => (
              <span key={i} className="intent-tag">{e}</span>
            ))}
          </div>
          <div className="ev-stat" style={{ marginTop: 10 }}>
            Поправить можно переключателями ниже — разбор только подставляет
            значения, решение остаётся за вами.
          </div>
        </div>
      )}
    </div>
  )
}

/** Слить разобранное с текущим контекстом, не затирая то, чего не поняли. */
export function mergeIntent(ctx: TripContext, p: ParsedIntent): TripContext {
  return {
    kind: (p.kind as TripContext['kind']) ?? ctx.kind,
    lineup: (p.lineup as TripContext['lineup']) ?? ctx.lineup,
    priorities: p.priorities.length ? p.priorities : ctx.priorities,
  }
}
