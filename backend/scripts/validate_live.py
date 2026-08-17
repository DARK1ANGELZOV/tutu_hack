# -*- coding: utf-8 -*-
"""Offline validation: does the engine actually separate trip contexts?"""
import asyncio, sys, json
sys.path.insert(0, ".")
from app.mcp_client import TutuMCP
from app.pipeline.scoring import score_hotel
from app.pipeline import segment as sg

CITY, CI, CO = "Казань", "2026-09-12", "2026-09-14"
CONTEXTS = [("vacation","couple",["quiet"]), ("vacation","family_kids",[]), ("business","solo",["wifi"])]

async def main():
    async with TutuMCP() as mcp:
        res = await mcp.search_hotels(CITY, CI, CO, adults=2, page_size=8, min_rating=7)
        hotels = res["hotels"]
        print(f"hotels: {len(hotels)}")
        jobs = [mcp.hotel_reviews(h["hotel_geo_id"], CI, CO) for h in hotels]
        corpora = await asyncio.gather(*jobs, return_exceptions=True)

        table = {}
        for h, c in zip(hotels, corpora):
            if isinstance(c, Exception):
                print("  ! skip", h["name"], c); continue
            reviews, header = c
            for kind, lineup, prio in CONTEXTS:
                r = score_hotel(h, reviews, header, kind=kind, lineup=lineup, priorities=prio)
                table.setdefault((kind,lineup), []).append(r)
            print(f"  {h['name'][:28]:28} reviews={len(reviews):4}")

        for ctx, rows in table.items():
            rows.sort(key=lambda r: r.personal_rating or 0, reverse=True)
            print(f"\n=== {ctx} ===")
            for i, r in enumerate(rows, 1):
                d = f"{r.delta:+.2f}" if r.delta is not None else "  n/a"
                print(f" {i}. {r.name[:26]:26} public={r.public_rating} personal={r.personal_rating} d={d} twins={r.twins_count} n_eff={r.n_effective} conf={r.confidence}")
            top = rows[0]
            for rk in top.risks[:2]:
                q = rk.quotes[0] if rk.quotes else None
                print(f"      RISK {rk.label} peer_neg={rk.neg_share} all_neg={rk.everyone_neg_share} gap={rk.personal_gap:+.2f}"
                      + (f' | "{q.text[:70]}" — {q.author}, {q.segment_label}, {q.date}' if q else ""))
asyncio.run(main())
