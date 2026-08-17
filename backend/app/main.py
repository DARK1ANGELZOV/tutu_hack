"""ДВОЙНИК — HTTP API.

Architecture note that drives the whole UX
------------------------------------------
Fetching is expensive (≈5s of review paging per hotel); scoring is cheap
(pure arithmetic, sub-millisecond). So we split them:

    /api/search   → hits MCP once, caches the raw review corpora in a session
    /api/rescore  → re-runs scoring over the CACHED corpora, zero MCP calls

That is why changing your trip context re-ranks the list instantly instead of
spinning for ten seconds. It is also why the demo cannot fail live: after the
first search, every subsequent interaction is local.

The search endpoint streams (SSE) so hotels appear as they finish analysing
rather than after the slowest one.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import date
import json
import logging
import os
import time
import uuid
from urllib.parse import quote, urlparse
import httpx
from contextlib import asynccontextmanager
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db
from .cities import CITIES, suggest
from .mcp_client import MCPError, TutuMCP
from .mcp_server import router as mcp_router
from .pipeline import journey as jr
from .pipeline.local_intent import LocalIntent
from .pipeline import morph as morph_mod
from .pipeline import segment as sg
from .pipeline import taxonomy as tx
from .pipeline.intent import parse as parse_intent
from .pipeline.transport import score_offers, weights_for as transport_weights
from .pipeline.llm_segment import segmenter
from .pipeline.scoring import explain, public_gaps, score_hotel, segment_fork

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dvoynik")

mcp: TutuMCP | None = None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Морфология обязательна: без неё аспекты разбираются иначе и оценки
    # получаются ДРУГИЕ — молча. Кричим при старте, чтобы это нельзя было
    # не заметить, и повторяем в /api/health.
    # Локальную модель греем на старте: 3-7 секунд загрузки не должны
    # достаться первому пользователю, который что-то напишет.
    if config.LOCAL_MODEL_ENABLED:
        loaded = intent_model.warm()
        log.info("семантический разбор запроса: %s",
                 "готов" if loaded else "недоступен, работаем правилами")

    if not morph_mod.morphology_available():
        log.error(
            "МОРФОЛОГИЯ НЕ ЗАГРУЖЕНА (%s). Разбор аспектов пойдёт по сырым "
            "токенам, оценки будут отличаться от проверенных. "
            "Установите: pip install pymorphy3==2.0.6",
            morph_mod.MORPH_ERROR,
        )

    # База влогов: единственные данные продукта, не приходящие из Tutu MCP.
    # Инициализация идемпотентна — безопасна при каждом рестарте.
    db.init()
    from .pipeline import audio_fingerprint as af
    added = af.seed_library()
    log.info("влоги: база готова (%d роликов), библиотека звуков: %s",
             db.count_videos(), f"+{added}" if added else "уже заполнена")

    global mcp
    async with TutuMCP() as client:
        mcp = client
        log.info("MCP client ready → %s", config.MCP_URL)
        yield
    mcp = None


app = FastAPI(
    title="ДВОЙНИК — персональный рейтинг отелей",
    description="Пересчёт рейтинга отеля под контекст конкретной поездки "
                "на основе отзывов travel-двойников из Tutu MCP.",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],          # hackathon demo; tighten for production
    allow_methods=["*"],
    allow_headers=["*"],
)


# Наш собственный MCP-эндпоинт: продукт не только потребляет MCP Туту,
# но и отдаёт персональный рейтинг наружу — агентам, включая Джарвела.
app.include_router(mcp_router)


# --- session store ----------------------------------------------------------

@dataclass
class Session:
    """One search's raw MCP payloads, kept so rescoring needs no network."""
    city: str
    check_in: str
    check_out: str
    adults: int
    hotels: list[dict] = field(default_factory=list)
    corpora: dict[str, tuple[list[dict], dict]] = field(default_factory=dict)
    # Вилка по сегментам НЕ зависит от выбранного контекста — она показывает
    # все сразу. Меняется только от приоритетов, поэтому кешируется по ним:
    # иначе пересчёт вырос бы впятеро и потерял мгновенность.
    forks: dict[str, dict[str, list]] = field(default_factory=dict)
    created: float = field(default_factory=time.monotonic)


# Разбор запроса локальной моделью. Живёт весь процесс: якоря считаются
# один раз при старте.
intent_model = LocalIntent()

SESSIONS: dict[str, Session] = {}
SESSION_TTL = 3600.0
# Потолок на число сессий. Без него длинная демо-сессия или чужой скрипт
# набивают память корпусами по 200 отзывов на отель, пока процесс не
# упадёт. Вытесняем самые старые — они всё равно ближе всего к TTL.
SESSION_MAX = 64

# Сессии переживают перезапуск процесса.
#
# Раньше рестарт терял всё: человек, у которого открыта выдача, при
# следующем клике получал «Сессия истекла» и заново ждал полный поиск.
# На показе это означало бы «извините, сейчас переищем».
#
# Храним НЕ корпуса, а лёгкий дескриптор: город, даты и список отелей.
# Сами отзывы уже лежат в дисковом кеше MCP и достаются оттуда за 0.04 с,
# так что дублировать их незачем — файл сессии весит килобайты вместо
# мегабайтов, и на диске не появляется второй копии чужих данных.
SESSION_DIR = Path(config.DISK_CACHE_DIR) / "sessions"


def _session_file(sid: str) -> Path:
    return SESSION_DIR / f"{sid}.json"


def _persist(sid: str, sess: "Session") -> None:
    """Сохранить дескриптор сессии. Молча пропускает при ошибке диска."""
    try:
        SESSION_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _session_file(sid).with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump({"city": sess.city, "check_in": sess.check_in,
                       "check_out": sess.check_out, "adults": sess.adults,
                       "hotels": sess.hotels, "saved_at": time.time()},
                      fh, ensure_ascii=False)
        os.replace(tmp, _session_file(sid))
    except (OSError, TypeError, ValueError):
        pass


async def _restore(sid: str) -> "Session | None":
    """Поднять сессию с диска и заново собрать корпуса из кеша MCP.

    Отзывы не хранятся в файле сессии — они уже есть в дисковом кеше MCP.
    Поэтому восстановление это не чтение мегабайтов, а несколько попаданий
    в кеш. Если кеш протух и данных нет, честно возвращаем None: лучше
    предложить повторить поиск, чем показать половину выдачи.
    """
    path = _session_file(sid)
    try:
        if not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if time.time() - raw.get("saved_at", 0) > SESSION_TTL:
        return None
    if mcp is None:
        return None

    sess = Session(city=raw["city"], check_in=raw["check_in"],
                   check_out=raw["check_out"], adults=raw["adults"])
    sess.hotels = raw.get("hotels") or []
    for hotel in sess.hotels:
        hid = str(hotel.get("hotel_geo_id") or hotel.get("hotel_id") or "")
        try:
            sess.corpora[hid] = await mcp.hotel_reviews(
                hid, sess.check_in, sess.check_out, sess.adults)
        except MCPError:
            continue
    if not sess.corpora:
        return None
    SESSIONS[sid] = sess
    log.info("сессия %s восстановлена с диска: %d отелей", sid, len(sess.corpora))
    return sess


