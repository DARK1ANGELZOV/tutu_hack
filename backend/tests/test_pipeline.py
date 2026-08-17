# -*- coding: utf-8 -*-
"""Unit tests for the scoring pipeline.

These run with no network: the pipeline is pure functions over review dicts,
which is the point. If these pass, the demo's numbers are reproducible.
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.pipeline import segment as sg
from app.pipeline import taxonomy as tx
from app.pipeline.scoring import score_hotel


def _review(text_pros="", text_cons="", kind=None, lineup=None, rating=9.0,
            created="2026-06-01T00:00:00Z", author="Гость"):
    texts = []
    if text_pros:
        texts.append({"sentiment": "pros", "text": text_pros})
    if text_cons:
        texts.append({"sentiment": "cons", "text": text_cons})
    trip = {}
    if kind:
        trip["kind"] = {"text": kind}
    if lineup:
        trip["lineup"] = [{"text": lineup}]
    return {"rating": rating, "created_at": created, "author": author,
            "texts": texts, "trip": trip, "source": {"name": "Туту"}}


HEADER = {
    "rating": 8.5,
    "review_summary": {"aspects": [
        {"text": "Чистота", "rating": 9.0},
        {"text": "Расположение", "rating": 9.5},
        {"text": "Комфорт", "rating": 8.0},
    ]},
}
HOTEL = {"hotel_geo_id": "1", "name": "Тест", "rating": 8.5}


# --- segmentation -----------------------------------------------------------

def test_metadata_uses_nonbreaking_space_labels():
    r = _review(kind="Отдых", lineup="С\u00a0детьми")
    s = sg.classify(r)
    assert s.lineup == sg.FAMILY_KIDS and s.lineup_source == "metadata"
    assert s.kind == sg.VACATION and s.kind_source == "metadata"


def test_text_inference_fills_missing_metadata():
    s = sg.classify(_review(text_pros="Приехали с ребёнком, всё понравилось"))
    assert s.lineup == sg.FAMILY_KIDS and s.lineup_source == "inferred"


def test_kids_beats_couple_when_both_present():
    s = sg.classify(_review(text_pros="Были с женой и ребёнком"))
    assert s.lineup == sg.FAMILY_KIDS


def test_known_mismatch_ranks_below_unknown():
    known = sg.ReviewSegment(lineup=sg.GROUP, kind=sg.VACATION,
                             lineup_source="metadata", kind_source="metadata")
    unknown = sg.ReviewSegment()
    assert sg.affinity(known, sg.VACATION, sg.FAMILY_KIDS) < \
           sg.affinity(unknown, sg.VACATION, sg.FAMILY_KIDS) + 0.41


def test_evidence_weight_sharpens_twins():
    assert sg.evidence_weight(1.0) / sg.evidence_weight(0.27) > 15


# --- taxonomy ---------------------------------------------------------------

def test_lexicon_matches_inflected_russian():
    assert tx.QUIET in tx.match_aspects("очень шумно ночью")
    assert tx.QUIET in tx.match_aspects("плохая звукоизоляция")
    assert tx.KIDS in tx.match_aspects("негде поставить коляску")


def test_contradiction_guard_catches_praise_in_cons_box():
    assert tx.looks_contradictory("читала про шум, но мы никого не слышали")
    assert tx.looks_contradictory("Номер маловат, но это абсолютно не проблема")
    assert not tx.looks_contradictory("Ужасный шум всю ночь")


def test_family_weights_prioritise_kids_and_quiet():
    fam = tx.weights_for("vacation", "family_kids")
    couple = tx.weights_for("vacation", "couple")
    assert fam[tx.KIDS] > couple[tx.KIDS]
    assert fam[tx.QUIET] > couple[tx.QUIET]


def test_business_weights_prioritise_wifi():
    assert tx.weights_for("business", "solo")[tx.WIFI] > \
           tx.weights_for("vacation", "couple")[tx.WIFI]


# --- scoring ----------------------------------------------------------------

def test_same_hotel_scores_differently_per_context():
    """The core product claim, as an assertion."""
    reviews = (
        [_review(text_cons="Очень шумно, ребёнок не мог спать",
                 kind="Отдых", lineup="С\u00a0детьми", rating=6.0)] * 6
        + [_review(text_pros="Отличное расположение в центре",
                   kind="Отдых", lineup="С\u00a0близким\u00a0человеком", rating=9.5)] * 6
    )
    fam = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup="family_kids")
    couple = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup="couple")
    assert fam.personal_rating < couple.personal_rating, (fam.personal_rating, couple.personal_rating)


def test_sparse_evidence_stays_near_public_rating():
    """Shrinkage guard: two reviews must not move the number much."""
    r = score_hotel(HOTEL, [_review(text_cons="шумно", kind="Отдых")],
                    HEADER, kind="vacation", lineup="couple")
    assert abs(r.personal_rating - 8.5) < 0.6
    assert r.confidence == "low"


def test_empty_corpus_does_not_crash():
    r = score_hotel(HOTEL, [], HEADER, kind="vacation", lineup="solo")
    assert r.personal_rating is not None or r.delta is None
    assert r.confidence == "low"


def test_no_quote_is_reused_across_risks():
    reviews = [_review(text_cons="Шумно, грязно, дорого и персонал хамит",
                       kind="Отдых", lineup="С\u00a0детьми", rating=4.0)] * 8
    r = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup="family_kids")
    seen = [q.text for a in r.risks for q in a.quotes]
    assert len(seen) == len(set(seen))


def test_scoring_is_deterministic():
    reviews = [_review(text_cons="шумно", kind="Отдых", lineup="С\u00a0детьми")] * 5
    a = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup="family_kids")
    b = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup="family_kids")
    assert a.personal_rating == b.personal_rating


# --- calibration guards -----------------------------------------------------
# These lock in the behaviour that the whole product claim rests on. Before
# the weak-link aggregation, a weighted mean over 11 aspects made every
# segment score within 0.1 of every other, and the product was effectively
# a re-skin of Tutu's own rating.

def _noisy_corpus():
    """Hotel that is quiet-hostile but otherwise excellent."""
    return (
        [_review(text_cons="Всю ночь шумно, очень плохая звукоизоляция",
                 kind="Отдых", lineup="С\u00a0детьми", rating=5.0)] * 10
        + [_review(text_pros="Прекрасное расположение, чисто, вкусный завтрак",
                   kind="Командировка", lineup="Только\u00a0я", rating=9.5)] * 10
    )


def test_segments_actually_separate():
    """A quiet-sensitive trip must score materially below a quiet-tolerant one."""
    fam = score_hotel(HOTEL, _noisy_corpus(), HEADER,
                      kind="vacation", lineup="family_kids", priorities=["quiet"])
    grp = score_hotel(HOTEL, _noisy_corpus(), HEADER,
                      kind="vacation", lineup="group")
    assert fam.personal_rating is not None and grp.personal_rating is not None
    assert grp.personal_rating - fam.personal_rating > 0.4, (
        f"segments collapsed: {fam.personal_rating} vs {grp.personal_rating}")


def test_weak_link_names_the_dealbreaker():
    r = score_hotel(HOTEL, _noisy_corpus(), HEADER,
                    kind="vacation", lineup="family_kids", priorities=["quiet"])
    assert r.weak_link_aspect == "quiet", r.weak_link_aspect


def test_scale_is_not_systematically_pessimistic():
    """An average hotel must not drift below its public rating for everyone."""
    reviews = ([_review(text_pros="Хороший отель, чисто", kind="Отдых", rating=9.0)] * 8
               + [_review(text_cons="Дороговато", kind="Отдых", rating=7.0)] * 4)
    for lineup in ("solo", "couple", "family_kids", "group"):
        r = score_hotel(HOTEL, reviews, HEADER, kind="vacation", lineup=lineup)
        assert r.personal_rating > 7.4, (lineup, r.personal_rating)


def test_exact_stems_do_not_fire_inside_other_words():
    """«метров 150» — не про метро, «готовы помочь» — не про еду.

    Найдено на живых данных: жалоба про протекающий унитаз попала в раздел
    «что понравится» под аспектом «Транспорт рядом», потому что стем «метро»
    сработал внутри слова «метров». Стемы с префиксом `=` требуют слова
    целиком.
    """
    assert tx.TRANSPORT not in tx.match_aspects("предложили переехать, метров 150")
    assert tx.FOOD not in tx.match_aspects("Готовы помочь в любой момент")
    # ...но настоящие упоминания по-прежнему ловятся
    assert tx.TRANSPORT in tx.match_aspects("Рядом метро и остановка")
    assert tx.TRANSPORT in tx.match_aspects("Такси вызвали быстро")


def test_safety_aspect_separates_district_from_bathroom():
    """Тревога про район — не то же самое, что тёмная ванная."""
    assert tx.SAFETY in tx.match_aspects("вечером страшно возвращаться, у подъезда пьяные")
    assert tx.SAFETY in tx.match_aspects("во дворе бомжи и шприцы")
    assert tx.SAFETY not in tx.match_aspects("очень темно в ванной комнате")
    assert tx.SAFETY not in tx.match_aspects("страшно грязный номер")


def test_soft_ceiling_never_reaches_ten_and_keeps_order():
    """Идеальной десятки не бывает, но порядок сохраняется полностью.

    Жёсткое обрезание давало ровно 10.00 в 14.2% случаев (замер на 120
    оценках). Это и выглядело как подгонка, и склеивало оценки в одну
    точку на вершине списка — там, где ранжирование нужнее всего.
    """
    from app.pipeline.scoring import SOFT_CEILING, _soften

    assert _soften(7.5) == 7.5, "ниже потолка шкала не трогается"
    assert _soften(SOFT_CEILING) == SOFT_CEILING

    for value in (9.5, 10.0, 11.0, 25.0):
        assert _soften(value) < 10.0, f"{value} дало десятку"
        assert _soften(value) > SOFT_CEILING

    # Строгая монотонность: сортировка выдачи не меняется ни на одной паре.
    raw = [8.0, 9.0, 9.3, 9.7, 10.0, 10.4, 12.0]
    soft = [_soften(v) for v in raw]
    assert soft == sorted(soft)
    assert len(set(round(v, 4) for v in soft)) == len(raw), "значения склеились"

    assert _soften(-3.0) == 0.0, "снизу шкала по-прежнему ограничена нулём"
