# -*- coding: utf-8 -*-
"""Анализ корпуса отзывов: накрутка, сезонность, дрейф качества.

Три вещи, которые публичный рейтинг не умеет и которые меняют решение
человека сильнее, чем сотая доля балла.

1. НАКРУТКА (пункт 15)
   Туту агрегирует отзывы из нескольких источников (в данных встречаются
   `tutu` и `ostrovok`). Всплеск одинаковых пятёрок за короткий период —
   реальный риск, и отфильтровать его полезно не только гостю, но и
   антифрод-команде Туту.

   Мы НЕ обвиняем отель в накрутке: доказать её по открытым данным
   нельзя. Мы помечаем аномалию и снижаем вес подозрительных отзывов.

2. СЕЗОННОСТЬ (пункт 18)
   Жалобы на духоту летом и на холод зимой — разные жалобы. Человек едет
   в конкретный месяц, а мы усредняли по всем. Здесь считается профиль
   жалоб по сезону поездки.

3. ДРЕЙФ КАЧЕСТВА (пункт 19)
   Отель отремонтировали — старые жалобы неактуальны. Экспоненциальное
   затухание сглаживает это, но не показывает момент перелома. Простой
   changepoint-детектор находит точку, где уровень жалоб изменился скачком.
"""
from __future__ import annotations

import collections
import math
import statistics
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import morph
from . import taxonomy as tx

# --- сезоны -----------------------------------------------------------------

SEASONS: dict[str, tuple[int, ...]] = {
    "winter": (12, 1, 2),
    "spring": (3, 4, 5),
    "summer": (6, 7, 8),
    "autumn": (9, 10, 11),
}
SEASON_LABELS = {"winter": "зимой", "spring": "весной",
                 "summer": "летом", "autumn": "осенью"}


def season_of(month: int) -> str:
    for name, months in SEASONS.items():
        if month in months:
            return name
    return "summer"


def _when(review: dict) -> datetime | None:
    raw = review.get("created_at") or ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


# --- накрутка ---------------------------------------------------------------

@dataclass(slots=True)
class FraudSignal:
    suspicious_count: int
    total: int
    share: float
    reasons: list[str] = field(default_factory=list)
    burst_dates: list[str] = field(default_factory=list)

    @property
    def is_suspicious(self) -> bool:
        # Один-два коротких хвалебных отзыва — норма. Настораживает доля.
        return self.share >= 0.15 and self.suspicious_count >= 5

    def to_dict(self) -> dict:
        d = asdict(self)
        d["is_suspicious"] = self.is_suspicious
        return d


# Антифрод и дрейф зависят только от корпуса отзывов, но score_hotel
# вызывается по разу на каждый контекст поездки (4-5 раз на отель) и на
# каждый пересчёт. Без кеша пересчёт замедлился с 190 мс до 3.6 с —
# в девятнадцать раз. Ключ — id списка плюс его длина: корпус в сессии
# не мутирует, а сравнивать содержимое дороже, чем считать заново.
_CORPUS_CACHE: dict[tuple[int, int], tuple] = {}


def _corpus_key(reviews: list[dict]) -> tuple[int, int]:
    return (id(reviews), len(reviews))


def analyse_corpus(reviews: list[dict]) -> tuple["FraudSignal", "QualityDrift"]:
    """Накрутка и дрейф за один проход, с кешем на время жизни корпуса."""
    key = _corpus_key(reviews)
    cached = _CORPUS_CACHE.get(key)
    if cached is not None:
        return cached
    result = (detect_fraud(reviews), detect_drift(reviews))
    if len(_CORPUS_CACHE) > 256:                 # простая защита от роста
        _CORPUS_CACHE.clear()
    _CORPUS_CACHE[key] = result
    return result


