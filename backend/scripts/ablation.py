# -*- coding: utf-8 -*-
"""Ablation: сколько разделяющей способности даёт каждый слой.

Отвечает на вопрос инженера в жюри — «а этот слой вообще нужен?».
Поочерёдно выключаем один механизм и смотрим, насколько схлопывается
разброс оценок между сегментами. Если выключение ничего не меняет,
слой лишний и его надо убрать.

Запуск:  python scripts/ablation.py
"""
from __future__ import annotations

import asyncio
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.mcp_client import TutuMCP              # noqa: E402
from app.pipeline import scoring as sc          # noqa: E402
from app.pipeline import segment as seg         # noqa: E402

CITY, CI, CO = "Казань", "2026-09-12", "2026-09-14"
CTX = [("vacation", "couple"), ("vacation", "family_kids"),
       ("business", "solo"), ("vacation", "group")]

# (название, что выключаем) — значения подставляются в модули на время замера
VARIANTS = [
    ("полная модель", {}),
    ("без слабого звена", {"sc.WEAK_LINK_PENALTY": 0.0}),
    ("без контраста сегментов", {"sc.AMP_PERSONAL": 0.0}),
    ("без заострения affinity", {"seg.EVIDENCE_GAMMA": 1.0}),
    ("без абсолютного члена", {"sc.AMP_ABS_DERIVED": 0.0, "sc.AMP_ABS_TUTU": 0.0}),
    ("без наклона к двойникам", {"sc.PEER_TILT": 0.0}),
]

MODULES = {"sc": sc, "seg": seg}


def apply(overrides: dict[str, float]) -> dict[str, float]:
    saved = {}
    for key, value in overrides.items():
        mod_name, attr = key.split(".")
        mod = MODULES[mod_name]
        saved[key] = getattr(mod, attr)
        setattr(mod, attr, value)
    return saved


async def main() -> None:
    async with TutuMCP() as mcp:
        found = await mcp.search_hotels(CITY, CI, CO, adults=2, page_size=8, min_rating=7)
        hotels = [h for h in found["hotels"] if (h.get("review_count") or 0) > 30]
        corpora = []
        for hotel in hotels:
            reviews, header = await mcp.hotel_reviews(hotel["hotel_geo_id"], CI, CO)
            corpora.append((hotel, reviews, header))
    print(f"Отелей в замере: {len(corpora)}  ({CITY})\n")

    print(f"{'вариант':28} {'разброс':>9} {'Δ':>6} {'инфо в аспектах':>17} {'Δ':>6}")
    print("-" * 72)
    base_spread = base_info = None
    for name, overrides in VARIANTS:
        saved = apply(overrides)
        try:
            spreads, infos = [], []
            for hotel, reviews, header in corpora:
                scores = []
                for k, l in CTX:
                    r = sc.score_hotel(hotel, reviews, header, kind=k, lineup=l)
                    scores.append(r.personal_rating or 0.0)
                    prior = r.public_rating or 8.0
                    # Насколько производные аспекты (которых у Туту НЕТ) ушли
                    # от приора — то есть сколько знания мы извлекли из текста.
                    derived = [a for a in r.aspects if a.is_derived and a.score is not None]
                    if derived:
                        infos.append(statistics.mean(abs(a.score - prior) for a in derived))
                spreads.append(max(scores) - min(scores))
            mean, info = statistics.mean(spreads), statistics.mean(infos)
        finally:
            apply(saved)                      # вернуть как было

        if base_spread is None:
            base_spread, base_info = mean, info
            print(f"{name:28} {mean:9.2f} {'—':>6} {info:17.2f} {'—':>6}")
        else:
            d1 = (mean - base_spread) / base_spread
            d2 = (info - base_info) / base_info if base_info else 0.0
            print(f"{name:28} {mean:9.2f} {d1:>5.0%} {info:17.2f} {d2:>5.0%}")

    print("\nДве метрики нужны потому, что измеряют разное:")
    print("  разброс  — насколько оценка МЕНЯЕТСЯ между сегментами (персонализация);")
    print("  инфо     — насколько производные аспекты (Тишина, Парковка — их у Туту")
    print("             нет) отходят от публичного рейтинга, т.е. сколько нового")
    print("             знания извлечено из текста отзывов.")
    print("\nПоэтому «без абсолютного члена» почти не трогает разброс: он влияет на")
    print("все сегменты ОДИНАКОВО и по построению не может его создать — зато")
    print("обваливает вторую метрику. Судить этот слой по разбросу значило бы")
    print("удалить ровно то, что делает Тишину 5.8 вместо приора 8.5.")


if __name__ == "__main__":
    asyncio.run(main())