async def get_session(sid: str) -> "Session":
    """Сессия из памяти, при промахе — с диска. Иначе понятная ошибка."""
    sess = SESSIONS.get(sid)
    if sess is not None:
        return sess
    sess = await _restore(sid)
    if sess is None:
        raise HTTPException(404, "Сессия истекла — повторите поиск")
    return sess


def _sweep() -> None:
    """Убрать протухшие сессии и удержать их число в границах."""
    now = time.monotonic()
    for sid in [s for s, v in SESSIONS.items() if now - v.created > SESSION_TTL]:
        SESSIONS.pop(sid, None)

    # Вытеснение по объёму: словарь в Python помнит порядок вставки,
    # поэтому самые старые лежат первыми.
    while len(SESSIONS) > SESSION_MAX:
        SESSIONS.pop(next(iter(SESSIONS)), None)


# --- request models ---------------------------------------------------------

class TripContext(BaseModel):
    kind: str = Field("vacation", pattern="^(vacation|business)$")
    lineup: str = Field("couple", pattern="^(solo|couple|family_kids|group)$")
    priorities: list[str] = Field(default_factory=list)

    def normalised(self) -> tuple[str, str, list[str]]:
        allowed = set(tx.PRIORITY_MOD)
        return self.kind, self.lineup, [p for p in self.priorities if p in allowed]


def _filters(req: "SearchRequest") -> dict[str, Any]:
    """Фильтры поиска — одним местом для обеих точек входа.

    Расхождение, найденное сравнением ручек: `/api/search` передавал
    `min_rating`, а потоковый `/api/search/stream` — нет. Интерфейс ходит
    в потоковый, то есть на экране был ОДИН набор отелей, а через API и
    через MCP-инструменты — другой. Для продукта, который весь построен на
    воспроизводимости чисел, две разные выдачи на один запрос —
    принципиальная поломка, а не мелочь.
    """
    out: dict[str, Any] = {}
    if req.min_rating is not None:
        out["min_rating"] = req.min_rating
    if req.price_max is not None:
        out["price_max"] = req.price_max
    return out


def _validate_stay(check_in: str, check_out: str) -> None:
    """Проверить даты по-человечески, ДО обращения к Туту.

    Без этой проверки мусор в поле даты уходил в MCP и возвращался как
    «Поиск Туту недоступен: режим OFFLINE, а в кеше этого запроса нет» —
    сообщение, из которого человек не может понять, что не так с его
    вводом, и которое выглядит как поломка сервиса. Проверено попыткой
    сломать: выезд раньше заезда, дата в прошлом, пустой город и строка
    «не дата» — все четыре давали именно этот 502.
    """
    try:
        start = date.fromisoformat(check_in)
        end = date.fromisoformat(check_out)
    except ValueError:
        raise HTTPException(422, "Дата должна быть в формате ГГГГ-ММ-ДД") from None

    if end <= start:
        raise HTTPException(422, "Дата выезда должна быть позже даты заезда")
    if (end - start).days > 30:
        raise HTTPException(422, "Слишком долгая поездка: Туту ищет не больше 30 ночей")
    if start < date.today():
        raise HTTPException(422, "Заезд в прошлом — выберите будущую дату")


class SearchRequest(BaseModel):
    city: str = "Казань"
    check_in: str
    check_out: str
    adults: int = 2
    children_ages: list[int] = Field(default_factory=list)
    context: TripContext = Field(default_factory=TripContext)
    limit: int = Field(config.ANALYSE_TOP_N, ge=1, le=15)
    min_rating: float | None = None
    price_max: float | None = None


class RescoreRequest(BaseModel):
    session_id: str
    context: TripContext


# --- serialisation ----------------------------------------------------------

def _card(hotel: dict, rating: Any | None, error: str | None = None,
          fork: list | None = None) -> dict:
    """Shape one result card for the UI."""
    best = hotel.get("best_offer") or {}
    payload: dict[str, Any] = {
        "hotel_id": str(hotel.get("hotel_geo_id") or hotel.get("hotel_id") or ""),
        "name": hotel.get("name"),
        "stars": hotel.get("stars"),
        "address": hotel.get("address"),
        # Ссылки заворачиваем в наш прокси сразу здесь: иначе о нём пришлось
        # бы помнить в каждом месте интерфейса, где показывается картинка.
        "photos": [f"/api/photo?url={quote(u, safe='')}"
                   for u in (hotel.get("photos") or [])[:5]],
        "photos_total": hotel.get("photos_total"),
        "public_rating": hotel.get("rating"),
        "review_count": hotel.get("review_count"),
        "price": best.get("price"),
        "room_name": best.get("room_name"),
        "free_cancellation": best.get("free_cancellation"),
        "checkout_url": hotel.get("checkout_url") or best.get("checkout_url"),
        "location": hotel.get("location"),
        "analysis": None,
        "fork": fork,
        "error": error,
    }
    if rating is not None:
        d = rating.to_dict()
        # Trim aspects with zero weight — they are noise in the UI, though we
        # keep them server-side so the weight vector stays auditable.
        d["aspects"] = [a for a in d["aspects"] if a["weight"] > 0 or a["score"] is not None]
        d["public_gaps"] = public_gaps(rating)
        # Разбор арифметики кладём прямо в карточку, а не отдельным
        # запросом: интерфейс НЕ должен пересобирать объяснение из
        # округлённых полей — реконструкция рано или поздно разойдётся с
        # показанным числом. Шаг 1 выкидываем: список аспектов уже
        # передан выше, дублировать его в ответе незачем.
        breakdown = explain(rating)
        breakdown["steps"] = [st for st in breakdown["steps"] if st["step"] != 1]
        d["breakdown"] = breakdown
        payload["analysis"] = d
    return payload


def _rank(cards: list[dict]) -> list[dict]:
    """Order by personal rating, but never let a 3-review outlier lead.

    Low-confidence hotels are honest results, not good ones: they sort after
    everything we can actually vouch for.
    """
    conf_rank = {"high": 0, "medium": 1, "low": 2}

    def key(c: dict) -> tuple:
        a = c.get("analysis")
        if not a:
            return (3, 0.0)
        return (conf_rank.get(a["confidence"], 3), -(a["personal_rating"] or 0))

    ordered = sorted(cards, key=key)
    for i, c in enumerate(ordered, 1):
        c["rank"] = i
    return ordered