def detect_fraud(reviews: list[dict]) -> FraudSignal:
    """Признаки накрутки. Не обвинение, а флаг для внимательного чтения.

    Считаем подозрительным отзыв, который одновременно:
      * ставит максимальный балл,
      * почти не содержит информации (короткий, без конкретики),
      * попадает во всплеск таких же отзывов в тот же день.

    Каждый признак по отдельности безобиден. Совпадение трёх — нет.
    """
    if len(reviews) < 20:
        return FraudSignal(0, len(reviews), 0.0, ["мало отзывов для анализа"])

    by_day: collections.Counter = collections.Counter()
    perfect_empty: list[dict] = []

    for review in reviews:
        rating = review.get("rating")
        text = morph.tokenize(" ".join(
            (t.get("text") or "") for t in review.get("texts") or []))
        moment = _when(review)
        if moment:
            by_day[moment.date().isoformat()] += 1
        if isinstance(rating, (int, float)) and rating >= 9.9 and len(text) <= 6:
            perfect_empty.append(review)

    # Всплеск: день, где отзывов кратно больше обычного.
    daily = list(by_day.values())
    burst_days: list[str] = []
    if len(daily) >= 5:
        median = statistics.median(daily)
        threshold = max(3.0, median * 4)
        burst_days = [d for d, n in by_day.items() if n >= threshold]

    suspicious = 0
    reasons: list[str] = []
    for review in perfect_empty:
        moment = _when(review)
        if moment and moment.date().isoformat() in burst_days:
            suspicious += 1

    share = suspicious / len(reviews)
    if perfect_empty:
        reasons.append(f"{len(perfect_empty)} отзывов с максимальной оценкой без текста")
    if burst_days:
        reasons.append(f"всплеск отзывов в дни: {', '.join(sorted(burst_days)[:3])}")
    if not reasons:
        reasons.append("аномалий не обнаружено")

    return FraudSignal(suspicious, len(reviews), round(share, 3),
                       reasons, sorted(burst_days)[:5])


def review_weight(review: dict, fraud: FraudSignal | None = None) -> float:
    """Вес отзыва при подсчёте: информативность × непохожесть на накрутку.

    Пустая пятёрка в день всплеска весит почти ноль; подробный разбор —
    полный вес. Без этого «Всё супер» перебивает содержательную жалобу
    просто за счёт количества.
    """
    text = " ".join((t.get("text") or "") for t in review.get("texts") or [])
    weight = morph.informativeness(text)

    if fraud and fraud.burst_dates:
        moment = _when(review)
        rating = review.get("rating")
        if (moment and moment.date().isoformat() in fraud.burst_dates
                and isinstance(rating, (int, float)) and rating >= 9.9
                and len(morph.tokenize(text)) <= 6):
            weight *= 0.2
    return round(weight, 3)


# --- сезонность -------------------------------------------------------------

@dataclass(slots=True)
class SeasonProfile:
    season: str
    label: str
    reviews: int
    complaint_rates: dict[str, float]
    notable: list[dict]

    def to_dict(self) -> dict:
        return asdict(self)


def season_profile(reviews: list[dict], season: str) -> SeasonProfile | None:
    """Профиль жалоб для конкретного сезона поездки.

    Возвращает None, если отзывов за этот сезон мало — лучше промолчать,
    чем показать долю, посчитанную по трём отзывам.
    """
    months = SEASONS.get(season)
    if not months:
        return None

    subset = []
    for review in reviews:
        moment = _when(review)
        if moment and moment.month in months:
            subset.append(review)
    if len(subset) < 8:
        return None

    rates: dict[str, float] = {}
    for aspect in tx.ALL_ASPECTS:
        pos = neg = 0
        for review in subset:
            for frag in review.get("texts") or []:
                text = (frag.get("text") or "").strip()
                if len(text) < 4:
                    continue
                is_neg = frag.get("sentiment") == "cons"
                if is_neg and morph.looks_like_praise_in_cons(text):
                    continue
                if aspect in tx.match_aspects(text):
                    neg += is_neg
                    pos += not is_neg
        if pos + neg >= 3:
            rates[aspect] = round(neg / (pos + neg), 3)

    # Чем этот сезон отличается от года в целом.
    year_rates: dict[str, float] = {}
    for aspect in rates:
        pos = neg = 0
        for review in reviews:
            for frag in review.get("texts") or []:
                text = (frag.get("text") or "").strip()
                if len(text) < 4:
                    continue
                is_neg = frag.get("sentiment") == "cons"
                if is_neg and morph.looks_like_praise_in_cons(text):
                    continue
                if aspect in tx.match_aspects(text):
                    neg += is_neg
                    pos += not is_neg
        if pos + neg >= 3:
            year_rates[aspect] = neg / (pos + neg)

    notable = []
    for aspect, rate in rates.items():
        baseline = year_rates.get(aspect)
        if baseline is None:
            continue
        gap = rate - baseline
        if gap >= 0.15:
            notable.append({
                "aspect": aspect,
                "label": tx.LABELS[aspect],
                "season_rate": rate,
                "year_rate": round(baseline, 3),
                "gap": round(gap, 3),
            })
    notable.sort(key=lambda x: -x["gap"])

    return SeasonProfile(season, SEASON_LABELS[season], len(subset),
                         rates, notable[:3])


