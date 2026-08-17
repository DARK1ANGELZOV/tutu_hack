# -*- coding: utf-8 -*-
"""Эталонные тесты на настоящих отзывах Туту.

Чем они отличаются от остальных
-------------------------------
Прочие тесты работают на выдуманных отзывах в три строки: «шумно»,
«грязный номер». Они проверяют логику и НЕ ловят того, что случалось на
самом деле — механизм молча начинал вести себя иначе на живом тексте:

* «метро» срабатывало внутри «метров», и жалоба на протекающий унитаз
  оказывалась плюсом в разделе «Транспорт рядом»;
* pymorphy3 не попал в requirements — в контейнере те же 181 отзыв дали
  9.61 вместо 9.46.

Оба раза всё выглядело исправным. Поймать такое можно только сравнением
с эталоном, снятым тогда, когда результат заведомо верен.

Что здесь фиксируется
---------------------
277 настоящих отзывов двух казанских отелей, четыре контекста поездки,
и для каждого — оценка, состав рисков, оценки по аспектам.

Эталон — это ПОВЕДЕНИЕ, а не истина. Осознанное улучшение механизма
законно меняет числа: тогда эталон пересоздают
(`python scripts/make_golden.py`) и смотрят diff глазами. Незаконно
только одно — чтобы числа изменились, а никто не заметил.

Допуск на оценку — 0.01: расчёт детерминированный, «примерно так же»
здесь не годится.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.pipeline.morph import morphology_available
from app.pipeline.scoring import explain, score_hotel

GOLDEN = Path(__file__).parent / "fixtures" / "golden_hotels.json"
TOLERANCE = 0.01


def _load() -> dict:
    if not GOLDEN.is_file():
        pytest.skip("эталон не снят — запустите scripts/make_golden.py")
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def _cases():
    data = _load()
    for entry in data["hotels"]:
        for case in entry["cases"]:
            yield pytest.param(
                entry, case,
                id=f'{entry["hotel"]["name"][:18]}-{case["kind"]}-{case["lineup"]}',
            )


def test_morphology_is_loaded():
    """Без морфологии остальные эталонные тесты бессмысленны.

    Они бы просто зафиксировали поведение сломанной сборки. Поэтому
    проверяем это первым и отдельно — чтобы причина падения читалась
    сразу, а не выводилась из десяти разошедшихся чисел.
    """
    assert morphology_available(), (
        "pymorphy3 не загружен: аспекты разбираются по сырым токенам, "
        "оценки будут отличаться от эталонных. pip install pymorphy3==2.0.6"
    )


@pytest.mark.parametrize("entry,case", list(_cases()))
def test_rating_matches_golden(entry: dict, case: dict):
    """Оценка на настоящих отзывах не изменилась."""
    rating = score_hotel(entry["hotel"], entry["reviews"], entry["header"],
                         kind=case["kind"], lineup=case["lineup"])

    assert rating.personal_rating is not None
    assert abs(rating.personal_rating - case["personal_rating"]) < TOLERANCE, (
        f'{entry["hotel"]["name"]} / {case["kind"]}-{case["lineup"]}: '
        f'стало {rating.personal_rating}, было {case["personal_rating"]}. '
        f'Если изменение осознанное — пересоздайте эталон '
        f'(python scripts/make_golden.py) и посмотрите diff.'
    )
    assert rating.twins_count == case["twins_count"], "изменился отбор двойников"
    assert rating.confidence == case["confidence"], "изменилась уверенность"


@pytest.mark.parametrize("entry,case", list(_cases()))
def test_aspect_scores_match_golden(entry: dict, case: dict):
    """Оценки по аспектам не поехали.

    Проверяются отдельно от итога намеренно: слабое звено и усадка могут
    скомпенсировать сдвиг двух аспектов в разные стороны, и итог сойдётся
    при сломанном разборе.
    """
    rating = score_hotel(entry["hotel"], entry["reviews"], entry["header"],
                         kind=case["kind"], lineup=case["lineup"])
    actual = {a.label: a.score for a in rating.aspects if a.score is not None}

    missing = sorted(set(case["aspects"]) - set(actual))
    extra = sorted(set(actual) - set(case["aspects"]))
    assert not missing, f"аспекты пропали: {missing}"
    assert not extra, f"аспекты появились: {extra}"

    drifted = {
        label: (actual[label], expected)
        for label, expected in case["aspects"].items()
        if abs(actual[label] - expected) >= TOLERANCE
    }
    assert not drifted, f"оценки аспектов изменились: {drifted}"


@pytest.mark.parametrize("entry,case", list(_cases()))
def test_risks_match_golden(entry: dict, case: dict):
    """Состав рисков не изменился.

    Порядок значим: риски показываются сверху вниз, и человек читает
    первый. Перестановка — это другой продукт для пользователя.
    """
    rating = score_hotel(entry["hotel"], entry["reviews"], entry["header"],
                         kind=case["kind"], lineup=case["lineup"])
    assert [a.label for a in rating.risks] == case["risks"]
    assert [a.label for a in rating.highlights] == case["highlights"]


@pytest.mark.parametrize("entry,case", list(_cases()))
def test_explain_still_reconciles_on_real_data(entry: dict, case: dict):
    """Разбор сходится с оценкой на настоящих отзывах.

    На выдуманных трёх отзывах сходится почти всё. Смысл проверки — в
    полном корпусе: с усадкой, слабым звеном и поправкой на двойников.
    """
    rating = score_hotel(entry["hotel"], entry["reviews"], entry["header"],
                         kind=case["kind"], lineup=case["lineup"])
    report = explain(rating)
    assert report["total"]["matches_shown_value"], (
        f'{entry["hotel"]["name"]}: объяснение даёт '
        f'{report["total"]["result"]}, показано {rating.personal_rating}'
    )


def test_golden_corpus_is_substantial():
    """Эталон должен быть достаточно большим, чтобы что-то значить."""
    data = _load()
    total = sum(len(e["reviews"]) for e in data["hotels"])
    assert total >= 150, f"в эталоне всего {total} отзывов — слишком мало"
    assert len(data["hotels"]) >= 2, "нужно минимум два отеля"


def test_personalisation_actually_moves_the_score():
    """Разные контексты дают разные оценки — на настоящих данных.

    Это центральное утверждение продукта, и проверять его надо на живом
    корпусе. Ранняя версия давала 7.84 / 7.77 / 7.88 на трёх контекстах:
    взвешенное среднее по одиннадцати аспектам гасило различия, и
    «персональный рейтинг» был персональным только на словах.
    """
    data = _load()
    for entry in data["hotels"]:
        scores = [c["personal_rating"] for c in entry["cases"]]
        spread = max(scores) - min(scores)
        assert spread >= 0.30, (
            f'{entry["hotel"]["name"]}: разброс между контекстами {spread:.2f} — '
            f'персонализация не выражается в числе ({scores})'
        )
