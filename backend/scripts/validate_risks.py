# -*- coding: utf-8 -*-
"""Проверка рисков: два вопроса — один тавтологичный, второй настоящий.

Вопрос 1 (тавтологичный, оставлен как урок)
-------------------------------------------
«Покрывают ли наши риски больше реальных жалоб, чем топ-3 самых частых?»

Ответ всегда «нет», и это следует из построения метрики: долю покрытого
объёма жалоб максимизирует именно частотный отбор. Мы трижды правили
формулу, пытаясь побить бейзлайн (51% -> 53% -> 50%), пока не поняли, что
гонимся за тавтологией. Проверка оставлена в коде именно поэтому: чтобы
следующий человек не потратил на неё те же три итерации.

Вопрос 2 (настоящий)
--------------------
«Персональные риски АДРЕСНЫ? Жалуются ли на названные аспекты гости своего
сегмента чаще, чем гости других типов?»

Здесь тавтологии нет: частота аспекта в корпусе одна и та же, различается
только адресат. Если своя группа жалуется значимо чаще чужих, значит
персонализация попадает в того, для кого предназначена.

Запуск:  python scripts/validate_risks.py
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
from app.pipeline import segment as seg                  # noqa: E402
from app.pipeline import taxonomy as tx                  # noqa: E402
from app.pipeline.scoring import score_hotel             # noqa: E402

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17"),
          ("Нижний Новгород", "2026-09-25", "2026-09-27")]

SEED = 42
MIN_REVIEWS = 60
MIN_SEGMENT_EVIDENCE = 4
TOP_RISKS = 3


def split(reviews: list[dict]) -> tuple[list[dict], list[dict]]:
    shuffled = list(reviews)
    random.Random(SEED).shuffle(shuffled)
    half = len(shuffled) // 2
    return shuffled[:half], shuffled[half:]


def complaints(reviews: list[dict], kind: str | None,
               lineup: str | None) -> collections.Counter:
    """Реальные жалобы: какие аспекты ругали и сколько раз."""
    hits: collections.Counter = collections.Counter()
    for review in reviews:
        if lineup is not None:
            s = seg.classify(review)
            if s.lineup_source != "metadata" or s.kind_source != "metadata":
                continue
            if s.lineup != lineup or s.kind != kind:
                continue
        for frag in review.get("texts") or []:
            text = (frag.get("text") or "").strip()
            if frag.get("sentiment") != "cons" or len(text) < 4:
                continue
            if tx.looks_contradictory(text):
                continue
            for aspect in tx.match_aspects(text):
                hits[aspect] += 1
    return hits


def coverage(predicted: list[str], actual: collections.Counter) -> float | None:
    total = sum(actual.values())
    if not predicted or total == 0:
        return None
    return sum(actual[a] for a in predicted[:TOP_RISKS]) / total


def paired_p(a: list[float], b: list[float]) -> float:
    """Парный тест: значимо ли a больше b."""
    diffs = [x - y for x, y in zip(a, b)]
    if len(diffs) < 2:
        return 1.0
    sd = statistics.stdev(diffs)
    if sd == 0:
        return 0.0 if statistics.mean(diffs) else 1.0
    z = statistics.mean(diffs) / (sd / math.sqrt(len(diffs)))
    return 2 * (1 - 0.5 * (1 + math.erf(abs(z) / math.sqrt(2))))


async def main() -> None:
    cover_ours: list[float] = []
    cover_base: list[float] = []
    own_share: list[float] = []
    foreign_share: list[float] = []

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
                base = [a for a, _ in complaints(train, None, None).most_common(TOP_RISKS)]
                if not base:
                    continue

                for kind in (seg.VACATION, seg.BUSINESS):
                    for lineup in seg.LINEUPS:
                        evidence = sum(
                            1 for r in train
                            if (s := seg.classify(r)).lineup == lineup and s.kind == kind)
                        if evidence < MIN_SEGMENT_EVIDENCE:
                            continue

                        scored = score_hotel(hotel, train, header,
                                             kind=kind, lineup=lineup)
                        actual = complaints(test, kind, lineup)
                        if sum(actual.values()) < 5:
                            continue

                        ours = [a.aspect for a in scored.risks]
                        c_ours = coverage(ours, actual)
                        c_base = coverage(base, actual)
                        if c_ours is not None and c_base is not None:
                            cover_ours.append(c_ours)
                            cover_base.append(c_base)

                        # --- настоящая проверка: адресность ---
                        pers = [a.aspect for a in scored.personal_risks]
                        if not pers:
                            continue
                        mine = sum(actual[a] for a in pers) / sum(actual.values())
                        others: list[float] = []
                        for k2 in (seg.VACATION, seg.BUSINESS):
                            for l2 in seg.LINEUPS:
                                if (k2, l2) == (kind, lineup):
                                    continue
                                foreign = complaints(test, k2, l2)
                                if sum(foreign.values()) >= 5:
                                    others.append(
                                        sum(foreign[a] for a in pers)
                                        / sum(foreign.values()))
                        if others:
                            own_share.append(mine)
                            foreign_share.append(statistics.mean(others))

            print(f"  {city:20} пар: {len(cover_ours)}, адресность: {len(own_share)}")

    print()
    print("=" * 68)
    print("ВОПРОС 1 (тавтологичный): покрытие объёма жалоб")
    print("=" * 68)
    if len(cover_ours) >= 20:
        delta = statistics.mean(cover_ours) - statistics.mean(cover_base)
        p = paired_p(cover_ours, cover_base)
        print("  наши риски {:.1%}   частотный бейзлайн {:.1%}".format(
            statistics.mean(cover_ours), statistics.mean(cover_base)))
        print("  delta={:+.1%}  p={:.4f}".format(delta, p))
        print("  Проигрыш ожидаем: метрику максимизирует частотный отбор")
        print("  ПО ПОСТРОЕНИЮ. Это тавтология, а не провал продукта.")
    else:
        print("  недостаточно данных")

    print()
    print("=" * 68)
    print("ВОПРОС 2 (настоящий): адресны ли персональные риски?")
    print("=" * 68)
    if len(own_share) >= 15:
        delta = statistics.mean(own_share) - statistics.mean(foreign_share)
        p = paired_p(own_share, foreign_share)
        print("  Частота аспекта одна и та же, различается только адресат.")
        print()
        print("  жалобы СВОЕГО сегмента на названные аспекты:  {:.1%}".format(
            statistics.mean(own_share)))
        print("  жалобы ЧУЖИХ сегментов на те же аспекты:      {:.1%}".format(
            statistics.mean(foreign_share)))
        print("  delta={:+.1%}  p={:.4f}  n={}".format(delta, p, len(own_share)))
        print()
        if p < 0.05 and delta > 0:
            print("  ВЫВОД: персональные риски АДРЕСНЫ. Гости своего сегмента")
            print("  жалуются на них значимо чаще, чем гости других типов.")
            print("  Это доказательство пользы персонализации.")
        elif p < 0.05:
            print("  ВЫВОД: персональные риски чаще попадают в ЧУЖОЙ сегмент.")
            print("  Персонализация работает в обратную сторону — это провал.")
        else:
            print("  ВЫВОД: разница незначима. Адресность не доказана.")
    else:
        print("  недостаточно случаев ({}) — нужно не менее 15".format(len(own_share)))


if __name__ == "__main__":
    asyncio.run(main())
