"""Aspect taxonomy, Russian lexicon and trip-context weight profiles.

Two families of aspects:

* **Tutu-scored** — the six aspects Tutu already publishes numerically in
  `review_summary.aspects`. We never recompute these; we *re-weight* them.
* **Derived** — five aspects Tutu does NOT score, mined from verbatim review
  text. This is where the product creates information that does not exist
  anywhere in the payload. "Тишина" is the headline one: it flips sign
  between trip contexts (central location = lively for a couple, sleepless
  for a family with a toddler) and no travel site scores it.

Polarity is never inferred. Tutu tags every fragment `sentiment: pros|cons`,
so a matched aspect inherits the fragment's own sign. That removes the single
most error-prone step of review mining.
"""
from __future__ import annotations

import re
from typing import Final

# --- aspect ids -------------------------------------------------------------

PRICE_QUALITY: Final = "price_quality"
CLEANLINESS: Final = "cleanliness"
LOCATION: Final = "location"
COMFORT: Final = "comfort"
FOOD: Final = "food"
SERVICE: Final = "service"
QUIET: Final = "quiet"
PARKING: Final = "parking"
WIFI: Final = "wifi"
TRANSPORT: Final = "transport"
KIDS: Final = "kids"
SAFETY: Final = "safety"
EXPECTATIONS: Final = "expectations"

TUTU_ASPECTS: Final = (PRICE_QUALITY, CLEANLINESS, LOCATION, COMFORT, FOOD, SERVICE)
DERIVED_ASPECTS: Final = (QUIET, PARKING, WIFI, TRANSPORT, KIDS, SAFETY,
                          EXPECTATIONS)
ALL_ASPECTS: Final = TUTU_ASPECTS + DERIVED_ASPECTS

LABELS: Final[dict[str, str]] = {
    PRICE_QUALITY: "Цена/качество",
    CLEANLINESS: "Чистота",
    LOCATION: "Расположение",
    COMFORT: "Комфорт номера",
    FOOD: "Питание",
    SERVICE: "Обслуживание",
    QUIET: "Тишина",
    PARKING: "Парковка",
    WIFI: "Интернет",
    TRANSPORT: "Транспорт рядом",
    KIDS: "Условия для детей",
    SAFETY: "Район и безопасность",
    EXPECTATIONS: "Совпало с описанием",
}

# Tutu spells its aspect names in Russian; map them onto our ids.
TUTU_ASPECT_NAMES: Final[dict[str, str]] = {
    "цена/качество": PRICE_QUALITY,
    "чистота": CLEANLINESS,
    "расположение": LOCATION,
    "комфорт": COMFORT,
    "питание": FOOD,
    "обслуживание": SERVICE,
}

# --- Russian lexicon --------------------------------------------------------
# Stems, not whole words: Russian is heavily inflected and substring matching
# on a stem beats a word list without dragging in a morphological analyser.
#
# A stem prefixed with "=" must match a WHOLE word. Needed where a short stem
# is a prefix of an unrelated common word: "метро" fires inside "метров 150",
# which put a complaint about a leaking toilet under "Транспорт рядом" as a
# POSITIVE quote. Substring matching is right for inflected stems and wrong
# for indeclinable words — mark those explicitly.

