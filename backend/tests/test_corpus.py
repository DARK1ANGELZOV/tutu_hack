# -*- coding: utf-8 -*-
"""Тесты анализа корпуса: накрутка, сезонность, дрейф, калибровка."""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline import corpus


def _review(rating=9.0, text="Хороший отель, чисто и тихо", days_ago=100):
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    return {"rating": rating, "created_at": when.isoformat(),
            "texts": [{"sentiment": "pros", "text": text}]}


def test_fraud_needs_all_three_signals():
    """Пустая пятёрка сама по себе — не накрутка. Нужен ещё и всплеск."""
    normal = [_review(days_ago=i * 7) for i in range(30)]
    signal = corpus.detect_fraud(normal)
    assert not signal.is_suspicious


def test_fraud_detects_burst_of_empty_fives():
    """20 пустых пятёрок в один день на фоне редких отзывов — аномалия."""
    reviews = [_review(rating=8.0, text="Подробный отзыв про завтрак и уборку",
                       days_ago=30 + i * 9) for i in range(25)]
    reviews += [_review(rating=10.0, text="Супер", days_ago=5) for _ in range(20)]
    signal = corpus.detect_fraud(reviews)
    assert signal.is_suspicious, signal.to_dict()
    assert signal.burst_dates


def test_small_corpus_is_not_judged():
    """На десяти отзывах вывод о накрутке делать нельзя."""
    signal = corpus.detect_fraud([_review() for _ in range(10)])
    assert not signal.is_suspicious
    assert "мало отзывов" in signal.reasons[0]


def test_review_weight_penalises_empty_praise():
    detailed = _review(text="Номер чистый, кровать удобная, завтрак разнообразный, "
                            "персонал вежливый, рядом метро")
    empty = _review(text="Супер")
    assert corpus.review_weight(detailed) > corpus.review_weight(empty) * 2


def test_drift_detects_step_change():
    """Ремонт: было плохо, стало хорошо — детектор обязан это увидеть."""
    old = [_review(rating=6.0, days_ago=500 - i * 5) for i in range(20)]
    new = [_review(rating=9.5, days_ago=100 - i * 4) for i in range(20)]
    drift = corpus.detect_drift(old + new)
    assert drift.changed and drift.direction == "improved"
    assert drift.after > drift.before + 2


def test_drift_stays_silent_on_stable_hotel():
    stable = [_review(rating=8.0 + (i % 3) * 0.2, days_ago=400 - i * 8)
              for i in range(40)]
    assert not corpus.detect_drift(stable).changed


def test_season_profile_requires_enough_data():
    few = [_review(days_ago=200) for _ in range(3)]
    assert corpus.season_profile(few, "summer") is None


def test_probability_is_monotonic_and_calibrated():
    """Выше оценка — ниже вероятность жалобы, и значения правдоподобны."""
    p95 = corpus.score_to_probability(9.5, "quiet")
    p50 = corpus.score_to_probability(5.0, "quiet")
    assert p95 < p50
    # Коэффициенты подогнаны на 170 живых наблюдениях (docs/16):
    # при 9.5 балла наблюдалось ~19% жалоб.
    assert 0.15 < p95 < 0.25
    assert 0.60 < p50 < 0.75


def test_season_of_maps_months():
    assert corpus.season_of(1) == "winter"
    assert corpus.season_of(7) == "summer"
    assert corpus.season_of(10) == "autumn"
