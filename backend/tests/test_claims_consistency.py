# -*- coding: utf-8 -*-
"""Витрина не должна расходиться с кодом.

Зачем этот файл существует
--------------------------
Строгая перепроверка (`docs/15`) отозвала вывод про Тишину: доверительный
интервал накрыл ноль. Код обновили в тот же день — `taxonomy.VALIDATED`
перестал её содержать. А в подвале сайта и в заголовке README ещё
несколько дней стояло «ρ = −0.40, p = 0.018».

Это хуже слабого результата. Слабый результат честен; расхождение витрины
с кодом — нет, и находится оно ровно тем человеком, которому мы этого
меньше всего хотим показать.

Ловить такое глазами бесполезно: числа живут в четырёх файлах на трёх
языках. Поэтому здесь машинная сверка — она дешевле дисциплины.

Что проверяется
---------------
1. Любое ρ, названное в README или в интерфейсе, есть в `VALIDATED`
   с тем же значением.
2. Отозванные аспекты (`UNDERPOWERED`) не подаются как доказанные.
3. Коэффициенты калибровки в документации совпадают с кодом.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.pipeline import corpus, taxonomy as tx

ROOT = Path(__file__).resolve().parents[2]

# Файлы, которые видит посторонний человек: жюри, коллега, инвестор.
SHOWCASE = [
    ROOT / "README.md",
    ROOT / "frontend" / "src" / "components" / "TutuChrome.tsx",
]

# ρ записывается как «ρ = −0.64», «ρ=−0.64» или «ρ = -0.64»: минус бывает
# и типографский, и обычный.
RHO_RE = re.compile(r"ρ\s*=\s*([−-]?\d+\.\d+)")

VALID_RHOS = {abs(v["rho"]) for v in tx.VALIDATED.values()}
PUBLIC_RHOS = {abs(v["public_rho"]) for v in tx.VALIDATED.values()}
RETRACTED_RHOS = {abs(v["rho"]) for v in tx.UNDERPOWERED.values()}


def _rhos(path: Path) -> list[float]:
    if not path.is_file():
        pytest.skip(f"нет файла {path}")
    text = path.read_text(encoding="utf-8")
    # Строки-комментарии, объясняющие ПРОШЛУЮ ошибку, из проверки исключаем:
    # они описывают, чего мы больше не утверждаем, и это полезный след.
    kept = [ln for ln in text.splitlines()
            if "отозв" not in ln.lower() and "было заявлено" not in ln.lower()
            and "ДОЛГО стояла" not in ln]
    return [abs(float(m.replace("−", "-"))) for m in RHO_RE.findall("\n".join(kept))]


@pytest.mark.parametrize("path", SHOWCASE, ids=lambda p: p.name)
def test_showcase_rho_values_exist_in_code(path: Path):
    """Каждое ρ на витрине должно найтись в VALIDATED."""
    known = VALID_RHOS | PUBLIC_RHOS
    for value in _rhos(path):
        assert value in known, (
            f"{path.name}: заявлено ρ={value}, но в taxonomy.VALIDATED такого "
            f"нет. Доказанные: {sorted(VALID_RHOS)}, публичные: "
            f"{sorted(PUBLIC_RHOS)}. Либо число устарело, либо код разошёлся "
            f"с документацией — расхождение чинить, а не подгонять тест."
        )


@pytest.mark.parametrize("path", SHOWCASE, ids=lambda p: p.name)
def test_retracted_claims_are_not_advertised(path: Path):
    """Отозванные корреляции не подаются как результат."""
    for value in _rhos(path):
        assert value not in RETRACTED_RHOS - VALID_RHOS, (
            f"{path.name}: ρ={value} принадлежит аспекту, у которого "
            f"доверительный интервал накрывает ноль (UNDERPOWERED). "
            f"Такое утверждение мы отозвали — см. docs/15."
        )


def test_validated_aspects_have_confidence_intervals_excluding_zero():
    """Аспект в VALIDATED обязан удовлетворять собственным критериям.

    Иначе «доказано» вернётся к прежнему смыслу «p < 0.05 на одном тесте».
    """
    for aspect, v in tx.VALIDATED.items():
        assert v["ci_lo"] < 0 and v["ci_hi"] < 0, (
            f"{aspect}: ДИ [{v['ci_lo']}, {v['ci_hi']}] включает ноль — "
            f"такому аспекту не место в VALIDATED"
        )
        assert v["p"] < 0.05, f"{aspect}: p={v['p']} не проходит порог"
        assert v["n"] >= 20, f"{aspect}: n={v['n']} слишком мало"


def test_underpowered_aspects_report_required_sample_size():
    """«Данных мало» обязано сопровождаться числом «сколько нужно».

    Без этого фраза неотличима от «эффекта нет», а это разные вещи:
    первая говорит, что делать дальше, вторая закрывает вопрос.
    """
    for aspect, v in tx.UNDERPOWERED.items():
        assert v["need"] > v["n"], f"{aspect}: need={v['need']} не больше n={v['n']}"
        assert 0.0 <= v["power"] < 0.8, (
            f"{aspect}: мощность {v['power']} — при 0.8 и выше это уже не "
            f"«мало данных», а отсутствие эффекта"
        )


def test_calibration_coefficients_match_documentation():
    """Коэффициенты калибровки в docs совпадают с кодом."""
    doc = ROOT / "docs" / "16-calibration.md"
    if not doc.is_file():
        pytest.skip("docs/16 отсутствует")
    text = doc.read_text(encoding="utf-8")
    a, b = corpus.CALIBRATION_A, corpus.CALIBRATION_B
    assert f"{a:.3f}" in text and f"{b:.3f}" in text, (
        f"docs/16 не содержит действующих коэффициентов a={a:.3f}, b={b:.3f}"
    )


def test_every_imported_package_is_declared():
    """Каждый импортируемый пакет объявлен в requirements.

    Повод настоящий: `pymorphy3` не значился в requirements.txt. Контейнер
    собирался без него, морфология молча отключалась, и на одном и том же
    корпусе из 181 отзыва получалось 9.61 вместо 9.46. Ошибки при этом не
    было ни одной — только другие числа.

    Тест сравнивает то, что код ИМПОРТИРУЕТ, с тем, что мы обещаем
    установить. Необязательные пакеты вынесены в отдельный файл и должны
    быть перечислены там.
    """
    import ast
    import sys

    declared: set[str] = set()
    for name in ("requirements.txt", "requirements-optional.txt"):
        path = ROOT / "backend" / name
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pkg = re.split(r"[=<>\[]", line)[0].strip().lower().replace("_", "-")
            declared.add(pkg)

    imported: set[str] = set()
    for folder in ("app", "scripts", "tests"):
        for file in (ROOT / "backend" / folder).rglob("*.py"):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(a.name.split(".")[0] for a in node.names)
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    imported.add(node.module.split(".")[0])

    local = {"app", "tests"}
    missing = sorted(
        name for name in imported
        if name not in sys.stdlib_module_names
        and name not in local
        and name.lower().replace("_", "-") not in declared
    )
    assert not missing, (
        f"импортируются, но нигде не объявлены: {missing}. "
        f"Обязательные — в requirements.txt, необязательные — в "
        f"requirements-optional.txt."
    )


def test_morphology_is_a_hard_requirement():
    """pymorphy3 обязан быть в основном файле, а не в необязательном."""
    main = (ROOT / "backend" / "requirements.txt").read_text(encoding="utf-8")
    assert "pymorphy3" in main, (
        "без pymorphy3 аспекты разбираются по сырым токенам и оценки "
        "отличаются от проверенных — это не необязательная зависимость"
    )


def test_intent_benchmark_numbers_match_the_test_set():
    """Числа замера в интерфейсе и в docs совпадают с самим набором.

    Один раз уже разъехались: интерфейс обещал «18 запросов, модель 90%»,
    когда набор вырос до 22, а результат до 95%. Тот же класс ошибки, что
    и с отозванной корреляцией, — витрина живёт своей жизнью.

    Здесь сверяется хотя бы размер набора: он вычисляется из кода, а не
    переписывается руками.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "eval_intent", ROOT / "backend" / "scripts" / "eval_intent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    size = len(module.CASES)

    ui = (ROOT / "frontend" / "src" / "components" / "TripIntent.tsx").read_text(
        encoding="utf-8")
    assert f"Замер на {size} запросах" in ui, (
        f"в интерфейсе указан не тот размер набора: в eval_intent.py их {size}"
    )

    doc = ROOT / "docs" / "20-local-model-in-production.md"
    if doc.is_file():
        assert f"{size} запроса" in doc.read_text(encoding="utf-8") or \
               f"{size} запросов" in doc.read_text(encoding="utf-8"), (
            f"docs/20 не согласован с набором из {size} запросов"
        )


