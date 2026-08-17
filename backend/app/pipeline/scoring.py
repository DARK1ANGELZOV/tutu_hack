"""Recompute a hotel's rating for one specific trip context.

Design rule the whole product rests on: **no language model may invent a
number or a fact here.** This module is pure arithmetic over evidence that
was extracted from verbatim review text. It is deterministic, unit-testable,
and reproducible — run it twice, get the same 7.2.

The pipeline, per hotel:

    reviews ──▶ segment each author        (segment.classify)
            ──▶ affinity to *your* trip    (segment.affinity)
            ──▶ tag fragments with aspects (taxonomy.match_aspects)
                 polarity = Tutu's own pros/cons tag, never inferred
            ──▶ per-aspect Bayesian score, weighted by affinity
            ──▶ re-weight aspects by trip context
            ──▶ blend with the twins' own mean rating

Two statistical guards, because a hotel with three matching reviews must not
be allowed to produce a confident 9.8:

* **Shrinkage.** Every aspect score is pulled toward a prior (Tutu's own
  published aspect score, or the hotel's global rating) with strength `k`.
  Little evidence ⇒ the answer stays near the public number, which is the
  correct default. Lots of evidence ⇒ the twins take over.
* **Effective sample size.** Reviews count fractionally, by affinity, so
  `n_eff` reflects real evidence rather than raw row count.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from . import corpus as corpus_mod
from . import segment as seg_mod
from . import taxonomy as tx

# Shrinkage strengths, in "equivalent reviews".
ASPECT_PRIOR_K = 4.0      # for all-guest tallies (raw counts)
PEER_PRIOR_K = 1.5        # for twin tallies (sharpened weights are small)
RATING_PRIOR_K = 4.0

# Aspect scores move on two independent terms:
#
#   ABS  — is this aspect a weak spot of the hotel *for everyone*?
#          Measured against the hotel's own complaint baseline.
#          Small for the six aspects Tutu already scores (their published
#          number already encodes absolute quality — double-counting it
#          would just re-derive the public rating), full-strength for the
#          five derived aspects, where nothing else carries the signal.
#   PERS — do *your twins* complain more than the average guest does?
#          Measured against that same aspect's all-guest rate, so a topic
#          everyone grumbles about (noise) contributes nothing unless your
#          segment grumbles about it disproportionately.
#
# Splitting them is what keeps the personal rating from being a systematically
# gloomier copy of the public one.
AMP_ABS_TUTU = 3.0
AMP_ABS_DERIVED = 8.0
AMP_PERSONAL = 9.0

# --- aggregation ------------------------------------------------------------
# A weighted MEAN over 11 aspects cannot express personalisation, and we
# measured exactly that: on АМАКС Сафар the aspects move hard between
# segments (Тишина 6.12 for a couple vs 8.10 on a business trip; Расположение
# 10.0 vs 7.41) yet the means land on 7.84 / 7.77 / 7.88. Aspects moving in
# opposite directions cancel, so the mean is nearly constant by construction.
#
# People do not book on an average. One dealbreaker sinks a hotel however
# good the rest is: a family will not take a 6.1-for-noise room because the
# location scores 10. So the score is the mean MINUS a penalty for the worst
# thing that matters to you — the weak link.
WEAK_LINK_TARGET = 8.5     # below this an aspect starts hurting
WEAK_LINK_PENALTY = 0.82   # how hard the worst important aspect bites
WEAK_LINK_MEAN_MIX = 0.45  # blend worst-aspect with average shortfall
PEER_TILT = 0.35           # pull toward what your twins actually rated

# The penalty is applied RELATIVE to a reference weak link, not absolutely.
# Without this every hotel scored ~0.7 below its public rating and the
# product read as "everything is worse than Tutu says" — which is not a
# personal rating, just a gloomier one.
#
# The value is CALIBRATED, not derived: it is chosen so that the mean delta
# to the public rating across 30 hotels in 5 cities sits near zero, i.e. the
# scale is unbiased and deltas go both ways. Re-derive with
# `python scripts/calibrate.py` if the aspect weights or lexicon change.
WEAK_LINK_BASELINE = 1.50

# --- мягкий потолок шкалы ---------------------------------------------------
# Жёсткое `min(10, x)` давало ровно 10.00 в 14.2% случаев (замер: 120 оценок,
# 5 городов, 3 контекста). Две беды сразу, и обе бьют по главному:
#
#   1. «10.00 из 10» читается как подгонка. Продукт, который весь построен на
#      том, что число можно проверить, не может показывать идеальный балл
#      каждому седьмому отелю.
#   2. Семнадцать оценок склеивались в одну точку — на ВЕРШИНЕ списка, где
#      ранжирование как раз и нужно. Кто первый, решал порядок из Туту.
#
# Поэтому выше SOFT_CEILING шкала сжимается асимптотически: преобразование
# монотонное (порядок сохраняется полностью), значения остаются различимыми,
# а десятки не бывает никогда — потому что идеальных отелей не бывает.
SOFT_CEILING = 9.0
SOFT_SPAN = 10.0 - SOFT_CEILING
WEAK_LINK_PRIOR_K = 6.0    # evidence needed before the weak link is believed

# A complaint from 2016 is not evidence about tonight. Evidence decays with a
# 3-year half-life, floored so old reviews still count for something on
# hotels whose corpus is mostly historical.
RECENCY_HALFLIFE_DAYS = 1095.0
RECENCY_FLOOR = 0.15

MIN_EVIDENCE_FOR_RISK = 0.6   # effective mentions before we flag anything
MIN_EVIDENCE_ALL = 2.0        # ...and this many mentions corpus-wide
MAX_QUOTES_PER_ASPECT = 2
DEFAULT_PRIOR = 8.0


def _soften(value: float) -> float:
    """Сжать верх шкалы, сохранив порядок.

    Ниже SOFT_CEILING ничего не меняется — там значения и так различимы.
    Выше applied `tanh`: 10.0 → 9.76, 11.0 → 9.96, ровно 10 не достигается
    никогда. Преобразование строго возрастающее, поэтому сортировка выдачи
    не меняется ни на одной паре.
    """
    if value <= SOFT_CEILING:
        return max(0.0, value)
    return SOFT_CEILING + SOFT_SPAN * math.tanh((value - SOFT_CEILING) / SOFT_SPAN)


@dataclass(slots=True)
class Quote:
    text: str
    author: str
    date: str
    rating: float | None
    segment_label: str
    sentiment: str
    affinity: float
    source: str
    recency: float = 1.0
    specificity: float = 1.0   # 1 / (aspects this fragment touches)

    @property
    def pick_score(self) -> float:
        """How quotable this fragment is *for this aspect*.

        Rewards a fragment that is about one thing (specificity), written by
        a real twin (affinity), recently (recency), and briefly — a 400-word
        rant matches every lexicon and proves nothing.
        """
        brevity = 1.0 if len(self.text) <= 180 else 0.55
        return self.affinity * self.recency * self.specificity * brevity


@dataclass(slots=True)
class AspectResult:
    aspect: str
    label: str
    weight: float
    score: float | None          # 0..10 after re-weighting evidence
    public_score: float | None   # Tutu's published number, if any
    pos_mentions: float
    neg_mentions: float
    neg_all_count: float         # сколько всего жалоб по корпусу — база отбора
    neg_share: float             # complaint share among YOUR twins
    everyone_neg_share: float    # complaint share among all reviewers
    other_neg_share: float       # complaint share among people UNLIKE you
    baseline_neg_share: float    # this hotel's own overall complaint rate
    is_derived: bool             # true = Tutu does not score this at all
    complaint_probability: float | None  # балл → вероятность жалобы (docs/16)
    validated: dict | None       # доказано строгой проверкой (docs/15)
    underpowered: dict | None    # данных мало — честно сообщаем, сколько нужно
    beats_rating: bool           # предсказываем точнее публичного рейтинга
    quotes: list[Quote] = field(default_factory=list)

    @property
    def personal_gap(self) -> float:
        """How much more your twins complain than the average guest.

        This is the personalisation signal itself: >0 means the problem is
        specifically yours, not the hotel's in general.
        """
        return round(self.neg_share - self.other_neg_share, 3)


@dataclass(slots=True)
class PersonalRating:
    hotel_id: str
    name: str
    public_rating: float | None
    personal_rating: float | None
    delta: float | None
    confidence: str              # high | medium | low
    twins_count: int
    n_effective: float
    reviews_analysed: int
    weak_link: float             # size of the weak-link penalty applied
    weak_link_aspect: str | None # which aspect is the dealbreaker for you
    fraud: dict | None           # признаки накрутки в корпусе
    drift: dict | None           # менялось ли качество скачком
    aspects: list[AspectResult]
    risks: list[AspectResult]           # главные проблемы отеля (частотные)
    personal_risks: list[AspectResult]  # что бьёт именно по вашему сегменту
    highlights: list[AspectResult]
    verdict: str
    # Слагаемые итоговой формулы. Хранятся, а не пересчитываются заново:
    # объяснение оценки должно воспроизводить ТО ЖЕ число, что показано
    # пользователю. Реконструкция по округлённым полям рано или поздно
    # разойдётся с оригиналом, и объяснение станет враньём.
    aspect_signal: float | None = None   # взвешенное среднее по аспектам
    peer_signal: float | None = None     # оценка двойников после усадки

    def to_dict(self) -> dict:
        return asdict(self)


_SEGMENT_LABELS = {
    seg_mod.SOLO: "один",
    seg_mod.COUPLE: "пара",
    seg_mod.FAMILY_KIDS: "с детьми",
    seg_mod.GROUP: "компания",
}
_KIND_LABELS = {seg_mod.VACATION: "отдых", seg_mod.BUSINESS: "командировка"}


def _segment_label(s: seg_mod.ReviewSegment) -> str:
    parts = [_SEGMENT_LABELS.get(s.lineup or ""), _KIND_LABELS.get(s.kind or "")]
    label = ", ".join(p for p in parts if p)
    return label or "без указания"


def _recency(raw: str | None) -> float:
    """Exponential decay on review age, floored at RECENCY_FLOOR."""
    if not raw:
        return RECENCY_FLOOR
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return RECENCY_FLOOR
    age_days = max(0.0, (datetime.now(timezone.utc) - dt).days)
    decay = 0.5 ** (age_days / RECENCY_HALFLIFE_DAYS)
    return max(RECENCY_FLOOR, decay)


def _fmt_date(raw: str | None) -> str:
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
        return dt.strftime("%d.%m.%Y")
    except ValueError:
        return raw[:10]


def _public_aspects(header: dict) -> dict[str, float]:
    """Pull Tutu's own six aspect scores out of the hotel header."""
    out: dict[str, float] = {}
    for entry in (header.get("review_summary") or {}).get("aspects") or []:
        key = tx.TUTU_ASPECT_NAMES.get((entry.get("text") or "").strip().lower())
        rating = entry.get("rating")
        if key and isinstance(rating, (int, float)):
            out[key] = float(rating)
    return out


