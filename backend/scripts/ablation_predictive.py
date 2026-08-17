# -*- coding: utf-8 -*-
"""Не вредит ли наша собственная сложность? Сравнение с простыми бейзлайнами.

Гипотеза, которую проверяем против себя
---------------------------------------
Holdout-проверка (`docs/12`) показала, что персональный рейтинг НЕ точнее
публичного. Возможных объяснений два:

  A. Сегментация в принципе не несёт сигнала о будущей оценке.
  B. Сигнал есть, но наша модель его портит: слои калибровались на
     «красивый разброс между сегментами», а не на точность предсказания.

Различить их можно только измерением. Берём тот же holdout и сравниваем
четыре предсказателя:

  1. Публичный рейтинг Туту — то, что человек видит сегодня.
  2. Среднее по всем отзывам корпуса — проверка, что публичный рейтинг
     вообще осмыслен.
  3. ПРОСТОЕ среднее по сегменту с байесовским сжатием — минимальная
     реализация нашей же идеи, без единого слоя поверх.
  4. Наш полный personal_rating — со всеми слоями.

Если (3) точнее (4), верна гипотеза B: сложность вредит, и её надо
снимать, а не защищать.

Запуск:  python scripts/ablation_predictive.py
"""
from __future__ import annotations

import asyncio
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.mcp_client import TutuMCP                       # noqa: E402
from app.pipeline import segment as seg                  # noqa: E402
from app.pipeline.scoring import score_hotel             # noqa: E402

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17"),
          ("Нижний Новгород", "2026-09-25", "2026-09-27")]

SEED = 42
MIN_REVIEWS = 60
MIN_SEGMENT_EVIDENCE = 3
SHRINK_K = 5.0        # сила сжатия простого среднего к публичному рейтингу


def split(reviews: list[dict]) -> tuple[list[dict], list[dict]]:
    shuffled = list(reviews)
    random.Random(SEED).shuffle(shuffled)
    half = len(shuffled) // 2
    return shuffled[:half], shuffled[half:]


def simple_segment_mean(train: list[dict], kind: str, lineup: str,
                        public: float) -> float | None:
    """Минимальная версия идеи: средняя оценка гостей этого сегмента.

    Без аспектов, без слабого звена, без контрастов — только среднее и
    байесовское сжатие к публичному рейтингу при малой выборке.
    """
    values = [
        float(r["rating"]) for r in train
        if isinstance(r.get("rating"), (int, float))
        and (s := seg.classify(r)).lineup == lineup and s.kind == kind
    ]
    if len(values) < MIN_SEGMENT_EVIDENCE:
        return None
    n = len(values)
    return (sum(values) + public * SHRINK_K) / (n + SHRINK_K)


def paired_test(a: list[float], b: list[float]) -> tuple[float, float]:
    """Парный тест: значимо ли a точнее b. Возвращает (разница, p)."""
    diffs = [y - x for x, y in zip(a, b)]      # >0 → a точнее
    if len(diffs) < 2:
        return 0.0, 1.0
    mean = statistics.mean(diffs)
    sd = statistics.stdev(diffs)
    if sd == 0:
        return mean, 0.0
    z = mean / (sd / math.sqrt(len(diffs)))
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))
    return mean, p