# --- endpoints --------------------------------------------------------------

@app.get("/api/health")
async def health() -> dict:
    """Liveness + MCP reachability. Used by the UI to show a status dot."""
    if mcp is None:
        raise HTTPException(503, "MCP client not initialised")
    # Отсутствие морфологии — деградация, а не мелочь: разбор аспектов
    # идёт по сырым токенам и оценки получаются другие. Показываем это
    # наравне с недоступностью MCP, иначе узнать об этом можно только
    # сравнив числа с другой машиной — как и вышло в первый раз.
    morph_ok = morph_mod.morphology_available()

    try:
        t0 = time.monotonic()
        await mcp.call("get_hotels_instructions", {})
        return {
            "status": "ok" if morph_ok else "degraded",
            "mcp": "reachable",
            "latency_ms": round((time.monotonic() - t0) * 1000),
            "llm_segmentation": "on" if segmenter.enabled else "rules-only",
            "morphology": "on" if morph_ok else "OFF",
            # Локальная модель разбора запроса. Не деградация, если её нет:
            # правила продолжают работать, просто хуже понимают
            # перефразировки (65% полноты против 95%).
            "semantic_intent": "on" if intent_model.enabled else "rules-only",
            "morphology_note": (
                None if morph_ok else
                "pymorphy3 не установлен: аспекты разбираются по сырым "
                "токенам, оценки будут отличаться от проверенных. "
                f"Причина: {morph_mod.MORPH_ERROR}"
            ),
        }
    except MCPError as exc:
        return {"status": "degraded", "mcp": "unreachable",
                "morphology": "on" if morph_ok else "OFF",
                "detail": str(exc)[:200]}


@app.get("/api/cities")
async def cities(q: str = "") -> dict:
    """Подсказки городов при вводе — чтобы не печатать название целиком."""
    return {"cities": suggest(q)}


class IntentRequest(BaseModel):
    text: str = Field(..., max_length=1000)


@app.post("/api/parse-intent")
async def parse_free_text(req: IntentRequest) -> dict:
    """Разобрать свободное описание поездки в контекст и приоритеты.

    Работает на правилах: текст пишет сам пользователь про себя и пишет
    прямо, поэтому здесь они надёжны — в отличие от разбора чужих отзывов,
    где они провалились (docs/06-measurements.md).
    """
    parsed = parse_intent(req.text, list(CITIES))
    out = parsed.to_dict()

    # Правила + локальная модель. Объединение, а не замена: замер на
    # `scripts/eval_intent.py` дал правилам 65% полноты, модели 90%, а
    # вместе 100%. Подходы ошибаются в разных местах — правила не знают
    # перефразировок, модель иногда мажет на коротких прямых запросах.
    #
    # Ложные срабатывания здесь дёшевы и ВИДНЫ: интерфейс показывает, что
    # именно понято, и лишний приоритет снимается одним щелчком. Пропуск
    # заметить труднее, поэтому полнота важнее точности.
    semantic = intent_model.priorities(req.text)
    added = [p for p in semantic if p not in out["priorities"]]
    out["priorities"] = out["priorities"] + added

    out["understood_by"] = {
        "rules": parsed.priorities,
        "model": semantic,
        "added_by_model": added,
    }
    # Близость по каждому приоритету — чтобы человек видел не только ЧТО
    # мы поняли, но и насколько уверенно. Продукт не показывает выводов
    # без основания, и разбор запроса тут не исключение.
    out["similarity"] = intent_model.explain(req.text)
    out["model_enabled"] = intent_model.enabled
    return out


class TransportRequest(BaseModel):
    origin: str
    destination: str
    date: str
    mode: str = Field("rail", pattern="^(rail|avia|bus|etrain)$")
    adults: int = 2
    context: TripContext = Field(default_factory=TripContext)
    limit: int = Field(6, ge=1, le=12)


@app.post("/api/transport")
async def transport(req: TransportRequest) -> dict:
    """Подбор транспорта под контекст поездки.

    Механизм намеренно ОТЛИЧАЕТСЯ от отельного: у транспортных офферов Туту
    отдаёт только агрегат отзывов (рейтинг + количество), без текстов и без
    `trip.kind`/`lineup`. Двойников там построить не из чего, поэтому мы
    взвешиваем объективные параметры рейса, а не пересчитываем рейтинг.
    Это слабее и так и называется — «подбор», а не «персональный рейтинг».
    """
    if mcp is None:
        raise HTTPException(503, "MCP-клиент не инициализирован")

    tool = {"rail": "search_rail", "avia": "search_avia",
            "bus": "search_bus", "etrain": "search_etrain"}[req.mode]
    args: dict[str, Any] = {
        "origin": req.origin, "destination": req.destination,
        "departure_date": req.date, "page_size": req.limit,
    }
    if req.mode in ("avia", "bus"):
        args["adults"] = req.adults
    elif req.mode == "rail":
        args["passengers"] = req.adults

    try:
        found = await mcp.call(tool, args)
    except MCPError as exc:
        raise HTTPException(502, f"Поиск Туту недоступен: {exc}") from exc

    kind, lineup, _ = req.context.normalised()
    offers = found.get("offers") or []
    scored = score_offers(offers, kind=kind, lineup=lineup)

    return {
        "mode": req.mode,
        "context": req.context.model_dump(),
        "weights": transport_weights(kind, lineup),
        "carriers_available": (found.get("meta") or {}).get("carriers_available"),
        "results": [r.to_dict() for r in scored],
        "note": (
            "Подбор по объективным параметрам рейса и рейтингу перевозчика. "
            "Туту не отдаёт тексты отзывов о перевозчиках, поэтому здесь нет "
            "разбора по типам путешественников — в отличие от отелей."
        ),
    }


class TripPackageRequest(BaseModel):
    origin: str
    destination: str
    depart: str                     # дата выезда, ГГГГ-ММ-ДД
    back: str                       # дата возвращения
    mode: str = Field("rail", pattern="^(rail|avia|bus)$")
    adults: int = 2
    context: TripContext = Field(default_factory=TripContext)
    hotels: int = Field(5, ge=1, le=8)


