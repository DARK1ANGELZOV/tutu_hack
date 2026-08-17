# -*- coding: utf-8 -*-
"""Морфологический разбор отзывов: леммы вместо подстрок.

Зачем это заменяет прежний матчер
---------------------------------
Прежняя версия искала стемы подстрокой. Русский язык этого не прощает, и
мы дважды ловили одинаковые по природе баги на живых данных:

* «метро» срабатывало внутри «метров 150» — жалоба на протекающий унитаз
  попадала в раздел «Транспорт рядом» как ПЛЮС;
* «я» срабатывало внутри «для» — фраза «хороший вариант для поездки с
  компанией» классифицировалась как групповая поездка.

Оба лечились точечно (список исключений, границы слова), и оба — симптомы
одной причины: подстрока не знает, где кончается слово и что это за слово.

Здесь лемматизация: «метров» → «метр», «метро» → «метро», «детьми» →
«ребёнок». Совпадение считается по нормальной форме, а не по началу строки.
Класс багов исчезает целиком, а не по одному.

Отрицания
---------
Полярность мы берём у Туту (`texts[].sentiment`), и это надёжнее любой
модели. Но гости регулярно пишут похвалу в поле «минусы»: «читала про
плохую звукоизоляцию, но мы никого не слышали».

Прежний guard был списком из двадцати фраз — он ловил ровно те формы,
которые кто-то догадался вписать. Здесь проверяется ОКНО ТОКЕНОВ вокруг
найденного аспекта: есть ли рядом отрицание и не переворачивает ли оно
смысл. Это работает на формах, которых в списке нет.

Скорость
--------
pymorphy3 разбирает ~10 слов за 1 мс, плюс кеш лемм на уровне процесса.
На 200 отзывов это доли секунды — в бюджет поиска укладывается.
"""
from __future__ import annotations

import functools
import re
from typing import Iterable

try:
    import pymorphy3
    _MORPH = pymorphy3.MorphAnalyzer()
    MORPH_ERROR: str | None = None
except Exception as _exc:                                # noqa: BLE001
    _MORPH = None
    MORPH_ERROR = str(_exc) or _exc.__class__.__name__


def morphology_available() -> bool:
    """Работает ли лемматизация.

    Спрашивать об этом нужно снаружи, а не догадываться. Без pymorphy3
    матчер сравнивает сырые токены, и возвращаются баги, ради которых
    лемматизация и вводилась: «метро» внутри «метров».

    Молчаливый откат опаснее падения: продукт продолжает выдавать числа,
    но ДРУГИЕ. Ровно это и произошло — пакета не оказалось в
    requirements.txt, контейнер собрался без него и на том же корпусе из
    181 отзыва показал 9.61 вместо 9.46. Никакой ошибки при этом никто
    не увидел.
    """
    return _MORPH is not None

_TOKEN_RE = re.compile(r"[а-яёa-z0-9]+", re.I)

# Отрицания и слова, снимающие проблему. «Не слышали», «без шума»,
# «не критично» — всё это переворачивает смысл соседнего аспекта.
_NEGATORS = frozenset({
    "не", "нет", "без", "ни", "никакой", "никаких", "никогда", "нисколько",
})
_DIMINISHERS = frozenset({
    "проблема", "критично", "страшно", "существенно", "мешать", "мешало",
    "беспокоить", "беспокоило", "слышно", "слышать", "жаловаться",
})
# Слова, после которых «минус» на деле оказывается похвалой.
_REVERSAL_HEADS = frozenset({"но", "хотя", "зато", "однако"})


@functools.lru_cache(maxsize=200_000)
def lemma(word: str) -> str:
    """Нормальная форма слова. Кешируется: слова в отзывах повторяются."""
    low = word.lower().replace("ё", "е")
    if _MORPH is None:
        return low
    try:
        return _MORPH.parse(low)[0].normal_form.replace("ё", "е")
    except Exception:                                    # noqa: BLE001
        return low


@functools.lru_cache(maxsize=200_000)
def is_noun(word: str) -> bool:
    """Существительное ли слово. Кешируется — это горячий путь.

    Без кеша `informativeness` съедала 10.3 с из 14.3 с всего анализа:
    она разбирала КАЖДЫЙ токен каждого отзыва заново, 47 726 вызовов
    pymorphy на 1216 отзывов. Уникальных слов там на порядок меньше,
    и повторный разбор — чистая потеря. Замерено профайлером, не на глаз.
    """
    if _MORPH is None:
        return False
    try:
        return "NOUN" in _MORPH.parse(word)[0].tag
    except Exception:                                    # noqa: BLE001
        return False


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower().replace("ё", "е"))


def lemmas(text: str) -> list[str]:
    return [lemma(t) for t in tokenize(text)]


def has_negation_near(tokens: list[str], position: int, window: int = 3) -> bool:
    """Есть ли отрицание рядом с найденным словом.

    Окно, а не вся фраза: «не было шумно, зато грязно» — отрицание
    относится к шуму, а не к грязи. Смотрим только соседей.
    """
    start = max(0, position - window)
    end = min(len(tokens), position + window + 1)
    return any(tokens[i] in _NEGATORS for i in range(start, end) if i != position)


