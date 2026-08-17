# -*- coding: utf-8 -*-
"""Распознавание звука в загруженных роликах: локальный акустический отпечаток.

Что здесь по-настоящему, а что нет
-----------------------------------
Настоящего Shazam мы не строим: он опознаёт любую из миллионов коммерческих
записей за счёт базы, которую годами наполняет правообладатель. У нас её
нет и не может быть — ни по времени хакатона, ни по праву (чужие
записи нельзя закладывать в свой продукт без лицензии).

Здесь — тот же алгоритм, что лежит в основе Shazam (Wang, 2003:
constellation map + пары пиков спектрограммы → хеши), применённый к
маленькой базе, которую формируем МЫ САМИ:

  1. Курируемая библиотека из нескольких размеченных дорожек — если
     звук ролика совпал с одной из них, показываем настоящее название.
  2. Дорожки самих пользователей: если фоновый звук нового ролика
     совпадает со звуком уже загруженного (тот же трек, начатый в любой
     точке — временной сдвиг не мешает), они группируются как «один и тот
     же звук», как делает и настоящий TikTok со своим «Used this sound».
  3. Если совпадений нет вовсе — «Оригинальный звук». Это НЕ признание
     поражения: настоящий TikTok показывает ту же подпись для авторского
     необработанного звука. Здесь это единственно честный ответ.

Мы никогда не выдумываем название. Если совпадения нет — поле остаётся
пустым, и это видно пользователю как есть.

Алгоритм
--------
1. Спектрограмма (STFT), скользящее окно.
2. На каждом кадре — по одному самому громкому пику на несколько
   частотных полос (полосы, а не глобальный максимум: иначе на любом
   кадре побеждает одна и та же басовая частота, и отпечаток теряет
   различимость).
3. Каждый пик соединяется парами с несколькими последующими пиками —
   хеш = (частота якоря, частота цели, сдвиг по времени между ними).
4. Совпадение подтверждается не количеством общих хешей (случайные
   коллизии по одной паре — обычное дело на большой базе), а тем, что
   разница времён «запрос минус эталон» СОВПАДАЕТ у множества хешей
   одновременно. Именно эта проверка (голосование по смещению) отличает
   настоящее совпадение от шума: у настоящего пары голосов образуют
   острый пик в одной корзине сдвига, у случайных коллизий голоса
   размазаны по всем корзинам поровну.

Проверено тестом на синтетических сигналах (`tests/test_audio_fingerprint.py`):
зашумлённая копия узнаётся, другой сигнал — нет, с запасом по числу
голосов на порядок.
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import numpy as np

from .. import config, db

log = logging.getLogger(__name__)

# --- параметры спектрограммы -------------------------------------------------
#
# 8 кГц достаточно: энергия, различающая мелодии и биты, живёт ниже 4 кГц,
# а более высокая частота дискретизации только утяжеляет БПФ без выигрыша
# в точности отпечатка (тот же выбор в опенсорсных реализациях: dejavu
# использует эффективно тот же диапазон при 44.1 кГц через фильтрацию бэндов).
TARGET_SR = 8000
N_FFT = 1024
HOP = 512
# Частотные полосы — те же пропорции, что в оригинальной схеме Ванга:
# логарифмически растущие, чтобы бас не забивал всё остальное.
_BAND_EDGES = [0, 8, 20, 40, 80, 160, N_FFT // 2]
# Порог шума: пик учитывается, только если он заметно громче среднего
# по кадру — иначе тишина между фразами порождает мусорные хеши.
NOISE_FACTOR = 1.6
# Абсолютный порог активности кадра, относительно самого громкого кадра
# всего клипа. Кадры тише этого порога не участвуют в поиске пиков вовсе —
# см. комментарий в fingerprint_samples про то, почему локального порога
# недостаточно.
SILENCE_FACTOR = 0.12
# Минимальный зазор в кадрах между двумя КЕПТ-пиками одной полосы, пока
# бин не меняется — см. комментарий у прореживания в fingerprint_samples.
MIN_PEAK_GAP_FRAMES = 4
# Сколько последующих пиков берём в пару с каждым якорем и в каком окне
# по времени — те же порядки величин, что и в dejavu/оригинальной статье.
FAN_OUT = 8
MAX_DELTA_FRAMES = 200          # ~200 * HOP/TARGET_SR ≈ 12.8 с

# Порог подтверждения совпадения подобран тестом на синтетике: настоящее
# совпадение (зашумлённая копия того же сигнала) даёт на порядок больше
# голосов в одной корзине сдвига, чем случайные коллизии между разными
# сигналами. Число — не догадка, оно проверяется в
# test_audio_fingerprint.py и обязано остаться меньше замеренного минимума.
MIN_MATCH_VOTES = 12


@dataclass(slots=True)
class MatchResult:
    sound_id: str
    votes: int
    query_hash_count: int


# --- ядро: чистая функция от массива сэмплов, без файлов и без сети --------

def fingerprint_samples(samples: np.ndarray, sr: int) -> list[tuple[int, float]]:
    """Отпечаток по PCM-массиву. Тестируется без ffmpeg и без файлов.

    Возвращает список (хеш:int, время_секунды:float). Пустой список —
    легитимный ответ для тишины или слишком короткого фрагмента, не ошибка.
    """
    if samples.size < N_FFT or sr <= 0:
        return []

    # STFT вручную: для наших размеров (сотни кадров) это быстрее и проще
    # контролировать, чем тащить scipy.signal.stft ради формата, который
    # потом всё равно разбирать вручную.
    window = np.hanning(N_FFT)
    n_frames = 1 + (len(samples) - N_FFT) // HOP
    if n_frames <= 0:
        return []

    # Два прохода: сначала считаем спектр и общую энергию каждого кадра,
    # потом решаем, какие кадры вообще участвуют в поиске пиков.
    #
    # Баг, найденный тестом на синтетике: между нотами сигнал уходит почти
    # в ноль, и локальный порог `spectrum.mean() * NOISE_FACTOR` тоже
    # уходит почти в ноль вместе с ним — тогда пропускает уже не сигнал, а
    # остаточный шум округления. Этот шум определяется формой окна Ханна,
    # а не содержанием звука, поэтому у ДВУХ РАЗНЫХ мелодий с одинаковой
    # структурой пауз он оказывается почти одинаковым — и давал ложное
    # совпадение на сотни голосов. Абсолютный порог по энергии всего
    # клипа (а не кадра) отсекает такие кадры целиком: тихая пауза не
    # участвует в отпечатке вовсе, вместо того чтобы участвовать своим
    # шумом.
    frames = np.empty((n_frames, N_FFT // 2), dtype=np.float64)
    for i in range(n_frames):
        start = i * HOP
        frame = samples[start:start + N_FFT] * window
        frames[i] = np.abs(np.fft.rfft(frame))[: N_FFT // 2]

    frame_energy = frames.sum(axis=1)
    peak_energy = float(frame_energy.max()) if frame_energy.size else 0.0
    if peak_energy <= 0:
        return []
    active = frame_energy > peak_energy * SILENCE_FACTOR

    # Прореживание устойчивых пиков — не оптимизация, а необходимость.
    #
    # Второй баг, найденный тем же тестом: устойчивый тон держит один и тот
    # же бин сотни кадров подряд, и он генерирует пару к каждому из
    # следующих FAN_OUT кадров НА КАЖДОМ шаге — то есть один и тот же хеш
    # (f,f,delta) повторяется десятки раз с разными временами привязки.
    # Если у двух РАЗНЫХ сигналов случайно совпал хотя бы один такой хеш
    # (здесь — 2-я гармоника одной ноты попала в тот же бин, что и
    # соседняя нота другой мелодии), голосование считает произведение
    # повторов запроса на повторы эталона — и даже одна случайная
    # коллизия давала сотни голосов. Держим не больше одного пика на
    # полосу за MIN_PEAK_GAP_FRAMES кадров, пока бин не меняется: для
    # реальной музыки это не теряет ничего (там пик и так не стоит на
    # месте кадр в кадр), а для устойчивого тона — единственный способ
    # не взорвать число хешей комбинаторно.
    peaks: list[tuple[int, int]] = []          # (номер_кадра, частотный_бин)
    last_kept: dict[int, tuple[int, int]] = {}  # band_index -> (frame, bin)
    for i in range(n_frames):
        if not active[i]:
            continue
        spectrum = frames[i]
        floor = spectrum.mean() * NOISE_FACTOR
        for band_idx, (lo, hi) in enumerate(zip(_BAND_EDGES, _BAND_EDGES[1:])):
            if hi <= lo:
                continue
            band = spectrum[lo:hi]
            if band.size == 0:
                continue
            local_bin = int(np.argmax(band))
            value = band[local_bin]
            if not (value > floor and value > 0):
                continue
            abs_bin = lo + local_bin
            prev = last_kept.get(band_idx)
            if prev is not None and prev[1] == abs_bin and i - prev[0] < MIN_PEAK_GAP_FRAMES:
                continue
            last_kept[band_idx] = (i, abs_bin)
            peaks.append((i, abs_bin))

    if len(peaks) < 2:
        return []

    hashes: list[tuple[int, float]] = []
    for idx, (t1, f1) in enumerate(peaks):
        paired = 0
        for t2, f2 in peaks[idx + 1: idx + 1 + FAN_OUT * 4]:
            delta = t2 - t1
            if delta <= 0:
                continue
            if delta > MAX_DELTA_FRAMES:
                break
            h = ((f1 & 0x3FF) << 20) | ((f2 & 0x3FF) << 10) | (delta & 0x3FF)
            anchor_time = t1 * HOP / sr
            hashes.append((h, anchor_time))
            paired += 1
            if paired >= FAN_OUT:
                break

    return hashes


def match(query_hashes: list[tuple[int, float]]) -> MatchResult | None:
    """Найти уже известный звук, совпадающий по временному сдвигу.

    Голосование по сдвигу — не косметика, а единственное, что отличает
    настоящее совпадение от случайных коллизий хешей. Один совпавший хеш
    ничего не значит на базе из тысяч записей; десятки голосов в ОДНОЙ
    корзине сдвига значат многое.

    Считаем ЧИСЛО РАЗЛИЧНЫХ хешей в лучшей корзине, а не число пар —
    это не то же самое, и разница существенна. Найдено тестом: устойчивый
    тон повторяет один и тот же хеш десятки раз (совпадает бин на многих
    кадрах подряд), и если у ДВУХ РАЗНЫХ звуков случайно совпал хотя бы
    один такой хеш, произведение повторов запроса на повторы эталона даёт
    сотни «голосов» из одной-единственной случайной коллизии. Настоящее
    совпадение отличается не количеством повторов, а РАЗНООБРАЗИЕМ:
    десятки РАЗНЫХ пар (частота, частота, сдвиг) одновременно указывают
    на один и тот же сдвиг во времени. Это и есть признак, который считаем.
    """
    if not query_hashes:
        return None

    query_time_by_hash: dict[int, list[float]] = defaultdict(list)
    for h, t in query_hashes:
        query_time_by_hash[h].append(t)

    grouped = db.candidate_sounds_for_hashes(list(query_time_by_hash))
    if not grouped:
        return None

    best: MatchResult | None = None
    for sound_id, pairs in grouped.items():
        offsets: dict[float, set[int]] = defaultdict(set)
        for ref_hash, ref_time in pairs:
            for q_time in query_time_by_hash.get(ref_hash, ()):
                # Корзины по полсекунды: сглаживают дрожание анализа между
                # запросом и эталоном, не размывая настоящий пик сдвига.
                bucket = round((q_time - ref_time) * 2) / 2
                offsets[bucket].add(ref_hash)
        if not offsets:
            continue
        bucket_sizes = {b: len(hs) for b, hs in offsets.items()}
        votes = max(bucket_sizes.values())
        if best is None or votes > best.votes:
            best = MatchResult(sound_id=sound_id, votes=votes,
                               query_hash_count=len(query_hashes))

    if best is None or best.votes < MIN_MATCH_VOTES:
        return None
    return best


# --- работа с файлами: ffmpeg на входе, всё остальное — чистые функции выше --

def _run(cmd: list[str], timeout: float = 30.0) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("не удалось выполнить %s: %s", cmd[0], exc)
        return None


def probe_media(path: str) -> dict[str, Any]:
    """Длительность и разрешение видео. Best-effort: при сбое — пустые поля.

    Ролик грузится и проигрывается независимо от того, ответил ли ffprobe —
    это метаданные для карточки, а не входные данные расчёта, поэтому
    молчаливая деградация здесь допустима (см. правило в docs/17: тихий
    откат уместен там, где меняется не факт, а полнота вывода).
    """
    out: dict[str, Any] = {"duration_s": None, "width": None, "height": None}
    proc = _run([
        config.FFPROBE_BIN, "-v", "error", "-print_format", "json",
        "-show_entries", "format=duration:stream=width,height,codec_type",
        path,
    ])
    if proc is None or proc.returncode != 0:
        return out
    try:
        import json
        data = json.loads(proc.stdout.decode("utf-8", errors="ignore"))
        fmt = data.get("format") or {}
        if fmt.get("duration"):
            out["duration_s"] = round(float(fmt["duration"]), 2)
        for stream in data.get("streams") or []:
            if stream.get("codec_type") == "video":
                out["width"] = stream.get("width")
                out["height"] = stream.get("height")
                break
    except (ValueError, KeyError, TypeError):
        pass
    return out


def extract_audio(path: str) -> tuple[np.ndarray, int] | None:
    """Вытащить моно-дорожку из видео через ffmpeg. None при любом сбое."""
    with tempfile.TemporaryDirectory() as tmp:
        wav_path = os.path.join(tmp, "audio.wav")
        proc = _run([
            config.FFMPEG_BIN, "-y", "-i", path, "-vn",
            "-ac", "1", "-ar", str(TARGET_SR), "-f", "wav", wav_path,
        ], timeout=45.0)
        if proc is None or proc.returncode != 0 or not os.path.isfile(wav_path):
            return None
        try:
            from scipy.io import wavfile
            sr, samples = wavfile.read(wav_path)
        except (ValueError, OSError) as exc:
            log.warning("не удалось прочитать извлечённое аудио: %s", exc)
            return None

    if samples.dtype.kind == "i":
        samples = samples.astype(np.float32) / np.iinfo(samples.dtype).max
    else:
        samples = samples.astype(np.float32)
    return samples, sr


def fingerprint_file(path: str) -> list[tuple[int, float]]:
    """Отпечаток видеофайла. Пустой список при любом сбое — не исключение.

    Отсутствие ffmpeg или битый файл не должны ронять загрузку: худший
    честный исход — ролик отобразится с пометкой «Оригинальный звук»,
    то есть с тем же ответом, что и у настоящего нераспознанного звука.
    Мы не утверждаем факт («это трек X»), когда его не смогли проверить —
    поэтому тихий откат здесь принципа не нарушает.
    """
    extracted = extract_audio(path)
    if extracted is None:
        return []
    samples, sr = extracted
    return fingerprint_samples(samples, sr)


def process_upload(path: str) -> str | None:
    """Полный цикл для одного ролика: отпечаток → совпадение → звук.

    Возвращает sound_id или None, если анализ не удался вовсе (не путать
    с «совпадения нет» — тот случай тоже возвращает id, просто у новой
    анонимной записи).
    """
    hashes = fingerprint_file(path)
    if not hashes:
        return None

    found = match(hashes)
    if found is not None:
        db.touch_sound_usage(found.sound_id)
        log.info("звук распознан: sound_id=%s голосов=%d/%d",
                 found.sound_id, found.votes, found.query_hash_count)
        return found.sound_id

    sound_id = db.create_sound(title=None, artist=None, source="user", hashes=hashes)
    db.touch_sound_usage(sound_id)   # первое использование — тоже использование
    return sound_id


# --- курируемая библиотека -----------------------------------------------------
#
# Несколько дорожек, которые генерируем и подписываем САМИ — «Двойник
# Originals». Не выдаём себя за обладателя прав на чужую музыку: реальный
# коммерческий трек мы распознать не можем и не пытаемся. Библиотека нужна,
# чтобы показать механизм целиком, включая ветку «звук найден и подписан».
#
# Мелодии детерминированные (фиксированные частоты, без случайности) —
# результат сидирования воспроизводим побайтово между запусками.
LIBRARY: tuple[dict[str, Any], ...] = (
    {
        "id": "lib0001dvoynik00",
        "title": "Летний бриз",
        "artist": "Двойник Originals",
        "notes": (523.25, 659.25, 783.99, 659.25, 523.25, 392.00),  # C5 E5 G5 E5 C5 G4
    },
    {
        "id": "lib0002dvoynik00",
        "title": "Дорога домой",
        "artist": "Двойник Originals",
        "notes": (440.00, 523.25, 587.33, 523.25, 440.00, 349.23),  # A4 C5 D5 C5 A4 F4
    },
    {
        "id": "lib0003dvoynik00",
        "title": "Утро в горах",
        "artist": "Двойник Originals",
        "notes": (392.00, 493.88, 587.33, 698.46, 587.33, 493.88),  # G4 B4 D5 F5 D5 B4
    },
)


def synth_tone_sequence(notes: tuple[float, ...], sr: int = TARGET_SR,
                        note_seconds: float = 0.9) -> np.ndarray:
    """Сгенерировать деталированный тестовый сигнал: последовательность нот.

    Не чистый синус — основной тон плюс вторая гармоника и лёгкая огибающая,
    чтобы спектр был похож на настоящий инструмент, а не на калибровочный
    свисток. Используется и для библиотеки, и для тестов (там — с явной
    меткой, что сигнал синтетический).
    """
    out = np.zeros(0, dtype=np.float32)
    t = np.arange(int(sr * note_seconds)) / sr
    envelope = np.minimum(1.0, np.minimum(t * 20, (note_seconds - t) * 20 + 0.05))
    envelope = np.clip(envelope, 0.0, 1.0)
    for freq in notes:
        wave = (0.8 * np.sin(2 * np.pi * freq * t)
                + 0.2 * np.sin(2 * np.pi * freq * 2 * t))
        out = np.concatenate([out, (wave * envelope).astype(np.float32)])
    return out


def seed_library() -> int:
    """Наполнить библиотеку курируемых звуков. Идемпотентно, безопасно при рестарте.

    Возвращает число ДОБАВЛЕННЫХ звуков (0 при повторном вызове — уже есть).
    """
    added = 0
    for entry in LIBRARY:
        if db.sound_exists(entry["id"]):
            continue
        samples = synth_tone_sequence(entry["notes"])
        hashes = fingerprint_samples(samples, TARGET_SR)
        db.create_sound(title=entry["title"], artist=entry["artist"],
                        source="library", hashes=hashes, sound_id=entry["id"])
        added += 1
    if added:
        log.info("библиотека звуков: добавлено %d из %d", added, len(LIBRARY))
    return added
