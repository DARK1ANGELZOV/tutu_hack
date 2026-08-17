"""Async client for the Tutu MCP server (JSON-RPC 2.0 over streamable HTTP).

Deliberately dependency-light: MCP here is a stateless request/response
protocol, so a full SDK session would buy us nothing but failure modes.

Behaviours that matter on stage:
  * tolerates both `application/json` and `text/event-stream` replies
  * turns MCP tool-level errors into a typed exception instead of a dict
    that silently poisons the pipeline
  * in-process TTL cache, so re-ranking the same city is instant
  * bounded concurrency, so we never trip Tutu's rate limiter
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import httpx

from . import config

log = logging.getLogger(__name__)


class MCPError(RuntimeError):
    """A tool call failed — transport, protocol, or tool-level."""


class _DiskCache:
    """Кеш ответов MCP на диске.

    Ключ — хеш от имени инструмента и аргументов, значение — распакованный
    ответ. Переживает перезапуск процесса: повторный прогон демо не ждёт
    сеть, а в режиме OFFLINE приложение работает вообще без интернета.
    """

    def __init__(self, directory: str, ttl: float) -> None:
        self._dir = Path(directory)
        self._ttl = ttl
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._ok = True
        except OSError as exc:                       # noqa: BLE001
            log.warning("дисковый кеш недоступен (%s) — работаем без него", exc)
            self._ok = False

    def _path(self, key: str) -> Path:
        return self._dir / (hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".json")

    def get(self, key: str, ignore_ttl: bool = False) -> Any | None:
        if not self._ok:
            return None
        path = self._path(key)
        try:
            if not path.is_file():
                return None
            if not ignore_ttl and time.time() - path.stat().st_mtime > self._ttl:
                return None
            with path.open(encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, key: str, value: Any) -> None:
        if not self._ok:
            return
        try:
            # Пишем через временный файл: прерванная запись не оставит
            # битый JSON, который потом молча сломает загрузку.
            tmp = self._path(key).with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                json.dump(value, fh, ensure_ascii=False)
            os.replace(tmp, self._path(key))
        except (OSError, TypeError, ValueError):
            pass


def _parse_body(raw: str) -> dict[str, Any]:
    """MCP may answer as plain JSON or as an SSE frame. Accept both."""
    text = raw.lstrip()
    if text.startswith(("event:", "data:")):
        for line in text.splitlines():
            if line.startswith("data:"):
                text = line[5:].strip()
                break
    return json.loads(text)


class TutuMCP:
    def __init__(self, url: str = config.MCP_URL) -> None:
        self._url = url
        self._client: httpx.AsyncClient | None = None
        self._sem = asyncio.Semaphore(config.MCP_CONCURRENCY)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._disk = (
            _DiskCache(config.DISK_CACHE_DIR, config.DISK_CACHE_TTL)
            if config.DISK_CACHE else None
        )
        self.stats = {"net": 0, "mem": 0, "disk": 0}

    async def __aenter__(self) -> "TutuMCP":
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(config.MCP_SLOW_TIMEOUT),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            },
        )
        return self

    async def __aexit__(self, *_exc: object) -> None:
        if self._client:
            await self._client.aclose()

    # -- plumbing ------------------------------------------------------------

    async def _rpc(self, method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        """Один вызов JSON-RPC с повторами на временных сбоях.

        Повторы добавлены не «на всякий случай», а по наблюдению: во время
        сквозной проверки mcp.tutu.ru дважды ответил 503 на совершенно
        исправные запросы, соседние при этом прошли. Апстрим иногда
        отказывает, и без повтора инструмент падает у пользователя на
        ровном месте.

        Повторяем ТОЛЬКО то, что осмысленно повторять:
          * 5xx — сбой на стороне сервера, запрос корректен;
          * таймаут и обрыв соединения — сеть.
        Ошибки 4xx не повторяем: запрос неправильный, и десять одинаковых
        неправильных запросов правильным его не сделают.

        Все инструменты Туту, которые мы вызываем, читающие — повтор
        ничего не создаёт дважды и побочных эффектов не имеет.
        """
        if self._client is None:  # pragma: no cover - misuse guard
            raise MCPError("TutuMCP used outside its async context manager")

        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last: Exception | None = None

        for attempt in range(config.MCP_RETRIES + 1):
            try:
                resp = await self._client.post(self._url, json=payload, timeout=timeout)
                resp.raise_for_status()
                break
            except httpx.HTTPStatusError as exc:
                last = exc
                if exc.response.status_code < 500:
                    raise MCPError(f"{method} transport failure: {exc}") from exc
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
            except httpx.HTTPError as exc:
                raise MCPError(f"{method} transport failure: {exc}") from exc

            if attempt == config.MCP_RETRIES:
                raise MCPError(
                    f"{method}: Туту не ответил за {attempt + 1} попытки — {last}"
                ) from last
            # Пауза растёт: 0.4 с, 0.8 с, 1.6 с. Долбить упавший сервер
            # без задержки — верный способ продлить его падение.
            delay = config.MCP_RETRY_BASE * (2 ** attempt)
            log.warning("mcp %s: попытка %d не удалась (%s), повтор через %.1f с",
                        method, attempt + 1, last, delay)
            await asyncio.sleep(delay)

        body = _parse_body(resp.text)
        if "error" in body:
            raise MCPError(f"{method} protocol error: {body['error']}")
        return body.get("result", {})

    @staticmethod
    def _cache_key(tool: str, arguments: dict[str, Any]) -> str:
        """Ключ кеша, устойчивый к типу числа.

        Баг, найденный при проверке офлайн-демо: прогрев писал
        `min_rating=7` (int), а API запрашивал `min_rating=7.0` (float из
        pydantic). JSON сериализует их по-разному, ключи расходились, и
        офлайн-режим падал с «в кеше этого запроса нет» — то есть демо на
        сцене без интернета не открылось бы вообще.

        Приводим целые float к int и отбрасываем None: то же самое по
        смыслу должно давать тот же ключ.
        """
        norm: dict[str, Any] = {}
        for name, value in arguments.items():
            if value is None:
                continue
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            norm[name] = value
        return f"{tool}:{json.dumps(norm, sort_keys=True, ensure_ascii=False)}"

    # Списки, которые возвращают инструменты Туту. Знать их имена нужно,
    # чтобы усечение страницы было осознанным, а не «обрежем любой список,
    # который попадётся» — второе рано или поздно испортит вложенные данные.
    _PAGE_FIELDS = ("hotels", "offers", "results")
    _PAGE_SIZES = (5, 6, 8, 10, 15, 20)

    def _offline_from_larger_page(
        self, tool: str, arguments: dict[str, Any]
    ) -> Any | None:
        """В офлайне взять ответ из кеша с большим page_size и усечь.

        Зачем это есть
        --------------
        Прогрев кладёт в кеш несколько типовых размеров страницы. Но агент,
        подключивший наш MCP, вправе попросить любой: `limit: 5`, `limit: 7`.
        Промах по одному лишь `page_size` ронял весь вызов, хотя нужный
        ответ фактически лежит в кеше — просто длиннее.

        Почему это корректно, а не подмена данных: `page_size` — параметр
        пагинации. Туту возвращает один и тот же ранжированный список,
        отличается только его длина, поэтому первые N элементов страницы
        на 10 и есть страница на N. Мы НЕ подбираем по городу, датам или
        числу гостей — расхождение в них означало бы другие данные, и там
        честнее упасть.

        Работает только при OFFLINE: в обычном режиме проще сходить в сеть.
        """
        want = arguments.get("page_size")
        if not isinstance(want, int) or self._disk is None:
            return None

        for size in self._PAGE_SIZES:
            if size <= want:
                continue
            probe = dict(arguments, page_size=size)
            hit = self._disk.get(self._cache_key(tool, probe), ignore_ttl=True)
            if not isinstance(hit, dict):
                continue
            for field in self._PAGE_FIELDS:
                items = hit.get(field)
                if isinstance(items, list) and len(items) >= want:
                    trimmed = dict(hit)
                    trimmed[field] = items[:want]
                    log.info("офлайн: %s взят из кеша page_size=%d, усечён до %d",
                             tool, size, want)
                    return trimmed
        return None

    async def call(
        self,
        tool: str,
        arguments: dict[str, Any],
        *,
        slow: bool = False,
        cache: bool = True,
    ) -> Any:
        """Call an MCP tool and return its decoded payload."""
        key = self._cache_key(tool, arguments)
        now = time.monotonic()

        if cache and (hit := self._cache.get(key)):
            ts, value = hit
            if now - ts < config.CACHE_TTL:
                self.stats["mem"] += 1
                return value

        # В офлайне TTL игнорируем: устаревшие данные лучше, чем никаких.
        if cache and self._disk is not None:
            disk_hit = self._disk.get(key, ignore_ttl=config.OFFLINE)
            if disk_hit is not None:
                self.stats["disk"] += 1
                self._cache[key] = (time.monotonic(), disk_hit)
                return disk_hit

        if config.OFFLINE:
            salvaged = self._offline_from_larger_page(tool, arguments)
            if salvaged is not None:
                self.stats["disk"] += 1
                return salvaged
            raise MCPError(f"{tool}: режим OFFLINE, а в кеше этого запроса нет")

        timeout = config.MCP_SLOW_TIMEOUT if slow else config.MCP_TIMEOUT
        started = now
        async with self._sem:
            result = await self._rpc(
                "tools/call", {"name": tool, "arguments": arguments}, timeout
            )

        blocks = result.get("content") or []
        if not blocks:
            raise MCPError(f"{tool} returned no content")
        text = blocks[0].get("text", "")

        # Tutu reports tool-level failures as a plain-text content block
        # rather than a JSON-RPC error. Catch it here or it becomes a
        # `'str' object has no attribute 'get'` three layers deeper.
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            if text.lstrip().startswith("Error executing tool"):
                raise MCPError(f"{tool}: {text.strip()[:300]}") from None
            payload = text  # instruction playbooks are markdown by design

        self.stats["net"] += 1
        log.info("mcp %s ok in %.2fs (%d chars)", tool, time.monotonic() - started, len(text))
        if cache:
            self._cache[key] = (time.monotonic(), payload)
            if self._disk is not None:
                self._disk.put(key, payload)
        return payload

    # -- typed helpers -------------------------------------------------------

    async def search_hotels(
        self,
        city: str,
        check_in: str,
        check_out: str,
        adults: int = 2,
        children_ages: list[int] | None = None,
        page_size: int = 10,
        **extra: Any,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {
            "city_name": city,
            "check_in": check_in,
            "check_out": check_out,
            "adults": adults,
            "page_size": page_size,
            **extra,
        }
        if children_ages:
            args["children_ages"] = children_ages
        return await self.call("search_hotels", args)

    async def _review_page(
        self, hotel_geo_id: str, check_in: str, check_out: str,
        adults: int, offset: int,
    ) -> dict[str, Any]:
        return await self.call(
            "get_offer_details",
            {
                "product_type": "hotels",
                "offer_id": str(hotel_geo_id),
                "check_in": check_in,
                "check_out": check_out,
                "adults": adults,
                "view": "reviews",
                "review_limit": config.REVIEW_PAGE_SIZE,
                "review_offset": offset,
            },
        )

    async def hotel_reviews(
        self,
        hotel_geo_id: str,
        check_in: str,
        check_out: str,
        adults: int = 2,
        max_pages: int = config.REVIEW_MAX_PAGES,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Fetch a hotel's review corpus.

        Optimisation that matters: Tutu returns `total_reviews` and a fixed
        page size in the FIRST response, and `review_offset` is a plain
        number — so the remaining pages are fully determined after one call.
        Walking them one-by-one (request → read next_offset → request) spends
        eight round-trips in sequence and measured 4.7s per hotel; fetching
        page 1, then the rest concurrently, cuts that to about a second.

        With eight hotels analysed in parallel this is the difference between
        a search that finishes in ~5s and one that finishes in ~19s on a
        slow connection — i.e. between a demo that lands and one that dies
        on stage.

        Returns (reviews, hotel_header). `hotel_header` carries Tutu's own
        6-aspect breakdown, which we re-weight rather than recompute.
        """
        first = await self._review_page(
            hotel_geo_id, check_in, check_out, adults, 0
        )
        hotel = first.get("hotel") or {}
        header = hotel
        block = hotel.get("reviews") or {}
        reviews: list[dict[str, Any]] = list(block.get("reviews") or [])

        pagination = block.get("pagination") or {}
        if not reviews or not pagination.get("has_more"):
            return reviews, header

        page_size = pagination.get("limit") or config.REVIEW_PAGE_SIZE
        total = block.get("total_reviews") or 0
        # Сколько страниц ещё имеет смысл тянуть: по объёму корпуса, но не
        # больше нашего потолка (он ограничивает худший случай на сцене).
        remaining = max_pages - 1
        if total:
            remaining = min(remaining, max(0, -(-total // page_size) - 1))
        if remaining <= 0:
            return reviews, header

        offsets = [page_size * (i + 1) for i in range(remaining)]
        pages = await asyncio.gather(
            *(self._review_page(hotel_geo_id, check_in, check_out, adults, off)
              for off in offsets),
            return_exceptions=True,
        )

        for page in pages:
            # Отвал одной страницы — не повод терять весь корпус: анализ
            # честно работает на том, что пришло, и говорит объём в UI.
            if isinstance(page, BaseException):
                log.warning("страница отзывов не пришла: %s", page)
                continue
            batch = ((page.get("hotel") or {}).get("reviews") or {}).get("reviews") or []
            reviews.extend(batch)

        return reviews, header

    async def search_multitransport(
        self, origin: str, destination: str, date: str, adults: int = 2, **extra: Any
    ) -> dict[str, Any]:
        """Measured at ~25s. Always call this off the critical path."""
        return await self.call(
            "search_multitransport",
            {
                "origin": origin,
                "destination": destination,
                "departure_date": date,
                "adults": adults,
                "page_size": 5,
                **extra,
            },
            slow=True,
        )

    async def checkout_link(self, checkout_ref: dict[str, Any]) -> dict[str, Any]:
        ref = {k: v for k, v in checkout_ref.items() if v is not None}
        ref.setdefault("product_type", ref.pop("transport", "hotels"))
        return await self.call("create_checkout_link", ref, cache=False)