LEXICON: Final[dict[str, tuple[str, ...]]] = {
    QUIET: (
        "шум", "тих", "тишин", "слышн", "звукоизол", "громк", "храп",
        "орал", "кричал", "музык", "дискотек", "спать не", "не поспа",
        "стены тонк", "тонкие стен", "гуд", "гремел",
    ),
    PARKING: (
        "парков", "стоянк", "припарк", "автомобил", "машину", "машины",
        "паркинг",
    ),
    WIFI: (
        "wifi", "wi-fi", "вай-фай", "вайфай", "интернет", "связь плох",
        "ловит", "роутер",
    ),
    TRANSPORT: (
        "=метро", "автобус", "остановк", "транспорт", "=такси", "вокзал",
        "аэропорт", "добрать", "доехать", "трамва", "маршрутк",
    ),
    KIDS: (
        "ребен", "ребён", "детьм", "детей", "детск", "малыш", "коляск",
        "кроватк", "с дет", "аниматор", "игров",
    ),
    # УЗКИЙ лексикон намеренно. Первая версия ловила «страшно» и «темно» —
    # и собирала жалобы на грязную ванную, а не на район. Замер по 2101
    # отзыву: широкий словарь давал 3.7% совпадений, из которых настоящих
    # про район — единицы. Поэтому только однозначные маркеры окружения;
    # общие слова тревоги («страшно», «ужасно») исключены, они почти всегда
    # про состояние номера.
    SAFETY: (
        "бомж", "пьяные", "пьяных", "пьяная компания", "алкаш", "наркоман",
        "гопник", "шпана", "шприц", "криминал", "неблагополучн",
        "подозрительн", "приставал", "драка", "драки", "ограбил", "украли",
        "небезопасн", "опасный район", "опасно возвращаться",
        "страшно возвращаться", "страшно идти", "страшно выходить",
        "не освещен", "не освещён", "темная подворотня", "тёмная подворотня",
        "охрана", "видеонаблюден", "консьерж",
    ),
    # Самый чистый сигнал во всём корпусе: 38 упоминаний на 2719 отзывов,
    # и 36 из них (95%) — негативные. Люди почти никогда не пишут «номер
    # оказался ровно как на фото»; они пишут об этом, только когда обманулись.
    # Поэтому аспект по своей природе односторонний, и это нормально:
    # предупредить о расхождении с витриной полезнее, чем похвалить совпадение.
    #
    # Гипотеза была шире — «скрытые расходы». Данные её не подтвердили:
    # депозиты упоминаются в 0.3% отзывов, курортный сбор в 0.04%, а «доплата»
    # ловится грязно (цепляет «не смогли помочь с парковкой»). Оставили
    # только ту жилу, которая реально есть.
    EXPECTATIONS: (
        "не соответств", "не как на фото", "фото не соответ",
        "на фото был", "на фотографиях", "не соответствует фотограф",
        "в описании было", "в описании указан", "заявлен",
        "совсем другой номер", "другой номер", "обманул", "ввели в заблужд",
        "не то, что", "не тот номер", "фото приукраш",
    ),
    CLEANLINESS: (
        "чист", "грязн", "убор", "убира", "пыл", "плесен", "запах",
        "постельн", "полотенц", "таракан", "насеком", "клоп", "свеж",
        "антисанит", "вонял", "воняет",
    ),
    FOOD: (
        "завтрак", "питан", "еда", "ресторан", "кухн", "кофе", "шведск",
        "обед", "ужин", "буфет", "меню", "вкусн", "невкусн",
    ),
    SERVICE: (
        "персонал", "сотрудник", "администрат", "ресепш", "обслуж",
        "вежлив", "хамств", "хамил", "приветлив", "горничн", "заселен",
        "отзывчив", "грубost", "груб", "внимательн",
    ),
    LOCATION: (
        "располож", "центр", "локац", "рядом", "близко", "далеко",
        "баумана", "кремл", "пешк", "район", "набережн", "в шаговой",
    ),
    # NB: no bare "номер" / "маленьк" / "тепл". Those fire on almost every
    # review ("номер отличный", "тепло встретили"), which made Комфорт the
    # top risk for every hotel at once and drowned out the aspects that
    # actually separate them. Specific nouns and bigrams only.
    COMFORT: (
        "кроват", "матрас", "душ", "ванн", "кондиционер", "уютн",
        "простор", "тесн", "мебел", "балкон", "вид из окна", "сантехник",
        "туалет", "холодильник", "духот", "обшарп", "крошечн",
        "номер мал", "номер тесн", "номер крошеч", "маленький номер",
        "тесный номер", "требует ремонт", "старая мебель", "узк",
    ),
    PRICE_QUALITY: (
        "цена", "цену", "цены", "дорог", "дёшев", "дешев", "стоимост",
        "переплат", "завышен", "деньг", "за свои", "не стоит тех",
        "соотношение",
    ),
}

# --- trip-context weight profiles ------------------------------------------
# Each aspect gets a weight in [0, 3]. 1.0 == "matters as much as average".
# Profiles are additive: base ← lineup modifier ← trip-kind modifier.

_BASE: Final[dict[str, float]] = {
    PRICE_QUALITY: 1.0,
    CLEANLINESS: 1.2,
    LOCATION: 1.0,
    COMFORT: 1.0,
    FOOD: 0.7,
    SERVICE: 0.8,
    QUIET: 0.8,
    PARKING: 0.3,
    WIFI: 0.4,
    TRANSPORT: 0.6,
    KIDS: 0.0,
    SAFETY: 0.7,
    EXPECTATIONS: 1.0,
}

