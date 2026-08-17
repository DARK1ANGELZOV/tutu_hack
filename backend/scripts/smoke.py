# -*- coding: utf-8 -*-
"""Сквозная проверка живого сервера: все разделы, все ручки, оба интерфейса.

Зачем отдельный скрипт
----------------------
Модульные тесты проверяют функции. Они не поймают того, что ломается чаще
всего перед показом: непрогретый ключ кеша, разошедшиеся формы данных,
раздел, который работает онлайн и падает офлайн. Всё это находится только
обращением к поднятому серверу.

Так были найдены три настоящих дефекта, каждый из которых убил бы демо:

* `min_rating=7` против `7.0` — ключи кеша расходились, офлайн-поиск падал;
* путь агента (MCP-сервер) вообще не прогревался — веб работал, агент нет;
* цена билета складывалась как «за всех», хотя Туту отдаёт её за одного:
  на маршруте Москва → Казань это давало 27 198 ₽ вместо 31 797 ₽.

Запуск
------
    python scripts/smoke.py                     # против localhost:8077
    python scripts/smoke.py --base http://…     # против другого адреса

Код возврата — число провалов, поэтому годится для CI и для проверки
за минуту до выхода на сцену.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

CTX = {"kind": "vacation", "lineup": "couple", "priorities": ["quiet"]}
CITY, CHECK_IN, CHECK_OUT = "Казань", "2026-09-12", "2026-09-14"


class Checker:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.passed = 0
        self.failed = 0

    # -- транспорт -----------------------------------------------------------

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        url = self.base + path
        if params:
            # Кириллицу в query обязательно кодировать: без этого urllib
            # падает на ascii, а браузер — нет, и расхождение выглядит
            # как ошибка сервера, которой нет.
            url += "?" + urllib.parse.urlencode(params)
        with urllib.request.urlopen(url, timeout=120) as resp:
            return json.loads(resp.read().decode())

    def post(self, path: str, body: dict, headers: dict | None = None) -> str:
        head = {"Content-Type": "application/json"}
        head.update(headers or {})
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=head,
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            return resp.read().decode()

    def json_post(self, path: str, body: dict) -> Any:
        return json.loads(self.post(path, body))

    def tool(self, name: str, args: dict, *, headers: dict | None = None,
             meta: dict | None = None) -> str:
        params: dict[str, Any] = {"name": name, "arguments": args}
        if meta:
            params["_meta"] = meta
        return self.post("/mcp", {"jsonrpc": "2.0", "id": 1,
                                  "method": "tools/call", "params": params}, headers)

    def tool_payload(self, name: str, args: dict) -> Any:
        body = json.loads(self.tool(name, args))["result"]
        text = body["content"][0]["text"]
        if body.get("isError"):
            raise AssertionError(text)
        return json.loads(text)

    # -- механика ------------------------------------------------------------

    def check(self, name: str, fn: Callable[[], str]) -> None:
        started = time.time()
        try:
            detail = fn()
        except Exception as exc:                             # noqa: BLE001
            self.failed += 1
            print(f"  ✗ {name:32} {type(exc).__name__}: {exc}")
            return
        self.passed += 1
        print(f"  ✓ {name:32} {detail}   [{time.time() - started:.2f}s]")


def run(base: str) -> int:
    c = Checker(base)
    state: dict[str, Any] = {}

    print(f"Проверка {base}\n\n-- веб-интерфейс --")

    c.check("здоровье", lambda: c.get("/api/health")["status"])
    c.check("подсказка городов",
            lambda: ", ".join(c.get("/api/cities", {"q": "каз"})["cities"][:3]))
    c.check("параметры контекста",
            lambda: f'{len(c.get("/api/context-options")["priorities"])} приоритетов')

    def search() -> str:
        data = c.json_post("/api/search", {
            "city": CITY, "check_in": CHECK_IN, "check_out": CHECK_OUT,
            "adults": 2, "limit": 8, "min_rating": 7, "context": CTX})
        state["search"] = data
        assert data["results"], "выдача пустая"
        # Главный инвариант продукта: объяснение обязано сходиться с числом.
        broken = [x["name"] for x in data["results"]
                  if x.get("analysis")
                  and not x["analysis"]["breakdown"]["total"]["matches_shown_value"]]
        assert not broken, f"разбор разошёлся с оценкой: {broken}"
        return f'{len(data["results"])} отелей, все разборы сходятся'

    c.check("поиск отелей", search)

    def rescore() -> str:
        before = [x["name"] for x in state["search"]["results"]]
        data = c.json_post("/api/rescore", {
            "session_id": state["search"]["session_id"],
            "context": {"kind": "business", "lineup": "solo", "priorities": []}})
        after = [x["name"] for x in data["results"]]
        moved = sum(1 for a, b in zip(before, after) if a != b)
        return (f'{data.get("compute_ms")} мс, позиций изменилось {moved}'
                if moved else f'{data.get("compute_ms")} мс, порядок не изменился')

    c.check("пересчёт под контекст", rescore)

    def detail() -> str:
        hid = state["search"]["results"][0]["hotel_id"]
        data = c.get(f'/api/hotel/{state["search"]["session_id"]}/{hid}',
                     {"kind": "vacation", "lineup": "couple"})
        assert data["explain"]["total"]["matches_shown_value"], \
            "разбор в деталях не сходится с оценкой"
        return f'{data["corpus_size"]} отзывов, {len(data["segment_census"])} сегментов'

    c.check("детали и доказательства", detail)
    c.check("разбор свободного текста", lambda: c.json_post(
        "/api/parse-intent",
        {"text": "едем с детьми в Казань, важно чтобы было тихо"})["lineup"])

    def semantic() -> str:
        """Фраза БЕЗ единого словарного слова — правила тут бессильны."""
        data = c.json_post("/api/parse-intent",
                           {"text": "приеду на своей машине, её надо где-то оставить"})
        if not data.get("model_enabled"):
            return "модель выключена — работают только правила"
        got = data.get("understood_by", {})
        assert "parking" in data["priorities"], f"не понято: {data['priorities']}"
        assert "parking" in got.get("added_by_model", []), (
            "приоритет пришёл не от модели — значит проверка ничего не проверяет"
        )
        return f'«своей машине» → parking, добавила модель'

    c.check("семантический разбор", semantic)

    for mode, origin, dest in (("rail", "Москва", "Казань"),
                               ("avia", "Москва", "Сочи"),
                               ("bus", "Москва", "Тула")):
        c.check(f"транспорт: {mode}", lambda m=mode, o=origin, d=dest: (
            f'{len(c.json_post("/api/transport", {"origin": o, "destination": d, "date": CHECK_IN, "mode": m, "limit": 6, "context": CTX})["results"])} вариантов'
        ))

    def trip() -> str:
        data = c.json_post("/api/trip", {
            "origin": "Москва", "destination": CITY, "depart": CHECK_IN,
            "back": CHECK_OUT, "mode": "rail", "adults": 2, "hotels": 5,
            "context": CTX})
        total = data["total"]
        assert total, data["total_note"]
        parts = total["breakdown"]
        summed = parts["tickets"]["sum"] + parts["hotel"]["sum"]
        assert abs(summed - total["amount"]) < 0.01, "итог не равен сумме частей"
        return f'{round(total["amount"])} ₽, отелей {len(data["hotels"])}'

    c.check("поездка целиком", trip)

    print("\n-- Влоги --")

    c.check("лента", lambda: f'{c.get("/api/ugc/videos", {"limit": "5"})["total"]} роликов всего')

    def sound_grouping() -> str:
        feed = c.get("/api/ugc/videos", {"limit": "10"})
        grouped = [v for v in feed["results"] if v.get("sound") and v["sound"]["usage_count"] and v["sound"]["usage_count"] > 1]
        assert grouped, "ни один звук не сгруппирован — сидировали ли демо-контент? (scripts/seed_ugc_demo.py)"
        return f'звук «{grouped[0]["sound"]["title"] or "без названия"}» используют {grouped[0]["sound"]["usage_count"]} роликов'

    c.check("группировка звука", sound_grouping)

    def stream_range() -> str:
        feed = c.get("/api/ugc/videos", {"limit": "1"})
        assert feed["results"], "лента пуста — нечем проверить стриминг"
        vid = feed["results"][0]["id"]
        import urllib.request
        req = urllib.request.Request(c.base + f"/api/ugc/stream/{vid}",
                                     headers={"Range": "bytes=0-99"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            assert resp.status == 206, resp.status
            assert len(resp.read()) == 100
        return "Range-запрос вернул 206, 100 байт"

    c.check("потоковая отдача (Range)", stream_range)

    print("\n-- Штурман --")

    def navigator_avia() -> str:
        r = c.json_post("/api/navigator", {"text": "хочу самолётом из Москвы в Сочи"})
        assert r["product"] == "avia", r["product"]
        assert r["origin"] == "Москва" and r["destination"] == "Сочи"
        assert "transport" not in r["context"]["priorities"], (
            "приоритет транспорта просочился в билетный продукт")
        return r["summary"]

    c.check("маршрут + продукт", navigator_avia)

    print("\n-- MCP-сервер для агентов --")

    c.check("tools/list", lambda: ", ".join(
        t["name"] for t in json.loads(
            c.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        )["result"]["tools"]))

    base_args = {"city": CITY, "check_in": CHECK_IN, "check_out": CHECK_OUT,
                 "kind": "vacation", "lineup": "couple", "limit": 5}

    def disclosure() -> str:
        brief = c.tool("personal_hotel_rating", dict(base_args, detail="brief"))
        full = c.tool("personal_hotel_rating", dict(base_args, detail="full"))
        assert len(full) > len(brief), "brief не короче full"
        return f'brief {len(brief)}, full {len(full)} — короче в {len(full)/len(brief):.1f} раза'

    c.check("прогрессивное раскрытие", disclosure)

    def idempotent() -> str:
        one = c.tool_payload("personal_hotel_rating", dict(base_args, detail="brief"))
        two = c.tool_payload("personal_hotel_rating", dict(base_args, detail="brief"))
        assert one["snapshot"] == two["snapshot"], "отпечаток нестабилен"
        return f'отпечаток {one["snapshot"]} стабилен'

    c.check("идемпотентность", idempotent)

    def explain() -> str:
        top = c.tool_payload("personal_hotel_rating",
                             dict(base_args, detail="brief"))["hotels"][0]["hotel"]
        report = c.tool_payload("explain_score", {
            "city": CITY, "hotel_name": top, "check_in": CHECK_IN,
            "check_out": CHECK_OUT, "kind": "vacation", "lineup": "couple"})
        assert report["total"]["matches_shown_value"], "объяснение разошлось с числом"
        return f'{top}: {report["personal_rating"]}, сумма шагов сходится'

    c.check("explain_score", explain)

    def streaming() -> str:
        raw = c.tool("personal_hotel_rating", base_args,
                     headers={"Accept": "text/event-stream"},
                     meta={"progressToken": "smoke"})
        frames = [json.loads(l[5:]) for l in raw.splitlines() if l.startswith("data:")]
        progress = [f for f in frames if f.get("method") == "notifications/progress"]
        assert progress, "уведомлений о ходе не пришло"
        assert "result" in frames[-1], "последним кадром пришёл не результат"
        return f'{len(frames)} кадров, из них {len(progress)} о ходе'

    c.check("стриминг прогресса", streaming)
    c.check("методология", lambda:
            f'{len(c.tool_payload("get_rating_methodology", {})["methodology"])} символов')
    c.check("сравнение перевозчиков", lambda:
            f'{len(c.tool_payload("compare_carriers", {"origin": "Москва", "destination": CITY, "date": CHECK_IN, "mode": "rail"})["carriers"])} перевозчиков')

    print(f"\nИТОГ: пройдено {c.passed}, провалено {c.failed}")
    if c.failed:
        print("Демо в таком виде показывать нельзя.")
    return c.failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8077")
    sys.exit(run(parser.parse_args().base))
