# -*- coding: utf-8 -*-
"""Оценка поездки целиком: тот же принцип слабого звена, но на уровень выше.

Зачем это появилось
-------------------
Собственный разбор проекта нашёл структурную дыру: механизм персонализации
работал только на отелях. Дорога подбиралась отдельно, тур собирался
композицией, и половина сервисов Туту оставалась вне продукта. На вопрос
«а что ваш подход даёт для поезда?» честного ответа не было.

Ответ оказался в самой идее продукта. Она формулируется так:

    Среднее прощает провал. Человек — нет.

Это верно не только для аспектов отеля. Поездка тоже не средневзвешенная:
прекрасный отель не спасёт прибытие в 4:40 утра с двумя детьми, а идеальный
поезд не спасёт отель, где не убирают. **Поездка стоит ровно столько,
сколько стоит её худшее звено.**

Поэтому здесь тот же расчёт, что в `scoring.py`, применённый к трём
элементам: дорога туда, отель, дорога обратно.

Чего здесь СОЗНАТЕЛЬНО нет
--------------------------
Оценки транспорта и отеля получены по-разному и значат разное:

* отель — пересчёт по отзывам гостей того же типа поездки;
* рейс — подбор по объективным параметрам, потому что текстов отзывов о
  перевозчиках Туту не отдаёт (только агрегат).

Складывать их в одно среднее означало бы делать вид, что это однородные
величины. Мы этого не делаем. Слабое звено — не среднее: оно не смешивает
величины, а отвечает на вопрос «что здесь испортит поездку», и на этот
вопрос обе оценки отвечают одинаково законно.

Поэтому итог поездки называется не «рейтингом», а **уровнем слабого
звена**, и рядом всегда стоит, какой именно элемент им оказался.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# Порог, ниже которого элемент начинает портить поездку. Тот же, что у
# аспектов отеля (WEAK_LINK_TARGET), и по той же причине: восьмёрка с
# половиной — граница, после которой люди начинают писать в поддержку.
TARGET = 8.5

# Насколько среднее подмешивается к худшему. Ноль означал бы «поездка равна
# худшему элементу», что слишком жестоко: одна неудобная пересадка не делает
# всю поездку провальной. Значение то же, что в аспектах отеля.
MEAN_MIX = 0.45


@dataclass(slots=True)
class JourneyLink:
    """Одно звено поездки."""
    kind: str                  # there | hotel | back
    label: str
    name: str
    score: float | None
    basis: str                 # чем измерено — разное у отеля и у рейса
    why: str                   # почему такая оценка, человеческим языком
    price: float | None = None


@dataclass(slots=True)
class JourneyVerdict:
    score: float | None            # 0..10, уровень поездки по слабому звену
    weakest: str | None            # какое звено тянет вниз
    weakest_label: str | None
    headline: str                  # одна фраза для человека
    advice: str | None             # что с этим делать, если есть что
    links: list[JourneyLink] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _describe(link: JourneyLink, deficit: float) -> str:
    """Как назвать провал звена, не преувеличивая его."""
    if deficit <= 0.2:
        return f"{link.label} в порядке"
    if deficit <= 0.8:
        return f"{link.label} — слабое место, но не критичное"
    return f"{link.label} — то, из-за чего поездка может не получиться"


def evaluate(links: list[JourneyLink]) -> JourneyVerdict:
    """Оценить поездку по её слабейшему звену.

    Возвращает уровень, само слабое звено и человеческую формулировку.
    Если оценок нет вовсе — честный None, а не выдуманное число.
    """
    scored = [x for x in links if x.score is not None]
    if not scored:
        return JourneyVerdict(
            score=None, weakest=None, weakest_label=None,
            headline="Не хватает данных, чтобы оценить поездку целиком.",
            advice=None, links=links,
        )

    # Оценивать «поездку целиком» по одному уцелевшему звену нельзя: это
    # уже не поездка, а тот же отель под другим именем. Если часть
    # маршрута не пришла, честнее сказать это, чем показать число, которое
    # выглядит как оценка всей поездки.
    if len(scored) < 2:
        only = scored[0]
        return JourneyVerdict(
            score=None, weakest=None, weakest_label=None,
            headline=(f"Оценить поездку целиком не получилось: известно только "
                      f"одно звено ({only.label.lower()}). Туту не вернул "
                      f"остальные на эти даты."),
            advice=None, links=links,
        )

    values = [x.score or 0.0 for x in scored]
    worst_value = min(values)
    weakest = scored[values.index(worst_value)]
    mean_value = sum(values) / len(values)

    # Оценка лежит МЕЖДУ худшим звеном и средним, ближе к худшему.
    #
    # Первая версия отсчитывала штраф от порога 8.5 и на ровной поездке из
    # звеньев 9.11 / 9.22 / 9.23 выдавала 8.5 — то есть хуже каждого своего
    # элемента. Найдено на живых данных сразу после подключения. Правильная
    # постановка: поездка не может быть лучше слабейшего звена и не должна
    # быть хуже него же.
    score = round(worst_value + MEAN_MIX * (mean_value - worst_value), 2)

    # Слабое звено называем, только когда оно действительно слабое: либо
    # ниже порога, либо заметно отстаёт от остальных. Иначе на ровной
    # поездке мы бы вешали ярлык «слабое звено» на элемент с оценкой 9.2 —
    # предупреждение на пустом месте обесценивает все остальные.
    gap = mean_value - worst_value
    is_real = worst_value < TARGET or gap >= 0.5

    if not is_real:
        return JourneyVerdict(
            score=score, weakest=None, weakest_label=None,
            headline="Вся поездка ровная — заметно слабых мест нет.",
            advice=None, links=links,
        )

    deficit = max(0.0, TARGET - worst_value)
    headline = (
        f"Поездка настолько хороша, насколько хорошо самое слабое звено: "
        f"{_describe(weakest, max(deficit, gap))}."
    )
    advice = weakest.why or None

    return JourneyVerdict(
        score=score,
        weakest=weakest.kind,
        weakest_label=weakest.label,
        headline=headline,
        advice=advice,
        links=links,
    )


def link_from_transport(fit: dict, kind: str, label: str) -> JourneyLink:
    """Звено-дорога из результата подбора транспорта."""
    return JourneyLink(
        kind=kind,
        label=label,
        name=fit.get("carrier") or "перевозчик не указан",
        score=fit.get("fit"),
        basis="подбор по параметрам рейса — текстов отзывов Туту не отдаёт",
        why=(fit.get("verdict") or "").strip(),
        price=fit.get("price"),
    )


def link_from_hotel(card: dict) -> JourneyLink:
    """Звено-отель из карточки выдачи."""
    analysis = card.get("analysis") or {}
    risks = analysis.get("risks") or []
    why = ""
    if risks:
        top = risks[0]
        why = f"главная жалоба гостей — {str(top.get('label', '')).lower()}"
    return JourneyLink(
        kind="hotel",
        label="Отель",
        name=card.get("name") or "",
        score=analysis.get("personal_rating"),
        basis="пересчёт по отзывам гостей с таким же типом поездки",
        why=why,
        price=(card.get("price") or {}).get("amount"),
    )