async def main() -> None:
    errors: dict[str, list[float]] = {
        "public": [], "corpus_mean": [], "simple_segment": [], "full_model": [],
    }
    hotels_used = 0

    async with TutuMCP() as mcp:
        for city, check_in, check_out in CITIES:
            try:
                found = await mcp.search_hotels(city, check_in, check_out,
                                                adults=2, page_size=8)
            except Exception as exc:                      # noqa: BLE001
                print(f"{city}: пропущен ({exc})")
                continue

            for hotel in found.get("hotels", []):
                if (hotel.get("review_count") or 0) < MIN_REVIEWS:
                    continue
                try:
                    reviews, header = await mcp.hotel_reviews(
                        str(hotel.get("hotel_geo_id")), check_in, check_out)
                except Exception:                          # noqa: BLE001
                    continue
                if len(reviews) < MIN_REVIEWS:
                    continue

                public = header.get("rating") or hotel.get("rating")
                if not isinstance(public, (int, float)):
                    continue
                public = float(public)

                train, test = split(reviews)
                train_ratings = [float(r["rating"]) for r in train
                                 if isinstance(r.get("rating"), (int, float))]
                if not train_ratings:
                    continue
                corpus_mean = statistics.mean(train_ratings)

                full: dict[tuple[str, str], float] = {}
                simple: dict[tuple[str, str], float] = {}
                for kind in (seg.VACATION, seg.BUSINESS):
                    for lineup in seg.LINEUPS:
                        evidence = sum(
                            1 for r in train
                            if (s := seg.classify(r)).lineup == lineup and s.kind == kind
                        )
                        if evidence < MIN_SEGMENT_EVIDENCE:
                            continue
                        scored = score_hotel(hotel, train, header,
                                             kind=kind, lineup=lineup)
                        if scored.personal_rating:
                            full[(kind, lineup)] = scored.personal_rating
                        value = simple_segment_mean(train, kind, lineup, public)
                        if value is not None:
                            simple[(kind, lineup)] = value

                if not full:
                    continue
                hotels_used += 1

                for review in test:
                    rating = review.get("rating")
                    if not isinstance(rating, (int, float)):
                        continue
                    s = seg.classify(review)
                    if s.lineup_source != "metadata" or s.kind_source != "metadata":
                        continue
                    key = (s.kind, s.lineup)
                    if key not in full or key not in simple:
                        continue
                    actual = float(rating)
                    errors["public"].append(abs(public - actual))
                    errors["corpus_mean"].append(abs(corpus_mean - actual))
                    errors["simple_segment"].append(abs(simple[key] - actual))
                    errors["full_model"].append(abs(full[key] - actual))

            print(f"  {city:20} проверок: {len(errors['public'])}")

    n = len(errors["public"])
    if n < 30:
        print("\nВыборка слишком мала для выводов.")
        return

    print("\n" + "=" * 66)
    print(f"КТО ЛУЧШЕ ПРЕДСКАЗЫВАЕТ ОЦЕНКУ ГОСТЯ  (n = {n}, отелей {hotels_used})")
    print("=" * 66)
    names = {
        "public": "Публичный рейтинг Туту",
        "corpus_mean": "Среднее по корпусу",
        "simple_segment": "ПРОСТОЕ среднее по сегменту",
        "full_model": "Наша полная модель",
    }
    ranked = sorted(errors.items(), key=lambda kv: statistics.mean(kv[1]))
    for key, values in ranked:
        print(f"  {names[key]:32} MAE {statistics.mean(values):.4f}")

    print("\n--- значимость против публичного рейтинга ---")
    for key in ("corpus_mean", "simple_segment", "full_model"):
        diff, p = paired_test(errors[key], errors["public"])
        verdict = "значимо" if p < 0.05 else "НЕзначимо"
        print(f"  {names[key]:32} Δ={diff:+.4f}  p={p:.3f}  {verdict}")

    print("\n--- простое среднее против нашей модели ---")
    diff, p = paired_test(errors["simple_segment"], errors["full_model"])
    if p < 0.05 and diff > 0:
        print(f"  ПРОСТОЕ СРЕДНЕЕ ТОЧНЕЕ нашей модели на {diff:.4f} (p={p:.3f}).")
        print("  Вывод: сложность вредит. Слои надо снимать, а не защищать.")
    elif p < 0.05:
        print(f"  Наша модель точнее простого среднего на {-diff:.4f} (p={p:.3f}).")
        print("  Вывод: слои оправданы.")
    else:
        print(f"  Разница незначима (Δ={diff:+.4f}, p={p:.3f}).")
        print("  Вывод: сложность НЕ окупается точностью. Если она нужна,")
        print("  то ради объяснимости, и говорить надо именно так.")


if __name__ == "__main__":
    asyncio.run(main())
