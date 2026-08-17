# -*- coding: utf-8 -*-
"""Прогрев кеша под демо: после запуска показ работает полностью офлайн.

Зачем
-----
Холодный поиск занимает до 19 секунд: восемь отелей по 200 отзывов каждый.
На чужом Wi-Fi это единственный риск, способный обнулить всё остальное —
механизм, замеры, дизайн.

Скрипт прогоняет весь демо-сценарий заранее и складывает ответы MCP в
дисковый кеш. После этого:

    OFFLINE=1 uvicorn app.main:app

работает без интернета вообще: поиск отдаётся из кеша за доли секунды,
пересчёт контекста и так локальный.

Что прогревается
----------------
* города демо-сценария и соседние (на случай, если спросят другой);
* все четыре контекста поездки — их пересчёт локальный, но отзывы нужны;
* транспорт по демо-маршрутам;
* инструкции MCP, которые дёргает health-check.

Запуск:  python scripts/warmup_demo.py
Проверка: python scripts/warmup_demo.py --verify
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import config                                   # noqa: E402
from app.main import fetch_photo                        # noqa: E402
from app.mcp_client import MCPError, TutuMCP             # noqa: E402
from app.pipeline.scoring import score_hotel, segment_fork  # noqa: E402
from app.pipeline.transport import score_offers          # noqa: E402

# Основной сценарий защиты плюс запасные города на случай вопроса из зала.
DEMO_HOTELS = [
    ("Казань", "2026-09-12", "2026-09-14"),
    ("Санкт-Петербург", "2026-10-03", "2026-10-06"),
    ("Сочи", "2026-09-20", "2026-09-23"),
    ("Москва", "2026-09-18", "2026-09-20"),
    ("Екатеринбург", "2026-09-15", "2026-09-17"),
]

DEMO_TRANSPORT = [
    ("rail", "Москва", "Казань", "2026-09-12"),
    ("avia", "Москва", "Сочи", "2026-09-12"),
    ("bus", "Москва", "Тула", "2026-09-12"),
]

# Поездки целиком. Даты возврата НАСТОЯЩИЕ, а не одна на все маршруты:
# первая версия прогревала обратное плечо всегда на 2026-09-14, из-за чего
# Сочи (возврат 23-го) офлайн оставался без рейсов вовсе — раздел «Туры»
# показывал поездку из одного отеля. Отели в точке назначения тоже нужны:
# без них поездка собирается наполовину.
DEMO_TRIPS = [
    ("rail", "Москва", "Казань", "2026-09-12", "2026-09-14"),
    ("avia", "Москва", "Сочи", "2026-09-20", "2026-09-23"),
    ("bus", "Москва", "Тула", "2026-09-12", "2026-09-14"),
]

CONTEXTS = [("vacation", "couple"), ("vacation", "family_kids"),
            ("business", "solo"), ("vacation", "group")]


def _photo_urls_in_cache() -> list[str]:
    """Все ссылки на фотографии, встречающиеся в закешированных ответах.

    Обходим кеш, а не сценарий: разные ручки спрашивают Туту с разными
    фильтрами и получают разные наборы отелей. Прогрев по одному сценарию
    неизбежно пропустит чужие картинки — что и случилось.
    """
    urls: set[str] = set()
    cache_dir = config.DISK_CACHE_DIR
    if not os.path.isdir(cache_dir):
        return []
    for name in os.listdir(cache_dir):
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(cache_dir, name), encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue
        for hotel in (payload.get("hotels") or []) if isinstance(payload, dict) else []:
            if isinstance(hotel, dict):
                urls.update((hotel.get("photos") or [])[:5])
    return sorted(urls)


async def warm(verify: bool) -> int:
    if verify:
        os.environ["OFFLINE"] = "1"
        config.OFFLINE = True
        print("РЕЖИМ ПРОВЕРКИ: сеть отключена, всё должно прийти из кеша\n")

    failures = 0
    started = time.time()

    async with TutuMCP() as mcp:
        # health-check дёргает этот инструмент — он тоже должен быть в кеше
        try:
            await mcp.call("get_hotels_instructions", {})
        except MCPError as exc:
            print(f"  ! инструкции: {exc}")
            failures += 1

        for city, check_in, check_out in DEMO_HOTELS:
            t0 = time.time()
            try:
                found = await mcp.search_hotels(city, check_in, check_out,
                                                adults=2, page_size=8, min_rating=7)
            except MCPError as exc:
                print(f"  ! {city}: {exc}")
                failures += 1
                continue

            hotels = found.get("hotels") or []

            analysed = 0
            for hotel in hotels:
                try:
                    reviews, header = await mcp.hotel_reviews(
                        str(hotel.get("hotel_geo_id")), check_in, check_out)
                except MCPError:
                    failures += 1
                    continue
                if not reviews:
                    continue
                # Прогоняем сам расчёт: он ловит ошибки, которые кеш не покажет.
                for kind, lineup in CONTEXTS:
                    score_hotel(hotel, reviews, header, kind=kind, lineup=lineup)
                segment_fork(hotel, reviews, header)
                analysed += 1

            print(f"  {city:20} отелей {len(hotels):2}, разобрано {analysed:2}"
                  f"  за {time.time() - t0:5.1f}s")

        for mode, origin, dest, date in DEMO_TRANSPORT:
            tool = {"rail": "search_rail", "avia": "search_avia", "bus": "search_bus"}[mode]
            # Прогреваем ВСЕ размеры страницы, которые может прислать
            # интерфейс: ключ кеша включает page_size, и промах по нему
            # роняет офлайн-демо ровно так же, как промах по городу.
            for page_size in (6, 8):
                args = {"origin": origin, "destination": dest,
                        "departure_date": date, "page_size": page_size}
                if mode in ("avia", "bus"):
                    args["adults"] = 2
                elif mode == "rail":
                    args["passengers"] = 2
                try:
                    found = await mcp.call(tool, args)
                    offers = found.get("offers") or []
                    for kind, lineup in CONTEXTS:
                        score_offers(offers, kind=kind, lineup=lineup)
                    if page_size == 6:
                        print(f"  {mode:20} {origin}→{dest}: вариантов {len(offers)}")
                except MCPError as exc:
                    print(f"  ! {mode} {origin}→{dest} (page_size={page_size}): {exc}")
                    failures += 1

        # Путь АГЕНТА: наш MCP-сервер зовёт Туту с другим набором
        # аргументов (без min_rating, со своим page_size), поэтому ключи
        # кеша у него свои. Без этого блока веб-демо работало офлайн, а
        # подключённый агент получал «в кеше этого запроса нет» — то есть
        # ровно та часть, которая закрывает агентную номинацию, падала.
        import app.main as main_mod
        from app import mcp_server as srv

        prev_client = getattr(main_mod, "mcp", None)
        main_mod.mcp = mcp
        try:
            for city, check_in, check_out in DEMO_HOTELS[:3]:
                for kind, lineup in CONTEXTS[:2]:
                    call_args = {"city": city, "check_in": check_in,
                                 "check_out": check_out, "kind": kind,
                                 "lineup": lineup, "limit": 10}
                    try:
                        await srv._tool_personal_hotel_rating(call_args)
                    except MCPError as exc:
                        print(f"  ! агент {city}/{kind}: {exc}")
                        failures += 1
            print(f"  {'путь агента':20} прогрет: personal_hotel_rating, explain_score")

            # Раздел «Туры»: оба плеча маршрута со СВОИМИ датами плюс отели
            # в точке назначения. Всё это в веб-сценарии не встречается.
            for mode, origin, dest, depart, back in DEMO_TRIPS:
                tool = {"rail": "search_rail", "avia": "search_avia",
                        "bus": "search_bus"}[mode]
                for o, d, dt in ((origin, dest, depart), (dest, origin, back)):
                    args = {"origin": o, "destination": d,
                            "departure_date": dt, "page_size": 6}
                    if mode in ("avia", "bus"):
                        args["adults"] = 2
                    else:
                        args["passengers"] = 2
                    try:
                        await mcp.call(tool, args)
                    except MCPError as exc:
                        print(f"  ! плечо {o}→{d} {dt}: {exc}")
                        failures += 1
                # Отели точки назначения нужны ВМЕСТЕ С ОТЗЫВАМИ: без них
                # разбор офлайн падает, карточка приходит с ошибкой, и
                # поездка собирается из одних плеч маршрута. Ровно так
                # Тула показывала «поездку» без отеля.
                try:
                    found = await mcp.search_hotels(dest, depart, back, 2, page_size=5)
                    for hotel in (found.get("hotels") or []):
                        try:
                            await mcp.hotel_reviews(
                                str(hotel.get("hotel_geo_id")), depart, back)
                        except MCPError:
                            failures += 1
                except MCPError as exc:
                    print(f"  ! отели {dest} {depart}: {exc}")
                    failures += 1
            print(f"  {'поездки целиком':20} прогреты: {len(DEMO_TRIPS)} маршрута с отелями")

            # compare_carriers ходит в Туту со СВОИМИ аргументами
            # (page_size=10, свой набор полей), поэтому и ключи кеша у него
            # свои. Ровно та же ловушка, что была с путём агента: инструмент
            # работал онлайн и падал офлайн.
            for mode, origin, dest, date in DEMO_TRANSPORT:
                try:
                    await srv._tool_compare_carriers(
                        {"origin": origin, "destination": dest,
                         "date": date, "mode": mode})
                except MCPError as exc:
                    print(f"  ! перевозчики {mode}: {exc}")
                    failures += 1
            print(f"  {'перевозчики':20} прогрет: compare_carriers")
        finally:
            main_mod.mcp = prev_client

        # Фотографии качаем ОДНИМ проходом по всему дисковому кешу, а не
        # по ходу сценария.
        #
        # Первая версия качала их только для того набора отелей, который
        # запрашивала сама, — и в браузере три картинки из восьми всё
        # равно остались битыми. Причина: разные ручки спрашивают Туту с
        # разными фильтрами и получают РАЗНЫЕ отели, а прогрев знал только
        # про свой набор. Обход всего кеша снимает этот класс промахов
        # целиком: что закешировано — то и показывается.
        photos = _photo_urls_in_cache()
        got = 0
        for url in photos:
            if await fetch_photo(url) is not None:
                got += 1
        print(f"  {'фотографии':20} {got} из {len(photos)} в кеше")
        if got < len(photos):
            failures += len(photos) - got

        stats = mcp.stats

    elapsed = time.time() - started
    print()
    print(f"Время: {elapsed:.1f}s   сеть: {stats['net']}   "
          f"память: {stats['mem']}   диск: {stats['disk']}")

    if verify:
        if failures:
            print(f"\nПРОВЕРКА НЕ ПРОЙДЕНА: {failures} запросов не нашлись в кеше.")
            print("Запустите прогрев без --verify и повторите.")
        elif stats["net"]:
            print(f"\nВНИМАНИЕ: {stats['net']} запросов ушли в сеть — "
                  "офлайн-режим неполный.")
        else:
            print("\nПРОВЕРКА ПРОЙДЕНА: демо полностью работает без интернета.")
    else:
        size = 0
        cache_dir = config.DISK_CACHE_DIR
        if os.path.isdir(cache_dir):
            # Считаем и вложенные каталоги: фотографии лежат в photos/ и
            # весят больше, чем все ответы MCP вместе взятые.
            size = sum(
                os.path.getsize(os.path.join(root, name))
                for root, _dirs, files in os.walk(cache_dir)
                for name in files
            )
        print(f"Кеш: {size / 1e6:.1f} МБ в {cache_dir}")
        print("\nТеперь демо можно показывать офлайн:")
        print("  OFFLINE=1 uvicorn app.main:app --port 8077")
        print("Проверить: python scripts/warmup_demo.py --verify")

    return failures


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true",
                        help="проверить, что всё работает без сети")
    args = parser.parse_args()
    sys.exit(1 if asyncio.run(warm(args.verify)) else 0)