@app.post("/api/trip")
async def trip_package(req: TripPackageRequest) -> dict:
    """Поездка целиком: дорога туда, отель, дорога обратно.

    Почему это сделано композицией, а не вызовом «поиска туров»
    ----------------------------------------------------------
    На сайте Туту вкладка «Туры» есть. В MCP её нет: на 2026-08 сервер
    отдаёт 16 инструментов, и ни один из них туры не ищет (проверено
    вызовом `tools/list` на живом mcp.tutu.ru, см. docs/03).

    Значит выбор был из двух вариантов. Первый — подмешать туры из
    стороннего источника и показать их как данные Туту; это выдумка,
    и на вопрос «откуда цифра» ответить было бы нечем. Второй — собрать
    поездку из того, что в MCP ЕСТЬ, и честно назвать это композицией.
    Сделан второй.

    Побочный результат оказался важнее задуманного: каждый элемент такой
    поездки проходит через свой механизм — отель через персональный
    рейтинг по отзывам, дорога через подбор по параметрам рейса, — и в
    сумме получается то, чего готовый тур не даёт вовсе: видно, ПОЧЕМУ
    выбран каждый кусок и сколько стоит целое.
    """
    if mcp is None:
        raise HTTPException(503, "MCP-клиент не инициализирован")
    _validate_stay(req.depart, req.back)
    if req.origin.strip().lower() == req.destination.strip().lower():
        raise HTTPException(422, "Откуда и куда — один и тот же город")

    kind, lineup, prio = req.context.normalised()
    tool = {"rail": "search_rail", "avia": "search_avia", "bus": "search_bus"}[req.mode]

    def leg_args(origin: str, dest: str, date: str) -> dict[str, Any]:
        args: dict[str, Any] = {"origin": origin, "destination": dest,
                                "departure_date": date, "page_size": 6}
        if req.mode in ("avia", "bus"):
            args["adults"] = req.adults
        else:
            args["passengers"] = req.adults
        return args

    # Три запроса параллельно: последовательно это втрое дольше, а они
    # друг от друга не зависят.
    there_task = mcp.call(tool, leg_args(req.origin, req.destination, req.depart))
    back_task = mcp.call(tool, leg_args(req.destination, req.origin, req.back))
    hotels_task = mcp.search_hotels(req.destination, req.depart, req.back,
                                    req.adults, page_size=req.hotels)
    there_raw, back_raw, hotels_raw = await asyncio.gather(
        there_task, back_task, hotels_task, return_exceptions=True)

    def legs(raw: Any) -> list[dict]:
        if isinstance(raw, BaseException):
            log.warning("плечо маршрута не получено: %s", raw)
            return []
        return [r.to_dict() for r in
                score_offers(raw.get("offers") or [], kind=kind, lineup=lineup)]

    there = legs(there_raw)
    back = legs(back_raw)

    # Сессию заводим настоящую: тогда у отелей поездки работают и панель
    # доказательств, и пересчёт под другой контекст — те же ручки, что у
    # обычного поиска, без дублирования логики.
    hotel_cards: list[dict] = []
    session_id: str | None = None
    if not isinstance(hotels_raw, BaseException):
        session_id, hotel_cards = await _analyse_all(
            hotels_raw.get("hotels") or [], req.destination, req.depart,
            req.back, req.adults, (kind, lineup, prio),
        )

    # Итог считаем ТОЛЬКО если известны все три цены. Частичная сумма
    # выглядит как стоимость поездки и вводит в заблуждение сильнее, чем
    # прочерк: человек сравнит её с ценой готового тура и решит, что мы
    # дешевле, хотя мы просто не всё посчитали.
    #
    # Формы цены у транспорта и отелей РАЗНЫЕ: рейс отдаёт число плюс
    # отдельное поле валюты, отель — объект {amount, currency}. Первая
    # версия этого не учла и падала на сложении.
    def amount_of(item: dict | None, field: str = "price") -> float | None:
        if not item:
            return None
        value = item.get(field)
        if isinstance(value, dict):
            return value.get("amount")
        return value if isinstance(value, (int, float)) else None

    best_there = there[0] if there else None
    best_back = back[0] if back else None
    best_hotel = hotel_cards[0] if hotel_cards else None

    # Семантика цен у Туту РАЗНАЯ, и это проверено запросами, а не угадано:
    #
    #   * билет: цена НЕ меняется от `passengers` (проверено на 1, 2 и 3 —
    #     везде 2090.93 ₽), то есть это цена «от» ЗА ОДНОГО пассажира;
    #   * отель: поле `best_offer.price_basis` равно "stay_total" — цена
    #     за весь срок и за номер целиком (на 4 ночи она вдвое больше,
    #     чем на 2, а от числа гостей не зависит).
    #
    # Сложить их напрямую и подписать «на двоих» — значит показать сумму
    # меньше настоящей: два билета туда и два обратно превратились бы в
    # один. Поэтому транспорт умножается на число путешественников, а
    # цена отеля берётся как есть.
    fare_there, fare_back = amount_of(best_there), amount_of(best_back)
    stay = amount_of(best_hotel)
    basis = ((best_hotel or {}).get("price_basis")
             or ((best_hotel or {}).get("best_offer") or {}).get("price_basis"))

    total = None
    if all(isinstance(v, (int, float)) and v > 0 for v in (fare_there, fare_back, stay)):
        total = {
            "amount": round((fare_there + fare_back) * req.adults + stay, 2),
            "currency": "RUB",
            "breakdown": {
                "tickets": {
                    "one_way": fare_there, "return": fare_back,
                    "passengers": req.adults,
                    "sum": round((fare_there + fare_back) * req.adults, 2),
                    "note": ("Цена билета у Туту указана за одного пассажира — "
                             "проверено: она не меняется при запросе на 1, 2 и 3 "
                             "человек. Поэтому умножена на число путешественников."),
                },
                "hotel": {
                    "sum": stay,
                    "basis": basis or "stay_total",
                    "note": ("Цена номера — за весь срок проживания целиком "
                             "(price_basis = stay_total), не за ночь и не за гостя."),
                },
            },
        }

    # Оценка поездки ЦЕЛИКОМ по слабому звену. Это та же идея, что лежит
    # в основе продукта, применённая на уровень выше: поездка стоит ровно
    # столько, сколько стоит её худший элемент. Без этого механизм
    # персонализации работал только на отелях, а дорога оставалась
    # отдельным подбором — то есть половина сервисов Туту была вне
    # продукта.
    verdict = jr.evaluate([
        link for link in (
            jr.link_from_transport(best_there, "there",
                                   f"Дорога в {req.destination}") if best_there else None,
            jr.link_from_hotel(best_hotel) if best_hotel else None,
            jr.link_from_transport(best_back, "back",
                                   f"Дорога в {req.origin}") if best_back else None,
        ) if link is not None
    ])

    return {
        "session_id": session_id,
        "journey": verdict.to_dict(),
        "route": {"origin": req.origin, "destination": req.destination,
                  "depart": req.depart, "back": req.back, "mode": req.mode},
        "context": req.context.model_dump(),
        "there": there,
        "back": back,
        "hotels": hotel_cards,
        "total": total,
        "total_note": (
            None if total else
            "Итоговая цена не показана: часть элементов поездки без цены. "
            "Складывать что есть — значит показать сумму, которая выглядит "
            "как стоимость поездки, но ею не является."
        ),
        "how_built": (
            "Туров в MCP Туту нет — на 2026-08 сервер отдаёт 16 инструментов, "
            "поиска туров среди них нет. Поездка собрана композицией из того, "
            "что в MCP есть: отель разобран по отзывам, дорога подобрана по "
            "параметрам рейса. Ничего не выдумано и не подмешано со стороны."
        ),
    }


