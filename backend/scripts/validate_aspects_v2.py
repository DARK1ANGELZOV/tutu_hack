# -*- coding: utf-8 -*-
"""Главный эксперимент, переделанный по правилам: несут ли аспекты информацию?

Что исправлено по сравнению с первой версией
--------------------------------------------
Первая версия (`validate_aspects.py`) дала правильное направление, но
содержала три методологические дыры. Все три закрыты здесь.

1. ВРЕМЕННОЙ holdout вместо случайного.
   Раньше корпус делился случайно — то есть отзыв 2026 года мог
   «предсказывать» отзыв 2023-го. Это утечка из будущего. Теперь делим по
   дате: учимся на прошлом, проверяем на будущем. Это и есть настоящая
   задача продукта — предсказать, на что пожалуются ЗАВТРА.

2. КЛАСТЕРНЫЙ бутстрэп вместо нормального приближения.
   Тринадцать аспектов одного отеля зависимы: отель либо в целом хорош,
   либо в целом плох. Обычная формула считает их независимыми и занижает
   стандартную ошибку, завышая значимость. Перевыбираем ОТЕЛИ целиком.

3. ПОПРАВКА на множественные сравнения (Бенджамини-Хохберг).
   Мы проверяем 10+ аспектов разом. При пороге 0.05 одно ложное открытие
   из двадцати ожидается по случайности, поэтому «p < 0.05» само по себе
   не доказывает ничего.

Плюс добавлены перестановочный тест (без предположений о распределении)
и расчёт мощности — чтобы отличать «эффекта нет» от «данных мало».

Запуск:  python scripts/validate_aspects_v2.py
"""
from __future__ import annotations

import asyncio
import collections
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import stats                                    # noqa: E402
from app.mcp_client import TutuMCP                       # noqa: E402
from app.pipeline import taxonomy as tx                  # noqa: E402
from app.pipeline.scoring import score_hotel             # noqa: E402

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17"),
          ("Нижний Новгород", "2026-09-25", "2026-09-27"),
          ("Москва", "2026-09-18", "2026-09-20"),
          ("Краснодар", "2026-09-22", "2026-09-24"),
          ("Калининград", "2026-09-26", "2026-09-28")]

MIN_REVIEWS = 50
MIN_MENTIONS = 4
TRAIN_FRACTION = 0.6      # 60% старых отзывов — обучение, 40% новых — проверка


def when(review: dict) -> datetime:
    raw = review.get("created_at") or ""
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=None)


def time_split(reviews: list[dict]) -> tuple[list[dict], list[dict]]:
    """Делим по времени: учимся на прошлом, проверяем на будущем.

    Случайное деление было утечкой — оно позволяло «предсказывать» прошлое
    по будущему. Здесь задача честная и совпадает с продуктовой.
    """
    dated = [r for r in reviews if when(r) != datetime.min]
    if len(dated) < MIN_REVIEWS:
        return [], []
    dated.sort(key=when)
    cut = int(len(dated) * TRAIN_FRACTION)
    return dated[:cut], dated[cut:]


def complaint_rate(reviews: list[dict], aspect: str) -> tuple[float | None, int]:
    pos = neg = 0
    for review in reviews:
        for frag in review.get("texts") or []:
            text = (frag.get("text") or "").strip()
            if len(text) < 4:
                continue
            is_neg = frag.get("sentiment") == "cons"
            if is_neg and tx.looks_contradictory(text):
                continue
            if aspect in tx.match_aspects(text):
                if is_neg:
                    neg += 1
                else:
                    pos += 1
    total = pos + neg
    return (neg / total if total else None), total


