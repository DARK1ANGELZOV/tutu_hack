# -*- coding: utf-8 -*-
"""Штурман: разбор маршрута и определение продукта, слой правил."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline.route_intent import (                               # noqa: E402
    Product, classify_product, parse_route,
)


def test_route_with_explicit_connector():
    r = parse_route("хочу слетать из Москвы в Сочи на выходные")
    assert r.origin == "Москва"
    assert r.destination == "Сочи"


def test_route_with_dash():
    r = parse_route("билеты Казань - Санкт-Петербург на завтра")
    assert r.origin == "Казань"
    assert r.destination == "Санкт-Петербург"


def test_route_with_only_destination():
    r = parse_route("хочу отель в Казани на двоих")
    assert r.origin is None
    assert r.destination == "Казань"


def test_route_with_alias_cities():
    r = parse_route("из Питера в Мск, срочно")
    assert r.origin == "Санкт-Петербург"
    assert r.destination == "Москва"


def test_route_with_no_cities_returns_nothing():
    r = parse_route("хочу куда-нибудь на море")
    assert r.origin is None and r.destination is None


def test_route_with_two_unrelated_mentions_is_not_a_route():
    """Два города без связки между ними — не маршрут, а совпадение."""
    r = parse_route("были в Казани прошлым летом, теперь думаем про Сочи")
    # Оба слова — города, но текст не содержит явной связки «из X в Y»
    # между их позициями (там «прошлым летом, теперь думаем про»).
    assert r.origin is None


def test_empty_text_returns_nothing():
    r = parse_route("")
    assert r.origin is None and r.destination is None


# --- классификация продукта --------------------------------------------------

def test_avia_direct_word():
    g = classify_product("хочу самолётом до Сочи")
    assert g.value == Product.AVIA.value
    assert g.evidence["rules"] == "avia"


def test_rail_direct_word():
    g = classify_product("нужен поезд до Казани")
    assert g.value == Product.RAIL.value


def test_bus_direct_word():
    g = classify_product("автобус до Тулы есть?")
    assert g.value == Product.BUS.value


def test_hotel_direct_word():
    g = classify_product("нужен отель в Казани")
    assert g.value == Product.HOTELS.value


def test_trip_beats_hotel_when_both_mentioned():
    """«И дорогу и отель» должно распознаваться как ПОЕЗДКА, не отель."""
    g = classify_product("хочу и дорогу и отель одним запросом в Сочи")
    assert g.value == Product.TRIP.value


def test_empty_text_defaults_to_hotels_with_low_confidence():
    g = classify_product("")
    assert g.value == Product.HOTELS.value
    assert g.confidence < 0.5


def test_ambiguous_text_defaults_to_hotels_honestly():
    """Без модели (model=None) и без прямых слов — честный дефолт, не отказ."""
    g = classify_product("хочу что-нибудь приятное", model=None)
    assert g.value == Product.HOTELS.value
    assert g.confidence <= 0.3
    assert g.evidence["rules"] is None
    assert g.evidence["model"] is None


def test_rules_win_over_disagreeing_model():
    """При разногласии побеждают правила — прямая формулировка надёжнее."""
    class FakeModel:
        def product_scores(self, text):
            return {"hotels": 0.9, "avia": 0.1}

    g = classify_product("хочу самолётом", model=FakeModel())
    assert g.value == Product.AVIA.value   # правило "самолёт" выигрывает
