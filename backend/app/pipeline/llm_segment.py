"""LLM-классификация сегмента автора отзыва.

Зачем это нужно — измерено, а не предположено
---------------------------------------------
Туту проставляет `trip.lineup` только у **24%** отзывов, `trip.kind` — у 62%
(замер на 200 отзывах, см. `docs/03-mcp-findings.md`). Регулярные выражения
в `segment.py` вытягивают часть остатка, но ловят только явные формулировки
(«ездили с ребёнком»). Формулировки вроде «сын капризничал в номере» или
«прилетел на конференцию, отель рядом с площадкой» они пропускают.

А сигнал персонализации — это **разница** между тем, как жалуются ваши
двойники, и тем, как жалуются остальные. Чем больше отзывов остаются без
сегмента, тем сильнее обе группы сходятся к среднему и тем слабее продукт.
Поэтому покрытие сегментации — не украшение, а прямой множитель качества.

Границы роли модели
-------------------
Модель **не считает оценку и не формулирует выводы**. Она отвечает ровно на
один вопрос: «кем был автор этого отзыва». Дальше — детерминированная
арифметика (`scoring.py`). Ошибка классификатора может слегка сместить вес
отзыва; выдумать факт об отеле она не может физически.

Деградация
----------
Без ключа API модуль отключается целиком, и конвейер работает на метаданных
и регекспах. Это не запасной путь «на всякий случай» — это режим, в котором
проект едет на сцену по умолчанию.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Literal

from pydantic import BaseModel, Field

from .. import config
from . import segment as seg

log = logging.getLogger(__name__)

Lineup = Literal["solo", "couple", "family_kids", "group", "unknown"]
Kind = Literal["vacation", "business", "unknown"]


class ReviewSegmentOut(BaseModel):
    """Классификация одного отзыва."""
    id: int = Field(description="Порядковый номер отзыва из запроса")
    lineup: Lineup = Field(description="С кем человек ездил")
    kind: Kind = Field(description="Цель поездки")


class BatchOut(BaseModel):
    items: list[ReviewSegmentOut]


SYSTEM = """\
Ты классифицируешь отзывы об отелях по контексту поездки автора.

Для каждого отзыва определи:
- lineup: solo (один) | couple (вдвоём с партнёром) | family_kids (с детьми) |
  group (компанией/с друзьями/коллегами) | unknown
- kind: vacation (отдых/туризм) | business (командировка/работа) | unknown

Правила:
- Отвечай unknown, если в тексте нет прямых указаний. Не угадывай.
  Половина отзывов действительно не содержит этой информации — это нормально.
- «с женой и ребёнком» → family_kids (наличие детей важнее пары).
- «с коллегами на конференции» → group + business.
- Упоминание детской кроватки, коляски, анимации → family_kids.
- Конференция, выставка, «по работе», «командировка» → business.
- Не додумывай по косвенным признакам вроде цены или типа номера.

Верни классификацию для КАЖДОГО отзыва, сохранив его id."""


def _prompt(batch: list[tuple[int, str]]) -> str:
    lines = [f"[{i}] {text[:600]}" for i, text in batch]
    return "Классифицируй отзывы:\n\n" + "\n\n".join(lines)


class LLMSegmenter:
    """Батч-классификатор с кешем по тексту отзыва.

    Кеш ключуется текстом, а не review_id: один и тот же отзыв приходит в
    разных поисковых сессиях, и платить за него дважды незачем.
    """

    def __init__(self) -> None:
        self._cache: dict[str, tuple[str | None, str | None]] = {}
        self._client = None
        self._sem = asyncio.Semaphore(4)
        self.enabled = bool(config.LLM_ENABLED and config.ANTHROPIC_API_KEY)
        self.calls = 0
        self.classified = 0

        if not self.enabled:
            log.info("LLM-сегментация выключена — работаем на правилах")
            return
        try:
            from anthropic import AsyncAnthropic
            self._client = AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)
            log.info("LLM-сегментация включена (%s)", config.LLM_MODEL)
        except ImportError:
            log.warning("пакет anthropic не установлен — работаем на правилах")
            self.enabled = False

    async def _classify_batch(self, batch: list[tuple[int, str]]) -> dict[int, tuple[str | None, str | None]]:
        assert self._client is not None
        async with self._sem:
            self.calls += 1
            resp = await self._client.messages.parse(
                model=config.LLM_MODEL,
                max_tokens=4096,
                system=SYSTEM,
                messages=[{"role": "user", "content": _prompt(batch)}],
                output_format=BatchOut,
                # Классификация по явным маркерам — глубокое рассуждение здесь
                # не нужно и только удорожает проход по сотням отзывов.
                output_config={"effort": "low"},
            )

        out: dict[int, tuple[str | None, str | None]] = {}
        parsed = resp.parsed_output
        if parsed is None:
            return out
        for item in parsed.items:
            out[item.id] = (
                None if item.kind == "unknown" else item.kind,
                None if item.lineup == "unknown" else item.lineup,
            )
        return out

    async def enrich(self, reviews: list[dict]) -> None:
        """Проставить `_llm_segment` там, где Туту не дал метаданных.

        Мутирует отзывы на месте. Никогда не бросает исключение: сбой
        классификатора обязан деградировать до правил, а не ронять поиск.
        """
        if not self.enabled:
            return

        pending: list[tuple[int, str]] = []
        index: dict[int, dict] = {}

        for review in reviews:
            s = seg.classify(review)
            # Модель нужна только там, где Туту молчит по ОБОИМ полям и
            # регекспы тоже не сработали — иначе мы платим за то, что уже знаем.
            if s.lineup_source == "metadata" and s.kind_source == "metadata":
                continue
            text = seg.review_text(review)
            if len(text) < 15:
                continue
            if (hit := self._cache.get(text)) is not None:
                review["_llm_segment"] = hit
                continue
            i = len(pending)
            pending.append((i, text))
            index[i] = review

        if not pending:
            return

        batches = [pending[i:i + 25] for i in range(0, len(pending), 25)]
        results = await asyncio.gather(
            *(self._classify_batch(b) for b in batches), return_exceptions=True
        )

        for batch, result in zip(batches, results):
            if isinstance(result, BaseException):
                log.warning("батч классификации не удался: %s", result)
                continue
            for i, text in batch:
                if (verdict := result.get(i)) is None:
                    continue
                self._cache[text] = verdict
                index[i]["_llm_segment"] = verdict
                if verdict[0] or verdict[1]:
                    self.classified += 1


segmenter = LLMSegmenter()