async def main() -> None:
    # aspect -> (наша оценка, публичный рейтинг, реальная доля жалоб, отель)
    data: dict[str, list[tuple[float, float, float, str]]] = collections.defaultdict(list)

    async with TutuMCP() as mcp:
        for city, check_in, check_out in CITIES:
            try:
                found = await mcp.search_hotels(city, check_in, check_out,
                                                adults=2, page_size=10)
            except Exception as exc:                      # noqa: BLE001
                print(f"  {city}: пропущен ({exc})")
                continue

            for hotel in found.get("hotels", []):
                if (hotel.get("review_count") or 0) < MIN_REVIEWS:
                    continue
                try:
                    reviews, header = await mcp.hotel_reviews(
                        str(hotel.get("hotel_geo_id")), check_in, check_out)
                except Exception:                          # noqa: BLE001
                    continue

                train, test = time_split(reviews)
                if not train or not test:
                    continue
                public = header.get("rating") or hotel.get("rating")
                if not isinstance(public, (int, float)):
                    continue

                scored = score_hotel(hotel, train, header,
                                     kind="vacation", lineup="couple")
                by_aspect = {a.aspect: a for a in scored.aspects}
                hotel_id = str(hotel.get("hotel_geo_id"))

                for aspect in tx.ALL_ASPECTS:
                    got = by_aspect.get(aspect)
                    if got is None or got.score is None:
                        continue
                    rate, mentions = complaint_rate(test, aspect)
                    if rate is None or mentions < MIN_MENTIONS:
                        continue
                    data[aspect].append((got.score, float(public), rate, hotel_id))

            print(f"  {city:20} наблюдений: {sum(len(v) for v in data.values())}")

    # --- анализ -------------------------------------------------------------
    print()
    print("=" * 86)
    print("ВРЕМЕННОЙ HOLDOUT: учимся на старых отзывах, проверяем на новых")
    print("=" * 86)
    print("Кластерный бутстрэп по отелям · перестановочный тест · поправка FDR\n")

    results: dict[str, dict] = {}
    for aspect, rows in data.items():
        if len(rows) < 8:
            continue
        ours = [r[0] for r in rows]
        pub = [r[1] for r in rows]
        rate = [r[2] for r in rows]
        clusters = [r[3] for r in rows]

        rho, lo, hi, p_cluster = stats.cluster_bootstrap_spearman(ours, rate, clusters)
        _, p_perm = stats.permutation_test_spearman(ours, rate)
        rho_pub = stats.spearman(pub, rate)
        results[aspect] = {
            "n": len(rows), "rho": rho, "lo": lo, "hi": hi,
            "p_cluster": p_cluster, "p_perm": p_perm, "rho_pub": rho_pub,
            "power": stats.power_for_rho(rho, len(rows)),
        }

    # Поправка считается по САМОМУ КОНСЕРВАТИВНОМУ из двух p-value:
    # если методы расходятся, верим тому, который строже.
    pvals = {a: max(r["p_cluster"], r["p_perm"]) for a, r in results.items()}
    survives = stats.benjamini_hochberg(pvals)

    print(f"{'аспект':22} {'n':>4} {'rho':>7} {'95% ДИ':>16} "
          f"{'p':>8} {'мощн':>6} {'рейтинг':>8}  вердикт")
    print("-" * 86)
    for aspect in tx.ALL_ASPECTS:
        r = results.get(aspect)
        if not r:
            continue
        star = "*" if aspect in tx.DERIVED_ASPECTS else " "
        ci = f"[{r['lo']:+.2f}, {r['hi']:+.2f}]"
        ok = survives.get(aspect, False) and r["rho"] < 0 and r["hi"] < 0
        if ok:
            verdict = "ДОКАЗАНО"
        elif r["power"] < 0.5:
            verdict = "мало данных"
        else:
            verdict = "не подтв."
        print(f"{tx.LABELS[aspect]:20}{star} {r['n']:4} {r['rho']:+7.2f} {ci:>16} "
              f"{pvals[aspect]:8.4f} {r['power']:6.2f} {r['rho_pub']:+8.2f}  {verdict}")

    print("-" * 86)
    print("* — аспект, которого у Туту нет. ДИ не должен включать ноль.")
    print()

    proven = [a for a, ok in survives.items()
              if ok and results[a]["rho"] < 0 and results[a]["hi"] < 0]
    print(f"Выдержали временной holdout + кластерный бутстрэп + FDR: "
          f"{len(proven)} из {len(results)}")
    for a in proven:
        r = results[a]
        better = abs(r["rho"]) > abs(r["rho_pub"]) * 1.4
        print(f"  {tx.LABELS[a]:22} rho={r['rho']:+.2f} "
              f"ДИ=[{r['lo']:+.2f},{r['hi']:+.2f}]"
              f"{'  ← точнее публичного рейтинга' if better else ''}")

    weak = [a for a in results if results[a]["power"] < 0.5]
    if weak:
        print()
        print("Недостаточная мощность (нельзя утверждать отсутствие эффекта):")
        for a in weak:
            need = stats.min_n_for_rho(results[a]["rho"] or -0.3)
            print(f"  {tx.LABELS[a]:22} n={results[a]['n']:3}, "
                  f"нужно ~{need} для мощности 0.8")


if __name__ == "__main__":
    asyncio.run(main())