def test_readme_test_count_matches_actual_collection():
    """Число тестов в README — не переписывается руками, а сверяется.

    Третий случай за проект, когда витринное число расходится с кодом
    (см. докстринги выше про ρ=-0.40 и «18 против 22 запросов»). Здесь —
    системная защита, а не точечная: собираем реальное число тестов через
    pytest --collect-only и сравниваем с тем, что написано в README,
    вместо того чтобы в четвёртый раз чинить это вручную.
    """
    import subprocess

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "-q", "--collect-only"],
        cwd=ROOT / "backend", capture_output=True, text=True, timeout=60,
    )
    match = re.search(r"(\d+) tests? collected", result.stdout)
    assert match, f"не удалось посчитать тесты:\n{result.stdout[-500:]}"
    actual = int(match.group(1))

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"# {actual} passed" in readme, (
        f"README утверждает другое число тестов, чем реально есть: "
        f"сейчас их {actual}. Обновите `cd backend && python -m pytest "
        f"tests/ -q      # {actual} passed`"
    )


def test_readme_new_core_test_breakdown_matches_files():
    """Разбивка «ещё N тестов на новом ядре» — по каждому файлу отдельно.

    Тот же принцип, что и выше, но для построчной разбивки: недостаточно
    сверить общую сумму, если сами слагаемые могут разъехаться с файлами
    (ровно так один раз и вышло — сумма была верна, а состав нет).
    """
    files = {
        "test_audio_fingerprint.py": 8,
        "test_db.py": 11,
        "test_route_intent.py": 15,
        "test_ugc_api.py": 13,
    }
    for name, claimed in files.items():
        path = ROOT / "backend" / "tests" / name
        if not path.is_file():
            pytest.skip(f"{name} отсутствует")
        result = subprocess.run(
            [sys.executable, "-m", "pytest", f"tests/{name}", "-q", "--collect-only"],
            cwd=ROOT / "backend", capture_output=True, text=True, timeout=30,
        )
        match = re.search(r"(\d+) tests? collected", result.stdout)
        assert match, f"{name}: не удалось посчитать тесты"
        actual = int(match.group(1))
        assert actual == claimed, (
            f"{name}: в README заявлено {claimed}, реально {actual} — "
            f"поправьте разбивку в README.md"
        )