def _confidence(n_eff: float) -> str:
    if n_eff >= 12:
        return "high"
    if n_eff >= 4:
        return "medium"
    return "low"


# Веса отзывов переиспользуются между контекстами одного корпуса.
_WEIGHTS_CACHE: dict[int, dict[int, float]] = {}


def score_hotel(
    hotel: dict,
    reviews: list[dict],
    header: dict,
    *,
    kind: str,
    lineup: str,
    priorities: list[str] | None = None,
) -> PersonalRating:
    """Produce the personal rating for one hotel under one trip context."""
    weights = tx.weights_for(kind, lineup, priorities)
    public_rating = header.get("rating") or hotel.get("rating")
    public_rating = float(public_rating) if isinstance(public_rating, (int, float)) else None
    public_aspects = _public_aspects(header)

    # --- pass 1: segment authors and accumulate aspect evidence -------------
    # Two parallel tallies. `*_peer` is affinity-weighted (your twins);
    # `*_all` counts every reviewer equally. The DIFFERENCE between them is
    # the personalisation signal — an absolute tally alone cannot tell
    # "this hotel is noisy" apart from "this hotel is noisy *for you*".
    pos: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    neg: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    pos_all: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    neg_all: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    pos_out: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    neg_out: dict[str, float] = {a: 0.0 for a in tx.ALL_ASPECTS}
    quotes: dict[str, list[Quote]] = {a: [] for a in tx.ALL_ASPECTS}

    rating_num = 0.0
    rating_den = 0.0
    n_eff = 0.0
    twins = 0
    # Вес отзыва не зависит от контекста поездки — считаем один раз.
    weights_cache = _WEIGHTS_CACHE.setdefault(id(reviews), {})

    # Накрутка считается один раз на корпус: пустые пятёрки в день всплеска
    # получают вес 0.2 вместо 1.0, чтобы «Всё супер» не перебивало
    # содержательную жалобу количеством.
    fraud, drift = corpus_mod.analyse_corpus(reviews)

    for review in reviews:
        s = seg_mod.classify(review)
        aff = seg_mod.affinity(s, kind, lineup)
        # Информативность отзыва — отдельный множитель к его весу (пункт 14).
        info = weights_cache.get(id(review))
        if info is None:
            info = corpus_mod.review_weight(review, fraud)
            weights_cache[id(review)] = info
        n_eff += seg_mod.evidence_weight(aff)
        if aff >= seg_mod.TWIN_THRESHOLD:
            twins += 1

        w = seg_mod.evidence_weight(aff) * info   # заострение × информативность
        w_out = seg_mod.outgroup_weight(aff) * info

        rating = review.get("rating")
        if isinstance(rating, (int, float)) and w > 0:
            rating_num += w * float(rating)
            rating_den += w

        label = _segment_label(s)
        rec = _recency(review.get("created_at"))
        w *= rec                      # stale evidence counts for less
        w_out *= rec
        date = _fmt_date(review.get("created_at"))
        author = review.get("author") or "Гость"
        source = ((review.get("source") or {}).get("name")) or "Туту"

        for frag in review.get("texts") or []:
            text = (frag.get("text") or "").strip()
            if text in ("", "-") or len(text) < 4:
                continue
            sentiment = frag.get("sentiment") or "pros"
            if sentiment == "cons" and tx.looks_contradictory(text):
                continue      # a compliment typed into the "минусы" box
            is_pos = sentiment == "pros"
            peer_bucket = pos if is_pos else neg
            all_bucket = pos_all if is_pos else neg_all
            out_bucket = pos_out if is_pos else neg_out

            matched = tx.match_aspects(text)
            # A fragment touching six aspects is a rant, not evidence about
            # any one of them. Spread its weight rather than counting it
            # six times over.
            spec = 1.0 / max(1, len(matched))
            for aspect in matched:
                all_bucket[aspect] += rec * spec
                out_bucket[aspect] += w_out * spec
                if w <= 0.005:
                    continue
                peer_bucket[aspect] += w * spec
                quotes[aspect].append(Quote(
                    text=text, author=author, date=date,
                    rating=float(rating) if isinstance(rating, (int, float)) else None,
                    segment_label=label, sentiment=sentiment,
                    affinity=round(aff, 3), source=source,
                    recency=round(rec, 3), specificity=round(spec, 3),
                ))

    # This hotel's own complaint baseline: what share of all aspect mentions,
    # across all guests, are negative. Scores move relative to THIS, so a
    # generally-grumbly review culture does not drag every hotel down.
    total_all = sum(pos_all.values()) + sum(neg_all.values())
    baseline_neg = (sum(neg_all.values()) / total_all) if total_all else 0.25

    # --- pass 2: per-aspect differential score ------------------------------
    aspects: list[AspectResult] = []
    for aspect in tx.ALL_ASPECTS:
        p, n = pos[aspect], neg[aspect]
        total = p + n
        total_a = pos_all[aspect] + neg_all[aspect]
        is_derived = aspect in tx.DERIVED_ASPECTS
        prior = public_aspects.get(aspect, public_rating or DEFAULT_PRIOR)

        total_o = pos_out[aspect] + neg_out[aspect]
        peer_neg = (n / total) if total else 0.0
        every_neg = (neg_all[aspect] / total_a) if total_a else 0.0
        other_neg = (neg_out[aspect] / total_o) if total_o else every_neg

        if total > 0 or total_a > 0:
            amp_abs = AMP_ABS_DERIVED if is_derived else AMP_ABS_TUTU
            shrink_all = total_a / (total_a + ASPECT_PRIOR_K) if total_a else 0.0
            # The contrast is only as trustworthy as its THINNER side: a
            # 40-point gap built on 1.5 twin-mentions is noise.
            contrast_n = min(total, total_o)
            shrink_contrast = contrast_n / (contrast_n + PEER_PRIOR_K) if contrast_n else 0.0

            absolute_term = amp_abs * (every_neg - baseline_neg) * shrink_all
            # vs the control group, not vs the mean — see segment.outgroup_weight
            personal_term = AMP_PERSONAL * (peer_neg - other_neg) * shrink_contrast

            score = max(0.0, min(10.0, prior - absolute_term - personal_term))
        elif not is_derived and aspect in public_aspects:
            score = public_aspects[aspect]   # no twin evidence: keep the public number
        else:
            score = None                      # genuinely unknown — say so

        picked = sorted(quotes[aspect], key=lambda q: q.pick_score, reverse=True)
        aspects.append(AspectResult(
            aspect=aspect,
            label=tx.LABELS[aspect],
            weight=weights.get(aspect, 0.0),
            score=round(score, 2) if score is not None else None,
            public_score=public_aspects.get(aspect),
            pos_mentions=round(p, 2),
            neg_mentions=round(n, 2),
            neg_all_count=round(neg_all[aspect], 2),
            neg_share=round(peer_neg, 3),
            everyone_neg_share=round(every_neg, 3),
            other_neg_share=round(other_neg, 3),
            baseline_neg_share=round(baseline_neg, 3),
            is_derived=is_derived,
            complaint_probability=(corpus_mod.score_to_probability(score, aspect)
                                   if score is not None else None),
            validated=tx.VALIDATED.get(aspect),
            underpowered=tx.UNDERPOWERED.get(aspect),
            beats_rating=aspect in tx.BEATS_RATING,
            quotes=picked,
        ))

    # --- pass 3: combine ----------------------------------------------------
    scored_w = [a for a in aspects if a.score is not None and a.weight > 0]
    num = sum(a.weight * a.score for a in scored_w)
    den = sum(a.weight for a in scored_w)
    aspect_signal = num / den if den else None

    # Weak-link penalty: how badly does the most important failing aspect
    # fail, relative to how much it matters to THIS trip?
    weak_link = 0.0
    top_weak_aspect: str | None = None
    if scored_w:
        w_max = max(a.weight for a in scored_w) or 1.0
        deficits = [
            (a.weight / w_max) * max(0.0, WEAK_LINK_TARGET - (a.score or 0.0))
            for a in scored_w
        ]
        worst = max(deficits)
        mean_def = sum(deficits) / len(deficits)
        weak_link = (1 - WEAK_LINK_MEAN_MIX) * worst + WEAK_LINK_MEAN_MIX * mean_def
        top_weak_aspect = scored_w[deficits.index(worst)].aspect

        # Shrink toward the reference, NOT toward zero. A hotel with one
        # review has no visible weak link, and because the penalty is
        # centred, "no weak link" would otherwise become a large BONUS —
        # ranking unknown hotels above well-evidenced good ones. Caught by
        # test_sparse_evidence_stays_near_public_rating.
        weak_link = (
            (weak_link * n_eff + WEAK_LINK_BASELINE * WEAK_LINK_PRIOR_K)
            / (n_eff + WEAK_LINK_PRIOR_K)
        )

    peer_signal = None
    if rating_den > 0 and public_rating is not None:
        raw_peer = rating_num / rating_den
        peer_signal = (
            (raw_peer * rating_den + public_rating * RATING_PRIOR_K)
            / (rating_den + RATING_PRIOR_K)
        )

    if aspect_signal is not None:
        personal = aspect_signal - WEAK_LINK_PENALTY * (weak_link - WEAK_LINK_BASELINE)
        # Nudge toward what your twins actually scored, without letting the
        # public average dominate again.
        if peer_signal is not None and public_rating is not None:
            personal += PEER_TILT * (peer_signal - public_rating)
    else:
        personal = peer_signal

    personal = round(_soften(personal), 2) if personal is not None else None
    delta = round(personal - public_rating, 2) if personal and public_rating else None

    # --- risks & highlights -------------------------------------------------
    scored = [a for a in aspects if a.weight > 0]
    # РИСКИ: два списка вместо одного — так решил замер, а не вкус.
    #
    # Три holdout-эксперимента (scripts/validate_risks.py, docs/13):
    #   * отбор рисков «по специфичности для сегмента» покрывал 51% реальных
    #     жалоб гостя, простой частотный бейзлайн — 65% (p < 0.001);
    #   * три попытки перебалансировать формулу дали 53%, 50%, 50% — то есть
    #     не помогли.
    #
    # Разбор показал, что метрика «покрытие объёма жалоб» максимизируется
    # частотным отбором ПО ПОСТРОЕНИЮ: самые частые проблемы отеля покрывают
    # больше всего жалоб у любого сегмента. Побить её сегментацией нельзя,
    # и гнаться за этим — подгонка.
    #
    # Правильный вывод не «персонализация не нужна», а «она отвечает на
    # другой вопрос». Человеку нужно и то и другое:
    #   `risks`          — главные проблемы отеля (частотные, надёжные);
    #   `personal_risks` — что из этого бьёт именно по его типу поездки.
    #
    # Мы показываем оба списка и честно говорим, какой на чём основан.
    risk_candidates = [a for a in scored if a.neg_all_count >= 2.0]

    # Главные проблемы отеля: чистая частота жалоб по всему корпусу.
    risks = sorted(
        risk_candidates,
        key=lambda a: a.neg_all_count,
        reverse=True,
    )[:3]

    # Специфичные для сегмента: где ваши двойники жалуются заметно чаще
    # остальных. Список может быть пустым — и это честный ответ.
    personal_risks = sorted(
        (a for a in risk_candidates
         if a.personal_gap >= 0.10
         and a.neg_mentions >= MIN_EVIDENCE_FOR_RISK
         and a.weight >= 0.8),
        key=lambda a: a.personal_gap * a.weight,
        reverse=True,
    )[:2]

    highlights = sorted(
        (a for a in scored
         if a.pos_mentions >= MIN_EVIDENCE_FOR_RISK and a.neg_share <= 0.30),
        key=lambda a: a.weight * (1 - a.neg_share) * min(a.pos_mentions, 10),
        reverse=True,
    )[:3]

    # One fragment must not appear under three different risks. Aspects claim
    # quotes in rank order, so the strongest risk gets first pick.
    used: set[str] = set()
    for group, want in ((risks, "cons"), (personal_risks, "cons"),
                        (highlights, "pros")):
        for a in group:
            chosen: list[Quote] = []
            for q in a.quotes:
                if q.sentiment != want or q.text in used:
                    continue
                chosen.append(q)
                used.add(q.text)
                if len(chosen) == MAX_QUOTES_PER_ASPECT:
                    break
            a.quotes = chosen
    # An aspect that lost every quote to a higher-ranked one has nothing to
    # show the user; drop it rather than render an empty card.
    risks = [a for a in risks if a.quotes]
    personal_risks = [a for a in personal_risks if a.quotes]
    highlights = [a for a in highlights if a.quotes]

    return PersonalRating(
        hotel_id=str(hotel.get("hotel_geo_id") or hotel.get("hotel_id") or ""),
        name=hotel.get("name") or header.get("name") or "",
        public_rating=public_rating,
        personal_rating=personal,
        delta=delta,
        confidence=_confidence(n_eff),
        twins_count=twins,
        n_effective=round(n_eff, 1),
        reviews_analysed=len(reviews),
        weak_link=round(weak_link, 3),
        weak_link_aspect=top_weak_aspect,
        aspect_signal=round(aspect_signal, 4) if aspect_signal is not None else None,
        peer_signal=round(peer_signal, 4) if peer_signal is not None else None,
        fraud=fraud.to_dict(),
        drift=drift.to_dict(),
        aspects=aspects,
        risks=risks,
        personal_risks=personal_risks,
        highlights=highlights,
        verdict=_verdict(delta, twins, _confidence(n_eff)),
    )


