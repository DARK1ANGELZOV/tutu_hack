# -*- coding: utf-8 -*-
"""Доказательство пользы: предсказывает ли персональный рейтинг лучше публичного?

Проблема, которую этот скрипт закрывает
---------------------------------------
До сих пор мы могли доказать только, что выдача ДРУГАЯ (Kendall tau 0.72,
разброс 0.93). На вопрос «а почему ваш порядок правильнее» ответа не было:
данных о бронированиях в MCP нет.

Но данные для проверки всё это время лежали в самих отзывах. У каждого
отзыва есть две вещи: оценка, которую поставил автор, и его сегмент
поездки. Значит можно поставить честный эксперимент.

Метод (holdout)
---------------
Для каждого отеля:
  1. Делим корпус отзывов пополам, случайно и с фиксированным seed.
  2. По ПЕРВОЙ половине считаем персональный рейтинг для каждого сегмента —
     ровно так, как это делает продукт.
  3. Берём ВТОРУЮ половину, которую модель не видела. Каждый отзыв в ней —
     это реальный гость с известным сегментом и известной оценкой.
  4. Спрашиваем: что точнее предсказывает его оценку —
       * публичный рейтинг отеля (что показывает Туту всем), или
       * персональный рейтинг для ЕГО сегмента (что показываем мы)?
  5. Считаем MAE — среднюю абсолютную ошибку предсказания.

Если наш MAE меньше, польза доказана измерением, а не рассуждением.

Честность метода
----------------
* Отзывы из проверочной половины НЕ участвуют в расчёте — иначе мы бы
  проверяли модель на её же данных.
* Берём только отзывы с ДОСТОВЕРНЫМ сегментом (метка Туту): предсказывать
  оценку гостя, чей сегмент мы сами и угадали, было бы подгонкой.
* Сравниваем с честным базовым уровнем — публичным рейтингом. Это то, что
  пользователь видит сегодня, и то, что нужно превзойти.

Запуск:  python scripts/validate_predictive.py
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
MIN_REVIEWS = 60          # меньше — делить пополам бессмысленно
MIN_SEGMENT_EVIDENCE = 3  # столько отзывов сегмента нужно в обучающей половине


def split(reviews: list[dict]) -> tuple[list[dict], list[dict]]:
    shuffled = list(reviews)
    random.Random(SEED).shuffle(shuffled)
    half = len(shuffled) // 2
    return shuffled[:half], shuffled[half:]


async def main() -> None:
    ours: list[float] = []
    public: list[float] = []
    per_segment: dict[str, list[tuple[float, float]]] = {}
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

                train, test = split(reviews)
                public_rating = header.get("rating") or hotel.get("rating")
                if not isinstance(public_rating, (int, float)):
                    continue

                # Считаем персональный рейтинг по каждому сегменту —
                # только на обучающей половине.
                predictions: dict[tuple[str, str], float] = {}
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
                            predictions[(kind, lineup)] = scored.personal_rating

                if not predictions:
                    continue
                hotels_used += 1

                # Проверяем на отложенной половине.
                for review in test:
                    rating = review.get("rating")
                    if not isinstance(rating, (int, float)):
                        continue
                    s = seg.classify(review)
                    # Только достоверные метки Туту: угаданный нами сегмент
                    # превратил бы проверку в самоподтверждение.
                    if s.lineup_source != "metadata" or s.kind_source != "metadata":
                        continue
                    predicted = predictions.get((s.kind, s.lineup))
                    if predicted is None:
                        continue

                    ours.append(abs(predicted - float(rating)))
                    public.append(abs(float(public_rating) - float(rating)))
                    key = f"{s.lineup}/{s.kind}"
                    per_segment.setdefault(key, []).append(
                        (abs(predicted - float(rating)),
                         abs(float(public_rating) - float(rating))))

            print(f"  {city:20} накоплено проверок: {len(ours)}")

    if not ours:
        print("\nНе удалось собрать проверочную выборку.")
        return

    mae_ours = statistics.mean(ours)
    mae_public = statistics.mean(public)
    better = sum(1 for a, b in zip(ours, public) if a < b)
    gain = (mae_public - mae_ours) / mae_public * 100

    print("\n" + "=" * 64)
    print("ПРЕДСКАЗАНИЕ ОЦЕНКИ РЕАЛЬНОГО ГОСТЯ (отложенная половина отзывов)")
    print("=" * 64)
    print(f"Отелей в эксперименте:        {hotels_used}")
    print(f"Проверочных отзывов:          {len(ours)}")
    print()
    print(f"MAE публичного рейтинга Туту: {mae_public:.3f}")
    print(f"MAE персонального рейтинга:   {mae_ours:.3f}")
    print(f"Улучшение:                    {gain:+.1f}%")
    print(f"Точнее в                      {better / len(ours):.1%} случаев")
    print()
    print("Читается так: насколько ошибается оценка, когда мы пытаемся")
    print("предсказать, какой балл поставит РЕАЛЬНЫЙ гость этого сегмента.")
    print("Публичный рейтинг — то, что пользователь видит сегодня.")
    print()

    print("--- по сегментам ---")
    for key, rows in sorted(per_segment.items(), key=lambda kv: -len(kv[1])):
        if len(rows) < 20:
            continue
        o = statistics.mean(r[0] for r in rows)
        p = statistics.mean(r[1] for r in rows)
        mark = "лучше" if o < p else "хуже"
        print(f"  {key:22} n={len(rows):4}  наш {o:.3f}  публичный {p:.3f}  → {mark}")

    if mae_ours >= mae_public:
        print("\nВЫВОД: персональный рейтинг НЕ точнее публичного.")
        print("Это отрицательный результат, и его надо принять, а не спрятать:")
        print("он означает, что мы показываем другое, но не доказали, что лучше.")
    else:
        print(f"\nВЫВОД: персональный рейтинг предсказывает оценку реального")
        print(f"гостя точнее публичного на {gain:.1f}%. Это доказательство пользы")
        print("измерением, а не рассуждением.")


if __name__ == "__main__":
    asyncio.run(main())
