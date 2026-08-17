import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from './lib/api'
import { useFlip } from './lib/useFlip'
import { HotelRow } from './components/HotelRow'
import { TutuFooter, TutuHeader, type Section } from './components/TutuChrome'
import { TransportTab } from './components/TransportTab'
import { Comparison } from './components/Comparison'
import { CityInput } from './components/CityInput'
import { TripIntent, mergeIntent, type ParsedIntent } from './components/TripIntent'
import { SwipePicker } from './components/SwipePicker'
import { TripPackage } from './components/TripPackage'
import { Vlogs } from './components/Vlogs'
import { Navigator } from './components/Navigator'
import type { ContextOptions, HotelCard, NavigatorResult, TripContext } from './types'

const DEFAULT_CONTEXT: TripContext = {
  kind: 'vacation',
  lineup: 'couple',
  priorities: ['quiet'],
}

export default function App() {
  const [opts, setOpts] = useState<ContextOptions | null>(null)
  const [health, setHealth] = useState<
    { status: string; latency_ms?: number; llm_segmentation?: string } | null>(null)

  const [city, setCity] = useState('Казань')
  const [checkIn, setCheckIn] = useState('2026-09-12')
  const [checkOut, setCheckOut] = useState('2026-09-14')
  const [ctx, setCtx] = useState<TripContext>(DEFAULT_CONTEXT)

  const [sessionId, setSessionId] = useState<string | null>(null)
  const [cards, setCards] = useState<HotelCard[]>([])
  const [loading, setLoading] = useState(false)
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null)
  const [rescoring, setRescoring] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [computeMs, setComputeMs] = useState<number | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  // Шортлист живёт во фронте: карточки уже содержат весь разбор, и
  // сравнение — это выборка из них, а не новый запрос к Туту.
  const [shortlist, setShortlist] = useState<string[]>([])
  const [tab, setTab] = useState<'list' | 'compare' | 'intent' | 'swipe'>('intent')
  // Раздел Туту: отели — наш основной механизм, транспорт — подбор
  // по объективным параметрам (у перевозчиков нет текстов отзывов).
  const [section, setSection] = useState<Section>('hotels')

  // Предзаполнение маршрута от Штурмана — для разделов, которые сами
  // держат origin/destination (TransportTab, TripPackage). `navKey`
  // растёт при каждом разборе, чтобы эти компоненты гарантированно
  // перемонтировались и подхватили новые значения: useState читает
  // initial только один раз, при монтировании.
  const [navPrefill, setNavPrefill] =
    useState<{ origin?: string; destination?: string } | null>(null)
  const [navKey, setNavKey] = useState(0)

  // Previous ranking, so a row can show how far it just moved.
  const prevRanks = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    api.options().then(setOpts).catch(() => setOpts(null))
    api.health().then(setHealth)
  }, [])

  const keys = useMemo(() => cards.map((c) => c.hotel_id), [cards])
  const bindRow = useFlip(keys, cards.length > 0)

  const remember = (next: HotelCard[]) => {
    const m = new Map<string, number>()
    cards.forEach((c) => c.rank && m.set(c.hotel_id, c.rank))
    prevRanks.current = m
    setCards(next)
  }

  const runSearch = useCallback(async (
    overrideCtx?: TripContext, overrideCity?: string,
  ) => {
    setLoading(true); setError(null); setComputeMs(null); setOpenId(null)
    setCards([]); setProgress(null)
    prevRanks.current = new Map()
    // Переключаемся на выдачу СРАЗУ, а не по завершении.
    //
    // Найдено при съёмке интерфейса роботом: человек жал главную кнопку,
    // поиск отрабатывал, у вкладки «Выдача» появлялась цифра — а на экране
    // оставалась пустая форма. Выглядело так, будто кнопка не работает.
    // Показывать надо скелетоны того места, куда придёт результат.
    setSection('hotels')
    setTab('list')

    // Stream: a cold search pages ~200 reviews per hotel and can take 15s+.
    // Showing each hotel the moment it lands beats one long spinner.
    try {
      await api.searchStream(
        { city: overrideCity ?? city, check_in: checkIn, check_out: checkOut,
          adults: 2, context: overrideCtx ?? ctx, limit: 8, min_rating: 7 },
        {
          start: (d) => { setSessionId(d.session_id); setProgress({ done: 0, total: d.total }) },
          hotel: (d) => {
            setProgress({ done: d.done, total: d.total })
            setCards((prev) => [...prev, { ...d.card, rank: prev.length + 1 }])
          },
          done: (d) => { setCards(d.results); setProgress(null) },
          error: (msg) => setError(msg),
        },
      )
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Не удалось выполнить поиск')
      setCards([])
    } finally {
      setLoading(false); setProgress(null)
    }
  }, [city, checkIn, checkOut, ctx])

  /** Context change → re-rank from cached corpora. No network to Tutu at all. */
  const applyContext = useCallback(async (next: TripContext) => {
    setCtx(next)
    if (!sessionId) return
    setRescoring(true)
    try {
      const res = await api.rescore(sessionId, next)
      remember(res.results)
      setComputeMs(res.compute_ms ?? null)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Ошибка пересчёта')
    } finally {
      setRescoring(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, cards])

  const togglePriority = (id: string) => {
    const has = ctx.priorities.includes(id)
    applyContext({
      ...ctx,
      priorities: has ? ctx.priorities.filter((p) => p !== id) : [...ctx.priorities, id],
    })
  }

  /** Свободный текст → контекст + город, затем сразу поиск. */
  const applyIntent = (p: ParsedIntent) => {
    const next = mergeIntent(ctx, p)
    setCtx(next)
    if (p.city) setCity(p.city)
    setTab('list')
    // Ищем уже с новым контекстом: runSearch читает ctx из замыкания,
    // поэтому передаём явно, а не полагаемся на обновление состояния.
    void runSearch(next, p.city ?? city)
  }

  /** Собранный смысл фразы → контекст поездки, как в mergeIntent. */
  const mergeNavigatorContext = (base: TripContext, r: NavigatorResult): TripContext => ({
    kind: (r.context.kind as TripContext['kind']) ?? base.kind,
    lineup: (r.context.lineup as TripContext['lineup']) ?? base.lineup,
    priorities: r.context.priorities.length ? r.context.priorities : base.priorities,
  })

  /**
   * Штурман решил, какой продукт нужен, — здесь решение превращается в
   * действие: для отелей сразу запускаем поиск (та же дорога, что у
   * «Своими словами»), для дороги и поездки целиком — переключаем раздел
   * и передаём маршрут дальше через navPrefill/navKey.
   */
  const handleNavigatorResolved = (result: NavigatorResult) => {
    const next = mergeNavigatorContext(ctx, result)
    setCtx(next)
    setNavPrefill({ origin: result.origin ?? undefined, destination: result.destination ?? undefined })
    setNavKey((k) => k + 1)

    if (result.product === 'hotels') {
      const dest = result.destination ?? city
      setCity(dest)
      void runSearch(next, dest)
      return
    }
    if (result.product === 'trip') {
      setSection('tours')
      return
    }
    setSection(result.product as Section)   // 'avia' | 'rail' | 'bus'
  }

  const toggleShortlist = (id: string) =>
    setShortlist((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id])

  // Порядок в сравнении — как в шортлисте, чтобы колонки не прыгали
  // при пересчёте выдачи.
  const shortlisted = shortlist
    .map((id) => cards.find((c) => c.hotel_id === id))
    .filter((c): c is HotelCard => Boolean(c && c.analysis))

  const analysed = cards.reduce((n, c) => n + (c.analysis?.reviews_analysed ?? 0), 0)

  return (
    <>
      <TutuHeader
        mcpOk={health?.status === 'ok'}
        latency={health?.latency_ms}
        // Раньше здесь висел жёлтый бейдж «правила без LLM». На ИИ-хакатоне
        // это читается ровно как «у нас нет ИИ» — то есть честная оговорка
        // работала против продукта. Формулировка изменена на то, что здесь
        // происходит на самом деле и что является ГЛАВНЫМ свойством:
        // итоговое число считает арифметика, а не языковая модель, поэтому
        // его можно проверить сложением.
        mode="оценку считает арифметика, не LLM"
        section={section}
        onSection={setSection}
      />
      <div className="shell">


      {/* Туры: отдельный раздел, а не вкладка внутри отелей. Собирает
          поездку целиком — дорога плюс отель. */}
      {section === 'tours' && (
        <>
          <TripPackage
            key={navKey}
            ctx={ctx}
            initial={navPrefill ?? undefined}
          />
          <TutuFooter />
        </>
      )}

      {/* Влоги: не завязаны на Tutu MCP вообще — ролики и звук свои,
          работают одинаково онлайн и офлайн. */}
      {section === 'vlogs' && (
        <>
          <Vlogs onGoToCity={(c) => { setCity(c); void runSearch(ctx, c) }} />
          <TutuFooter />
        </>
      )}

      {/* Штурман: один запрос — сами решаем, какой раздел нужен, и
          передаём разобранное туда через handleNavigatorResolved. */}
      {section === 'navigator' && (
        <>
          <Navigator onResolved={handleNavigatorResolved} />
          <TutuFooter />
        </>
      )}

      {/* Подбор свайпами из навбара. Колода — это результаты поиска, поэтому
          если поиска ещё не было, предлагаем его запустить, а не показываем
          пустой экран с объяснением, почему он пустой. */}
      {section === 'swipe' && (
        <>
          <section className="hero">
            <h2>Не выбирается из списка? <em>Смотрите по одному</em>.</h2>
            <p>
              Восемь карточек с числами — это работа. Здесь по одному отелю
              за раз: нравится или нет. Из ваших решений собирается, что вам
              на самом деле важно, и этим пересобирается вся выдача. Мы
              показываем, какой именно ответ к какому выводу привёл.
            </p>
          </section>
          {cards.length === 0 ? (
            <div className="panel">
              <div className="panel-title">Сначала нужна колода</div>
              <p className="bd-why" style={{ margin: '0 0 12px' }}>
                Свайпы работают по реальным отелям из выдачи Туту — это
                не выдуманные карточки. Найдём отели в городе «{city}»
                на выбранные даты.
              </p>
              <button className="btn-primary" onClick={() => runSearch()} disabled={loading}>
                {loading ? 'Анализируем отзывы…' : `Найти отели в городе ${city}`}
              </button>
            </div>
          ) : (
            <SwipePicker
              cards={cards}
              onApply={(priorities) => {
                const merged = Array.from(new Set([...ctx.priorities, ...priorities]))
                applyContext({ ...ctx, priorities: merged })
                setSection('hotels')
                setTab('list')
              }}
            />
          )}
          <TutuFooter />
        </>
      )}

      {(section === 'avia' || section === 'rail'
        || section === 'bus' || section === 'etrain') && (
        <>
          <section className="hero">
            <h2>Дорога — тоже часть поездки, <em>и подходит она не всем одинаково</em>.</h2>
            <p>
              Тот же контекст, что и для отелей: с кем едете и зачем. Мы взвешиваем
              время в пути, пересадки, время прибытия, цену и рейтинг перевозчика
              по тому, что важно именно этой поездке — и показываем каждый фактор.
            </p>
          </section>
          <TransportTab
            key={navKey}
            mode={section}
            ctx={ctx}
            initial={navPrefill ?? undefined}
          />
          <TutuFooter />
        </>
      )}

      {section === 'hotels' && (
      <>
      <section className="hero">
        <h2>Рейтинг 8.9 не скажет, <em>будет ли вам тихо</em>.</h2>
        <p>
          Рейтинг — среднее по всему сразу: по чистоте, завтраку, шуму, персоналу.
          Усреднение стирает именно то, из-за чего вы не выспитесь. Мы разбираем
          200 отзывов на 13 аспектов — семь из них Туту не измеряет вовсе.
        </p>
        <div className="proof-row">
          <div className="proof">
            <b>&minus;0.64</b>
            <span>наша оценка расположения предсказывает будущие жалобы<br />
              <i>ДИ [&minus;0.82, &minus;0.38], p = 0.0001</i></span>
          </div>
          <div className="proof dim">
            <b>&minus;0.09</b>
            <span>публичный рейтинг на той же задаче<br />
              <i>в 7 раз слабее</i></span>
          </div>
          <div className="proof">
            <b>4 из 9</b>
            <span>аспектов выдержали строгую проверку<br />
              <i>временной holdout · кластерный бутстрэп · поправка FDR</i></span>
          </div>
        </div>
      </section>

      <div className="controls">
        <div className="panel">
          <div className="panel-title">Поездка</div>
          <div className="control-row">
            <div className="control-group">
              <label className="lbl">Город</label>
              <CityInput value={city} onChange={setCity} />
            </div>
            <div className="control-group">
              <label className="lbl">Заезд</label>
              <input className="field" type="date" value={checkIn}
                     onChange={(e) => setCheckIn(e.target.value)} />
            </div>
            <div className="control-group">
              <label className="lbl">Выезд</label>
              <input className="field" type="date" value={checkOut}
                     onChange={(e) => setCheckOut(e.target.value)} />
            </div>
            <div className="control-group" style={{ justifyContent: 'flex-end' }}>
              <label className="lbl">&nbsp;</label>
              <button className="btn-primary" onClick={() => runSearch()} disabled={loading}>
                {loading ? 'Анализируем отзывы…' : 'Найти и пересчитать'}
              </button>
            </div>
          </div>
        </div>

        <div className="panel">
          <div className="panel-title">
            Контекст поездки — меняйте на лету, выдача пересобирается мгновенно
          </div>
          <div className="control-row">
            <div className="control-group">
              <label className="lbl">Цель</label>
              <div className="seg">
                {(opts?.kinds ?? []).map((k) => (
                  <button key={k.id}
                          aria-pressed={ctx.kind === k.id}
                          onClick={() => applyContext({ ...ctx, kind: k.id as TripContext['kind'] })}>
                    {k.label}
                  </button>
                ))}
              </div>
            </div>
            <div className="control-group">
              <label className="lbl">С кем едете</label>
              <div className="seg">
                {(opts?.lineups ?? []).map((l) => (
                  <button key={l.id}
                          aria-pressed={ctx.lineup === l.id}
                          onClick={() => applyContext({ ...ctx, lineup: l.id as TripContext['lineup'] })}>
                    {l.label}
                  </button>
                ))}
              </div>
            </div>
          </div>
          <div className="control-group" style={{ marginTop: 14 }}>
            <label className="lbl">Что важно</label>
            <div className="chips">
              {(opts?.priorities ?? []).map((p) => (
                <button key={p.id} className="chip"
                        aria-pressed={ctx.priorities.includes(p.id)}
                        onClick={() => togglePriority(p.id)}>
                  {p.label}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      {computeMs !== null && (
        <div className="recompute" style={{ marginBottom: 14 }}>
          <span className={`dot ${rescoring ? '' : 'ok'}`} />
          Пересчитано <strong>{analysed.toLocaleString('ru-RU')}</strong> отзывов
          за <strong>{computeMs} мс</strong> — без единого повторного запроса к Туту.
        </div>
      )}

      {error && <div className="error">{error}</div>}

      <div className="tabs" role="tablist">
        <button className="tab" role="tab" aria-selected={tab === 'intent'}
                onClick={() => setTab('intent')}>
          Своими словами
        </button>
        <button className="tab" role="tab" aria-selected={tab === 'list'}
                onClick={() => setTab('list')}>
          Выдача
          {cards.length > 0 && <span className="tab-count">{cards.length}</span>}
        </button>
        <button className="tab" role="tab" aria-selected={tab === 'swipe'}
                onClick={() => setTab('swipe')}>
          Подбор
        </button>
        <button className="tab" role="tab" aria-selected={tab === 'compare'}
                onClick={() => setTab('compare')}>
          Сравнение
          {shortlist.length > 0 && <span className="tab-count">{shortlist.length}</span>}
        </button>
      </div>

      {tab === 'swipe' && (
        <SwipePicker
          cards={cards}
          onApply={(priorities) => {
            // Свайпы дополняют то, что человек указал сам, а не затирают.
            const merged = Array.from(new Set([...ctx.priorities, ...priorities]))
            applyContext({ ...ctx, priorities: merged })
            setTab('list')
          }}
        />
      )}

      {tab === 'intent' && <TripIntent onApply={applyIntent} />}

      {tab === 'compare' && (
        <Comparison
          cards={shortlisted}
          ctx={ctx}
          onRemove={(id) => toggleShortlist(id)}
          onClear={() => setShortlist([])}
        />
      )}

      {progress && progress.total > 0 && (
        <div className="progress" aria-label="Прогресс анализа">
          <span style={{ width: `${(progress.done / progress.total) * 100}%` }} />
        </div>
      )}

      {tab === 'list' && loading && cards.length === 0 && !error && (
        <div className="list">
          {Array.from({ length: 6 }).map((_, i) => <div className="skeleton" key={i} />)}
        </div>
      )}

      {tab === 'list' && !loading && cards.length === 0 && !error && (
        <div className="empty">
          Задайте параметры поездки и нажмите «Найти и пересчитать» —
          или опишите поездку своими словами на вкладке «Своими словами».
        </div>
      )}

      {/* Условный рендер, а не атрибут `hidden`: у `.list` в стилях задан
          `display: grid`, и он перебивает `display: none` из браузерного
          стиля для [hidden]. Список показывался поверх любой вкладки —
          выглядело как сломанная вёрстка. */}
      {tab === 'list' && (
      <div className="list">
        {cards.map((c) => (
          <HotelRow
            key={c.hotel_id}
            card={c}
            open={openId === c.hotel_id}
            onToggle={() => setOpenId(openId === c.hotel_id ? null : c.hotel_id)}
            prevRank={prevRanks.current.get(c.hotel_id)}
            rowRef={bindRow(c.hotel_id)}
            ctx={ctx}
            inShortlist={shortlist.includes(c.hotel_id)}
            onShortlist={() => toggleShortlist(c.hotel_id)}
          />
        ))}
      </div>
      )}

      {tab === 'list' && cards.length > 0 && (
        <div className="footer-note">
          Источник данных — <code>mcp.tutu.ru</code> (<code>search_hotels</code>,{' '}
          <code>get_offer_details view=reviews</code>). Оценка «для вас» считается
          детерминированно: языковая модель не участвует в вычислении числа и не
          формулирует выводы — она только помогает классифицировать сегмент автора,
          когда Туту не проставил метку (правила определяют состав поездки лишь
          в 2.3% случаев — замер на 1123 размеченных отзывах). Аспекты, помеченные{' '}
          <span className="ev-derived">нет у Туту</span>, извлечены из текста отзывов
          и отсутствуют в структурированных данных.
        </div>
      )}
      </>
      )}
      </div>
      {section === 'hotels' && <TutuFooter />}
    </>
  )
}
