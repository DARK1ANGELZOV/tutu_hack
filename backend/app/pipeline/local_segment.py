"""Локальный классификатор сегмента на квантованных эмбеддингах.

Зачем он вообще нужен — измерено, а не предположено
---------------------------------------------------
Правила определяют состав поездки лишь в **2.3%** случаев (замер на 1123
размеченных отзывах, `scripts/eval_segmenter.py`). Причина в самом языке:
русские отзывы дают советы («отлично отдыхать с детьми»), а не факты о себе,
а фраза «сын всю ночь капризничал» не содержит ни одной подстроки, за
которую можно зацепиться шаблоном.

Эмбеддинги видят смысл, а не подстроку. На той же фразе близость к семейной
поездке 0.47 против 0.27 к парной — регексп здесь молчит.

Почему именно эта модель
------------------------
`paraphrase-multilingual-MiniLM-L12-v2` в **квантованном ONNX** (int8):
220 МБ на диске, ~5 мс на текст на CPU, без torch и без CUDA. На машине
разработки свободно 2.5 ГБ RAM — модель на 1–2 ГБ туда просто не влезла бы
рядом с приложением, а эта оставляет запас.

Это же и ответ на вопрос «где здесь квантизация»: она тут, в самой модели,
и именно она делает локальный ИИ-слой возможным на обычном ноутбуке без
видеокарты и без обращения к внешнему API.

Место в конвейере
-----------------
    метаданные Туту  →  облачная LLM  →  ЛОКАЛЬНАЯ МОДЕЛЬ  →  правила

Каждый следующий уровень включается только там, где предыдущий промолчал.
Нет модели — работают правила, продукт остаётся рабочим.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from .. import config
from . import segment as seg

log = logging.getLogger(__name__)

# Прототипы: как люди РЕАЛЬНО пишут о себе в отзывах. Не определения
# сегментов, а формулировки — модель сравнивает смысл текста с ними.
LINEUP_PROTOTYPES: dict[str, tuple[str, ...]] = {
    seg.FAMILY_KIDS: (
        "приехали с ребёнком, ему было неудобно",
        "сын всю ночь не мог уснуть из-за шума",
        "дочка была в восторге от бассейна",
        "с детьми здесь удобно, есть детская кроватка",
        "негде было поставить коляску",
        "отдыхали всей семьёй с двумя детьми",
    ),
    seg.COUPLE: (
        "отдыхали вдвоём с женой, всё понравилось",
        "приехали с мужем на выходные",
        "романтическая поездка вдвоём",
        "мы с девушкой останавливались на две ночи",
        "номер на двоих был уютный",
    ),
    seg.GROUP: (
        "ездили большой компанией с друзьями",
        "останавливались вчетвером",
        "отмечали с коллегами, было весело",
        "заселялись компанией из пяти человек",
    ),
    seg.SOLO: (
        "жил один, мне было достаточно",
        "приехал в одиночку по своим делам",
        "останавливалась одна на одну ночь",
        "путешествую сам, номер устроил",
    ),
}

KIND_PROTOTYPES: dict[str, tuple[str, ...]] = {
    seg.BUSINESS: (
        "приехал в командировку по работе",
        "останавливался на время конференции",
        "деловая поездка, важен был интернет",
        "работал в номере, нужен был стол",
    ),
    seg.VACATION: (
        "приехали отдохнуть и погулять по городу",
        "были в отпуске, ходили на экскурсии",
        "туристическая поездка на выходные",
        "отдыхали и осматривали достопримечательности",
    ),
}

# Ниже этой близости молчим. Порог откалиброван на золотом наборе:
# см. scripts/eval_segmenter.py — уверенная ошибка вреднее молчания,
# потому что относит гостя в чужую группу сравнения.
MIN_SIMILARITY = float(config.LOCAL_MIN_SIMILARITY)
# Насколько лучший вариант должен опережать второй. Без этого зазора
# модель уверенно выбирает между двумя почти одинаковыми смыслами.
MIN_MARGIN = float(config.LOCAL_MIN_MARGIN)


def _normalise(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def _dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


class LocalSegmenter:
    """Ленивая загрузка: модель поднимается при первом обращении."""

    def __init__(self) -> None:
        self._model: Any = None
        self._proto: dict[str, list[tuple[str, list[float]]]] = {}
        self._failed = False
        self.enabled = config.LOCAL_MODEL_ENABLED

    def _ensure(self) -> bool:
        if self._model is not None:
            return True
        if self._failed or not self.enabled:
            return False
        try:
            from fastembed import TextEmbedding
        except ImportError:
            log.info("fastembed не установлен — локальная модель выключена")
            self._failed = True
            return False
        try:
            self._model = TextEmbedding(config.LOCAL_MODEL_NAME)
            self._build_prototypes()
            log.info("локальная модель готова: %s", config.LOCAL_MODEL_NAME)
            return True
        except Exception as exc:                       # noqa: BLE001
            # Нет сети для первой загрузки, мало памяти, битый кеш — что
            # угодно. Продукт обязан продолжить работать на правилах.
            log.warning("локальная модель недоступна (%s) — работаем на правилах", exc)
            self._failed = True
            return False

    def _build_prototypes(self) -> None:
        for field, table in (("lineup", LINEUP_PROTOTYPES), ("kind", KIND_PROTOTYPES)):
            phrases: list[str] = []
            labels: list[str] = []
            for label, examples in table.items():
                for text in examples:
                    phrases.append(text)
                    labels.append(label)
            vectors = [_normalise(list(v)) for v in self._model.embed(phrases)]
            self._proto[field] = list(zip(labels, vectors))

    def _best(self, field: str, vector: list[float]) -> str | None:
        scores: dict[str, float] = {}
        for label, proto in self._proto[field]:
            score = _dot(vector, proto)
            if score > scores.get(label, -1.0):
                scores[label] = score
        if not scores:
            return None
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        best_label, best_score = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else -1.0
        if best_score < MIN_SIMILARITY or (best_score - second) < MIN_MARGIN:
            return None                                # молчим, а не гадаем
        return best_label

    def classify_batch(self, texts: list[str]) -> list[tuple[str | None, str | None]]:
        """Вернуть (kind, lineup) для каждого текста. Никогда не бросает."""
        if not texts or not self._ensure():
            return [(None, None)] * len(texts)
        try:
            vectors = [_normalise(list(v)) for v in self._model.embed(texts)]
        except Exception as exc:                       # noqa: BLE001
            log.warning("ошибка эмбеддинга (%s) — пропускаем", exc)
            return [(None, None)] * len(texts)
        return [(self._best("kind", v), self._best("lineup", v)) for v in vectors]

    def enrich(self, reviews: list[dict]) -> int:
        """Проставить `_local_segment` там, где ни Туту, ни LLM не ответили.

        Возвращает число отзывов, которым удалось назначить сегмент.
        """
        if not self._ensure():
            return 0

        pending: list[tuple[int, str]] = []
        for i, review in enumerate(reviews):
            s = seg.classify(review)
            if s.lineup is not None and s.kind is not None:
                continue                               # уже всё известно
            text = seg.review_text(review)
            if len(text) < 15:
                continue
            pending.append((i, text))

        if not pending:
            return 0

        verdicts = self.classify_batch([t for _, t in pending])
        filled = 0
        for (idx, _), (kind, lineup) in zip(pending, verdicts):
            if kind or lineup:
                reviews[idx]["_local_segment"] = (kind, lineup)
                filled += 1
        return filled


local_segmenter = LocalSegmenter()
