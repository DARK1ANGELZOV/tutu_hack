# -*- coding: utf-8 -*-
"""Тесты морфологического матчера.

Каждый тест соответствует реальному багу, найденному на живых данных
или в процессе разработки. Это не абстрактные проверки.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline.lexicon_lemmas import LEMMA_LEXICON
from app.pipeline.morph import (MorphMatcher, informativeness, lemma,
                                looks_like_praise_in_cons)

M = MorphMatcher(LEMMA_LEXICON)


def test_substring_bug_is_gone():
    """«метров 150» больше не даёт транспорт — баг с живых данных."""
    assert "transport" not in M.match("предложили переехать, метров 150")
    assert "transport" in M.match("рядом метро и остановка")


def test_homonym_trap_dorogoy():
    """lemma('дорогой') == 'дорога' — прилагательное о цене стало бы дорогой.

    Поэтому «дорогой» в словаре отсутствует, цена ловится другими словами.
    """
    assert lemma("дорогой") == "дорога"          # ловушка существует
    got = M.match("отель дорогой, цена завышена")
    assert "transport" not in got, "цена не должна попадать в транспорт"
    assert "price_quality" in got


def test_all_parts_of_speech_are_covered():
    """«шум», «шумно», «шумный» — три разные леммы одного понятия."""
    for text in ("очень шумно ночью", "шумный номер", "постоянный шум"):
        assert "quiet" in M.match(text), text


def test_negation_removes_complaint():
    assert "quiet" not in M.match("не было шумно, спали отлично")
    assert "quiet" in M.match("было очень шумно")


def test_negation_of_positive_word_creates_complaint():
    """«не соответствует» — это жалоба, а не её снятие.

    Первая версия теряла ровно ту жалобу, ради которой аспект заводился.
    """
    assert "expectations" in M.match("номер не соответствует фотографиям")
    assert "safety" in M.match("нет охраны, район стрёмный")
    assert "cleanliness" in M.match("не убирают в номере")


def test_praise_in_cons_box_detected_structurally():
    """Разворот «но ... не проблема» ловится структурой, не списком фраз."""
    assert looks_like_praise_in_cons("читала про шум, но мы никого не слышали")
    assert looks_like_praise_in_cons("номер маловат, но это не проблема")
    assert looks_like_praise_in_cons("нареканий нет")
    assert not looks_like_praise_in_cons("ужасный шум всю ночь")


def test_informativeness_separates_empty_from_detailed():
    assert informativeness("Всё супер") < 0.3
    assert informativeness(
        "Номер чистый, кровать удобная, завтрак разнообразный, "
        "персонал вежливый, расположение рядом с метро") > 0.6


def test_matcher_is_fast_enough():
    """200 отзывов × ~3 фрагмента должны разбираться за доли секунды."""
    import time
    text = "Шумно ночью, кровать продавленная, завтрак невкусный, персонал грубый"
    start = time.perf_counter()
    for _ in range(600):
        M.match(text)
    elapsed = time.perf_counter() - start
    assert elapsed < 1.0, f"600 разборов заняли {elapsed:.2f}s"


def test_generic_words_do_not_fire():
    """«Готовы помочь» не про еду, «номер» сам по себе не про комфорт."""
    assert "food" not in M.match("готовы помочь в любой момент")
    assert M.match("номер был") == set()


def test_clause_splitting_uses_a_raw_regex():
    """Разбиение на части должно ловить союзы, а не символ забоя.

    В обычной строке «\b» — это управляющий символ (0x08), а не граница
    слова. Регулярка компилируется без ошибок и молча перестаёт делить
    фразу по союзам. Проект уже наступал на это в лексиконе аспектов, и
    здесь наступил снова — тест закрывает класс ошибки, а не случай.
    """
    from app.pipeline.local_intent import _clauses

    parts = _clauses("хочется тихо и чтобы завтрак нормальный")
    assert "хочется тихо" in parts, parts
    assert "чтобы завтрак нормальный" in parts, parts

    # Целая фраза остаётся: короткие запросы делить незачем.
    assert "хочется тихо и чтобы завтрак нормальный" in parts

    # Запятые тоже делят.
    assert "до 15 тысяч" in _clauses("еду с женой, до 15 тысяч")


def test_neutral_anchor_list_covers_trip_circumstances():
    """Нулевой класс обязан описывать обстоятельства, а не предпочтения.

    Он существует ровно для того, чтобы «еду с женой на годовщину» не
    превращалось в приоритет «завтрак» (замерено: близость 0.57 — выше,
    чем у истинного срабатывания honesty 0.52; порогом не разделяется).
    """
    from app.pipeline.local_intent import ANCHORS, NEUTRAL

    assert len(NEUTRAL) >= 6, "слишком мало примеров — класс будет неустойчив"

    # В нейтральных фразах не должно быть слов, по которым мы ловим
    # приоритеты, иначе класс начнёт глушить настоящие срабатывания.
    priority_words = {w for phrases in ANCHORS.values()
                      for p in phrases for w in p.lower().split()}
    for phrase in NEUTRAL:
        overlap = {w for w in phrase.lower().split() if w in priority_words
                   and len(w) > 4}
        assert not overlap, f"«{phrase}» пересекается с якорями приоритетов: {overlap}"
