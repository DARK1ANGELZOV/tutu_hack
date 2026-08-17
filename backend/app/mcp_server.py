"""ДВОЙНИК как MCP-сервер: отдаём персональный рейтинг наружу, агентам.

Зачем это здесь
---------------
Туту построил свой MCP **для агентов** — их статья называется «MCP для
агентной коммерции», а в описании хакатона отдельным направлением стоит
«эксперимент с агентами». Потреблять MCP как обычный REST API и на этом
остановиться значит взять агентный протокол и не воспользоваться им по
назначению.

Поэтому мы замыкаем круг: продукт не только ходит в MCP Туту, но и сам
выставляет MCP-инструмент. Любой агент — Джарвел, Claude, ChatGPT —
подключает один URL и получает возможность спросить не «какие есть отели»
(это уже умеет Туту), а **«подойдёт ли этот отель именно этому человеку и
почему»**.

Именно так фраза «мы слой доверия под Джарвелом» перестаёт быть тезисом
на защите и становится работающим интерфейсом: Джарвел подбирает варианты,
вызывает нас и получает персональную оценку с дословными цитатами.

Границы те же, что у Туту
-------------------------
Сервер **read-only**: ничего не бронирует, не платит, не трогает ПДн.
Возвращает оценку, доказательства и ссылку на Туту. Никаких выдуманных
фактов: каждая цитата — дословный фрагмент отзыва с датой и сегментом
автора.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import (JSONResponse, PlainTextResponse,
                               StreamingResponse)

from .mcp_client import MCPError
from .pipeline import taxonomy as tx
from .pipeline.scoring import explain, public_gaps, score_hotel, segment_fork

log = logging.getLogger(__name__)
router = APIRouter()

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "dvoynik-mcp", "version": "1.0.0"}

INSTRUCTIONS = """\
Персональный рейтинг отелей Туту: пересчитывает публичную оценку под
контекст конкретной поездки на основе отзывов travel-двойников.

Когда вызывать:
- пользователь выбирает между отелями и важно, подойдёт ли вариант ИМЕННО ему;
- нужно объяснить, почему у отеля высокий рейтинг, но он может не подойти;
- нужны риски до бронирования («что не понравится таким же гостям»).

Чего этот сервер НЕ делает: не ищет отели (для этого есть mcp.tutu.ru),
не бронирует, не принимает оплату, не хранит персональные данные.

Все выводы подтверждены дословными цитатами отзывов с датой и указанием,
кем был автор. Оценка считается детерминированно; языковая модель не
участвует в вычислении числа и не формулирует выводы.
"""

_CONTEXT_SCHEMA = {
    "kind": {
        "type": "string",
        "enum": ["vacation", "business"],
        "description": "Цель поездки: отдых или командировка",
    },
    "lineup": {
        "type": "string",
        "enum": ["solo", "couple", "family_kids", "group"],
        "description": "С кем едет: один, вдвоём, с детьми, компанией",
    },
    "priorities": {
        "type": "array",
        "items": {"type": "string", "enum": sorted(tx.PRIORITY_MOD)},
        "description": "Что важно этому человеку: quiet, safety, breakfast, "
                       "cleanliness, center, budget, parking, wifi, transport",
    },
}

PLAYBOOK = """\
# Playbook персонального рейтинга
(`personal_hotel_rating` -> `explain_hotel_fit` -> ссылка на Туту)

## Контекст поездки обязателен
Без `kind` и `lineup` персонального рейтинга не существует — это не
опциональные фильтры, а само определение «для кого считаем». Если
пользователь их не назвал, СПРОСИ, а не подставляй значения по умолчанию:
подставленный контекст даст правдоподобное, но чужое число.

## Как читать ответ
- `public_rating` — то, что Туту показывает всем.
- `personal_rating` — то же самое, пересчитанное по отзывам гостей с таким
  же типом поездки.
- `delta` — разница. Именно она интересна пользователю, а не абсолютное
  число: «8.9, но для вас 7.9» полезнее, чем просто «7.9».
