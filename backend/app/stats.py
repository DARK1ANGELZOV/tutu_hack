# -*- coding: utf-8 -*-
"""Статистические инструменты для проверки собственных утверждений.

Зачем отдельный модуль
----------------------
Первые версии наших экспериментов считали значимость через нормальное
приближение на выборках в 30 наблюдений и не учитывали ни зависимость
наблюдений внутри отеля, ни множественность тестов. На таких данных это
даёт заниженные p-value — то есть мы могли объявить «доказано» то, что
объясняется случайностью.

Здесь собраны методы, которые не требуют предположений о нормальности и
честно обращаются со структурой данных:

* `bootstrap_ci`     — доверительный интервал перевыборкой (пункт 1);
* `cluster_bootstrap`— то же, но перевыбираются ОТЕЛИ, а не наблюдения,
                       потому что 13 аспектов одного отеля зависимы (2);
* `permutation_test` — нулевое распределение перемешиванием меток (7);
* `benjamini_hochberg` — контроль доли ложных открытий при N тестах;
* `power_for_rho`    — сколько наблюдений нужно, чтобы эффект был виден (6).

Всё на стандартной библиотеке: scipy в окружении нет, а тянуть его ради
пяти функций — лишняя зависимость в образе.
"""
from __future__ import annotations

