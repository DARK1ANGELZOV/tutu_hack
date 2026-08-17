"""Разбор свободного текста поездки: «еду с женой на годовщину, важна тишина».

Зачем это здесь
---------------
Переключатели «отдых / вдвоём / тишина» — честный интерфейс, но неестественный
вход. Человек не думает категориями; он думает «едем с женой на годовщину,
хочется тихо и чтобы завтрак нормальный». Этот модуль превращает вторую
формулировку в первую.

Почему на правилах, а не на модели
----------------------------------
Здесь текст пишет САМ пользователь про СЕБЯ, в одном-двух предложениях, и
пишет прямо: «с женой», «в командировку», «с ребёнком». Это принципиально
не та задача, на которой правила провалились в `docs/06-measurements.md` —
там надо было выуживать состав поездки из чужого отзыва про матрас и
завтрак, где он упоминается вскользь или не упоминается вовсе.

Здесь же формулировка прямая, и правила дают предсказуемый результат
мгновенно, без сети и без ключа. Ровно то, что нужно на сцене.

Модель тут всё же полезна — но не вместо правил, а поверх: если ключ есть,
она разбирает то, что правила не поймали («хочу выспаться перед важной
встречей» → командировка + тишина). Это подключается в `main.py`.

Ничего не выдумываем: если сигнала нет, поле остаётся пустым, и интерфейс
показывает значение по умолчанию, а не догадку.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import segment as seg
from . import taxonomy as tx


@dataclass(slots=True)
class ParsedIntent:
    kind: str | None = None
    lineup: str | None = None
    priorities: list[str] = field(default_factory=list)
    budget: int | None = None
    city: str | None = None
    nights: int | None = None
    # Что именно сработало — показываем пользователю, чтобы он видел,
    # как его слова превратились в фильтры, и мог поправить.
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "lineup": self.lineup,
            "priorities": self.priorities, "budget": self.budget,
            "city": self.city, "nights": self.nights,
            "evidence": self.evidence,
        }


# Приоритеты: как человек говорит о том, что для него важно.
_PRIORITY_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("quiet", r"(тих|тишин|выспат|высплю|поспат|не шум|без шум|шумно не|"
              r"спокойн|уснуть|сон|высыпа)", "важна тишина"),
    ("breakfast", r"(завтрак|поесть|кормят|питани|шведск|голодн)", "важен завтрак"),
    ("cleanliness", r"(чистот|чист|стерильн|грязн|убор)", "важна чистота"),
    ("center", r"(центр|в шаговой|рядом с достоприм|погулять пешком|"
               r"пешей доступн|исторический)", "важен центр"),
    ("budget", r"(бюджет|подешевле|недорог|дешёв|дешев|эконом|не дороже|"
               r"уложиться|цена важн)", "важен бюджет"),
    ("parking", r"(парков|на машине|своя машина|на авто|приедем на)", "нужна парковка"),
    ("wifi", r"(wi-?fi|вай-?фай|интернет|работать удал|созвон|zoom)", "важен интернет"),
    ("transport", r"(метро|транспорт|остановк|добираться|без машины)", "важен транспорт"),
    ("safety", r"(безопасн|спокойн(ый|ом) район|страшн|тёмн|темн|"
               r"вечером возвращ|один возвращ)", "важна безопасность района"),
)

# Состав поездки — прямые формулировки от первого лица.
_LINEUP_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (seg.FAMILY_KIDS, r"(с ребен|с ребён|с детьм|с дочк|с сын|с малыш|"
                      r"детьми|ребёнок|ребенок|семь[ёе]й|коляск|грудн)", "с детьми"),
    (seg.GROUP, r"(с друз|компани|с коллег|вчетвером|впятером|вшестером|"
                r"нас \d|группой)", "компанией"),
    (seg.COUPLE, r"(с жен|с муж|с девушк|с парн|с супруг|вдвоём|вдвоем|"
                 r"с любим|романти|годовщин|медовый|свидан)", "вдвоём"),
    (seg.SOLO, r"(один|одна|сам|сама|в одиночку|соло)", "один"),
)

_BUSINESS = r"(командировк|по работе|рабоч|деловая|конференц|выставк|"
_BUSINESS += r"переговор|встреч[аи] с клиент|по делам|бизнес)"
_VACATION = r"(отдых|отпуск|выходн|путешеств|погулять|туризм|экскурс|" \
            r"каникул|отдохнуть)"

# Бюджет: «до 15 тысяч», «15000», «не дороже 12 т.р.»
_BUDGET = re.compile(
    r"(?:до|не дороже|не больше|бюджет\w*|в пределах|максимум)?\s*"
    r"(\d[\d\s]{2,8})\s*(?:руб|₽|р\.|т\.?р|тыс|k|к)?",
    re.I)
_NIGHTS = re.compile(r"(\d+)\s*(?:ноч|сут|дн)", re.I)


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def parse(text: str, known_cities: list[str] | None = None) -> ParsedIntent:
    """Разобрать свободное описание поездки. Никогда не бросает."""
    out = ParsedIntent()
    if not text or not text.strip():
        return out
    low = _norm(text)

    # --- цель поездки -------------------------------------------------------
    if re.search(_norm(_BUSINESS), low):
        out.kind = seg.BUSINESS
        out.evidence.append("командировка")
    elif re.search(_norm(_VACATION), low):
        out.kind = seg.VACATION
        out.evidence.append("отдых")

    # --- состав -------------------------------------------------------------
    for lineup, pattern, label in _LINEUP_PATTERNS:
        if re.search(_norm(pattern), low):
            out.lineup = lineup
            out.evidence.append(label)
            break          # порядок важен: дети главнее пары

    # --- приоритеты ---------------------------------------------------------
    for name, pattern, label in _PRIORITY_PATTERNS:
        if name in tx.PRIORITY_MOD and re.search(_norm(pattern), low):
            out.priorities.append(name)
            out.evidence.append(label)

    # --- бюджет -------------------------------------------------------------
    # Ищем только рядом со словами о деньгах: голое число в тексте чаще
    # оказывается количеством ночей или номером, а не рублями.
    money_zone = re.search(
        r"(?:до|не дороже|не больше|бюджет\w*|в пределах|максимум|за)\s*"
        r"(\d[\d\s]{2,8})\s*(тыс|т\.?р|k|к|руб|₽)?", low)
    if money_zone:
        raw = money_zone.group(1).replace(" ", "")
        try:
            value = int(raw)
            unit = money_zone.group(2) or ""
            if unit.startswith(("тыс", "т", "k", "к")) and value < 1000:
                value *= 1000
            if 1000 <= value <= 1_000_000:
                out.budget = value
                out.evidence.append(f"бюджет до {value:,}".replace(",", " ") + " ₽")
        except ValueError:
            pass

    if (m := _NIGHTS.search(low)):
        try:
            nights = int(m.group(1))
            if 1 <= nights <= 30:
                out.nights = nights
        except ValueError:
            pass

    # --- город --------------------------------------------------------------
    # Сверяем со справочником, а не пытаемся угадать: выдуманный город
    # приведёт к пустой выдаче и выглядит как поломка.
    from ..cities import ALIASES

    for alias, city in ALIASES.items():
        if alias in low:
            out.city = city
            out.evidence.append(f"город: {city}")
            break

    if out.city is None and known_cities:
        for city in sorted(known_cities, key=len, reverse=True):
            stem = _norm(city)[: max(4, len(city) - 2)]
            if stem and stem in low:
                out.city = city
                out.evidence.append(f"город: {city}")
                break

    # --- досбор цели --------------------------------------------------------
    # «на годовщину», «с ребёнком» — про цель не сказано, но она очевидна.
    # Командировку так не достраиваем: ошибиться в эту сторону дороже.
    if out.kind is None and out.lineup in (seg.COUPLE, seg.FAMILY_KIDS, seg.GROUP):
        out.kind = seg.VACATION

    return out