def _verdict(delta: float | None, twins: int, confidence: str) -> str:
    """One honest sentence. Never overclaims beyond the evidence."""
    if delta is None:
        return "Недостаточно отзывов, чтобы пересчитать рейтинг под вашу поездку."
    if confidence == "low":
        return (
            f"Мало похожих гостей ({twins}) — оценка ориентировочная, "
            "опирайтесь на публичный рейтинг."
        )
    if delta <= -0.35:
        return f"Для вашей поездки заметно хуже, чем показывает общий рейтинг ({delta:+.1f})."
    if delta >= 0.35:
        return f"Для вашей поездки лучше, чем выглядит по общему рейтингу ({delta:+.1f})."
    return "Для вашей поездки — примерно так же, как для всех остальных."


# --- вилка по сегментам -----------------------------------------------------

FORK_CONTEXTS: tuple[tuple[str, str, str], ...] = (
    ("vacation", "solo", "Один"),
    ("vacation", "couple", "Вдвоём"),
    ("vacation", "family_kids", "С детьми"),
    ("vacation", "group", "Компанией"),
    ("business", "solo", "Командировка"),
)


def segment_fork(
    hotel: dict, reviews: list[dict], header: dict,
    priorities: list[str] | None = None,
) -> list[dict]:
    """Оценка одного отеля сразу для всех типов путешественников.

    Это самое прямое доказательство продуктового тезиса: одна карточка,
    один корпус отзывов — и пять разных чисел. Переключать контекст, чтобы
    увидеть разницу, не нужно; она видна сразу.

    Стоит дёшево — весь корпус уже в памяти, а расчёт локальный.
    """
    out: list[dict] = []
    for kind, lineup, label in FORK_CONTEXTS:
        r = score_hotel(hotel, reviews, header,
                        kind=kind, lineup=lineup, priorities=priorities)
        out.append({
            "kind": kind,
            "lineup": lineup,
            "label": label,
            "score": r.personal_rating,
            "delta": r.delta,
            "confidence": r.confidence,
            "twins": r.twins_count,
            "weak_link": tx.LABELS.get(r.weak_link_aspect or "", None),
        })
    return out