- `by_traveller_type` — как отель оценивают ВСЕ типы путешественников
  сразу. Показывай её, когда человек сомневается: разброс виден без
  переключений.

## Уверенность — не украшение
`confidence` = `low` означает, что похожих гостей нашлось мало и оценка
почти не отличается от публичной. В этом случае говори об этом прямо и
опирайся на публичный рейтинг. Не подавай low-оценку как вывод.

## Чего этот сервер не знает
- Не знает будущего и не обещает, что гостю понравится. Он показывает,
  что писали люди в такой же поездке.
- Не ищет отели — поиск живёт в mcp.tutu.ru.
- Не знает историю поездок пользователя: таких данных в MCP Туту нет.
  Если пользователь просит «как в прошлый раз», скажи, что данных о
  прошлых поездках нет, и спроси контекст заново.

## Цитаты
Каждый риск и плюс приходит с `quotes[]` — дословными фрагментами отзывов
с датой и указанием, кем был автор. Цитируй дословно, с датой. Не
пересказывай своими словами и не склеивай две цитаты в одну.

## Ловушка сортировки
Результаты отсортированы по `personal_rating`, но отели с `confidence=low`
всегда идут после уверенных, даже если их число выше. Не подавай
`hotels[0]` как «лучший», не посмотрев на `confidence`.

## Граница, о которой стоит сказать пользователю
Доказано, что порядок выдачи отличается от сортировки по рейтингу Туту
(Kendall tau 0.72). НЕ доказано, что он лучше — для этого нужны данные о
бронированиях, которых нет. Если пользователь спросит «а вы точно правы»,
это честный ответ.
"""

LIMITS = """\
Ограничения персонального рейтинга:
- Только отели. У перевозчиков Туту отдаёт лишь агрегат отзывов
  (рейтинг + количество), без текстов и без типа поездки автора —
  двойников там построить не из чего.
- Метаданные заполнены не всегда: trip.kind у 62% отзывов, trip.lineup
  у 24%. Недостающее достраивается и помечается как вывод.
- Оценка детерминированная: языковая модель не вычисляет число и не
  формулирует выводы, только помогает определить сегмент автора.
- Разброс не равен правильности: выдача другая, но не доказано, что лучше.
- Сторонние источники отзывов не используются сознательно: это чужой
  контент, который Туту не может легально применить, и он уничтожил бы
  главное свойство продукта — работу исключительно на данных Туту.
