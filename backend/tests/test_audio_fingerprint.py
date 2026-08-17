# -*- coding: utf-8 -*-
"""Проверка распознавания звука на синтетических сигналах.

Почему синтетика, а не настоящая музыка
----------------------------------------
Мы не имеем права закладывать в тесты чужие звукозаписи (авторское право),
и не имеем базы для честного Shazam-масштаба. Тест проверяет САМ алгоритм —
что зашумлённая копия узнаётся, а другой сигнал нет, — а не то, знает ли
он конкретную песню. Это ровно то свойство, на котором держится продукт:
детерминированная, воспроизводимая проверка механизма.

Два сигнала для теста — заведомо разные последовательности нот
(`synth_tone_sequence` с разными частотами), не белый шум и не константный
тон: константный тон дал бы вырожденный отпечаток (один и тот же пик на
каждом кадре), на котором ЛЮБОЙ тест матчинга проходил бы неинформативно.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import db                                                    # noqa: E402
from app.pipeline.audio_fingerprint import (                          # noqa: E402
    MIN_MATCH_VOTES, TARGET_SR, fingerprint_samples, match,
    synth_tone_sequence,
)

SONG_A = (523.25, 659.25, 783.99, 659.25, 523.25, 392.00)
SONG_B = (349.23, 293.66, 261.63, 293.66, 349.23, 440.00)   # другая мелодия


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    """Каждый тест — со своей базой на диске, чтобы звуки не копились между тестами."""
    from app import config
    monkeypatch.setattr(config, "UGC_DB_PATH", str(tmp_path / "test.db"))
    db.init()
    yield


def test_fingerprint_is_empty_for_silence():
    """Тишина не должна порождать хеши — иначе матчинг ловил бы фантомы."""
    silence = np.zeros(TARGET_SR * 3, dtype=np.float32)
    assert fingerprint_samples(silence, TARGET_SR) == []


def test_fingerprint_is_empty_for_too_short_clip():
    tiny = np.random.randn(200).astype(np.float32)
    assert fingerprint_samples(tiny, TARGET_SR) == []


def test_noisy_copy_of_the_same_signal_matches():
    """Главный позитивный тест: зашумлённая, тише звучащая копия — тот же звук.

    Это не тест на побайтовое равенство хешей (тривиально и ничего не
    доказывает про DSP), а тест на устойчивость: сигнал прогнан через
    гауссов шум и изменение громкости — то, что реально происходит при
    перекодировании видео на телефоне.
    """
    reference = synth_tone_sequence(SONG_A, note_seconds=1.2)
    rng = np.random.default_rng(7)
    noisy = reference * 0.85 + rng.normal(0, 0.02, size=reference.shape).astype(np.float32)

    ref_hashes = fingerprint_samples(reference, TARGET_SR)
    query_hashes = fingerprint_samples(noisy.astype(np.float32), TARGET_SR)
    assert len(ref_hashes) > 50, "эталонный сигнал должен дать содержательный отпечаток"

    sound_id = db.create_sound(title="Тест A", artist="synthetic",
                               source="library", hashes=ref_hashes)

    found = match(query_hashes)
    assert found is not None, "зашумлённая копия обязана распознаться"
    assert found.sound_id == sound_id
    assert found.votes >= MIN_MATCH_VOTES


def test_different_signal_does_not_match():
    """Негативный контроль: другая мелодия не должна давать ложное совпадение."""
    reference = synth_tone_sequence(SONG_A)
    other = synth_tone_sequence(SONG_B)

    ref_hashes = fingerprint_samples(reference, TARGET_SR)
    db.create_sound(title="Тест A", artist="synthetic",
                    source="library", hashes=ref_hashes)

    other_hashes = fingerprint_samples(other, TARGET_SR)
    assert match(other_hashes) is None, "разные мелодии не должны склеиваться"


def test_match_threshold_has_real_margin():
    """Порог совпадения — не догадка: замеряем разрыв между `да` и `нет`.

    Голосов у настоящего совпадения должно быть заметно больше порога, а у
    случайных коллизий — заметно меньше. Если когда-нибудь этот запас
    исчезнет (например, при смене параметров БПФ), тест упадёт раньше, чем
    это увидят на демо в виде ложных срабатываний или молчания там, где
    звук совпадает.
    """
    reference = synth_tone_sequence(SONG_A, note_seconds=1.5)
    rng = np.random.default_rng(3)
    noisy = reference + rng.normal(0, 0.03, size=reference.shape).astype(np.float32)
    unrelated = synth_tone_sequence(SONG_B, note_seconds=1.5)

    ref_hashes = fingerprint_samples(reference, TARGET_SR)
    db.create_sound(title="Тест A", artist="synthetic", source="library", hashes=ref_hashes)

    positive = match(fingerprint_samples(noisy.astype(np.float32), TARGET_SR))
    negative = match(fingerprint_samples(unrelated, TARGET_SR))

    assert positive is not None
    assert negative is None
    # Явный запас: положительный случай минимум вдвое выше порога.
    assert positive.votes >= MIN_MATCH_VOTES * 2, (
        f"запас слишком мал: {positive.votes} голосов против порога {MIN_MATCH_VOTES}"
    )


def test_time_shifted_clip_still_matches():
    """Ролик, где трек начинается не с нуля, — тоже должен узнаваться.

    Это то самое свойство, ради которого используется голосование по
    СМЕЩЕНИЮ времени, а не по абсолютному совпадению позиций: человек
    начинает снимать в произвольный момент трека.
    """
    reference = synth_tone_sequence(SONG_A, note_seconds=1.0)
    silence_before = np.zeros(TARGET_SR * 2, dtype=np.float32)   # 2с тишины в начале ролика
    shifted = np.concatenate([silence_before, reference])

    ref_hashes = fingerprint_samples(reference, TARGET_SR)
    sound_id = db.create_sound(title="Тест A", artist="synthetic",
                               source="library", hashes=ref_hashes)

    found = match(fingerprint_samples(shifted, TARGET_SR))
    assert found is not None
    assert found.sound_id == sound_id


def test_second_upload_of_same_sound_groups_with_the_first():
    """Два ролика с одним и тем же фоном должны схлопнуться в один звук.

    Это симулирует ветку `process_upload`, отвечающую за «используют этот
    звук N человек», без реального файла на диске и без ffmpeg — только
    через прямой вызов create_sound/match, то есть тестируется логика
    группировки, а не извлечение аудио (для этого отдельный интеграционный
    тест с ffmpeg, если он доступен).
    """
    track = synth_tone_sequence(SONG_A, note_seconds=1.1)
    first_hashes = fingerprint_samples(track, TARGET_SR)
    sound_id = db.create_sound(title=None, artist=None, source="user", hashes=first_hashes)
    db.touch_sound_usage(sound_id)

    rng = np.random.default_rng(11)
    second_take = track + rng.normal(0, 0.015, size=track.shape).astype(np.float32)
    second_hashes = fingerprint_samples(second_take.astype(np.float32), TARGET_SR)

    found = match(second_hashes)
    assert found is not None and found.sound_id == sound_id

    db.touch_sound_usage(found.sound_id)
    row = db.get_sound(sound_id)
    assert row is not None and row["usage_count"] == 2


def test_demo_seed_frequencies_do_not_collide_with_the_library():
    """Частоты demo-роликов реально проверены против библиотеки.

    Живой баг: первая версия «уникального» демо-звука (622/587/523/493/440 Гц)
    случайно совпадала со вторым треком библиотеки — обе последовательности
    сидят на одной и той же 12-тоновой шкале и делят общие частоты.Нашлось
    только запуском настоящего match(), не на глаз. Тест фиксирует случай.
    """
    from app.pipeline.audio_fingerprint import seed_library

    seed_library()
    unique_notes = (611.0, 577.0, 611.0, 655.0)
    q = synth_tone_sequence(unique_notes, note_seconds=0.8)
    assert match(fingerprint_samples(q, TARGET_SR)) is None, (
        "«уникальный» демо-звук не должен совпадать с библиотекой"
    )
