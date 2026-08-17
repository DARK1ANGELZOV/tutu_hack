"""Подбор транспорта под контекст поездки.

Чем это ОТЛИЧАЕТСЯ от механизма для отелей — и почему честно назвать иначе
------------------------------------------------------------------------
Для отелей мы находим travel-двойников: у каждого отзыва есть `trip.kind`
и `trip.lineup`, поэтому можно пересчитать оценку по людям с такой же
поездкой.

**У транспорта этих данных нет.** Проверено на живых ответах MCP: у офферов
avia / rail / bus есть только агрегат `review_summary` — рейтинг и число
отзывов (например, «Победа 6.65/10, 14 242 отзыва», «поезд 274Х 6.9/10,
303 отзыва»). Ни текстов, ни сегмента автора. Значит и «двойников» здесь
построить не из чего.

Поэтому механизм другой и называется иначе: **не персональный рейтинг,
а подбор под контекст**. Мы взвешиваем ОБЪЕКТИВНЫЕ параметры рейса —
длительность, пересадки, время отправления и прибытия, цену, класс мест —
по тому, что важно для конкретной поездки, и добавляем рейтинг перевозчика
как один из факторов.

Это слабее, чем у отелей, и мы говорим об этом прямо, а не выдаём одно
за другое. Зато проверяемо: каждый фактор виден и объясним.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from . import segment as seg

# --- факторы ----------------------------------------------------------------

DURATION = "duration"
TRANSFERS = "transfers"
DEPARTURE = "departure_time"
ARRIVAL = "arrival_time"
PRICE = "price"
CARRIER = "carrier_rating"
COMFORT = "comfort_class"

LABELS: dict[str, str] = {
    DURATION: "Время в пути",
    TRANSFERS: "Пересадки",
    DEPARTURE: "Время отправления",
    ARRIVAL: "Время прибытия",
    PRICE: "Цена",
    CARRIER: "Рейтинг перевозчика",
    COMFORT: "Класс мест",
}

# Веса по контексту поездки. Смысл каждого числа — почему это важно
# именно этому человеку, а не «так принято».
_BASE: dict[str, float] = {
    DURATION: 1.0, TRANSFERS: 1.0, DEPARTURE: 0.5,
    ARRIVAL: 0.5, PRICE: 1.0, CARRIER: 0.8, COMFORT: 0.6,
}

_LINEUP_MOD: dict[str, dict[str, float]] = {
    # С детьми пересадка с коляской и багажом — главная боль, а долгий
    # ночной перегон наоборот терпим: ребёнок спит.
    "family_kids": {TRANSFERS: +1.4, COMFORT: +0.9, DURATION: +0.3, PRICE: +0.2},
    # В одиночку легче переносить пересадки, зато цена чувствительнее.
    "solo": {PRICE: +0.6, TRANSFERS: -0.3, COMFORT: -0.2},
    "couple": {COMFORT: +0.5, DEPARTURE: +0.2},
    # Компанией обычно ищут дешевле и готовы потерпеть.
    "group": {PRICE: +0.8, COMFORT: -0.3, TRANSFERS: -0.2},
}

_KIND_MOD: dict[str, dict[str, float]] = {
    # В командировке решает, успеешь ли ты к рабочему дню, и сколько
    # времени съест дорога. Цена вторична — платит компания.
    "business": {ARRIVAL: +1.3, DURATION: +0.8, TRANSFERS: +0.5, PRICE: -0.4},
    "vacation": {PRICE: +0.3, COMFORT: +0.2},
}


def weights_for(kind: str, lineup: str) -> dict[str, float]:
    w = dict(_BASE)
    for source in (_LINEUP_MOD.get(lineup, {}), _KIND_MOD.get(kind, {})):
        for factor, delta in source.items():
            w[factor] = w.get(factor, 0.0) + delta
    return {f: max(0.0, round(v, 2)) for f, v in w.items()}


@dataclass(slots=True)
class Factor:
    factor: str
    label: str
    weight: float
    score: float           # 0..10
    note: str              # человекочитаемое объяснение


@dataclass(slots=True)
class TransportFit:
    offer_id: str
    transport: str
    carrier: str
    fit: float                     # 0..10, подбор под контекст
    price: float | None
    currency: str
    duration_min: int | None
    duration_text: str
    transfers: int
    departure_at: str
    arrival_at: str
    carrier_rating: float | None
    carrier_reviews: int | None
    route: list[dict] = field(default_factory=list)
    factors: list[Factor] = field(default_factory=list)
    verdict: str = ""
    checkout_url: str | None = None
    search_url: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def _hhmm(minutes: int | None) -> str:
    if not minutes:
        return "—"
    return f"{minutes // 60} ч {minutes % 60:02d} мин" if minutes % 60 else f"{minutes // 60} ч"


def _hour(iso: str | None) -> int | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso).hour
    except ValueError:
        return None


def _score_duration(minutes: int | None, best: int | None) -> tuple[float, str]:
    """Относительно лучшего варианта на этом маршруте, а не по абсолюту:
    5 часов до соседнего города — долго, а до Владивостока — рекорд."""
    if not minutes or not best:
        return 5.0, "нет данных о длительности"
    ratio = minutes / best
    score = max(0.0, min(10.0, 10.0 - (ratio - 1.0) * 12.0))
    if ratio <= 1.05:
        return score, "самый быстрый вариант"
    return score, f"дольше самого быстрого на {_hhmm(minutes - best)}"


def _score_transfers(count: int) -> tuple[float, str]:
    if count <= 0:
        return 10.0, "без пересадок"
    if count == 1:
        return 6.0, "одна пересадка"
    return max(0.0, 6.0 - (count - 1) * 2.5), f"{count} пересадки"


def _score_price(price: float | None, cheapest: float | None) -> tuple[float, str]:
    if not price or not cheapest:
        return 5.0, "нет данных о цене"
    ratio = price / cheapest
    score = max(0.0, min(10.0, 10.0 - (ratio - 1.0) * 10.0))
    over = round((ratio - 1) * 100)
    if ratio <= 1.02:
        return score, "самый дешёвый вариант"
    # Формулировка обязана соответствовать оценке, иначе получается
    # «Сильная сторона — цена: дороже минимума на 19%» — фраза, которая
    # называет недостатком то, что только что признали достоинством.
    # Найдено в живом вердикте по рейсу Москва → Сочи.
    if score >= GOOD_ENOUGH:
        return score, f"в рынке — всего на {over}% выше самого дешёвого"
    return score, f"дороже минимума на {over}%"


def _score_arrival(hour: int | None, kind: str) -> tuple[float, str]:
    if hour is None:
        return 5.0, "нет данных"
    if kind == seg.BUSINESS:
        # Прилететь к рабочему дню — 7:00–11:00 идеально, ночью плохо.
        if 7 <= hour <= 11:
            return 10.0, "прибытие к началу рабочего дня"
        if 12 <= hour <= 17:
            return 7.0, "прибытие днём — половина дня уйдёт"
        if 0 <= hour < 5:
            return 3.0, "прибытие глубокой ночью"
        return 5.5, "прибытие вечером"
    if 8 <= hour <= 20:
        return 9.0, "удобное дневное прибытие"
    if 5 <= hour < 8:
        return 6.5, "раннее прибытие — заселение может быть недоступно"
    return 4.0, "ночное прибытие — сложно с заселением"


def _score_departure(hour: int | None, lineup: str) -> tuple[float, str]:
    if hour is None:
        return 5.0, "нет данных"
    if lineup == seg.FAMILY_KIDS:
        # С ребёнком подъём в 4 утра — отдельный вид страдания.
        if 5 <= hour < 8:
            return 3.5, "очень ранний выезд — тяжело с детьми"
        if 8 <= hour <= 20:
            return 9.5, "удобное время выезда с детьми"
        return 6.0, "поздний выезд"
    if 6 <= hour <= 22:
        return 9.0, "удобное время выезда"
    return 5.5, "неудобное время выезда"


def _score_carrier(rating: float | None, reviews: int | None) -> tuple[float, str]:
    if rating is None:
        return 5.0, "перевозчик без отзывов"
    note = f"{rating:.1f}/10"
    if reviews:
        note += f" по {reviews:,} отзывам".replace(",", " ")
    return rating, note


def _score_comfort(offer: dict, lineup: str) -> tuple[float, str]:
    """Для ЖД — есть ли купе; для остальных нейтрально: данных нет."""
    fares = offer.get("fares") or {}
    cats = (fares.get("seat_categories") or {}) if isinstance(fares, dict) else {}
    if not cats:
        return 5.0, "нет данных о классах мест"
    has_compartment = "COMPARTMENT" in cats or "SUITE" in cats
    has_seated = "RESERVED_SEAT" in cats or "SITTING" in cats
    names = []
    if has_compartment:
        names.append("купе")
    if has_seated:
        names.append("плацкарт/сидячий")
    note = "в продаже: " + ", ".join(names) if names else "нет данных"
    if lineup in (seg.FAMILY_KIDS, seg.COUPLE):
        # Закрытое купе для семьи и пары — принципиально другое качество ночи.
        return (9.5 if has_compartment else 5.0), note
    return (7.5 if has_compartment else 6.5), note


def _route(offer: dict) -> list[dict]:
    """Станции по маршруту — то, что человек хочет видеть до покупки."""
    out: list[dict] = []
    for leg in offer.get("legs") or []:
        for s in leg.get("segments") or []:
            out.append({
                "from": s.get("from"),
                "to": s.get("to"),
                "departure_at": s.get("departure_at"),
                "arrival_at": s.get("arrival_at"),
                "duration_min": s.get("duration_min"),
                "duration_text": _hhmm(s.get("duration_min")),
                "voyage_no": s.get("voyage_no"),
                "carrier": s.get("carrier"),
            })
    return out


def score_offers(offers: list[dict], *, kind: str, lineup: str) -> list[TransportFit]:
    """Оценить и упорядочить варианты под контекст поездки."""
    if not offers:
        return []

    weights = weights_for(kind, lineup)
    durations = [o.get("duration_min") for o in offers if o.get("duration_min")]
    prices = [(o.get("price") or {}).get("amount") for o in offers
              if (o.get("price") or {}).get("amount")]
    best_duration = min(durations) if durations else None
    cheapest = min(prices) if prices else None

    results: list[TransportFit] = []
    for offer in offers:
        rs = offer.get("review_summary") or {}
        price = (offer.get("price") or {}).get("amount")
        transfers = max(0, (offer.get("segments_count") or 1) - 1)

        factors = [
            Factor(DURATION, LABELS[DURATION], weights[DURATION],
                   *_score_duration(offer.get("duration_min"), best_duration)),
            Factor(TRANSFERS, LABELS[TRANSFERS], weights[TRANSFERS],
                   *_score_transfers(transfers)),
            Factor(PRICE, LABELS[PRICE], weights[PRICE],
                   *_score_price(price, cheapest)),
            Factor(ARRIVAL, LABELS[ARRIVAL], weights[ARRIVAL],
                   *_score_arrival(_hour(offer.get("arrival_at")), kind)),
            Factor(DEPARTURE, LABELS[DEPARTURE], weights[DEPARTURE],
                   *_score_departure(_hour(offer.get("departure_at")), lineup)),
            Factor(CARRIER, LABELS[CARRIER], weights[CARRIER],
                   *_score_carrier(rs.get("rating"), rs.get("review_count"))),
            Factor(COMFORT, LABELS[COMFORT], weights[COMFORT],
                   *_score_comfort(offer, lineup)),
        ]

        total_w = sum(f.weight for f in factors) or 1.0
        fit = sum(f.weight * f.score for f in factors) / total_w

        carriers = offer.get("carriers") or []
        results.append(TransportFit(
            offer_id=str(offer.get("offer_id") or ""),
            transport=offer.get("transport") or "",
            carrier=", ".join(carriers) if carriers else "—",
            fit=round(fit, 2),
            price=price,
            currency=(offer.get("price") or {}).get("currency") or "RUB",
            duration_min=offer.get("duration_min"),
            duration_text=_hhmm(offer.get("duration_min")),
            transfers=transfers,
            departure_at=offer.get("departure_at") or "",
            arrival_at=offer.get("arrival_at") or "",
            carrier_rating=rs.get("rating"),
            carrier_reviews=rs.get("review_count"),
            route=_route(offer),
            factors=factors,
            verdict=_verdict(factors, kind, lineup),
            checkout_url=offer.get("checkout_url"),
            search_url=offer.get("search_results_url"),
        ))

    results.sort(key=lambda r: -r.fit)
    return results


GOOD_ENOUGH = 8.0


def _verdict(factors: list[Factor], kind: str, lineup: str) -> str:
    """Одна фраза о том, что решило.

    «Сильной стороной» называем только фактор, который действительно
    хорош (>= 8 из 10). Иначе получалась бессмыслица вида «сильная
    сторона — время в пути: дольше самого быстрого на час».
    """
    # Факторы, про которые Туту ничего не отдал, из вердикта исключаем
    # целиком. Иначе выходит «Слабое место — класс мест: нет данных о
    # классах мест» — отсутствие данных подано как недостаток рейса.
    # Это ровно тот тип утверждения, который продукт себе не позволяет:
    # мы не знаем — не значит плохо.
    weighted = [f for f in factors
                if f.weight > 0 and "нет данных" not in f.note.lower()]
    if not weighted:
        return "Туту не отдал по этому рейсу параметров, по которым мы сравниваем."

    strong = [f for f in weighted if f.score >= GOOD_ENOUGH]
    weak = [f for f in weighted if f.score < 6.5]

    best = max(strong, key=lambda f: f.weight * f.score) if strong else None
    worst = max(weak, key=lambda f: f.weight * (10 - f.score)) if weak else None

    if best and not worst:
        return f"Хорош по всем важным параметрам: {best.note}."
    if best and worst:
        return (f"Сильная сторона — {best.label.lower()}: {best.note}. "
                f"Слабое место — {worst.label.lower()}: {worst.note}.")
    if worst:
        return f"Главный минус — {worst.label.lower()}: {worst.note}."
    return "Средний вариант без выраженных плюсов и минусов."
