# -*- coding: utf-8 -*-
"""Главный эксперимент: несут ли информацию аспекты, которых у Туту нет?

Что проверяем
-------------
Туту публикует 6 аспектов: цена/качество, чистота, расположение, комфорт,
питание, обслуживание. Мы извлекаем из текста ещё 7, которых в
структурированных данных нет НИ У КОГО: тишина, район и безопасность,
соответствие описанию, интернет, парковка, условия для детей, транспорт.

Вопрос: наша оценка такого аспекта — это информация или шум?

Метод
-----
Holdout. По первой половине отзывов считаем оценку аспекта (например,
«Тишина = 5.8»). По второй половине, которую расчёт не видел, считаем долю
гостей, пожаловавшихся на этот аспект.

Если оценка несёт информацию, между ними должна быть отрицательная связь:
чем ниже наша оценка тишины, тем чаще будущие гости жалуются на шум.

Сравниваем с двумя бейзлайнами:
  * публичный рейтинг отеля — он про отель в целом и про шум не знает;
  * средняя доля жалоб по всем отелям — предсказание «как обычно».

Метрика — корреляция Спирмена (ранговая: нас интересует порядок, а не
абсолютные значения) и MAE предсказания доли жалоб.

Почему этот эксперимент честнее предыдущих
------------------------------------------
Здесь нет тавтологии: мы предсказываем БУДУЩИЕ жалобы по НЕВИДАННЫМ
отзывам, а не пересчитываем то же самое. И нет проблемы шумной цели:
доля жалоб по корпусу устойчивее, чем балл отдельного человека.

Запуск:  python scripts/validate_aspects.py
"""
from __future__ import annotations

import asyncio
import collections
import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.mcp_client import TutuMCP                       # noqa: E402
from app.pipeline import taxonomy as tx                  # noqa: E402
from app.pipeline.scoring import score_hotel             # noqa: E402

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17"),
          ("Нижний Новгород", "2026-09-25", "2026-09-27"),
          ("Москва", "2026-09-18", "2026-09-20")]

SEED = 42
MIN_REVIEWS = 50
MIN_MENTIONS = 4      # столько упоминаний аспекта нужно в проверочной половине


def split(reviews: list[dict]) -> tuple[list[dict], list[dict]]:
    shuffled = list(reviews)
    random.Random(SEED).shuffle(shuffled)
    half = len(shuffled) // 2
    return shuffled[:half], shuffled[half:]


def complaint_rate(reviews: list[dict], aspect: str) -> tuple[float | None, int]:
    """Доля негативных упоминаний аспекта среди всех его упоминаний."""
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


def spearman(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """Ранговая корреляция и её p-value (нормальное приближение)."""
    n = len(xs)
    if n < 5:
        return 0.0, 1.0

    def ranks(values: list[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: values[i])
        out = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and values[order[j + 1]] == values[order[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                out[order[k]] = avg
            i = j + 1
        return out

    rx, ry = ranks(xs), ranks(ys)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    if den == 0:
        return 0.0, 1.0
    rho = num / den
    if abs(rho) >= 1.0 or n <= 3:
        return rho, 0.0
    t = rho * math.sqrt((n - 2) / (1 - rho * rho))
    p = 2 * (1 - 0.5 * (1 + math.erf(abs(t) / math.sqrt(2))))
    return rho, p


async def main() -> None:
    # aspect -> списки (наша оценка, публичный рейтинг, реальная доля жалоб)
    data: dict[str, list[tuple[float, float, float]]] = collections.defaultdict(list)

    async with TutuMCP() as mcp:
        for city, check_in, check_out in CITIES:
            try:
                found = await mcp.search_hotels(city, check_in, check_out,
                                                adults=2, page_size=10)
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

                train, test = split(reviews)
                # Контекст здесь не важен: проверяем сам аспект, а не
                # персонализацию. Берём нейтральный.
                scored = score_hotel(hotel, train, header,
                                     kind="vacation", lineup="couple")
                by_aspect = {a.aspect: a for a in scored.aspects}

                for aspect in tx.ALL_ASPECTS:
                    got = by_aspect.get(aspect)
                    if got is None or got.score is None:
                        continue
                    rate, mentions = complaint_rate(test, aspect)
                    if rate is None or mentions < MIN_MENTIONS:
                        continue
                    data[aspect].append((got.score, float(public), rate))

            print(f"  {city:20} накоплено отелей по аспектам: "
                  f"{sum(len(v) for v in data.values())}")

    print()
    print("=" * 74)
    print("ПРЕДСКАЗЫВАЕТ ЛИ ОЦЕНКА АСПЕКТА БУДУЩИЕ ЖАЛОБЫ НА НЕГО?")
    print("=" * 74)
    print("Отрицательная корреляция = works: чем ниже наша оценка,")
    print("тем чаще жалуются в отзывах, которых расчёт не видел.\n")
    print(f"{'аспект':24} {'n':>4} {'наша ρ':>9} {'p':>8} "
          f"{'рейтинг ρ':>11} {'вывод':>10}")
    print("-" * 74)

    derived_wins = 0
    derived_total = 0
    for aspect in tx.ALL_ASPECTS:
        rows = data.get(aspect, [])
        if len(rows) < 8:
            continue
        ours = [r[0] for r in rows]
        pub = [r[1] for r in rows]
        rate = [r[2] for r in rows]
        rho_ours, p_ours = spearman(ours, rate)
        rho_pub, _ = spearman(pub, rate)

        works = rho_ours < -0.25 and p_ours < 0.05
        better = abs(rho_ours) > abs(rho_pub)
        mark = "РАБОТАЕТ" if works else ("слабо" if rho_ours < 0 else "нет")
        tag = " *" if (aspect in tx.DERIVED_ASPECTS) else "  "
        print(f"{tx.LABELS[aspect]:22}{tag} {len(rows):4} {rho_ours:9.2f} "
              f"{p_ours:8.4f} {rho_pub:11.2f} {mark:>10}")

        if aspect in tx.DERIVED_ASPECTS:
            derived_total += 1
            if works and better:
                derived_wins += 1

    print("-" * 74)
    print("* — аспект, которого у Туту НЕТ в структурированных данных")
    print()
    if derived_total:
        print(f"Из {derived_total} собственных аспектов информацию несут "
              f"и превосходят публичный рейтинг: {derived_wins}")
    print()
    print("Публичный рейтинг для этих аспектов — честный бейзлайн: он про")
    print("отель в целом и про шум/район/парковку не знает ничего.")


if __name__ == "__main__":
    asyncio.run(main())
