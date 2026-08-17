# -*- coding: utf-8 -*-
"""Заморозить живые данные Туту и ожидаемый результат разбора.

Зачем
-----
Модульные тесты работают на выдуманных отзывах в три строки. Они ловят
логику, но не ловят главное — что механизм МОЛЧА начал вести себя иначе
на настоящем тексте. Именно так прошли незамеченными:

* «метро» внутри «метров» — жалоба на унитаз попадала в «Транспорт»;
* отсутствие pymorphy3 — те же 181 отзыв давали 9.61 вместо 9.46.

Оба случая выглядели как исправная работа. Разница видна только при
сравнении с эталоном, снятым тогда, когда всё было заведомо правильно.

Что записывается
----------------
`tests/fixtures/golden_hotels.json`:

* сырые отзывы двух реальных отелей — как их отдал Туту, дословно;
* ожидаемые оценки по четырём контекстам поездки;
* ожидаемые аспекты каждого контекста и состав рисков.

Файл фиксирует ПОВЕДЕНИЕ, а не правильность. Расхождение — не всегда
ошибка: если механизм улучшили осознанно, эталон пересоздают этим
скриптом и глазами смотрят на diff. Запрещено только одно — молчаливое
изменение.

Запуск:  python scripts/make_golden.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.mcp_client import TutuMCP                       # noqa: E402
from app.pipeline.scoring import explain, score_hotel    # noqa: E402

CITY, CHECK_IN, CHECK_OUT = "Казань", "2026-09-12", "2026-09-14"
CONTEXTS = [("vacation", "couple"), ("vacation", "family_kids"),
            ("business", "solo"), ("vacation", "group")]
HOW_MANY = 2

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "fixtures",
                   "golden_hotels.json")


def snapshot(hotel: dict, reviews: list[dict], header: dict) -> dict:
    cases = []
    for kind, lineup in CONTEXTS:
        rating = score_hotel(hotel, reviews, header, kind=kind, lineup=lineup)
        report = explain(rating)
        cases.append({
            "kind": kind,
            "lineup": lineup,
            "personal_rating": rating.personal_rating,
            "confidence": rating.confidence,
            "twins_count": rating.twins_count,
            "weak_link_aspect": rating.weak_link_aspect,
            "aspect_signal": rating.aspect_signal,
            "risks": [a.label for a in rating.risks],
            "highlights": [a.label for a in rating.highlights],
            "aspects": {a.label: a.score for a in rating.aspects
                        if a.score is not None},
            "explain_matches": report["total"]["matches_shown_value"],
        })
    return {
        "hotel": hotel,
        "header": header,
        "reviews": reviews,
        "public_rating": hotel.get("rating"),
        "reviews_count": len(reviews),
        "cases": cases,
    }


async def main() -> int:
    async with TutuMCP() as mcp:
        found = await mcp.search_hotels(CITY, CHECK_IN, CHECK_OUT,
                                        adults=2, page_size=HOW_MANY + 2)
        entries = []
        for hotel in (found.get("hotels") or []):
            reviews, header = await mcp.hotel_reviews(
                str(hotel.get("hotel_geo_id")), CHECK_IN, CHECK_OUT)
            if len(reviews) < 30:            # слишком мало для устойчивого эталона
                continue
            entries.append(snapshot(hotel, reviews, header))
            print(f"  {hotel.get('name'):34} отзывов {len(reviews)}")
            if len(entries) >= HOW_MANY:
                break

    if not entries:
        print("Не удалось собрать эталон: Туту не вернул отелей с отзывами.")
        return 1

    payload = {
        "generated_for": {"city": CITY, "check_in": CHECK_IN,
                          "check_out": CHECK_OUT},
        "note": ("Эталон поведения. Расхождение не обязательно ошибка, но "
                 "обязательно повод посмотреть глазами. Пересоздать: "
                 "python scripts/make_golden.py"),
        "hotels": entries,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)

    size = os.path.getsize(OUT) / 1e6
    print(f"\nЗаписано: {OUT} ({size:.1f} МБ), отелей {len(entries)}, "
          f"случаев {len(entries) * len(CONTEXTS)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