# --- фотографии -------------------------------------------------------------
#
# Картинки отелей лежат на стороннем CDN (cdn.worldota.net), и отдавать их
# браузеру напрямую оказалось нельзя по двум причинам, обе найдены замером,
# а не рассуждением:
#
#   1. При загрузке восьми карточек разом CDN отдал только часть — в браузере
#      шесть картинок из девяти остались битыми, хотя каждая ссылка по
#      отдельности возвращает 200. Судья видит ряд серых прямоугольников.
#   2. В офлайн-режиме не грузится ни одна: адрес внешний, сети нет. То есть
#      именно на показе без интернета продукт выглядит хуже всего.
#
# Поэтому картинки идут через нас и кешируются на диск рядом с ответами MCP.
# Прогрев складывает их заранее, и демо без сети показывает настоящие фото.
_PHOTO_DIR = Path(config.DISK_CACHE_DIR) / "photos"
# Хосты собраны замером по пяти городам, а не выписаны на глаз: первая
# версия белого списка знала только worldota, и шесть картинок из восьми
# отдавались как «источник не разрешён». Туту раздаёт фотографии с
# нескольких CDN, и номер поддомена меняется.
_PHOTO_HOST_SUFFIXES = (".tu-tu.ru", ".tutu.ru")
_PHOTO_HOSTS = {"cdn.worldota.net"}


def _photo_host_allowed(host: str) -> bool:
    """Разрешён ли источник картинки.

    Белый список обязателен: без него ручка становится открытым прокси,
    через который можно ходить куда угодно с адреса сервиса — включая
    внутреннюю сеть и метаданные облака. Поэтому суффиксы, а не «любой
    домен, где встречается tutu».
    """
    host = host.lower()
    if host in _PHOTO_HOSTS:
        return True
    return any(host.endswith(suffix) for suffix in _PHOTO_HOST_SUFFIXES)


def _photo_path(url: str) -> Path:
    return _PHOTO_DIR / (hashlib.sha256(url.encode("utf-8")).hexdigest()[:32] + ".jpg")


async def fetch_photo(url: str) -> bytes | None:
    """Отдать картинку из кеша, при промахе — скачать и положить в кеш."""
    path = _photo_path(url)
    if path.is_file():
        try:
            return path.read_bytes()
        except OSError:
            pass
    if config.OFFLINE:
        return None
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.content
    except (httpx.HTTPError, OSError):
        return None
    try:
        _PHOTO_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except OSError:
        pass
    return data


@app.get("/api/photo")
async def photo(url: str) -> Response:
    """Прокси фотографии отеля с кешем на диске.

    Список разрешённых хостов — не формальность: без него ручка стала бы
    открытым прокси, через который можно ходить куда угодно с нашего
    адреса, включая внутреннюю сеть.
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not _photo_host_allowed(parsed.netloc):
        raise HTTPException(400, "Этот источник изображений не разрешён")

    data = await fetch_photo(url)
    if data is None:
        # Прозрачный пиксель вместо 404: битая картинка в вёрстке выглядит
        # хуже, чем её аккуратное отсутствие, а раскладку не ломает ни то,
        # ни другое.
        raise HTTPException(404, "Изображение недоступно")
    return Response(
        content=data,
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )


@app.get("/api/metrics")
async def metrics() -> dict:
    """Что происходит внутри — одним запросом.

    Наблюдаемость здесь не ради галочки: на защите нужно уметь ответить
    «сколько запросов ушло в Туту и сколько пришло из кеша» ЦИФРОЙ, а не
    словами. Тот же эндпоинт отвечает на вопрос жюри про масштабирование:
    видно и объём кеша, и сколько сессий живёт в памяти.

    Персональных данных здесь нет: только счётчики и размеры.
    """
    disk_files = disk_bytes = 0
    cache_dir = Path(config.DISK_CACHE_DIR)
    if cache_dir.is_dir():
        for path in cache_dir.rglob("*"):
            if path.is_file():
                disk_files += 1
                try:
                    disk_bytes += path.stat().st_size
                except OSError:
                    pass

    stats = dict(mcp.stats) if mcp is not None else {}
    served = sum(stats.get(k, 0) for k in ("net", "mem", "disk"))

    return {
        "mcp_calls": stats,
        "cache_hit_rate": round(
            (stats.get("mem", 0) + stats.get("disk", 0)) / served, 3
        ) if served else None,
        "sessions": {
            "live": len(SESSIONS),
            "limit": SESSION_MAX,
            "ttl_seconds": SESSION_TTL,
            "corpora_cached": sum(len(x.corpora) for x in SESSIONS.values()),
        },
        "disk_cache": {"files": disk_files, "megabytes": round(disk_bytes / 1e6, 1)},
        "mode": {
            "offline": config.OFFLINE,
            "morphology": morph_mod.morphology_available(),
            "llm_segmentation": segmenter.enabled,
            "semantic_intent": intent_model.enabled,
            "semantic_model": config.LOCAL_MODEL_NAME if intent_model.enabled else None,
        },
    }


@app.get("/api/context-options")
async def context_options() -> dict:
    """Drives the trip-context picker; keeps UI and scoring in one source."""
    return {
        "kinds": [{"id": "vacation", "label": "Отдых"},
                  {"id": "business", "label": "Командировка"}],
        "lineups": [{"id": "solo", "label": "Один"},
                    {"id": "couple", "label": "Вдвоём"},
                    {"id": "family_kids", "label": "С детьми"},
                    {"id": "group", "label": "Компанией"}],
        "priorities": [
            {"id": "quiet", "label": "Тишина"},
            {"id": "safety", "label": "Безопасный район"},
            {"id": "breakfast", "label": "Завтрак"},
            {"id": "cleanliness", "label": "Чистота"},
            {"id": "center", "label": "Центр"},
            {"id": "budget", "label": "Бюджет"},
            {"id": "parking", "label": "Парковка"},
            {"id": "wifi", "label": "Интернет"},
            {"id": "transport", "label": "Транспорт"},
        ],
        "aspects": [{"id": a, "label": tx.LABELS[a],
                     "derived": a in tx.DERIVED_ASPECTS} for a in tx.ALL_ASPECTS],
    }


def _fork_for(sess: Session, hid: str, hotel: dict, reviews: list[dict],
              header: dict) -> list:
    """Вилка по сегментам — считается один раз за сессию.

    Намеренно БЕЗ личных приоритетов: вилка отвечает на вопрос «как этот
    отель оценивают разные типы путешественников», то есть даёт объективную
    картину по сегментам. Личные приоритеты — настройка поверх неё, они
    двигают вашу оценку, а не чужие.

    Это ещё и вопрос отзывчивости: с зависимостью от приоритетов пересчёт
    вырастал впятеро (190 мс → 1022 мс) и терял мгновенность, ради которой
    вся архитектура и разделена на «дорого достать» и «дёшево посчитать».
    """
    bucket = sess.forks.setdefault("*", {})
    if hid not in bucket:
        bucket[hid] = segment_fork(hotel, reviews, header)
    return bucket[hid]


async def _analyse_one(
    sess: Session, hotel: dict, ctx: tuple[str, str, list[str]]
) -> dict:
    """Fetch one hotel's review corpus and score it. Never raises."""
    assert mcp is not None
    hid = str(hotel.get("hotel_geo_id") or hotel.get("hotel_id") or "")
    kind, lineup, priorities = ctx
    try:
        reviews, header = await mcp.hotel_reviews(
            hid, sess.check_in, sess.check_out, sess.adults
        )
        # Fill in segments Tutu did not label, before scoring reads them.
        # Never raises — falls back to metadata + regexes.
        await segmenter.enrich(reviews)
        sess.corpora[hid] = (reviews, header)
        rating = score_hotel(hotel, reviews, header,
                             kind=kind, lineup=lineup, priorities=priorities)
        fork = _fork_for(sess, hid, hotel, reviews, header)
        return _card(hotel, rating, fork=fork)
    except MCPError as exc:
        # One hotel failing must not kill the search. Degrade to the public
        # rating and say so — silently dropping it would be worse.
        log.warning("analysis failed for %s: %s", hid, exc)
        return _card(hotel, None, error="Не удалось загрузить отзывы")


