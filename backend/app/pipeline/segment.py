"""Work out who wrote each review.

Tutu tags reviews with `trip.kind` and `trip.lineup`, but coverage is partial —
measured on a 200-review corpus (hotel 7655031, Kazan):

    trip.kind    62%  (Отдых 109, Командировка 14, missing 77)
    trip.lineup  24%  (couple 22, solo 17, group 8, family 1)

Metadata alone would therefore throw away most of the corpus. Three sources
fill the gaps, in strict priority order — metadata → LLM → regexes — and we
always record *which one* answered (`source`) so the UI can be honest.

How well each source actually works (measured against Tutu's own labels on
2525 reviews — `scripts/eval_segmenter.py`, results in `docs/06-measurements.md`):

    kind    regexes answer 11.9% of the time, 89.6% correct  → useful
    lineup  regexes answer  2.3% of the time, 73.1% correct  → effectively useless

That second row is the whole argument for the LLM layer, and it is a
measurement rather than an assumption. Russian reviews overwhelmingly give
ADVICE ("отлично отдыхать с детьми") rather than state who the author was,
and a phrase like "сын капризничал в номере" carries no token a pattern list
can key on. Only a model that reads the sentence can recover those.

Note the non-breaking spaces in Tutu's labels ("С\\xa0детьми") — matching on a
normal space silently classifies nothing.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

VACATION = "vacation"
BUSINESS = "business"

SOLO = "solo"
COUPLE = "couple"
FAMILY_KIDS = "family_kids"
GROUP = "group"

LINEUPS = (SOLO, COUPLE, FAMILY_KIDS, GROUP)

_KIND_LABELS = {"отдых": VACATION, "командировка": BUSINESS}
_LINEUP_LABELS = {
    "только я": SOLO,
    "с близким человеком": COUPLE,
    "с детьми": FAMILY_KIDS,
    "с компанией": GROUP,
    "с семьей": FAMILY_KIDS,
}

# Text fallbacks. Ordered by specificity — kids beats couple, because
# "с женой и ребёнком" is a family trip, not a romantic one.
#
# CALIBRATED AGAINST TUTU'S OWN LABELS (scripts/eval_segmenter.py, 1123
# lineup-labelled reviews). A looser first version matched a bare "с детьми"
# and scored 57% accuracy at 3.3% coverage — barely better than a coin toss,
# because Russian reviews constantly give ADVICE ("отлично отдыхать с детьми",
# "номер на двоих") rather than stating who the author was. A wrong lineup is
# worse than none: it files a guest into the wrong comparison group and
# corrupts the very contrast the product is built on. So every pattern below
# now demands a first-person travel context, and we abstain otherwise.
#
# This is also the measured case for the LLM layer: "сын капризничал в
# номере" states a family trip without any phrase a pattern list can key on.
#  is load-bearing: without it "я" matches inside "для", and
# "хороший вариант для поездки с компанией" was classified as a group trip.
_PERSON = r"(?:мы|я|нас|наш\w*|вдвоём|вдвоем)"
_TRAVEL_VERB = r"(?:приезжал\w*|приехал\w*|ездил\w*|отдыхал\w*|были|был|была|" \
               r"жил\w*|остановил\w*|заселял\w*|путешествовал\w*|прилетел\w*|летал\w*)"

_LINEUP_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (FAMILY_KIDS, re.compile(
        rf"({_TRAVEL_VERB}[^.!?]{{0,40}}?\b[си]\s+(ребен|ребён|детьм|дочк|сын|малыш)"
        rf"|{_PERSON}\s+[^.!?]{{0,20}}?\b[си]\s+(ребен|ребён|детьм|малыш)"
        r"|наш(ему|его|ей|а|и|им)?\s+(ребен|ребён|сын|доч|дет)"
        r"|с\s+нашим\s+(ребен|ребён|сын|малыш)"
        r"|коляск|детск(ая|ую|ой|ю)\s+кроват"
        r"|всей семьей|всей семьёй)", re.I)),
    (GROUP, re.compile(
        rf"({_TRAVEL_VERB}[^.!?]{{0,40}}?\bс\s+(друз|компани|коллег)"
        rf"|{_PERSON}\s+[^.!?]{{0,20}}?\bс\s+(друз|компани|коллег)"
        r"|вчетвером|впятером|нашей компани)", re.I)),
    (COUPLE, re.compile(
        r"(вдвоем|вдвоём"
        r"|с\s+(жен(ой|ои)|мужем|девушкой|парнем|супруг|любим)"
        r"|медовый месяц)", re.I)),
    (SOLO, re.compile(
        r"(один\s+(жил|остановил|приех|был)|одна\s+(жила|остановил|приех)"
        r"|в одиночку|сам приехал|я приехал один|ездил один|была одна)", re.I)),
)

_BUSINESS_PATTERN = re.compile(
    r"(командировк|по работе|рабочая поездк|деловая поездк|конференц|"
    r"на выставк|по делам|бизнес-поездк)", re.I)
_VACATION_PATTERN = re.compile(
    r"(отдых|отпуск|выходны|путешеств|погулять|туристич|экскурс)", re.I)


def _norm(value: str | None) -> str:
    """Fold non-breaking spaces and case so label matching actually works."""
    if not value:
        return ""
    return unicodedata.normalize("NFKC", value).replace(" ", " ").strip().lower()


@dataclass(slots=True)
class ReviewSegment:
    kind: str | None = None
    lineup: str | None = None
    kind_source: str = "unknown"      # metadata | inferred | unknown
    lineup_source: str = "unknown"
    evidence: list[str] = field(default_factory=list)


def review_text(review: dict) -> str:
    parts = [
        t.get("text", "")
        for t in (review.get("texts") or [])
        if (t.get("text") or "").strip() not in ("", "-")
    ]
    return "  ".join(parts)


def classify(review: dict) -> ReviewSegment:
    """Assign a trip context to one review. Metadata wins; text fills gaps."""
    seg = ReviewSegment()
    trip = review.get("trip") or {}

    # --- metadata -----------------------------------------------------------
    kind_label = _norm((trip.get("kind") or {}).get("text"))
    if kind_label in _KIND_LABELS:
        seg.kind = _KIND_LABELS[kind_label]
        seg.kind_source = "metadata"

    for entry in trip.get("lineup") or []:
        label = _norm(entry.get("text"))
        if label in _LINEUP_LABELS:
            seg.lineup = _LINEUP_LABELS[label]
            seg.lineup_source = "metadata"
            break

    # --- LLM verdict --------------------------------------------------------
    # Ranks between metadata and regexes: it reads the whole sentence, so it
    # catches "сын капризничал в номере" where a pattern list cannot — but a
    # label Tutu itself set still wins.
    llm = review.get("_llm_segment")
    if llm:
        llm_kind, llm_lineup = llm
        if seg.lineup is None and llm_lineup:
            seg.lineup, seg.lineup_source = llm_lineup, "llm"
        if seg.kind is None and llm_kind:
            seg.kind, seg.kind_source = llm_kind, "llm"

    # --- локальная модель ---------------------------------------------------
    # Между облачной LLM и правилами: видит смысл там, где нет подстроки.
    local = review.get("_local_segment")
    if local:
        loc_kind, loc_lineup = local
        if seg.lineup is None and loc_lineup:
            seg.lineup, seg.lineup_source = loc_lineup, "local"
        if seg.kind is None and loc_kind:
            seg.kind, seg.kind_source = loc_kind, "local"

    # --- text inference -----------------------------------------------------
    text = review_text(review)
    if not text:
        return seg

    if seg.lineup is None:
        for lineup, pattern in _LINEUP_PATTERNS:
            if (m := pattern.search(text)):
                seg.lineup = lineup
                seg.lineup_source = "inferred"
                seg.evidence.append(m.group(0))
                break

    if seg.kind is None:
        if (m := _BUSINESS_PATTERN.search(text)):
            seg.kind, seg.kind_source = BUSINESS, "inferred"
            seg.evidence.append(m.group(0))
        elif (m := _VACATION_PATTERN.search(text)):
            seg.kind, seg.kind_source = VACATION, "inferred"
            seg.evidence.append(m.group(0))

    return seg


def affinity(seg: ReviewSegment, kind: str, lineup: str) -> float:
    """How much this reviewer counts as *your* travel twin, in [0, 1].

    A graded score rather than a filter: with lineup metadata on only a
    quarter of reviews, a hard filter would discard the corpus. Partial
    matches still carry signal, they just carry less of it.
    """
    score = 0.0

    if seg.lineup == lineup:
        score += 0.60
    elif seg.lineup is None:
        score += 0.15          # unknown, not contradictory
    elif {seg.lineup, lineup} == {COUPLE, SOLO}:
        score += 0.20          # adjacent: both are quiet, small-party trips
    elif {seg.lineup, lineup} == {GROUP, FAMILY_KIDS}:
        score += 0.20          # adjacent: both are multi-person, noisy trips
    # else: a known, contradictory lineup contributes nothing. It must rank
    # BELOW "unknown" — a confirmed group trip is worse evidence about a
    # toddler's night than a review with no label at all.

    if seg.kind == kind:
        score += 0.40
    elif seg.kind is None:
        score += 0.12

    # Confidence in a derived label is real but lower than a Tutu label.
    # The LLM and the regexes carry the same penalty until we have a measured
    # accuracy for each (see scripts/eval_segmenter.py) — assuming the model
    # is better without having measured it would be exactly the kind of
    # unfounded claim this product exists to argue against.
    if seg.lineup_source in ("inferred", "llm", "local"):
        score -= 0.05
    if seg.kind_source in ("inferred", "llm", "local"):
        score -= 0.03

    return max(0.0, min(1.0, score))


TWIN_THRESHOLD = 0.55
"""Above this, we are willing to call someone a travel twin in the UI."""

EVIDENCE_GAMMA = 2.2
"""Sharpening exponent applied to affinity when tallying aspect evidence.

Affinity is deliberately generous — with `trip.lineup` present on only ~24%
of reviews, a strict filter would throw away three quarters of the corpus.
But using it raw makes "your twins" almost identical to "everyone", and the
personal rating collapses onto the public one.

Raising it to a power keeps the whole corpus in play while making a real
match dominate: 1.00 stays 1.00, while an all-unknown review (0.27) drops to
0.05 — a ~19x preference for genuine twins.
"""


def evidence_weight(aff: float) -> float:
    return aff ** EVIDENCE_GAMMA


def outgroup_weight(aff: float) -> float:
    """Weight of this reviewer as a NON-twin — the control group.

    Measured on live data: comparing your segment against *everyone* barely
    moves anything, because "everyone" is dominated by, and includes, your
    own segment. Complaint share about noise runs 0.44 for solo travellers,
    0.62 for couples and 0.69 for groups — a 0.25 spread that mostly
    cancels out against the mean.

    Comparing your segment against the people who are NOT like you keeps the
    full contrast. This is the control group for that comparison.
    """
    return (1.0 - aff) ** EVIDENCE_GAMMA
