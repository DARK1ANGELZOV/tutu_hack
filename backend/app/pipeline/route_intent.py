# -*- coding: utf-8 -*-
"""Штурман: из свободной фразы — маршрут и нужный продукт Туту.

Зачем это отдельно от intent.py
--------------------------------
`intent.py` разбирает КОНТЕКСТ одной поездки для отелей: с кем едете,
что важно, один город назначения. Он не решает более общий вопрос — а
это вообще про отель, или человек хочет долететь, доехать поездом или
собрать поездку целиком. Штурман должен ответить на этот вопрос ПЕРВЫМ,
а контекст поездки взять уже готовым из `intent.py` — не дублировать.

Дороги: правила + модель
-------------------------
Продукт определяется тем же приёмом, что и приоритеты в `local_intent.py`:
правила ловят прямые слова («самолёт», «поезд») мгновенно и без сети,
модель — то, что описано косвенно («хочу побыстрее долететь»). При
разногласии выигрывают правила: на прямой формулировке они надёжнее.

Маршрут (кто откуда куда) правилами: тот же довод, что и в intent.py —
человек называет города сам и прямо, это не задача для семантики.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any
from enum import Enum

from .. import cities as _cities
from .intent import parse as _parse_intent


@dataclass(slots=True)
class RouteGuess:
    origin: str | None
    destination: str | None
    evidence: list[str]


class Product(str, Enum):
    HOTELS = "hotels"
    AVIA = "avia"
    RAIL = "rail"
    BUS = "bus"
    TRIP = "trip"


@dataclass(slots=True)
class ProductGuess:
    value: str
    confidence: float
    evidence: dict[str, str | None]


def _norm(text: str) -> str:
    return text.lower().replace("ё", "е")


def _find_city_mentions(low: str, known_cities: list[str]) -> list[tuple[int, str]]:
    """Все упоминания городов в тексте с позицией, в порядке появления.

    Тот же подход, что в intent.py: сначала бытовые алиасы («питер»,
    «мск»), потом усечённая основа канонического имени. Здесь — не первое
    найденное, а ВСЕ, потому что маршруту нужны два города, а не один.
    """
    found: list[tuple[int, str]] = []
    taken_cities: set[str] = set()

    for alias, city in _cities.ALIASES.items():
        pos = low.find(_norm(alias))
        if pos != -1 and city not in taken_cities:
            found.append((pos, city))
            taken_cities.add(city)

    for city in sorted(known_cities, key=len, reverse=True):
        if city in taken_cities:
            continue
        stem = _norm(city)[: max(4, len(city) - 2)]
        pos = low.find(stem)
        if pos != -1:
            found.append((pos, city))
            taken_cities.add(city)

    found.sort(key=lambda x: x[0])
    return found


# Слова-разделители, подтверждающие, что перед нами именно МАРШРУТ
# («из А в Б»), а не два случайных упоминания городов в разных мыслях
# («был в Казани, теперь думаю про Сочи» — это НЕ маршрут).
_ROUTE_CONNECTOR = re.compile(
    r"\bиз\b|\bот\b|\bдо\b|\bв\b|\bна\b|[-–—]|→|->", re.I)


def parse_route(text: str, known_cities: list[str] | None = None) -> RouteGuess:
    """Откуда и куда. Ничего не подставляем — «Москва по умолчанию» решает
    интерфейс, а не разбор: угаданный факт должен быть виден как угаданный.
    """
    if not text or not text.strip():
        return RouteGuess(origin=None, destination=None, evidence=[])
    low = _norm(text)
    mentions = _find_city_mentions(low, known_cities or list(_cities.CITIES))

    if len(mentions) >= 2:
        first_pos, first_city = mentions[0]
        second_pos, second_city = mentions[1]
        between = low[first_pos:second_pos]
        if _ROUTE_CONNECTOR.search(between):
            return RouteGuess(
                origin=first_city, destination=second_city,
                evidence=[f"маршрут: {first_city} → {second_city}"],
            )
        # Два города есть, но без связки между ними — не рискуем считать
        # это маршрутом, честнее вернуть только направление.
        return RouteGuess(origin=None, destination=first_city,
                          evidence=[f"город: {first_city}"])

    if len(mentions) == 1:
        return RouteGuess(origin=None, destination=mentions[0][1],
                          evidence=[f"город: {mentions[0][1]}"])

    return RouteGuess(origin=None, destination=None, evidence=[])


# --- продукт: какой раздел Туту нужен ---------------------------------------
#
# Порядок ВАЖЕН: «поездка целиком» проверяется первой, иначе «и дорогу и
# отель» перехватило бы правило «отель» раньше, чем правило «целиком»
# успеет сработать на той же фразе.
_PRODUCT_RULES: tuple[tuple[Product, str], ...] = (
    (Product.TRIP, r"(поездк\w*\s*целиком|тур\s*под\s*ключ|"
                   r"и\s*дорог\w*[,\s]*и\s*отел|и\s*отел\w*[,\s]*и\s*(дорог|билет)|"
                   r"собрать\s*(всю\s*поездку|всё|все)|"
                   r"организовать\s*(всё|все)\b)"),
    (Product.AVIA, r"(самол[её]т|авиабилет|перел[её]т\w*|\bрейс\b|аэропорт|"
                   r"вылет\w*|прилет\w*|долете\w*)"),
    (Product.RAIL, r"(поезд\w*|ж\W?д\b|плацкарт\w*|купе\b|электричк\w*)"),
    (Product.BUS, r"(автобус\w*|маршрутк\w*)"),
    (Product.HOTELS, r"(отел[ья]\w*|гостиниц\w*|номер\w*\s*(снять|забронир\w*)|"
                     r"где\s*(остановиться|жить|переночевать)|апартамент\w*)"),
)


def classify_product(text: str, model: object | None = None) -> ProductGuess:
    """Какой продукт нужен: отель, авиа, жд, автобус или поездка целиком.

    `model` — LocalIntent или None. Принимается объектом, а не типом,
    чтобы не тащить сюда импорт-цикл: local_intent.py не должен знать про
    route_intent.py, а этот модуль — свободно использовать его метод
    `product_scores`, если он есть.
    """
    if not text or not text.strip():
        return ProductGuess(value=Product.HOTELS.value, confidence=0.0,
                            evidence={"rules": None, "model": None})
    low = _norm(text)

    rule_hit: str | None = None
    for product, pattern in _PRODUCT_RULES:
        if re.search(pattern, low, re.I):
            rule_hit = product.value
            break

    model_hit: str | None = None
    model_scores: dict[str, float] = {}
    scorer = getattr(model, "product_scores", None)
    if callable(scorer):
        model_scores = scorer(text) or {}
        if model_scores:
            model_hit = max(model_scores, key=lambda k: model_scores[k])

    if rule_hit:
        # Прямая формулировка — правила надёжнее модели, тот же вывод,
        # что и для приоритетов поездки (docs/20).
        confidence = 0.92 if model_hit == rule_hit else 0.75
        chosen = rule_hit
    elif model_hit and model_scores[model_hit] >= 0.38:
        chosen = model_hit
        confidence = round(model_scores[model_hit], 3)
    else:
        # Ни правила, ни модель не увидели сигнала — честный дефолт, а не
        # отказ. Отель — самый разработанный раздел, и это заявлено вслух
        # низкой уверенностью, а не молчанием.
        chosen = Product.HOTELS.value
        confidence = 0.25

    return ProductGuess(value=chosen, confidence=confidence,
                        evidence={"rules": rule_hit, "model": model_hit})


def resolve(text: str, intent_model: Any, known_cities: list[str] | None = None) -> dict[str, Any]:
    """Полный разбор свободной фразы: продукт + маршрут + контекст поездки.

    Общая точка входа для `/api/navigator` (веб) и MCP-инструмента
    `understand_request` (агенты). Раньше эта последовательность —
    включая фикс утечки приоритета «транспорт» в билетных продуктах,
    см. docs/22 — была продублирована в main.py и mcp_server.py по
    отдельности и рисковала разойтись: два места, отвечающие на один
    вопрос, рано или поздно отвечают по-разному. Теперь только здесь,
    и человек с агентом гарантированно видят один и тот же разбор.

    `intent_model` — LocalIntent или похожий объект с методами
    `priorities`, `explain`, `enabled`; принимается по духу, а не по
    типу, чтобы модуль не зависел от app.main (избегаем цикла импортов).
    """
    cities = known_cities or list(_cities.CITIES)
    parsed = _parse_intent(text, cities)
    route = parse_route(text, cities)
    product = classify_product(text, intent_model)

    enabled = bool(getattr(intent_model, "enabled", False))
    semantic = intent_model.priorities(text) if enabled else []
    added = [p for p in semantic if p not in parsed.priorities]
    priorities = parsed.priorities + added

    # «Транспорт рядом» — приоритет ПРО ОТЕЛЬ (близко к метро), а не про
    # сам билет. Модель считает «поезд»/«автобус» близкими к своему же
    # якорю транспорта (тот же класс утечки, что и в docs/20), и для
    # запроса про билет этот приоритет — почти наверняка ложное
    # срабатывание слова, а не желание пользователя.
    if product.value in ("avia", "rail", "bus") and "transport" in priorities:
        priorities = [p for p in priorities if p != "transport"]
        added = [p for p in added if p != "transport"]

    return {
        "product": product.value,
        "product_confidence": round(product.confidence, 3),
        "product_evidence": product.evidence,
        "origin": route.origin,
        # Ничего не подставляем сами — угаданное происхождение решает
        # вызывающая сторона, здесь только честный факт: нашли ли город
        # отправления в тексте.
        "origin_guessed": route.origin is None,
        "destination": route.destination or parsed.city,
        "context": {
            "kind": parsed.kind, "lineup": parsed.lineup,
            "priorities": priorities, "budget": parsed.budget, "nights": parsed.nights,
        },
        "evidence": parsed.evidence,
        "understood_by": {"rules": parsed.priorities, "model": semantic,
                          "added_by_model": added},
        "similarity": intent_model.explain(text) if hasattr(intent_model, "explain") else [],
        "model_enabled": enabled,
    }