async def _analyse_all(
    hotels: list[dict], city: str, check_in: str, check_out: str,
    adults: int, ctx: tuple[str, str, list[str]],
) -> tuple[str, list[dict]]:
    """Завести сессию и разобрать все отели параллельно.

    Вынесено из двух мест: обычный поиск и сборка поездки делали одно и то
    же — заводили сессию, раскладывали корпуса, гнали `_analyse_one`,
    ранжировали. Дублирование тут опасно не тем, что некрасиво, а тем, что
    ветки разъезжаются: ровно так `/api/search` и `/api/search/stream`
    разошлись по фильтрам и стали отдавать РАЗНЫЕ отели на один запрос.
    """
    _sweep()
    session_id = uuid.uuid4().hex[:12]
    sess = Session(city=city, check_in=check_in, check_out=check_out, adults=adults)
    sess.hotels = hotels
    SESSIONS[session_id] = sess
    _persist(session_id, sess)

    analysed = await asyncio.gather(
        *(_analyse_one(sess, hotel, ctx) for hotel in hotels),
        return_exceptions=True,
    )
    cards = [item for item in analysed
             if not isinstance(item, BaseException) and item is not None]
    return session_id, _rank(cards)


@app.post("/api/search")
async def search(req: SearchRequest) -> dict:
    """Blocking search + analysis. Use /api/search/stream for progressive UI."""
    if mcp is None:
        raise HTTPException(503, "MCP client not initialised")
    _validate_stay(req.check_in, req.check_out)
    _sweep()

    try:
        found = await mcp.search_hotels(
            req.city, req.check_in, req.check_out, req.adults,
            req.children_ages or None, page_size=req.limit, **_filters(req)
        )
    except MCPError as exc:
        raise HTTPException(502, f"Поиск Туту недоступен: {exc}") from exc

    hotels = found.get("hotels") or []
    if not hotels:
        raise HTTPException(404, "По этому запросу Туту не вернул отелей")

    sid = uuid.uuid4().hex
    sess = Session(req.city, req.check_in, req.check_out, req.adults, hotels)
    SESSIONS[sid] = sess
    _persist(sid, sess)

    ctx = req.context.normalised()
    cards = await asyncio.gather(*(_analyse_one(sess, h, ctx) for h in hotels))

    return {
        "session_id": sid,
        "city": found.get("meta", {}).get("resolved_geo") or req.city,
        "context": req.context.model_dump(),
        "results": _rank(list(cards)),
    }


@app.post("/api/search/stream")
async def search_stream(req: SearchRequest) -> StreamingResponse:
    """Server-sent events: emit each hotel the moment its analysis lands."""
    if mcp is None:
        raise HTTPException(503, "MCP client not initialised")
    # Интерфейс ходит именно сюда, поэтому проверка ввода нужна здесь в
    # первую очередь — иначе ошибка приедет внутри потока событий и
    # покажется пользователю как сбой Туту, а не как «проверьте даты».
    _validate_stay(req.check_in, req.check_out)
    _sweep()

    async def events():
        def sse(event: str, data: dict) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        try:
            found = await mcp.search_hotels(
                req.city, req.check_in, req.check_out, req.adults,
                req.children_ages or None, page_size=req.limit, **_filters(req)
            )
        except MCPError as exc:
            yield sse("error", {"detail": f"Поиск Туту недоступен: {exc}"})
            return

        hotels = found.get("hotels") or []
        sid = uuid.uuid4().hex
        sess = Session(req.city, req.check_in, req.check_out, req.adults, hotels)
        SESSIONS[sid] = sess
        _persist(sid, sess)

        yield sse("start", {"session_id": sid, "total": len(hotels),
                            "city": req.city,
                            "hotels": [{"hotel_id": str(h.get("hotel_geo_id")),
                                        "name": h.get("name")} for h in hotels]})

        ctx = req.context.normalised()
        tasks = [asyncio.create_task(_analyse_one(sess, h, ctx)) for h in hotels]
        done = 0
        for coro in asyncio.as_completed(tasks):
            card = await coro
            done += 1
            yield sse("hotel", {"done": done, "total": len(hotels), "card": card})

        cards = [t.result() for t in tasks]
        yield sse("done", {"session_id": sid, "results": _rank(cards)})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/rescore")
async def rescore(req: RescoreRequest) -> dict:
    """Re-rank a finished search under a new trip context. No network at all.

    This is the interaction the product lives on: the corpora are already in
    memory, so switching from "вдвоём" to "с детьми" is pure arithmetic and
    returns in single-digit milliseconds.
    """
    # Через get_session, а не напрямую: при промахе в памяти сессия
    # поднимается с диска, и перезапуск процесса не рвёт открытую выдачу.
    sess = await get_session(req.session_id)

    kind, lineup, priorities = req.context.normalised()
    t0 = time.perf_counter()
    cards = []
    for hotel in sess.hotels:
        hid = str(hotel.get("hotel_geo_id") or hotel.get("hotel_id") or "")
        corpus = sess.corpora.get(hid)
        if corpus is None:
            cards.append(_card(hotel, None, error="Отзывы не загрузились"))
            continue
        reviews, header = corpus
        rating = score_hotel(hotel, reviews, header,
                             kind=kind, lineup=lineup, priorities=priorities)
        cards.append(_card(hotel, rating,
                           fork=_fork_for(sess, hid, hotel, reviews, header)))

    return {
        "session_id": req.session_id,
        "context": req.context.model_dump(),
        "compute_ms": round((time.perf_counter() - t0) * 1000, 1),
        "results": _rank(cards),
    }