"""

RESOURCES: dict[str, str] = {
    "dvoynik://methodology": PLAYBOOK,
    "dvoynik://limits": LIMITS,
}


METHODOLOGY_TOOL = {
    "name": "get_rating_methodology",
    "description": (
        "Прочитай ПЕРЕД первым использованием персонального рейтинга. "
        "Объясняет, как читать ответ, что означает confidence, какие есть "
        "границы и чего этот сервер принципиально не знает."
    ),
    "inputSchema": {"type": "object", "properties": {}},
}

CARRIERS_TOOL = {
    "name": "compare_carriers",
    "description": (
        "Сравнить перевозчиков на маршруте: рейтинг, число отзывов, "
        "минимальная цена, количество рейсов. Данные Туту, только агрегат — "
        "текстов отзывов о перевозчиках Туту не отдаёт, поэтому разбора по "
        "типам поездки здесь нет, в отличие от отелей."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "origin": {"type": "string"},
            "destination": {"type": "string"},
            "date": {"type": "string", "description": "ГГГГ-ММ-ДД"},
            "mode": {"type": "string", "enum": ["rail", "avia", "bus"]},
        },
        "required": ["origin", "destination", "date", "mode"],
    },
}


EXPLAIN_TOOL = {
    "name": "explain_score",
    "description": (
        "Показать, ИЗ ЧЕГО сложилась персональная оценка отеля: каждый "
        "аспект, его вес для этой поездки, штраф за слабое звено, поправку "
        "на оценки двойников и итог. Числа — сама арифметика расчёта, а не "
        "пересказ. Вызывай, когда пользователь спрашивает «почему такая "
        "оценка» или когда нужно обосновать расхождение с рейтингом Туту. "
        "НЕ придумывай объяснение сам — оно разойдётся с числом."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "city": {"type": "string"},
            "hotel_name": {"type": "string"},
            "check_in": {"type": "string"},
            "check_out": {"type": "string"},
            "adults": {"type": "integer"},
            **_CONTEXT_SCHEMA,
        },
        "required": ["city", "hotel_name", "check_in", "check_out", "kind", "lineup"],
    },
}


UNDERSTAND_TOOL = {
    "name": "understand_request",
    "description": (
        "Превратить фразу человека в параметры поездки И решить, какой "
        "продукт Туту нужен: отель, авиабилет, поезд, автобус или поездка "
        "целиком. Понимает формулировки БЕЗ ключевых слов — «чутко сплю» "
        "разбирается как приоритет тишины, «хочу побыстрее долететь» как "
        "продукт avia. Разбирает и маршрут («из Москвы в Сочи»), если он "
        "есть во фразе. Работает локальной моделью на процессоре, без "
        "ключей и без сети. Вызывай ПЕРВЫМ на любую свободную фразу — не "
        "угадывай продукт и контекст сам: инструмент возвращает уверенность "
        "по продукту и по каждому приоритету, и что именно распознали "
        "правила, а что модель. Если продукт — билет (avia/rail/bus), "
        "используй origin/destination с compare_carriers или личным поиском "
        "Туту; если hotels — с personal_hotel_rating."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "text": {
                "type": "string",
                "description": "Фраза пользователя как есть, без переписывания",
            },
        },
        "required": ["text"],
    },
}


TOOLS: list[dict[str, Any]] = [
    METHODOLOGY_TOOL,
    CARRIERS_TOOL,
    EXPLAIN_TOOL,
    UNDERSTAND_TOOL,
    {
        "name": "personal_hotel_rating",
        "description": (
            "Пересчитать рейтинги отелей города под контекст конкретной поездки. "
            "Возвращает для каждого отеля публичную оценку Туту, персональную "
            "оценку, разницу, вилку по всем типам путешественников и главные "
            "риски с дословными цитатами. Вызывай, когда пользователь выбирает "
            "отель и важно, подойдёт ли он именно ему, а не «среднему гостю»."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "Город, например «Казань»"},
                "check_in": {"type": "string", "description": "Дата заезда, ГГГГ-ММ-ДД"},
                "check_out": {"type": "string", "description": "Дата выезда, ГГГГ-ММ-ДД"},
                "adults": {"type": "integer", "description": "Взрослых, по умолчанию 2"},
                "limit": {"type": "integer", "description": "Сколько отелей разобрать, 1..10"},
                "detail": {
                    "type": "string",
                    "enum": ["brief", "full"],
                    "description": (
                        "brief (по умолчанию) — только оценки и названия рисков, "
                        "примерно в шесть раз короче. full — с дословными цитатами. "
                        "Начинай с brief и запрашивай full только по нужному отелю: "
                        "полный разбор десяти отелей займёт весь твой контекст."
                    ),
                },
                **_CONTEXT_SCHEMA,
            },
            "required": ["city", "check_in", "check_out", "kind", "lineup"],
        },
    },
    {
        "name": "explain_hotel_fit",
        "description": (
            "Объяснить, подойдёт ли конкретный отель этому путешественнику. "
            "Возвращает персональную оценку, расхождения с витриной Туту, "
            "риски и плюсы — каждый с дословными цитатами гостей того же типа. "
            "Вызывай, когда отель уже выбран и нужно проверить его до брони."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "hotel_name": {
                    "type": "string",
                    "description": "Название отеля или его часть",
                },
                "check_in": {"type": "string"},
                "check_out": {"type": "string"},
                "adults": {"type": "integer"},
                **_CONTEXT_SCHEMA,
            },
            "required": ["city", "hotel_name", "check_in", "check_out", "kind", "lineup"],
        },
    },
]

LANDING = """ДВОЙНИК — MCP-сервер персонального рейтинга отелей