_LINEUP_MOD: Final[dict[str, dict[str, float]]] = {
    "solo": {SERVICE: +0.2, PRICE_QUALITY: +0.3, COMFORT: -0.1, FOOD: -0.1,
             SAFETY: +0.6},   # возвращаться в отель одному — отдельный риск
    "couple": {COMFORT: +0.5, QUIET: +0.4, FOOD: +0.3, LOCATION: +0.3, SERVICE: +0.2},
    "family_kids": {
        KIDS: +2.0, QUIET: +1.0, CLEANLINESS: +0.6, COMFORT: +0.4,
        FOOD: +0.5, PARKING: +0.3, LOCATION: -0.2, SAFETY: +0.8,
        EXPECTATIONS: +0.3,
    },
    "group": {PRICE_QUALITY: +0.5, LOCATION: +0.4, QUIET: -0.3, COMFORT: -0.2,
              SAFETY: -0.2},  # в компании район тревожит меньше
}

_KIND_MOD: Final[dict[str, dict[str, float]]] = {
    "vacation": {LOCATION: +0.2, FOOD: +0.2, COMFORT: +0.2},
    "business": {
        WIFI: +1.0, QUIET: +0.7, TRANSPORT: +0.5, SERVICE: +0.3,
        FOOD: -0.2, LOCATION: +0.1, KIDS: -0.0,
    },
}

# User-selectable emphases, surfaced in the UI as chips.
PRIORITY_MOD: Final[dict[str, dict[str, float]]] = {
    "quiet": {QUIET: +1.2},
    "safety": {SAFETY: +1.4},
    "honesty": {EXPECTATIONS: +1.2},
    "breakfast": {FOOD: +1.0},
    "cleanliness": {CLEANLINESS: +1.0},
    "center": {LOCATION: +1.0},
    "budget": {PRICE_QUALITY: +1.2},
    "parking": {PARKING: +1.2},
    "wifi": {WIFI: +1.0},
    "transport": {TRANSPORT: +1.0},
}


# --- доказанная предсказательная сила ---------------------------------------
# Источник: scripts/validate_aspects_v2.py (docs/15). Проверка строгая:
#
#   1. ВРЕМЕННОЙ holdout — учимся на старых отзывах, проверяем на новых.
#      Случайное деление было утечкой: отзыв 2026 года «предсказывал» 2023-й.
#   2. КЛАСТЕРНЫЙ бутстрэп по отелям — аспекты одного отеля зависимы,
#      обычная формула занижает стандартную ошибку и завышает значимость.
#   3. ПОПРАВКА Бенджамини-Хохберга — мы проверяем 10 аспектов разом.
#   4. Доверительный интервал не должен включать ноль.
#
# ЧТО ИЗМЕНИЛОСЬ ПОСЛЕ УЖЕСТОЧЕНИЯ. По слабому методу «Тишина» выглядела
# доказанной (rho=-0.40, p=0.018). Строгая проверка её не подтвердила:
# rho=-0.30, ДИ=[-0.59,+0.05] включает ноль, мощность 0.40. Мы убрали её
# из доказанных, хотя это был наш главный аргумент на первом экране.
# Зато «Расположение» оказалось сильнее, чем казалось: -0.64 против -0.09
# у публичного рейтинга.
VALIDATED: Final[dict[str, dict[str, float | bool]]] = {
    LOCATION:    {"rho": -0.64, "ci_lo": -0.82, "ci_hi": -0.38,
                  "p": 0.0001, "public_rho": -0.09, "n": 37},
    CLEANLINESS: {"rho": -0.62, "ci_lo": -0.84, "ci_hi": -0.30,
                  "p": 0.0001, "public_rho": -0.78, "n": 37},
    COMFORT:     {"rho": -0.48, "ci_lo": -0.70, "ci_hi": -0.18,
                  "p": 0.0031, "public_rho": -0.72, "n": 37},
    SERVICE:     {"rho": -0.48, "ci_lo": -0.71, "ci_hi": -0.15,
                  "p": 0.0044, "public_rho": -0.44, "n": 37},
}

# Аспекты, где мы предсказываем заметно точнее публичного рейтинга.
BEATS_RATING: Final[frozenset[str]] = frozenset(
    a for a, v in VALIDATED.items()
    if abs(float(v["rho"])) > abs(float(v["public_rho"])) * 1.4
)

# Аспекты, по которым данных пока не хватает, чтобы утверждать хоть что-то.
# Показываем их в интерфейсе, но НЕ как проверенный факт — и говорим,
# сколько наблюдений нужно. Это честнее, чем молча их прятать.
UNDERPOWERED: Final[dict[str, dict[str, float]]] = {
    QUIET:         {"rho": -0.30, "n": 34, "need": 86, "power": 0.40},
    FOOD:          {"rho": -0.30, "n": 35, "need": 87, "power": 0.41},
    TRANSPORT:     {"rho": -0.29, "n": 27, "need": 94, "power": 0.30},
    PRICE_QUALITY: {"rho": -0.17, "n": 34, "need": 286, "power": 0.15},
    PARKING:       {"rho": -0.07, "n": 13, "need": 1630, "power": 0.04},
}