import math
import random
import statistics
from collections.abc import Callable, Sequence


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float:
    """Ранговая корреляция. Нас интересует порядок, а не абсолютные значения."""
    n = len(xs)
    if n < 3:
        return 0.0

    def ranks(values: Sequence[float]) -> list[float]:
        order = sorted(range(n), key=lambda i: values[i])
        out = [0.0] * n
        i = 0
        while i < n:
            j = i
            while j + 1 < n and values[order[j + 1]] == values[order[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                out[order[k]] = avg
            i = j + 1
        return out

    rx, ry = ranks(xs), ranks(ys)
    mx, my = statistics.mean(rx), statistics.mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = math.sqrt(sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry))
    return num / den if den else 0.0


def bootstrap_ci(
    values: Sequence[float],
    statistic: Callable[[Sequence[float]], float] = statistics.mean,
    *,
    iterations: int = 10_000,
    alpha: float = 0.05,
    seed: int = 42,
) -> tuple[float, float, float]:
    """Доверительный интервал перевыборкой. Возвращает (оценка, низ, верх).

    Не требует нормальности — на выборках в 30 наблюдений это принципиально:
    нормальное приближение там систематически занижает интервал.
    """
    if len(values) < 3:
        return (statistic(values) if values else 0.0), 0.0, 0.0
    rng = random.Random(seed)
    n = len(values)
    draws = []
    for _ in range(iterations):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        draws.append(statistic(sample))
    draws.sort()
    lo = draws[int(alpha / 2 * iterations)]
    hi = draws[int((1 - alpha / 2) * iterations)]
    return statistic(values), lo, hi


def cluster_bootstrap_spearman(
    xs: Sequence[float],
    ys: Sequence[float],
    clusters: Sequence[str],
    *,
    iterations: int = 5_000,
    alpha: float = 0.05,
    seed: int = 42,
) -> tuple[float, float, float, float]:
    """Корреляция с кластерным бутстрэпом. Возвращает (rho, низ, верх, p).

    КЛЮЧЕВОЕ ОТЛИЧИЕ от обычного бутстрэпа: перевыбираются целые кластеры
    (отели), а не отдельные наблюдения. Тринадцать аспектов одного отеля
    зависимы между собой — отель либо в целом плохой, либо в целом хороший.
    Если этого не учесть, стандартная ошибка занижается, и значимость
    оказывается завышенной.

    p-value считается как доля бутстрэп-повторов, где знак корреляции
    противоположен наблюдаемому (двусторонний вариант).
    """
    if len(xs) < 5:
        return 0.0, 0.0, 0.0, 1.0

    by_cluster: dict[str, list[int]] = {}
    for i, c in enumerate(clusters):
        by_cluster.setdefault(c, []).append(i)
    names = list(by_cluster)
    if len(names) < 3:
        return spearman(xs, ys), 0.0, 0.0, 1.0

    observed = spearman(xs, ys)
    rng = random.Random(seed)
    draws: list[float] = []
    for _ in range(iterations):
        idx: list[int] = []
        for _ in range(len(names)):
            idx.extend(by_cluster[names[rng.randrange(len(names))]])
        if len(idx) < 5:
            continue
        draws.append(spearman([xs[i] for i in idx], [ys[i] for i in idx]))

    if not draws:
        return observed, 0.0, 0.0, 1.0
    draws.sort()
    lo = draws[int(alpha / 2 * len(draws))]
    hi = draws[int((1 - alpha / 2) * len(draws))]
    # Доля повторов по «неправильную» сторону от нуля — это и есть
    # вероятность увидеть такой эффект, если его на самом деле нет.
    wrong_side = sum(1 for d in draws if (d >= 0) != (observed >= 0))
    p = min(1.0, 2 * wrong_side / len(draws))
    return observed, lo, hi, p


def permutation_test_spearman(
    xs: Sequence[float],
    ys: Sequence[float],
    *,
    iterations: int = 10_000,
    seed: int = 42,
) -> tuple[float, float]:
    """Нулевое распределение перемешиванием. Возвращает (rho, p).

    Не делает вообще никаких предположений о распределении: если связи нет,
    перемешанные метки дадут такую же корреляцию не реже, чем с вероятностью p.
    """
    if len(xs) < 5:
        return 0.0, 1.0
    observed = spearman(xs, ys)
    rng = random.Random(seed)
    shuffled = list(ys)
    extreme = 0
    for _ in range(iterations):
        rng.shuffle(shuffled)
        if abs(spearman(xs, shuffled)) >= abs(observed):
            extreme += 1
    return observed, (extreme + 1) / (iterations + 1)


def benjamini_hochberg(
    pvalues: dict[str, float], alpha: float = 0.05
) -> dict[str, bool]:
    """Контроль доли ложных открытий при множественных тестах.

    Мы проверяем 10+ аспектов одновременно. При пороге 0.05 одно ложное
    срабатывание из двадцати ожидается по чистой случайности, поэтому
    «p < 0.05» само по себе ничего не доказывает.

    Бонферрони здесь слишком консервативен: тесты положительно
    коррелированы (аспекты одного отеля), а он рассчитан на худший случай.
    Бенджамини-Хохберг — стандарт для такой ситуации.
    """
    if not pvalues:
        return {}
    items = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(items)
    survivors = 0
    for i, (_, p) in enumerate(items, start=1):
        if p <= i / m * alpha:
            survivors = i
    return {name: (rank <= survivors)
            for rank, (name, _) in enumerate(items, start=1)}


def power_for_rho(rho: float, n: int, alpha: float = 0.05) -> float:
    """Мощность теста: с какой вероятностью мы заметим эффект такого размера.

    Нужна, чтобы отличать «эффекта нет» от «данных мало». Для аспекта
    «Интернет» у нас 9 наблюдений — без этого расчёта нельзя сказать,
    что связи не существует.
    """
    if n < 4 or rho == 0:
        return 0.0
    # Преобразование Фишера: z распределено приблизительно нормально.
    z = 0.5 * math.log((1 + abs(rho)) / (1 - abs(rho))) * math.sqrt(n - 3)
    crit = 1.959963985  # двусторонний 5%
    # Ф(z - crit) — вероятность попасть в область отклонения.
    return 0.5 * (1 + math.erf((z - crit) / math.sqrt(2)))


def min_n_for_rho(rho: float, power: float = 0.8, alpha: float = 0.05) -> int:
    """Сколько наблюдений нужно, чтобы увидеть эффект такого размера."""
    if rho == 0:
        return 10 ** 6
    for n in range(5, 5000):
        if power_for_rho(rho, n, alpha) >= power:
            return n
    return 5000
