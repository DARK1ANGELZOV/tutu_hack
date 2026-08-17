/**
 * Обвязка страницы в стиле Туту: шапка с разделами и футер.
 *
 * Смысл не в декорации, а в интеграции. Раздел, собранный на их токенах
 * Kite и с их навигацией, читается как часть сервиса, а не как отдельное
 * приложение рядом — жюри не нужно домысливать, как это встроится.
 *
 * Оговорка сознательная: это воспроизведение навигационных паттернов и
 * фирменных цветов, а не копия сайта. Их шрифты и графика внешней команде
 * недоступны, а «почти как оригинал» выглядит хуже честной сборки на
 * дизайн-системе.
 */

/**
 * Разделы Туту. Те, где наш механизм работает (отели и транспорт),
 * переключают раздел внутри приложения. Остальные ведут на настоящий
 * сайт — неработающая вкладка внутри прототипа была бы обманом.
 */
export type Section =
  | 'hotels' | 'avia' | 'rail' | 'bus' | 'etrain' | 'tours' | 'swipe'
  | 'vlogs' | 'navigator'

const SECTIONS: { id: string; label: string; href: string | null; accent?: boolean }[] = [
  { id: 'avia', label: 'Авиабилеты', href: null },
  { id: 'rail', label: 'Ж/Д билеты', href: null },
  { id: 'hotels', label: 'Отели', href: null },
  { id: 'bus', label: 'Автобусы', href: null },
  { id: 'etrain', label: 'Электрички', href: null },
  // «Туры» ведёт внутрь, а не на tours.tutu.ru. Причина в данных:
  // поиска туров в MCP нет вовсе (16 инструментов, ни одного про туры),
  // поэтому раздел собирает поездку композицией — дорога плюс отель — и
  // говорит об этом прямо. Ссылка наружу была бы честнее пустой вкладки,
  // но бесполезнее работающей.
  { id: 'tours', label: 'Туры', href: null },
  // Вертикальная лента роликов от путешественников — со звуком, который
  // мы распознаём локальным акустическим отпечатком (не выдумываем).
  { id: 'vlogs', label: 'Влоги', href: null },
  // Отдельная кнопка, а не вкладка внутри отелей: это другой способ
  // выбирать — когда список из восьми карточек уже утомил, а решение
  // всё ещё не принято. Свайпы собирают тот же контекст поездки, но
  // через предпочтения, а не через переключатели.
  { id: 'swipe', label: 'Подбор свайпами', href: null },
  // Единый разбор запроса: сам решает, отель это, билет или поездка
  // целиком, и открывает нужный раздел с заполненными полями.
  { id: 'navigator', label: 'Штурман', href: null, accent: true },
]

export function TutuHeader({
  mcpOk, latency, mode, section, onSection,
}: {
  mcpOk: boolean; latency?: number; mode?: string
  section: Section; onSection: (s: Section) => void
}) {
  return (
    <header className="tt-header">
      <div className="tt-header-inner">
        <div className="tt-logo">
          <span className="tt-logo-mark">ту·ту</span>
        </div>

        <nav className="tt-nav" aria-label="Разделы Туту">
          {SECTIONS.map((s) =>
            s.href ? (
              <a key={s.id} className="tt-nav-item" href={s.href}
                 target="_blank" rel="noreferrer" title="Открыть раздел на tutu.ru">
                {s.label}
              </a>
            ) : (
              <button
                key={s.id}
                className={`tt-nav-item${section === s.id ? ' active' : ''}`
                  + (s.accent ? ' accent' : '')}
                aria-current={section === s.id ? 'page' : undefined}
                onClick={() => onSection(s.id as Section)}
              >
                {s.label}
              </button>
            ),
          )}
        </nav>

        <div className="tt-header-right">
          <span className="status" title="Состояние подключения к Туту MCP">
            <span className={`dot ${mcpOk ? 'ok' : 'bad'}`} />
            {mcpOk ? `MCP · ${latency ?? 0} мс` : 'MCP недоступен'}
          </span>
          {mode && <span className="tt-mode">{mode}</span>}
        </div>
      </div>
    </header>
  )
}

export function TutuFooter() {
  return (
    <footer className="tt-footer">
      <div className="tt-footer-inner">
        <div className="tt-footer-col">
          <h4>Двойник</h4>
          <span>13 аспектов отеля из текста отзывов</span>
          <span>семь из них Туту не измеряет</span>
        </div>
        <div className="tt-footer-col">
          {/* Числа обязаны совпадать с taxonomy.VALIDATED и docs/15.
              Здесь ДОЛГО стояла «Тишина ρ=−0.40» — вывод, который строгая
              перепроверка отозвала (доверительный интервал накрыл ноль).
              Расхождение витрины с кодом опаснее слабого результата:
              слабый результат честен, расхождение — нет. */}
          <h4>Как это проверено</h4>
          <span>Временной holdout, кластерный бутстрэп, поправка на 10 тестов</span>
          <span>Расположение: ρ=−0.64, ДИ [−0.82, −0.38]</span>
          <span>Публичный рейтинг там же: ρ=−0.09</span>
        </div>
        <div className="tt-footer-col">
          <h4>Данные</h4>
          <span>Туту MCP · mcp.tutu.ru</span>
          <span>search_hotels · get_offer_details</span>
          <span>Отзывы и оценки принадлежат Туту</span>
        </div>
      </div>
      <div className="tt-footer-note">
        Проект ИИ-хакатона Туту, август 2026. Прототип: показывает механизм
        персонального рейтинга, не является продакшен-сервисом.
      </div>
    </footer>
  )
}