def public_gaps(rating: PersonalRating, limit: int = 3) -> list[dict]:
    """Аспекты, где наша оценка сильнее всего расходится с оценкой Туту.

    «Туту: Расположение 9.6 → для семьи с детьми: 6.2» — контраст между
    тем, что показывает витрина, и тем, что говорят похожие гости.
    Считаются только аспекты, у которых есть публичная оценка Туту:
    сравнивать производный аспект не с чем.
    """
    rows = []
    for a in rating.aspects:
        if a.public_score is None or a.score is None or a.weight <= 0:
            continue
        gap = a.score - a.public_score
        if abs(gap) < 0.4:
            continue
        rows.append({
            "aspect": a.aspect, "label": a.label,
            "public": a.public_score, "personal": a.score,
            "gap": round(gap, 2), "weight": a.weight,
        })
    rows.sort(key=lambda r: -abs(r["gap"]) * r["weight"])
    return rows[:limit]


def explain(rating: PersonalRating) -> dict:
    """Пошаговый разбор того, как получилось число (пункт 29).

    Зачем отдельным инструментом
    ----------------------------
    Агент, который показывает пользователю оценку 9.55 вместо витринных
    8.52, обязан уметь ответить «почему». Если объяснение генерирует
    языковая модель по итоговому числу — это пересказ, и он будет
    расходиться с расчётом. Здесь возвращается сама арифметика: каждое
    слагаемое, каждый вес, каждая усадка, и итог, который сходится.

    Проверяется тестом `test_explain_reproduces_the_number`: сумма шагов
    обязана дать ровно то, что лежит в `personal_rating`.
    """
    steps: list[dict] = []
    contributing = sorted(
        (a for a in rating.aspects if a.score is not None and a.weight > 0),
        key=lambda a: -a.weight,
    )

    steps.append({
        "step": 1,
        "name": "Оценки по аспектам",
        "explain": ("Каждый аспект оценён по отзывам и подтянут к публичному "
                    "рейтингу тем сильнее, чем меньше упоминаний (усадка Байеса)."),
        "aspects": [
            {
                "aspect": a.label,
                "score": a.score,
                "weight_for_this_trip": round(a.weight, 2),
                "mentions": {"plus": a.pos_mentions, "minus": a.neg_mentions},
                "scored_by_tutu": not a.is_derived,
                "predicts_future_complaints": a.beats_rating,
            }
            for a in contributing
        ],
    })

    steps.append({
        "step": 2,
        "name": "Взвешенное среднее",
        "explain": "Аспекты складываются с весами вашего типа поездки.",
        "formula": "sum(вес × оценка) / sum(вес)",
        "value": rating.aspect_signal,
    })

    penalty = (WEAK_LINK_PENALTY * (rating.weak_link - WEAK_LINK_BASELINE)
               if rating.aspect_signal is not None else 0.0)
    weak_size = rating.weak_link
    steps.append({
        "step": 3,
        "name": "Поправка на слабое звено",
        "explain": (
            "Среднее прощает провал: девятка по расположению гасит тройку по "
            "шуму, поэтому среднее арифметическое здесь математически не "
            "способно выразить персонализацию. Мы смотрим на худший из "
            "важных для вас аспектов. "
            "Поправка СРАВНИТЕЛЬНАЯ, а не абсолютная: она отсчитывается от "
            f"типичного слабого звена ({WEAK_LINK_BASELINE}). Если у отеля "
            "провал глубже типичного — поправка отрицательная, если слабое "
            "место мельче обычного — положительная. Иначе каждый отель "
            "получал бы штраф, и оценки просто съехали бы вниз все разом."
        ),
        "weakest_aspect": tx.LABELS.get(rating.weak_link_aspect or "",
                                        rating.weak_link_aspect),
        "weak_link_size": weak_size,
        "typical_weak_link": WEAK_LINK_BASELINE,
        "direction": ("минус: провал глубже типичного"
                      if weak_size > WEAK_LINK_BASELINE
                      else "плюс: слабое место мельче типичного"),
        "formula": f"−{WEAK_LINK_PENALTY} × (слабое звено − {WEAK_LINK_BASELINE})",
        "value": round(-penalty, 4),
    })

    tilt = 0.0
    if rating.peer_signal is not None and rating.public_rating is not None             and rating.aspect_signal is not None:
        tilt = PEER_TILT * (rating.peer_signal - rating.public_rating)
    steps.append({
        "step": 4,
        "name": "Поправка на оценки двойников",
        "explain": ("Сколько поставили гости с таким же типом поездки. "
                    "Влияет частично: при малом числе двойников это шум."),
        "twins_found": rating.twins_count,
        "effective_sample": rating.n_effective,
        "peer_score_after_shrinkage": rating.peer_signal,
        "formula": f"+{PEER_TILT} × (оценка двойников − публичный рейтинг)",
        "value": round(tilt, 4),
    })

    if rating.aspect_signal is not None:
        raw = rating.aspect_signal - penalty + tilt
    else:
        raw = rating.peer_signal
    clipped = round(_soften(raw), 2) if raw is not None else None

    return {
        "hotel": rating.name,
        "public_rating": rating.public_rating,
        "personal_rating": rating.personal_rating,
        "steps": steps,
        "total": {
            "formula": ("шаг2 + шаг3 + шаг4, затем мягкое сжатие верха шкалы "
                        f"выше {SOFT_CEILING}"),
            "soft_ceiling_note": (
                "Выше девяти шкала сжимается асимптотически, поэтому ровно "
                "десятка не выставляется никогда. Порядок отелей от этого не "
                "меняется: преобразование строго возрастающее. Причина — "
                "жёсткое обрезание давало 10.00 каждой седьмой оценке и "
                "склеивало вершину списка в ничью."
            ),
            "before_clipping": round(raw, 4) if raw is not None else None,
            "result": clipped,
            "matches_shown_value": clipped == rating.personal_rating,
        },
        "confidence": rating.confidence,
        "reviews_analysed": rating.reviews_analysed,
        "caveats": [
            "Число детерминированное: языковая модель его не вычисляет.",
            "Публичный рейтинг Туту не «неправильный» — он про среднего гостя.",
            "Мы НЕ доказали, что персональная оценка точнее публичной "
            "(p = 0.084). Доказано другое: оценки по аспектам предсказывают "
            "будущие жалобы, а общий рейтинг — почти нет.",
        ],
    }