def weights_for(kind: str, lineup: str, priorities: list[str] | None = None) -> dict[str, float]:
    """Resolve a trip context into a per-aspect weight vector."""
    w = dict(_BASE)
    for source in (_LINEUP_MOD.get(lineup, {}), _KIND_MOD.get(kind, {})):
        for aspect, delta in source.items():
            w[aspect] = w.get(aspect, 0.0) + delta
    for name in priorities or []:
        for aspect, delta in PRIORITY_MOD.get(name, {}).items():
            w[aspect] = w.get(aspect, 0.0) + delta
    return {a: max(0.0, round(v, 3)) for a, v in w.items()}


# --- сопоставление аспектов -------------------------------------------------
# Реализация переехала на морфологию (app/pipeline/morph.py). Прежний
# подстрочный матчер оставлен как фолбэк: если pymorphy3 недоступен,
# продукт обязан продолжать работать, пусть и хуже.
#
# Почему переехали: подстроки ломались дважды («метро» в «метров», «я» в
# «для»), и каждый раз чинились точечно. Леммы убирают класс целиком.

_MORPH_MATCHER = None


def _get_matcher():
    """Ленивая инициализация: словарь строится один раз за процесс."""
    global _MORPH_MATCHER
    if _MORPH_MATCHER is None:
        try:
            from .lexicon_lemmas import LEMMA_LEXICON
            from .morph import MorphMatcher, _MORPH
            if _MORPH is None:
                raise ImportError("pymorphy3 недоступен")
            _MORPH_MATCHER = MorphMatcher(LEMMA_LEXICON)
        except Exception:                                # noqa: BLE001
            _MORPH_MATCHER = False                       # фолбэк на подстроки
    return _MORPH_MATCHER


def _whole_word(haystack: str, word: str) -> bool:
    """Есть ли `word` в тексте как отдельное слово (фолбэк без морфологии)."""
    n = len(word)
    i = haystack.find(word)
    while i != -1:
        before_ok = i == 0 or not haystack[i - 1].isalpha()
        after = i + n
        after_ok = after >= len(haystack) or not haystack[after].isalpha()
        if before_ok and after_ok:
            return True
        i = haystack.find(word, i + 1)
    return False


def _match_by_substring(text: str) -> set[str]:
    """Прежний матчер. Используется, только если морфология не поднялась."""
    low = text.lower().replace("ё", "е")
    hits: set[str] = set()
    for aspect, stems in LEXICON.items():
        for stem in stems:
            if stem.startswith("="):
                if _whole_word(low, stem[1:].replace("ё", "е")):
                    hits.add(aspect)
                    break
            elif stem.replace("ё", "е") in low:
                hits.add(aspect)
                break
    return hits


def match_aspects(text: str) -> set[str]:
    """Вернуть все аспекты, упомянутые во фрагменте.

    Основной путь — морфологический: леммы плюс учёт отрицаний с поправкой
    на полярность слова («не шумно» снимает жалобу, «не соответствует» —
    создаёт). Фолбэк на подстроки сохранён для среды без pymorphy3.
    """
    matcher = _get_matcher()
    if matcher is False:
        return _match_by_substring(text)
    return matcher.match(text)


# --- contradiction guard ----------------------------------------------------
# Guests routinely type a compliment into the "минусы" box ("читала про плохую
# звукоизоляцию, но мы никого не слышали"). Tutu's pros/cons tag is the most
# reliable polarity signal we have, but it is not infallible, so we discount
# negative fragments that read as refutations. Cheap, and it removes the most
# embarrassing class of false risk.

_CONTRADICTION = (
    "но мы ", "но нам ", "но это не", "не проблема", "не критично",
    "не страшно", "не существенно", "не помешал", "но в целом",
    "это мелочи", "но всё равно понрав", "но все равно понрав", "не слышали", "не слышно", "не беспокоил",
    "не было проблем", "не подтвердил", "оказалось не так", "зря переживал",
    "все замечательно", "всё замечательно", "все отлично", "всё отлично",
    "нет минусов", "не обнаруж", "к счастью", "все понравилось",
    "всё понравилось", "не могу пожаловаться", "нареканий нет",
)


def looks_contradictory(text: str) -> bool:
    """True if a 'cons' fragment actually reads as praise."""
    low = text.lower().replace("ё", "е")
    return any(p.replace("ё", "е") in low for p in _CONTRADICTION)
