# -*- coding: utf-8 -*-
"""Регрессионные тесты качества сегментатора на эталонной разметке Туту.

Золотой набор построен без ручной разметки: это реальные отзывы, у которых
Туту сам проставил `trip.kind` / `trip.lineup`. Метка прячется, классификатор
работает по голому тексту, вердикт сравнивается с истиной.

Работает офлайн — фикстура лежит в репозитории.
Пересобрать: python scripts/eval_segmenter.py --save
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline import segment as seg

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "golden_segments.json")


@pytest.fixture(scope="module")
def golden():
    if not os.path.exists(FIXTURE):
        pytest.skip("золотой набор не собран (scripts/eval_segmenter.py --save)")
    with open(FIXTURE, encoding="utf-8") as fh:
        return json.load(fh)


def _score(golden, field, truth_key):
    answered = correct = 0
    for item in golden:
        truth = item[truth_key]
        if truth is None:
            continue
        clean = {"texts": item["texts"]}          # метки спрятаны
        predicted = getattr(seg.classify(clean), field)
        if predicted is None:
            continue
        answered += 1
        correct += predicted == truth
    total = sum(1 for i in golden if i[truth_key] is not None)
    return total, answered, correct


def test_golden_set_is_usable(golden):
    assert len(golden) >= 500
    assert sum(1 for g in golden if g["true_lineup"]) >= 300


def test_kind_accuracy_holds(golden):
    """Цель поездки правила определяют хорошо: ~11.7% покрытия, ~89.6% точности.

    163 наблюдения — достаточно, чтобы порог был проверкой, а не шумом.
    """
    total, answered, correct = _score(golden, "kind", "true_kind")
    accuracy = correct / answered
    assert answered / total >= 0.08, f"покрытие kind просело: {answered}/{total}"
    assert accuracy >= 0.82, f"точность kind просела до {accuracy:.1%}"


def test_lineup_rules_stay_conservative(golden):
    """По составу поездки правила почти бесполезны — и это ИЗМЕРЕНО.

    На 1123 размеченных отзывах правила отвечают лишь в 2.3% случаев.
    Ослабление паттернов поднимало покрытие до 3.3%, но роняло точность
    с 73% до 57% — а неверный lineup хуже отсутствующего: он относит гостя
    в чужую группу сравнения и разрушает тот самый контраст, ради которого
    продукт существует.

    Порога точности здесь нет намеренно: при ~12 ответах на выборке любая
    «точность» — шум, и тест, зависящий от неё, будет мигать. Фиксируем то,
    что действительно под контролем: правила не должны стать жадными.

    Именно этот замер, а не общие рассуждения, — обоснование LLM-слоя:
    поднять покрытие lineup больше нечем.
    """
    total, answered, _ = _score(golden, "lineup", "true_lineup")
    assert answered / total <= 0.06, (
        f"паттерны стали жадными ({answered}/{total}) — перепроверьте точность "
        f"через scripts/eval_segmenter.py")


def test_no_advice_is_mistaken_for_a_fact():
    """Рекомендация — не факт об авторе. Главный источник ложных срабатываний."""
    for advice in ("Отличный отель, рекомендую отдыхать с детьми",
                   "Хороший вариант для поездки с компанией",
                   "Удобный номер на двоих"):
        got = seg.classify({"texts": [{"sentiment": "pros", "text": advice}]})
        assert got.lineup is None, f"{advice!r} → {got.lineup}"


def test_first_person_statements_are_caught():
    """А личное утверждение — ловится."""
    cases = [
        ("Приехали с ребёнком, было тесно", seg.FAMILY_KIDS),
        ("Мы с женой отдыхали неделю", seg.COUPLE),
        ("Ездили с друзьями на выходные", seg.GROUP),
        ("Негде было поставить коляску", seg.FAMILY_KIDS),
    ]
    for text, expected in cases:
        got = seg.classify({"texts": [{"sentiment": "pros", "text": text}]})
        assert got.lineup == expected, f"{text!r} → {got.lineup}, ждали {expected}"