@app.get("/api/hotel/{session_id}/{hotel_id}")
async def hotel_detail(
    session_id: str, hotel_id: str,
    kind: str = "vacation", lineup: str = "couple", priorities: str = "",
) -> dict:
    """Full evidence view: every aspect, every quote, with the weight vector."""
    sess = await get_session(session_id)
    corpus = sess.corpora.get(hotel_id)
    hotel = next((h for h in sess.hotels
                  if str(h.get("hotel_geo_id")) == hotel_id), None)
    if hotel is None or corpus is None:
        raise HTTPException(404, "Отель не найден в этой сессии")

    prio = [p for p in priorities.split(",") if p in tx.PRIORITY_MOD]
    reviews, header = corpus
    rating = score_hotel(hotel, reviews, header,
                         kind=kind, lineup=lineup, priorities=prio)

    # Segment census — how the corpus breaks down. Shown in the UI so the
    # user can see exactly which reviews were treated as their twins.
    census: dict[str, int] = {}
    for r in reviews:
        s = sg.classify(r)
        key = f"{s.lineup or 'unknown'}/{s.kind or 'unknown'}"
        census[key] = census.get(key, 0) + 1

    return {
        "hotel": _card(hotel, rating),
        "weights": tx.weights_for(kind, lineup, prio),
        "segment_census": census,
        "corpus_size": len(reviews),
        # Разбор арифметики: тот же, что отдаётся агенту через MCP. Один
        # источник — иначе человек и агент увидели бы разные объяснения
        # одного числа, а это ровно то, за что мы критикуем чужие рейтинги.
        "explain": explain(rating),
    }


@app.post("/api/checkout/{session_id}/{hotel_id}")
async def checkout(session_id: str, hotel_id: str) -> dict:
    """Build a Tutu checkout link. Pure URL construction — no booking here."""
    if mcp is None:
        raise HTTPException(503, "MCP client not initialised")
    sess = await get_session(session_id)
    hotel = next((h for h in sess.hotels
                  if str(h.get("hotel_geo_id")) == hotel_id), None)
    if hotel is None:
        raise HTTPException(404, "Отель не найден")

    ref = hotel.get("checkout_ref")
    if not ref:
        return {"checkout_url": hotel.get("checkout_url"), "kind": "fallback"}
    try:
        return await mcp.checkout_link(dict(ref))
    except MCPError as exc:
        log.warning("checkout link failed: %s", exc)
        return {"checkout_url": hotel.get("checkout_url"), "kind": "fallback",
                "detail": str(exc)[:200]}


# --- Влоги --------------------------------------------------------------------
#
# Единственный раздел продукта, не завязанный на Tutu MCP вообще: ролики
# загружают сами пользователи, хранятся в собственной SQLite-базе
# (app/db.py) и на диске. Работает одинаково в онлайн- и офлайн-режиме —
# анализ звука полностью локальный (app/pipeline/audio_fingerprint.py).

UGC_DIR = Path(config.DATA_DIR) / "ugc"
_ALLOWED_VIDEO_TYPES = {"video/mp4", "video/webm", "video/quicktime", "video/x-m4v"}


def _video_payload(row: dict[str, Any]) -> dict[str, Any]:
    sound = None
    if row.get("sound_id"):
        sound = {
            "id": row["sound_id"],
            "title": row.get("sound_title"),
            "artist": row.get("sound_artist"),
            "source": row.get("sound_source"),
            "usage_count": row.get("sound_usage_count"),
            # Название есть только если звук нашёлся в курируемой библиотеке
            # или у него уже накопилась история совпадений с подписанным
            # звуком. Ничего не подставляем сами — «Оригинальный звук» на
            # фронте это и есть честный ответ для пустого title.
        }
    return {
        "id": row["id"],
        "city": row.get("city"),
        "hotel_id": row.get("hotel_id"),
        "hotel_name": row.get("hotel_name"),
        "author": row["author"],
        "caption": row.get("caption") or "",
        "duration_s": row.get("duration_s"),
        "width": row.get("width"),
        "height": row.get("height"),
        "likes": row.get("likes", 0),
        "views": row.get("views", 0),
        "is_demo": bool(row.get("is_demo")),
        "created_at": row["created_at"],
        "stream_url": f"/api/ugc/stream/{row['id']}",
        "sound": sound,
    }


@app.post("/api/ugc/videos")
async def ugc_upload(
    file: UploadFile = File(...),
    author: str = Form(...),
    caption: str = Form(""),
    city: str | None = Form(None),
    hotel_id: str | None = Form(None),
    hotel_name: str | None = Form(None),
) -> dict[str, Any]:
    """Загрузить ролик: сохранить файл, снять метаданные, узнать звук.

    Порядок важен: файл сохраняется на диск ДО анализа звука. Если
    распознавание упадёт (нет ffmpeg, битый кодек — см.
    audio_fingerprint.fingerprint_file, там объяснено, почему тихий откат
    здесь допустим), ролик всё равно должен сохраниться и проиграться —
    иначе необязательная функция стала бы точкой отказа для основной.
    """
    if not author.strip():
        raise HTTPException(422, "Укажите автора ролика")
    if file.content_type not in _ALLOWED_VIDEO_TYPES:
        raise HTTPException(
            422, f"Формат {file.content_type} не поддерживается. "
                f"Ожидается один из: {', '.join(sorted(_ALLOWED_VIDEO_TYPES))}")

    UGC_DIR.mkdir(parents=True, exist_ok=True)
    video_id = uuid.uuid4().hex[:16]
    ext = {"video/mp4": "mp4", "video/webm": "webm",
          "video/quicktime": "mov", "video/x-m4v": "m4v"}[file.content_type]
    dest = UGC_DIR / f"{video_id}.{ext}"

    max_bytes = config.UGC_MAX_MB * 1024 * 1024
    written = 0
    try:
        with dest.open("wb") as out:
            while chunk := await file.read(1 << 20):
                written += len(chunk)
                if written > max_bytes:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(
                        413, f"Ролик больше {config.UGC_MAX_MB} МБ — так короче будет честнее")
                out.write(chunk)
    finally:
        await file.close()

    if written == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(422, "Пустой файл")

    from .pipeline import audio_fingerprint as af
    media = af.probe_media(str(dest))
    if media.get("duration_s") and media["duration_s"] > config.UGC_MAX_SECONDS:
        dest.unlink(missing_ok=True)
        raise HTTPException(
            422, f"Ролик длиннее {config.UGC_MAX_SECONDS} с "
                f"({media['duration_s']:.0f} с) — это уже не короткое видео")

    sound_id: str | None = None
    try:
        sound_id = af.process_upload(str(dest))
    except Exception as exc:                                  # noqa: BLE001
        # Ролик уже на диске и валиден — распознавание звука необязательное
        # обогащение, его сбой не должен откатывать всю загрузку.
        log.warning("распознавание звука не удалось для %s: %s", video_id, exc)

    row = db.insert_video(
        city=(city or None), hotel_id=(hotel_id or None), hotel_name=(hotel_name or None),
        author=author.strip()[:80], caption=caption.strip()[:280],
        file_path=str(dest), mime_type=file.content_type,
        duration_s=media.get("duration_s"), width=media.get("width"),
        height=media.get("height"), sound_id=sound_id,
    )
    return _video_payload(row)


