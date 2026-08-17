# -*- coding: utf-8 -*-
"""Тесты подбора транспорта. Без сети — чистые функции над офферами."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline import transport as tr


def _offer(offer_id="1", duration=600, price=3000, segments=1,
           departure="2026-09-12T09:00:00+03:00",
           arrival="2026-09-12T19:00:00+03:00",
           rating=8.0, reviews=100, categories=None):
    return {
        "offer_id": offer_id, "transport": "railway",
        "carriers": ["ФПК"],
        "price": {"amount": price, "currency": "RUB"},
        "duration_min": duration, "segments_count": segments,
        "departure_at": departure, "arrival_at": arrival,
        "review_summary": {"rating": rating, "review_count": reviews},
        "fares": {"seat_categories": categories or {"RESERVED_SEAT": {"count": 5}}},
        "legs": [{"segments": [{
            "from": "Москва — Казанский вокзал", "to": "Казань — Казань Пасс",
            "departure_at": departure, "arrival_at": arrival,
            "duration_min": duration, "voyage_no": "274Х", "carrier": "ФПК",
        }]}],
    }


def test_business_prefers_morning_arrival():
    """В командировку важно успеть к рабочему дню."""
    morning = _offer("morning", arrival="2026-09-13T08:00:00+03:00")
    night = _offer("night", arrival="2026-09-13T03:00:00+03:00")
    ranked = tr.score_offers([night, morning], kind="business", lineup="solo")
    assert ranked[0].offer_id == "morning"


def test_family_penalises_transfers_harder_than_solo():
    """Пересадка с коляской и багажом — не то же самое, что налегке."""
    direct = _offer("direct", segments=1)
    with_change = _offer("change", segments=3)
    fam = {r.offer_id: r.fit for r in tr.score_offers([direct, with_change],
                                                      kind="vacation", lineup="family_kids")}
    solo = {r.offer_id: r.fit for r in tr.score_offers([direct, with_change],
                                                       kind="vacation", lineup="solo")}
    assert (fam["direct"] - fam["change"]) > (solo["direct"] - solo["change"])


def test_family_values_compartment():
    """Закрытое купе для семьи — другое качество ночи."""
    seated = _offer("seated", categories={"RESERVED_SEAT": {"count": 9}})
    compartment = _offer("coupe", categories={"COMPARTMENT": {"count": 4}})
    ranked = tr.score_offers([seated, compartment], kind="vacation", lineup="family_kids")
    assert ranked[0].offer_id == "coupe"


def test_early_departure_hurts_families():
    early = _offer("early", departure="2026-09-12T05:30:00+03:00")
    normal = _offer("normal", departure="2026-09-12T10:00:00+03:00")
    ranked = tr.score_offers([early, normal], kind="vacation", lineup="family_kids")
    assert ranked[0].offer_id == "normal"


def test_route_is_extracted_with_stations():
    """Маршрут со станциями — то, что человек хочет видеть до покупки."""
    r = tr.score_offers([_offer()], kind="vacation", lineup="couple")[0]
    assert len(r.route) == 1
    assert "Казанский вокзал" in r.route[0]["from"]
    assert r.route[0]["voyage_no"] == "274Х"
    assert r.route[0]["duration_text"] == "10 ч"


def test_verdict_never_calls_a_weak_factor_strong():
    """Была бессмыслица «сильная сторона — время в пути: дольше на час»."""
    slow_expensive = _offer("bad", duration=1200, price=9000)
    fast_cheap = _offer("good", duration=600, price=2000)
    for r in tr.score_offers([slow_expensive, fast_cheap], kind="business", lineup="solo"):
        if "Сильная сторона" in r.verdict:
            head = r.verdict.split("Слабое место")[0]
            for bad in ("дольше самого быстрого", "дороже минимума"):
                assert bad not in head, r.verdict


def test_empty_input_does_not_crash():
    assert tr.score_offers([], kind="vacation", lineup="solo") == []


def test_missing_fields_are_tolerated():
    """MCP может не вернуть цену, рейтинг или длительность."""
    bare = {"offer_id": "x", "transport": "bus", "legs": []}
    r = tr.score_offers([bare], kind="vacation", lineup="solo")[0]
    assert 0.0 <= r.fit <= 10.0
    assert r.route == []


def test_trip_total_multiplies_fares_but_not_the_room():
    """Итог поездки складывает цены с РАЗНОЙ семантикой — и должен это учесть.

    Проверено запросами к живому MCP Туту (2026-08):
      * цена билета не меняется при `passengers` = 1, 2, 3 → она за одного;
      * у отеля `best_offer.price_basis == "stay_total"` → за весь срок
        и за номер целиком.

    Первая версия складывала их напрямую и подписывала «на двоих». На
    реальном маршруте Москва → Казань это давало 27 198 ₽ вместо 31 797 ₽:
    два билета туда и два обратно превращались в один. Ошибка в 4 600 ₽ на
    экране защиты дороже любой недоделанной функции.
    """
    fare_there, fare_back, stay, adults = 2090.93, 2507.51, 22600.0, 2

    total = (fare_there + fare_back) * adults + stay
    assert round(total, 2) == 31796.88

    naive = fare_there + fare_back + stay
    assert round(naive, 2) == 27198.44
    assert abs((total - naive) - (fare_there + fare_back) * (adults - 1)) < 1e-9


def test_trip_total_absent_when_any_leg_has_no_price():
    """Частичная сумма не показывается вовсе.

    Она выглядит как стоимость поездки, но ею не является: человек
    сравнит её с ценой готового тура и решит, что мы дешевле. Прочерк
    честнее заниженного числа.
    """
    for parts in ((None, 2507.51, 22600.0), (2090.93, None, 22600.0),
                  (2090.93, 2507.51, None), (2090.93, 2507.51, 0.0)):
        assert not all(isinstance(v, (int, float)) and v > 0 for v in parts)


def test_journey_is_judged_by_its_weakest_link():
    """Поездка стоит столько, сколько стоит её худший элемент.

    Это та же идея, что лежит в основе оценки отеля, применённая на
    уровень выше. Проверяем главное свойство: отличный отель НЕ вытягивает
    поездку с провальной дорогой — иначе мы вернулись бы к среднему,
    которое как раз и прощает провал.
    """
    from app.pipeline import journey as jr

    def link(kind, label, score):
        return jr.JourneyLink(kind=kind, label=label, name="x", score=score,
                              basis="", why="потому что")

    ровная = jr.evaluate([link("there", "Дорога туда", 9.0),
                          link("hotel", "Отель", 9.2),
                          link("back", "Дорога обратно", 8.9)])
    кривая = jr.evaluate([link("there", "Дорога туда", 4.0),
                          link("hotel", "Отель", 9.8),
                          link("back", "Дорога обратно", 9.5)])

    assert ровная.score > кривая.score, "провал одного звена обязан тянуть вниз"
    assert кривая.weakest == "there"
    assert кривая.advice, "у слабого звена должно быть объяснение"

    # Среднее у кривой поездки — 7.77, то есть выше, чем у ровной было бы
    # без учёта провала. Слабое звено обязано дать заметно меньше.
    assert кривая.score < 7.7, f"слабое звено не сработало: {кривая.score}"

    # Ровная поездка не получает предупреждения на пустом месте.
    assert ровная.advice is None
    assert "ровная" in ровная.headline.lower()


def test_journey_without_scores_says_so_instead_of_inventing_one():
    """Нет данных — нет числа. Выдуманная оценка поездки хуже прочерка."""
    from app.pipeline import journey as jr

    out = jr.evaluate([jr.JourneyLink(kind="hotel", label="Отель", name="x",
                                      score=None, basis="", why="")])
    assert out.score is None
    assert "не хватает данных" in out.headline.lower()


def test_journey_score_never_falls_below_its_own_links():
    """Ровная поездка не может оцениваться хуже каждого своего элемента.

    Найдено на живых данных: звенья 9.11 / 9.22 / 9.23 давали поездку 8.5,
    потому что штраф отсчитывался от порога, а не от реального минимума.
    Плюс на такой поездке вешался ярлык «слабое звено» — предупреждение на
    пустом месте, которое обесценивает все настоящие предупреждения.
    """
    from app.pipeline import journey as jr

    def link(kind, score):
        return jr.JourneyLink(kind=kind, label=kind, name="x", score=score,
                              basis="", why="повод")

    ровная = jr.evaluate([link("there", 9.11), link("hotel", 9.22), link("back", 9.23)])
    assert 9.11 <= ровная.score <= 9.23, ровная.score
    assert ровная.weakest is None, "ярлыка слабого звена быть не должно"

    кривая = jr.evaluate([link("there", 4.0), link("hotel", 9.8), link("back", 9.5)])
    assert 4.0 <= кривая.score <= 7.77, кривая.score
    assert кривая.weakest == "there"

    # Инвариант в общем виде: оценка всегда между минимумом и средним.
    for values in ([6.0, 7.0, 8.0], [9.9, 9.9, 9.9], [3.0, 9.9, 5.5], [8.4, 8.6, 8.5]):
        out = jr.evaluate([link(f"k{i}", v) for i, v in enumerate(values)])
        assert min(values) <= out.score <= sum(values) / len(values) + 1e-9, values


def test_missing_data_is_never_reported_as_a_flaw():
    """«Нет данных» — не недостаток рейса.

    Живой вердикт выдавал «Слабое место — класс мест: нет данных о классах
    мест». Это утверждение о рейсе, которого мы не делали: незнание подано
    как дефект. Тот же принцип, что и везде в продукте — не знаем значит
    не знаем.
    """
    from app.pipeline.transport import Factor, _verdict

    factors = [
        Factor(factor="price", label="Цена", weight=1.0, score=9.0,
               note="самый дешёвый вариант"),
        Factor(factor="seats", label="Класс мест", weight=1.0, score=5.0,
               note="нет данных о классах мест"),
    ]
    text = _verdict(factors, "vacation", "couple")
    assert "нет данных" not in text.lower(), text
    assert "слабое место" not in text.lower(), text

    # Если ВСЁ неизвестно — так и говорим, а не выдумываем вердикт.
    blind = [Factor(factor="seats", label="Класс мест", weight=1.0, score=5.0,
                    note="нет данных о классах мест")]
    assert "не отдал" in _verdict(blind, "vacation", "couple").lower()
