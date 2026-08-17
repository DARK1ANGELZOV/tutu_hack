# -*- coding: utf-8 -*-
"""Измерение точности сегментатора на эталонной разметке Туту.

Идея, которая избавляет от ручной разметки
------------------------------------------
Отзывы, где Туту САМ проставил `trip.kind` / `trip.lineup`, — это готовый
золотой набор. Мы прячем метку, прогоняем классификатор по одному тексту и
сравниваем его вердикт с настоящей меткой. Разметка бесплатная, объективная
и её нельзя подогнать под себя.

Что считаем (и почему именно так)
---------------------------------
* **coverage** — доля отзывов, по которым классификатор вообще решился
  ответить. Здесь важнее accuracy: молчание безопасно (отзыв просто получает
  вес «неизвестно»), а уверенная ошибка вредна — она относит человека не в
  ту группу и портит контраст.
* **accuracy** — доля правильных среди тех, где ответ дан.
* **per-class** — где именно классификатор врёт.

Запуск:
    python scripts/eval_segmenter.py            # regex-only (без ключа)
    python scripts/eval_segmenter.py --save     # + сохранить золотой набор
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.mcp_client import TutuMCP                       # noqa: E402
from app.pipeline import segment as seg                  # noqa: E402
from app.pipeline.llm_segment import segmenter           # noqa: E402

CITIES = [("Казань", "2026-09-12", "2026-09-14"),
          ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
          ("Сочи", "2026-09-20", "2026-09-23"),
          ("Екатеринбург", "2026-09-15", "2026-09-17")]

FIXTURE = os.path.join(os.path.dirname(__file__), "..", "tests",
                       "fixtures", "golden_segments.json")


def strip_labels(review: dict) -> dict:
    """Копия отзыва без меток Туту — вход для классификатора."""
    clean = dict(review)
    clean.pop("trip", None)
    clean.pop("_llm_segment", None)
    return clean


async def collect() -> list[dict]:
    """Собрать отзывы, у которых Туту проставил хотя бы одну метку."""
    golden: list[dict] = []
    seen: set[str] = set()

    async with TutuMCP() as mcp:
        for city, ci, co in CITIES:
            try:
                found = await mcp.search_hotels(city, ci, co, adults=2, page_size=8)
            except Exception as exc:                       # noqa: BLE001
                print(f"  {city}: пропущен ({exc})")
                continue

            for hotel in found.get("hotels", []):
                if (hotel.get("review_count") or 0) < 30:
                    continue
                try:
                    reviews, _ = await mcp.hotel_reviews(hotel["hotel_geo_id"], ci, co)
                except Exception:                          # noqa: BLE001
                    continue

                for review in reviews:
                    truth = seg.classify(review)
                    text = seg.review_text(review)
                    # Нужен и текст, и хотя бы одна настоящая метка —
                    # иначе сравнивать не с чем.
                    if len(text) < 20:
                        continue
                    if truth.lineup_source != "metadata" and truth.kind_source != "metadata":
                        continue
                    key = text[:200]
                    if key in seen:
                        continue
                    seen.add(key)
                    golden.append({
                        "texts": review.get("texts"),
                        "true_lineup": truth.lineup if truth.lineup_source == "metadata" else None,
                        "true_kind": truth.kind if truth.kind_source == "metadata" else None,
                    })
            print(f"  {city:20} накоплено {len(golden)}")
    return golden


def evaluate(golden: list[dict], label: str) -> None:
    stats = {"lineup": collections.Counter(), "kind": collections.Counter()}
    confusion: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)

    for item in golden:
        got = seg.classify(strip_labels(item))
        for field, truth_key, predicted in (
            ("lineup", "true_lineup", got.lineup),
            ("kind", "true_kind", got.kind),
        ):
            truth = item[truth_key]
            if truth is None:
                continue
            stats[field]["total"] += 1
            if predicted is None:
                stats[field]["abstained"] += 1
                continue
            stats[field]["answered"] += 1
            if predicted == truth:
                stats[field]["correct"] += 1
            else:
                confusion[field][f"{truth}→{predicted}"] += 1

    print(f"\n{'=' * 62}\n{label}\n{'=' * 62}")
    for field in ("lineup", "kind"):
        s = stats[field]
        total, answered, correct = s["total"], s["answered"], s["correct"]
        if not total:
            continue
        cov = answered / total
        acc = correct / answered if answered else 0.0
        print(f"\n{field}:  эталонов={total}")
        print(f"  coverage  {cov:6.1%}  ({answered} ответов, {s['abstained']} воздержался)")
        print(f"  accuracy  {acc:6.1%}  ({correct}/{answered})")
        if confusion[field]:
            worst = confusion[field].most_common(4)
            print("  частые ошибки: " + ", ".join(f"{k} ×{v}" for k, v in worst))


# --- оценка локальной модели (вызывается из main при --local) ---------------
def evaluate_local(golden: list[dict]) -> None:
    from app.pipeline.local_segment import local_segmenter
    if not local_segmenter._ensure():                  # noqa: SLF001
        print("\n(локальная модель недоступна)")
        return
    clean = [strip_labels(g) for g in golden]
    filled = local_segmenter.enrich(clean)
    for src, dst in zip(clean, golden):
        if "_local_segment" in src:
            dst["_local_segment"] = src["_local_segment"]
    evaluate(golden, f"ПРАВИЛА + ЛОКАЛЬНАЯ МОДЕЛЬ (обогащено {filled})")
    for g in golden:
        g.pop("_local_segment", None)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--save", action="store_true", help="сохранить золотой набор")
    parser.add_argument("--offline", action="store_true", help="считать по сохранённому набору")
    parser.add_argument("--local", action="store_true",
                        help="сравнить с локальной моделью на эмбеддингах")
    parser.add_argument("--sample", type=int, default=1400,
                        help="сколько отзывов сохранить в фикстуру (случайно, seed=42)")
    args = parser.parse_args()

    if args.offline:
        with open(FIXTURE, encoding="utf-8") as fh:
            golden = json.load(fh)
        print(f"Загружено {len(golden)} эталонных отзывов из фикстуры")
    else:
        print("Собираем эталонный набор из отзывов с метками Туту...")
        golden = await collect()

    if not golden:
        print("Не удалось собрать эталонный набор")
        return

    print(f"\nЗолотой набор: {len(golden)} отзывов")
    print("  с меткой lineup:", sum(1 for g in golden if g["true_lineup"]))
    print("  с меткой kind:  ", sum(1 for g in golden if g["true_kind"]))

    evaluate(golden, "ТОЛЬКО ПРАВИЛА (регулярные выражения)")

    if args.local:
        evaluate_local(golden)

    if segmenter.enabled:
        clean = [strip_labels(g) for g in golden]
        await segmenter.enrich(clean)
        for src, dst in zip(clean, golden):
            if "_llm_segment" in src:
                dst["_llm_segment"] = src["_llm_segment"]
        evaluate(golden, f"ПРАВИЛА + LLM ({segmenter.calls} вызовов)")
    else:
        print("\n(LLM выключен — задайте ANTHROPIC_API_KEY, чтобы сравнить)")

    if args.save:
        os.makedirs(os.path.dirname(FIXTURE), exist_ok=True)
        for g in golden:
            g.pop("_llm_segment", None)
        # Случайная выборка с фиксированным seed: срез «первые N» смещён к
        # первым городам и даёт нерепрезентативные цифры.
        if len(golden) > args.sample:
            random.Random(42).shuffle(golden)
            golden = golden[:args.sample]
        with open(FIXTURE, "w", encoding="utf-8") as fh:
            json.dump(golden, fh, ensure_ascii=False, indent=1)
        print(f"\nЗолотой набор сохранён → {FIXTURE}")


if __name__ == "__main__":
    asyncio.run(main())
