# -*- coding: utf-8 -*-
"""Калибровка и замер разделяющей способности.

Отвечает на два вопроса, которые задаст инженер в жюри:
  1. Насколько персональная оценка вообще отличается между сегментами?
  2. Отличается ли наш порядок выдачи от простой сортировки по рейтингу?

Запуск:  python scripts/calibrate.py
"""
import asyncio, statistics, sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.mcp_client import TutuMCP
from app.pipeline import scoring as sc

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17"),
          ("Нижний Новгород", "2026-09-25", "2026-09-27")]
CTX = [("vacation", "couple"), ("vacation", "family_kids"),
       ("business", "solo"), ("vacation", "group")]


def kendall_tau(a: list[str], b: list[str]) -> float:
    """Согласованность двух порядков; 1.0 = идентичны, 0 = независимы."""
    idx = {h: i for i, h in enumerate(b)}
    conc = disc = 0
    for i in range(len(a)):
        for j in range(i + 1, len(a)):
            if a[i] not in idx or a[j] not in idx:
                continue
            s = (idx[a[j]] - idx[a[i]])
            conc += s > 0
            disc += s < 0
    total = conc + disc
    return (conc - disc) / total if total else 1.0


async def main() -> None:
    spreads, weak_links, deltas, taus = [], [], [], []
    async with TutuMCP() as mcp:
        for city, ci, co in CITIES:
            try:
                found = await mcp.search_hotels(city, ci, co, adults=2,
                                                page_size=8, min_rating=7)
            except Exception as exc:                      # noqa: BLE001
                print(f"{city}: пропущен ({exc})")
                continue
            hotels = [h for h in found.get("hotels", [])
                      if (h.get("review_count") or 0) > 30]
            if len(hotels) < 3:
                print(f"{city}: мало отелей с отзывами")
                continue

            rows = []
            for h in hotels:
                reviews, header = await mcp.hotel_reviews(h["hotel_geo_id"], ci, co)
                scores = []
                for kind, lineup in CTX:
                    r = sc.score_hotel(h, reviews, header, kind=kind, lineup=lineup)
                    scores.append(r.personal_rating or 0.0)
                    weak_links.append(r.weak_link)
                    if r.delta is not None:
                        deltas.append(r.delta)
                spreads.append(max(scores) - min(scores))
                rows.append((h["name"], h.get("rating") or 0, scores))

            by_rating = [r[0] for r in sorted(rows, key=lambda x: -x[1])]
            for i, (kind, lineup) in enumerate(CTX):
                ours = [r[0] for r in sorted(rows, key=lambda x: -x[2][i])]
                taus.append(kendall_tau(ours, by_rating))
            print(f"{city:20} отелей={len(rows):2}  "
                  f"разброс={statistics.mean(spreads[-len(rows):]):.2f}")

    print("\n" + "=" * 58)
    print(f"Разброс между сегментами   среднее {statistics.mean(spreads):.2f}  "
          f"медиана {statistics.median(spreads):.2f}  макс {max(spreads):.2f}")
    print(f"Дельта к публичному        среднее {statistics.mean(deltas):+.2f}  "
          f"медиана {statistics.median(deltas):+.2f}")
    print(f"  (близкая к нулю средняя дельта = оценка не смещена систематически)")
    print(f"Weak-link                  медиана {statistics.median(weak_links):.2f}"
          f"  ← значение для WEAK_LINK_BASELINE")
    print(f"Kendall tau к сортировке по рейтингу: {statistics.mean(taus):.2f}")
    print(f"  (1.00 = мы дублируем рейтинг Туту и бесполезны; ниже = добавляем информацию)")


if __name__ == "__main__":
    asyncio.run(main())