def looks_like_praise_in_cons(text: str) -> bool:
    """«Минус», который на деле похвала.

    Проверяем структуру, а не конкретные фразы: есть ли разворот («но»,
    «зато») и следует ли за ним отрицание проблемы. Так ловятся формы,
    которых нет ни в одном списке.
    """
    toks = tokenize(text)
    if not toks:
        return False
    lem = [lemma(t) for t in toks]

    for i, token in enumerate(toks):
        if token not in _REVERSAL_HEADS:
            continue
        tail_raw = toks[i + 1: i + 8]
        tail_lem = lem[i + 1: i + 8]
        # «но мы никого НЕ СЛЫШАЛИ», «но это НЕ ПРОБЛЕМА»
        if any(t in _NEGATORS for t in tail_raw) and (
            any(l in _DIMINISHERS for l in tail_lem)
            or any(l in {"слышать", "быть", "мешать"} for l in tail_lem)
        ):
            return True

    # Без разворота: «нареканий нет», «проблем не было»
    for i, l in enumerate(lem):
        if l in {"нарекание", "претензия", "проблема", "замечание"}:
            if any(t in _NEGATORS for t in toks[max(0, i - 3): i + 4]):
                return True
    return False


# Слова, которые сами по себе ПОЗИТИВНЫ. Для них отрицание не снимает
# аспект, а наоборот подтверждает жалобу: «не соответствует описанию»,
# «нет охраны», «не убирают». Обратная логика по сравнению с «не шумно».
#
# Найдено на живом примере: «Номер не соответствует фотографиям» матчер
# первой версии отбрасывал вместе с отрицанием — то есть терял ровно ту
# жалобу, ради которой аспект и заводился.
POSITIVE_STEMS: frozenset[str] = frozenset({
    # Наличие этих вещей — благо, поэтому их отрицание = жалоба.
    # Список пополнен по результатам замера на 2000+ живых фрагментов:
    # «Звукоизоляции просто не существует» терялось целиком.
    "соответствовать", "охрана", "видеонаблюдение", "консьерж",
    "убирать", "уборка", "чисто", "чистый", "чистота",
    "вежливый", "приветливый", "отзывчивый", "внимательный",
    "уютный", "просторный", "вкусный", "сытный", "разнообразный",
    "работать", "звукоизоляция", "слышимость", "тишина", "тихо", "тихий",
    "кондиционер", "холодильник", "интернет", "wifi", "вайфай", "связь",
    "парковка", "стоянка", "лифт", "завтрак", "питание", "полотенце",
    "постельное", "мебель", "балкон", "сантехника", "туалет", "душ",
    "ванна", "кровать", "матрас", "метро", "остановка", "транспорт",
    "кроватка", "коляска", "аниматор", "wi", "fi", "вай", "фай",
})


class MorphMatcher:
    """Сопоставление текста с аспектами по леммам.

    Словарь задаётся леммами, а не стемами: «шум», «кровать», «ребёнок».
    Все словоформы подтягиваются автоматически, поэтому список короче
    прежнего и при этом покрывает больше.
    """

    def __init__(self, lexicon: dict[str, Iterable[str]]) -> None:
        # лемма -> множество аспектов (одно слово может задевать несколько)
        self._index: dict[str, set[str]] = {}
        # многословные выражения проверяются отдельно
        self._phrases: dict[str, list[list[str]]] = {}

        for aspect, words in lexicon.items():
            for word in words:
                parts = word.split()
                if len(parts) == 1:
                    self._index.setdefault(lemma(word), set()).add(aspect)
                else:
                    self._phrases.setdefault(aspect, []).append(
                        [lemma(p) for p in parts])

    def match(self, text: str, *, respect_negation: bool = True) -> set[str]:
        """Аспекты, упомянутые в тексте.

        При `respect_negation` слово, окружённое отрицанием, не засчитывается:
        «не было шумно» — это не жалоба на шум.
        """
        toks = tokenize(text)
        if not toks:
            return set()
        lem = [lemma(t) for t in toks]
        found: set[str] = set()

        for i, l in enumerate(lem):
            aspects = self._index.get(l)
            if not aspects:
                continue
            if respect_negation and has_negation_near(toks, i):
                # Отрицание позитивного слова — это ЖАЛОБА, а не её снятие:
                # «не соответствует», «нет охраны», «не убирают».
                if l not in POSITIVE_STEMS:
                    continue
            found |= aspects

        for aspect, phrases in self._phrases.items():
            if aspect in found:
                continue
            for phrase in phrases:
                n = len(phrase)
                for i in range(len(lem) - n + 1):
                    if lem[i:i + n] == phrase:
                        # Проверяем ВСЮ фразу, а не только первое слово:
                        # у «wi fi» первое слово «wi» позитивным не значится,
                        # из-за чего «Wi-Fi не работает» терялось.
                        if (respect_negation and has_negation_near(toks, i)
                                and not any(p in POSITIVE_STEMS for p in phrase)):
                            break
                        found.add(aspect)
                        break
                if aspect in found:
                    break
        return found


def informativeness(text: str) -> float:
    """Насколько отзыв информативен, в диапазоне 0..1 (пункт 14).

    «Всё супер» и подробный разбор на пять абзацев не должны весить
    одинаково. Учитываем длину, долю существительных (конкретика) и
    отсутствие пустых оценочных штампов.
    """
    toks = tokenize(text)
    if len(toks) < 3:
        return 0.15

    # Длина: растёт до ~40 слов, дальше не даёт преимущества.
    length = min(1.0, len(toks) / 40.0)

    if _MORPH is None:
        return round(0.4 + 0.6 * length, 3)

    nouns = sum(1 for t in toks[:60] if is_noun(t))
    density = min(1.0, nouns / max(1, min(len(toks), 60)) / 0.35)

    return round(0.25 + 0.45 * length + 0.30 * density, 3)