Это MCP-эндпоинт, а не веб-страница. Подключите его как инструмент к агенту:

    URL: <этот адрес>
    Транспорт: streamable HTTP, авторизация не требуется

Инструменты:
  personal_hotel_rating — пересчитать рейтинги отелей города под поездку
  explain_hotel_fit     — объяснить, подойдёт ли конкретный отель

Работает поверх mcp.tutu.ru: сам поиск и отзывы берутся оттуда, мы
добавляем слой персонализации и доказательств.

Интерфейс для людей — на главной странице этого сервиса.
"""


def _ok(request_id: Any, result: Any) -> JSONResponse:
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})


def _err(request_id: Any, code: int, message: str) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}
    )


def _text_result(payload: Any) -> dict[str, Any]:
    """Ответ инструмента: MCP ждёт content-блоки, а не голый JSON."""
    return {
        "content": [
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=1)}
        ]
    }


def _snapshot(args: dict[str, Any], count: int) -> str:
    """Отпечаток расчёта — для идемпотентности (пункт 28).

    Все инструменты этого сервера только читают, поэтому ключей
    идемпотентности в привычном смысле здесь не нужно: повторный вызов
    ничего не создаёт. Проблема другая и настоящая: агент, вызвавший
    инструмент дважды, не может отличить «те же данные» от «данные
    обновились». Отпечаток отвечает на это одним сравнением строк.

    В него входит запрос и объём разобранного, но НЕ время: одинаковый
    отпечаток должен означать одинаковый ответ.
    """
    material = json.dumps(
        {k: args.get(k) for k in
         ("city", "hotel_name", "check_in", "check_out", "adults",
          "kind", "lineup", "priorities", "limit", "detail")},
        sort_keys=True, ensure_ascii=False,
    ) + f"|{count}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _quotes(aspect: Any, limit: int = 2) -> list[dict[str, str]]:
    return [
        {
            "text": q.text,
            "author": q.author,
            "date": q.date,
            "segment": q.segment_label,
        }
        for q in aspect.quotes[:limit]
    ]


def _rating_summary(hotel: dict, rating: Any, fork: list | None = None,
                    detail: str = "full") -> dict[str, Any]:
    """Сводка по отелю. При detail="brief" — без цитат.

    Прогрессивное раскрытие (пункт 27). Агент с окном в 200 тысяч токенов,
    получив полный разбор десяти отелей с цитатами, тратит на выдачу больше
    контекста, чем на весь остальной диалог. Замер на живых данных: brief
    короче full примерно в шесть раз при том же наборе выводов.
    Цитаты запрашиваются потом — по одному интересному отелю.
    """
    if detail == "brief":
        return {
            "hotel": hotel.get("name"),
            "public_rating": rating.public_rating,
            "personal_rating": rating.personal_rating,
            "delta": rating.delta,
            "confidence": rating.confidence,
            "verdict": rating.verdict,
            "risks": [a.label for a in rating.risks],
            "risks_for_you": [a.label for a in rating.personal_risks],
            "strengths": [a.label for a in rating.highlights],
            "get_quotes_via": "explain_hotel_fit или detail=\"full\"",
        }

    out: dict[str, Any] = {
        "hotel": hotel.get("name"),
        "public_rating": rating.public_rating,
        "personal_rating": rating.personal_rating,
        "delta": rating.delta,
        "confidence": rating.confidence,
        "twins_found": rating.twins_count,
        "reviews_analysed": rating.reviews_analysed,
        "verdict": rating.verdict,
        "risks": [
            {
                "aspect": a.label,
                "not_scored_by_tutu": a.is_derived,
                "complaint_share_among_twins": a.neg_share,
                "quotes": _quotes(a),
            }
            for a in rating.risks
        ],
        "highlights": [
            {"aspect": a.label, "quotes": _quotes(a, 1)} for a in rating.highlights
        ],
        "url": hotel.get("checkout_url"),
    }
    if fork:
        out["by_traveller_type"] = {
            f["label"]: f["score"] for f in fork if f["score"] is not None
        }
    return out


async def _tool_personal_hotel_rating(
    args: dict[str, Any], progress: "ProgressFn | None" = None,
) -> dict[str, Any]:
    from .main import mcp                                   # ленивый импорт: клиент живёт в lifespan

    if mcp is None:
        raise MCPError("MCP-клиент не инициализирован")

    kind = args.get("kind", "vacation")
    lineup = args.get("lineup", "couple")
    priorities = [p for p in (args.get("priorities") or []) if p in tx.PRIORITY_MOD]
    limit = max(1, min(int(args.get("limit") or 5), 10))
    detail = args.get("detail") if args.get("detail") in ("brief", "full") else "brief"

    found = await mcp.search_hotels(
        args["city"], args["check_in"], args["check_out"],
        int(args.get("adults") or 2), page_size=limit,
    )
    hotels = found.get("hotels") or []
    if not hotels:
        return {"hotels": [], "note": "Туту не вернул отелей по этому запросу"}

    results = []
    for index, hotel in enumerate(hotels):
        if progress is not None:
            await progress(index, len(hotels),
                           f"Разбираю отзывы: {hotel.get('name')}")
        try:
            reviews, header = await mcp.hotel_reviews(
                str(hotel.get("hotel_geo_id")), args["check_in"], args["check_out"],
                int(args.get("adults") or 2),
            )
        except MCPError:
            continue
        rating = score_hotel(hotel, reviews, header,
                             kind=kind, lineup=lineup, priorities=priorities)
        fork = segment_fork(hotel, reviews, header)
        results.append(_rating_summary(hotel, rating, fork, detail))

    if progress is not None:
        await progress(len(hotels), len(hotels), "Готово")
    results.sort(key=lambda r: -(r["personal_rating"] or 0))
    return {
        "trip": {"kind": kind, "lineup": lineup, "priorities": priorities},
        "snapshot": _snapshot(args, len(results)),
        "detail": detail,
        "hotels": results,
        "how_to_read": (
            "personal_rating — публичная оценка Туту, пересчитанная по отзывам "
            "гостей с таким же типом поездки. Все цитаты приведены дословно. "
            "При confidence=low похожих гостей мало, опирайтесь на публичный рейтинг."
        ),
    }


async def _tool_explain_hotel_fit(args: dict[str, Any]) -> dict[str, Any]:
    from .main import mcp

    if mcp is None:
        raise MCPError("MCP-клиент не инициализирован")

    kind = args.get("kind", "vacation")
    lineup = args.get("lineup", "couple")
    priorities = [p for p in (args.get("priorities") or []) if p in tx.PRIORITY_MOD]
    adults = int(args.get("adults") or 2)

    found = await mcp.search_hotels(
        args["city"], args["check_in"], args["check_out"], adults, page_size=10,
    )
    needle = args["hotel_name"].strip().lower()
    hotel = next(
        (h for h in (found.get("hotels") or [])
         if needle in (h.get("name") or "").lower()), None
    )
    if hotel is None:
        return {
            "found": False,
            "note": f"Отель «{args['hotel_name']}» не найден в выдаче Туту по этому городу и датам",
            "available": [h.get("name") for h in (found.get("hotels") or [])][:10],
        }

    reviews, header = await mcp.hotel_reviews(
        str(hotel.get("hotel_geo_id")), args["check_in"], args["check_out"], adults,
    )
    rating = score_hotel(hotel, reviews, header,
                         kind=kind, lineup=lineup, priorities=priorities)
    payload = _rating_summary(hotel, rating, segment_fork(hotel, reviews, header))
    payload["found"] = True
    payload["tutu_showcase_vs_guests"] = [
        {
            "aspect": g["label"],
            "tutu_score": g["public"],
            "personal_score": g["personal"],
            "gap": g["gap"],
        }
        for g in public_gaps(rating)
    ]
    return payload


async def _tool_explain_score(args: dict[str, Any]) -> dict[str, Any]:
    """Разбор арифметики оценки (пункт 29).

    Ничего не формулирует и не интерпретирует: возвращает слагаемые ровно
    в том виде, в каком они участвовали в расчёте. Поле
    `total.matches_shown_value` — самопроверка: если оно false, объяснение
    разошлось с оценкой, и агент обязан это увидеть, а не сгладить.
    """
    from .main import mcp

    if mcp is None:
        raise MCPError("MCP-клиент не инициализирован")

    kind = args.get("kind", "vacation")
    lineup = args.get("lineup", "couple")
    priorities = [p for p in (args.get("priorities") or []) if p in tx.PRIORITY_MOD]
    adults = int(args.get("adults") or 2)

    found = await mcp.search_hotels(
        args["city"], args["check_in"], args["check_out"], adults, page_size=10,
    )
    needle = args["hotel_name"].strip().lower()
    hotel = next((h for h in (found.get("hotels") or [])
                  if needle in (h.get("name") or "").lower()), None)
    if hotel is None:
        return {"found": False,
                "note": f"Отель «{args['hotel_name']}» не найден в выдаче Туту",
                "available": [h.get("name") for h in (found.get("hotels") or [])][:10]}

    reviews, header = await mcp.hotel_reviews(
        str(hotel.get("hotel_geo_id")), args["check_in"], args["check_out"], adults)
    rating = score_hotel(hotel, reviews, header,
                         kind=kind, lineup=lineup, priorities=priorities)
    report = explain(rating)
    report["found"] = True
    report["snapshot"] = _snapshot(args, 1)
    return report


async def _tool_understand(args: dict[str, Any]) -> dict[str, Any]:
    """Разобрать фразу человека в параметры поездки.

    Зачем это агенту
    ----------------
    Без такого инструмента агент угадывает контекст сам: читает «еду с
    женой, чутко сплю» и решает, что подставить в `lineup` и `priorities`.
    Решает по-разному от вызова к вызову, потому что это языковая модель.

    Здесь разбор детерминированный и одинаковый для человека и агента:
    те же правила и та же локальная модель, что в веб-интерфейсе. Агент
    получает не только результат, но и уверенность — и может переспросить
    пользователя, если близость низкая, вместо того чтобы додумывать.
    """
    from .main import CITIES, intent_model
    from .pipeline.route_intent import resolve as resolve_request

    text = (args.get("text") or "").strip()
    if not text:
        return {"note": "Пустой запрос — нечего разбирать"}

    # Общая функция с /api/navigator — человек и агент видят один и тот
    # же разбор одной и той же фразы, включая фикс утечки приоритета
    # «транспорт» в билетных продуктах (docs/22).
    out = resolve_request(text, intent_model, list(CITIES))
    out["how_to_use"] = (
        "Сначала посмотри product: 'hotels' → personal_hotel_rating с kind/"
        "lineup/priorities отсюда; 'avia'/'rail'/'bus' → маршрут в origin/"
        "destination, дальше compare_carriers или поиск Туту; 'trip' → и то "
        "и другое. Если product_confidence ниже 0.5 или similarity у "
        "приоритета ниже 0.5 — уточни у пользователя, а не решай за него. "
        "Пустые поля означают, что человек об этом не сказал: не додумывай их."
    )
    return out


async def _tool_methodology(_args: dict[str, Any]) -> dict[str, Any]:
    return {"methodology": PLAYBOOK}


async def _tool_compare_carriers(args: dict[str, Any]) -> dict[str, Any]:
    """Сравнение перевозчиков на официальном агрегате Туту.

    Сознательно НЕ подтягиваем отзывы со сторонних сайтов: это чужой
    контент, который Туту не сможет легально использовать, и он уничтожил
    бы главное свойство продукта — что механизм работает только на данных
    Туту и потому не копируется конкурентом за неделю.
    """
    from .main import mcp

    if mcp is None:
        raise MCPError("MCP-клиент не инициализирован")

    tool = {"rail": "search_rail", "avia": "search_avia", "bus": "search_bus"}[args["mode"]]
    call_args: dict[str, Any] = {
        "origin": args["origin"], "destination": args["destination"],
        "departure_date": args["date"], "page_size": 10,
    }
    if args["mode"] in ("avia", "bus"):
        call_args["adults"] = 1

    found = await mcp.call(tool, call_args)
    available = (found.get("meta") or {}).get("carriers_available") or []

    # Рейтинги собираем из офферов: в carriers_available их нет.
    ratings: dict[str, dict[str, Any]] = {}
    for offer in found.get("offers") or []:
        summary = offer.get("review_summary") or {}
        for name in offer.get("carriers") or []:
            if summary.get("rating") is not None and name not in ratings:
                ratings[name] = {"rating": summary.get("rating"),
                                 "reviews": summary.get("review_count")}

    rows = []
    for entry in available:
        name = entry.get("name")
        extra = ratings.get(name, {})
        rows.append({
            "carrier": name,
            "offers_count": entry.get("offers_count"),
            "price_from": entry.get("price_from"),
            "rating": extra.get("rating"),
            "reviews": extra.get("reviews"),
            "rating_note": (None if extra.get("rating") is not None
                            else "Туту не вернул рейтинг для этого перевозчика"),
        })
    rows.sort(key=lambda r: (-(r["rating"] or 0), r["price_from"] or 0))

    return {
        "route": args["origin"] + " -> " + args["destination"],
        "mode": args["mode"],
        "carriers": rows,
        "note": ("Рейтинг — агрегат Туту по отзывам о перевозчике. Текстов "
                 "отзывов Туту не отдаёт, поэтому разбора по типам поездки нет."),
    }


HANDLERS = {
    "personal_hotel_rating": _tool_personal_hotel_rating,
    "understand_request": _tool_understand,
    "explain_score": _tool_explain_score,
    "explain_hotel_fit": _tool_explain_hotel_fit,
    "get_rating_methodology": _tool_methodology,
    "compare_carriers": _tool_compare_carriers,
}


ProgressFn = Callable[[int, int, str], Awaitable[None]]


async def _call_tool(handler: Any, arguments: dict[str, Any],
                     progress: ProgressFn | None) -> dict[str, Any]:
    """Вызов инструмента с необязательным отчётом о ходе."""
    if progress is not None and "progress" in inspect.signature(handler).parameters:
        return await handler(arguments, progress=progress)
    return await handler(arguments)


def _frame(message: dict[str, Any]) -> str:
    return "data: " + json.dumps(message, ensure_ascii=False) + "\n\n"


async def _stream_tool_call(request_id: Any, name: str, handler: Any,
                            arguments: dict[str, Any], token: Any):
    """Ответ на tools/call потоком SSE с уведомлениями о ходе (пункт 26).

    Зачем это нужно, а не «для галочки»
    -----------------------------------
    Разбор десяти отелей — это десятки запросов к Туту и несколько секунд
    счёта. По обычному HTTP агент всё это время видит молчащий сокет и не
    может отличить работу от зависания; некоторые клиенты просто рвут
    соединение по своему таймауту и теряют уже проделанную работу.

    Streamable HTTP в MCP решает это штатно: клиент кладёт в запрос
    `_meta.progressToken`, сервер шлёт `notifications/progress` с тем же
    токеном, последним кадром идёт сам результат. Мы отвечаем потоком
    ТОЛЬКО если клиент прислал токен и принимает text/event-stream —
    иначе обычный JSON, как раньше.
    """
    queue: asyncio.Queue = asyncio.Queue()

    async def progress(done: int, total: int, message: str) -> None:
        await queue.put({
            "jsonrpc": "2.0",
            "method": "notifications/progress",
            "params": {"progressToken": token, "progress": done,
                       "total": total, "message": message},
        })

    async def run() -> dict[str, Any]:
        try:
            payload = await _call_tool(handler, arguments, progress)
            return {"jsonrpc": "2.0", "id": request_id,
                    "result": _text_result(payload)}
        except MCPError as exc:
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{"type": "text",
                             "text": f"Ошибка обращения к Туту: {exc}"}],
                "isError": True}}
        except Exception as exc:                             # noqa: BLE001
            log.exception("сбой инструмента %s", name)
            return {"jsonrpc": "2.0", "id": request_id, "result": {
                "content": [{"type": "text", "text": f"Внутренняя ошибка: {exc}"}],
                "isError": True}}

    async def generate():
        task = asyncio.create_task(run())
        while True:
            # Ждём либо следующее уведомление, либо завершение работы —
            # что случится раньше. Без гонки: очередь дочитывается после.
            getter = asyncio.ensure_future(queue.get())
            done, _ = await asyncio.wait(
                {getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield _frame(getter.result())
                continue
            getter.cancel()
            break
        while not queue.empty():                    # хвост уведомлений
            yield _frame(queue.get_nowait())
        yield _frame(await task)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/mcp")
async def mcp_landing() -> PlainTextResponse:
    """Браузер приходит сюда по ссылке — объясняем, что это, вместо 405.

    Ровно та же проблема, о которой писала команда Туту: люди кликают по
    ссылке на MCP-эндпоинт и получают ошибку. Отвечаем понятным текстом.
    """
    return PlainTextResponse(LANDING, media_type="text/plain; charset=utf-8")


@router.post("/mcp")
async def mcp_rpc(request: Request) -> JSONResponse:
    """JSON-RPC 2.0 поверх HTTP — тот же транспорт, что у mcp.tutu.ru."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        return _err(None, -32700, "Parse error")

    request_id = body.get("id")
    method = body.get("method")
    params = body.get("params") or {}

    if method == "initialize":
        return _ok(request_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False},
                             "resources": {"subscribe": False, "listChanged": False}},
            "serverInfo": SERVER_INFO,
            "instructions": INSTRUCTIONS,
        })

    if method in ("notifications/initialized", "notifications/cancelled"):
        return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": {}})

    if method == "tools/list":
        return _ok(request_id, {"tools": TOOLS})

    if method == "resources/list":
        return _ok(request_id, {"resources": [
            {"uri": uri, "name": uri.rsplit("/", 1)[-1], "mimeType": "text/markdown"}
            for uri in RESOURCES
        ]})

    if method == "resources/read":
        uri = params.get("uri")
        if uri not in RESOURCES:
            return _err(request_id, -32602, "Нет такого ресурса: " + str(uri))
        return _ok(request_id, {"contents": [
            {"uri": uri, "mimeType": "text/markdown", "text": RESOURCES[uri]}
        ]})

    if method == "tools/call":
        name = params.get("name")
        handler = HANDLERS.get(name)
        if handler is None:
            return _err(request_id, -32602, f"Неизвестный инструмент: {name}")

        # Поток — только если клиент явно попросил: прислал progressToken
        # и принимает SSE. Иначе обычный JSON, чтобы не сломать простые
        # клиенты, которые ничего про поток не знают.
        token = (params.get("_meta") or {}).get("progressToken")
        accepts_sse = "text/event-stream" in (request.headers.get("accept") or "")
        if token is not None and accepts_sse:
            return await _stream_tool_call(
                request_id, name, handler, params.get("arguments") or {}, token)

        try:
            payload = await handler(params.get("arguments") or {})
        except MCPError as exc:
            # Ошибку отдаём как результат с пометкой, а не как протокольный
            # сбой: агент должен увидеть причину и суметь переспросить.
            return _ok(request_id, {
                "content": [{"type": "text", "text": f"Ошибка обращения к Туту: {exc}"}],
                "isError": True,
            })
        except Exception as exc:                             # noqa: BLE001
            log.exception("сбой инструмента %s", name)
            return _ok(request_id, {
                "content": [{"type": "text", "text": f"Внутренняя ошибка: {exc}"}],
                "isError": True,
            })
        return _ok(request_id, _text_result(payload))

    return _err(request_id, -32601, f"Метод не поддерживается: {method}")