# --- дрейф качества ---------------------------------------------------------

@dataclass(slots=True)
class QualityDrift:
    changed: bool
    direction: str            # improved | worsened | stable
    breakpoint: str | None    # дата перелома
    before: float
    after: float
    reviews_after: int

    def to_dict(self) -> dict:
        return asdict(self)


def detect_drift(reviews: list[dict], min_side: int = 12) -> QualityDrift:
    """Найти момент, когда качество изменилось скачком.

    Простой changepoint: перебираем возможные точки разрыва и берём ту,
    где разница средних оценок до и после максимальна. Значимость
    проверяем грубо — через размер эффекта и объём обеих сторон, потому
    что полноценный тест на серии с автокорреляцией здесь избыточен.

    Зачем: отель отремонтировали, и жалобы двухлетней давности говорят
    о другом отеле. Затухание это сглаживает, но не объясняет человеку.
    """
    dated = [(m, r) for r in reviews
             if (m := _when(r)) and isinstance(r.get("rating"), (int, float))]
    if len(dated) < min_side * 2:
        return QualityDrift(False, "stable", None, 0.0, 0.0, 0)

    dated.sort(key=lambda x: x[0])
    ratings = [float(r["rating"]) for _, r in dated]

    best_gap = 0.0
    best_i = None
    for i in range(min_side, len(ratings) - min_side):
        before = statistics.mean(ratings[:i])
        after = statistics.mean(ratings[i:])
        gap = after - before
        if abs(gap) > abs(best_gap):
            best_gap, best_i = gap, i

    # Порог 0.8 балла — ниже этого разница неотличима от обычного разброса
    # оценок, который в наших данных составляет около 1.2 балла.
    if best_i is None or abs(best_gap) < 0.8:
        return QualityDrift(False, "stable", None,
                            round(statistics.mean(ratings), 2),
                            round(statistics.mean(ratings), 2), 0)

    return QualityDrift(
        changed=True,
        direction="improved" if best_gap > 0 else "worsened",
        breakpoint=dated[best_i][0].date().isoformat(),
        before=round(statistics.mean(ratings[:best_i]), 2),
        after=round(statistics.mean(ratings[best_i:]), 2),
        reviews_after=len(ratings) - best_i,
    )


# --- калибровка (пункт 16) --------------------------------------------------
#
# logit(доля жалоб) = A + B × балл_аспекта
#
# Вынесены в константы модуля намеренно: тест
# `test_calibration_coefficients_match_documentation` сверяет их с docs/16,
# чтобы описание методики не разъехалось с работающим кодом. Такое уже
# случалось с корреляциями (см. docs/15), и ловить это глазами дорого.
#
# Пересчитываются скриптом `python scripts/calibrate.py`.
CALIBRATION_A = 3.198
CALIBRATION_B = -0.491


def score_to_probability(score: float, aspect: str) -> float:
    """Перевести оценку аспекта в вероятность жалобы.

    «Тишина 5.8» требует шкалы в голове. «56% гостей упомянут шум» —
    не требует.

    Коэффициенты ПОДОГНАНЫ НА ЖИВЫХ ДАННЫХ, а не выбраны на глаз: 170 пар
    «оценка аспекта → реальная доля жалоб» с 4 городов, логистическая
    регрессия. Средняя ошибка 0.128 против 0.188 у константного прогноза —
    то есть связь действительно есть и она полезна.

    Что даёт действующая калибровка (проверено `scripts/calibrate.py`):

        балл 10  → 15%      балл 7 → 44%      балл 5 → 68%
        балл 9.5 → 19%      балл 6 → 56%      балл 3 → 85%

    Числа выше, чем подсказывает интуиция, и это НЕ ошибка: доля считается
    от гостей, вообще упомянувших аспект, а не от всех постояльцев. Тот,
    кто про шум не написал, в знаменатель не попадает.

    Первая версия использовала выдуманные коэффициенты (4.2 / −0.62) и
    давала 16% жалоб для оценки 9.5 — ниже наблюдаемых 19%.
    """
    z = CALIBRATION_A + CALIBRATION_B * max(0.0, min(10.0, score))
    return round(1.0 / (1.0 + math.exp(-z)), 3)