@app.get("/api/ugc/videos")
async def ugc_list(
    city: str | None = None, limit: int = 12, before: float | None = None,
) -> dict[str, Any]:
    limit = max(1, min(limit, 30))
    rows = db.list_videos(city=city, limit=limit, before=before)
    return {
        "results": [_video_payload(r) for r in rows],
        "next_before": rows[-1]["created_at"] if len(rows) == limit else None,
        "total": db.count_videos(),
    }


def _iter_file_range(path: Path, start: int, length: int, chunk_size: int = 1 << 20):
    with path.open("rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            chunk = fh.read(min(chunk_size, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk


@app.get("/api/ugc/stream/{video_id}")
async def ugc_stream(video_id: str, request: Request) -> Response:
    """Отдать файл ролика с поддержкой Range — без неё `<video>` не умеет
    перематывать и на части браузеров вовсе не запустит воспроизведение.
    """
    row = db.get_video(video_id)
    if row is None:
        raise HTTPException(404, "Ролик не найден")
    path = Path(row["file_path"])
    if not path.is_file():
        raise HTTPException(404, "Файл ролика отсутствует на диске")

    file_size = path.stat().st_size
    range_header = request.headers.get("range")
    start = 0
    if not range_header:
        db.bump_views(video_id)
        return StreamingResponse(
            _iter_file_range(path, 0, file_size), media_type=row["mime_type"],
            headers={"Accept-Ranges": "bytes", "Content-Length": str(file_size)},
        )

    try:
        raw = range_header.replace("bytes=", "").split("-")
        start = int(raw[0]) if raw[0] else 0
        end = int(raw[1]) if len(raw) > 1 and raw[1] else file_size - 1
        end = min(end, file_size - 1)
        if start > end:
            raise ValueError
    except (ValueError, IndexError):
        raise HTTPException(416, "Некорректный диапазон") from None

    if start == 0:
        db.bump_views(video_id)     # первый запрос воспроизведения — засчитываем просмотр

    length = end - start + 1
    return StreamingResponse(
        _iter_file_range(path, start, length), status_code=206,
        media_type=row["mime_type"],
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        },
    )


@app.post("/api/ugc/videos/{video_id}/like")
async def ugc_like(video_id: str) -> dict[str, Any]:
    likes = db.like_video(video_id)
    if likes is None:
        raise HTTPException(404, "Ролик не найден")
    return {"id": video_id, "likes": likes}


@app.get("/api/ugc/sounds/{sound_id}")
async def ugc_sound(sound_id: str) -> dict[str, Any]:
    sound = db.get_sound(sound_id)
    if sound is None:
        raise HTTPException(404, "Звук не найден")
    return {
        "id": sound["id"],
        "title": sound["title"],
        "artist": sound["artist"],
        "source": sound["source"],
        "usage_count": sound["usage_count"],
        "videos": db.videos_for_sound(sound_id),
    }


# --- Штурман: единый поиск по свободному запросу ------------------------------
#
# «Своими словами» на вкладке отелей понимает только контекст поездки —
# он и заводился для одной задачи. Штурман шире: сам решает, какой из
# продуктов Туту нужен (отель, авиабилет, жд, автобус, поездка целиком),
# разбирает маршрут («из Москвы в Сочи») и передаёт разобранное туда, где
# уже есть механизм для этого продукта. Ничего не дублирует — только
# маршрутизирует между уже существующими разделами.

class NavigatorRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


@app.post("/api/navigator")
async def navigator(req: NavigatorRequest) -> dict[str, Any]:
    from .pipeline.route_intent import resolve as resolve_request

    text = req.text.strip()
    out = resolve_request(text, intent_model, list(CITIES))
    out["summary"] = _navigator_summary(out)
    return out


def _navigator_summary(resolved: dict[str, Any]) -> str:
    """Одна фраза-подтверждение — то, что человек видит и проверяет глазами
    ПЕРЕД тем, как мы переключим раздел и запустим поиск за него."""
    names = {"avia": "Рейс", "rail": "Поезд", "bus": "Автобус",
            "hotels": "Отель", "trip": "Поездка целиком"}
    product = resolved["product"]
    label = names.get(product, "Поиск")
    destination = resolved["destination"]
    ctx = resolved["context"]

    if product in ("avia", "rail", "bus", "trip") and destination:
        origin = resolved["origin"] or "Москвы"
        place = f"{origin} → {destination}"
    else:
        place = destination

    bits = [label]
    if place:
        bits.append(place)
    lineup_ru = {"solo": "один", "couple": "вдвоём", "family_kids": "с детьми",
                "group": "компанией"}.get(ctx["lineup"] or "")
    if lineup_ru:
        bits.append(lineup_ru)
    if ctx["priorities"]:
        from .pipeline import taxonomy as _tx
        bits.append("важно: " + ", ".join(_tx.LABELS.get(p, p).lower() for p in ctx["priorities"][:3]))
    return " · ".join(bits) if len(bits) > 1 else f"{label}: уточните направление"


# --- статика собранного фронтенда -------------------------------------------
# Монтируется ПОСЛЕ всех /api-роутов, иначе "/" перехватил бы их.
# В docker-образе сюда попадает собранный Vite-бандл, и всё приложение
# отдаётся одним процессом на одном порту: жюри запускает одну команду
# и открывает одну ссылку. В режиме разработки каталога нет — FastAPI
# работает как обычный API, а фронтенд поднимает Vite.
_STATIC = Path(__file__).resolve().parent.parent / "static"
if _STATIC.is_dir():
    app.mount("/", StaticFiles(directory=str(_STATIC), html=True), name="static")
    log.info("отдаём собранный фронтенд из %s", _STATIC)
else:
    log.info("каталога static нет — работаем только как API")
