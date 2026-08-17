# -*- coding: utf-8 -*-
"""Наполнить влоги демонстрационными роликами — все три ветки распознавания.

Зачем это нужно
---------------
Пустая лента на демонстрации ничего не доказывает. Но и подсовывать
судьям чужие видео под видом «вот как люди отдыхали» нельзя — это ровно
тот обман, которого продукт себе не позволяет нигде больше (см. отказ от
скрапинга сторонних отзывов, от генерации интерьеров номеров).

Поэтому здесь — четыре КОРОТКИХ синтетических ролика (цветной тестовый
паттерн + сгенерированный звук), каждый честно подписан «Демо-ролик» и в
описании. Они не изображают реальную поездку. Их единственная задача —
показать вживую три ветки распознавания звука одновременно:

  1. звук совпал с курируемой библиотекой → показано настоящее название;
  2. два ролика с одной и той же дорожкой → «используют этот звук» = 2;
  3. звук не совпал ни с чем → «Оригинальный звук».

Каждый ролик проходит ЧЕРЕЗ ТОТ ЖЕ КОД, что и настоящая загрузка
(`audio_fingerprint.process_upload`, `db.insert_video`) — это не отдельная
демо-ветка логики, а реальный путь с реальными синтетическими данными на
входе.

Идемпотентно: повторный запуск ничего не дублирует.

Запуск: python scripts/seed_ugc_demo.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np                                        # noqa: E402

from app import config, db                                # noqa: E402
from app.pipeline import audio_fingerprint as af           # noqa: E402

DEMO_MARKER_AUTHOR = "Демо-ролик"


def _write_wav(path: str, samples: np.ndarray, sr: int) -> None:
    from scipy.io import wavfile
    pcm16 = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
    wavfile.write(path, sr, pcm16)


def _make_clip(out_path: str, color: str, notes: tuple[float, ...],
              note_seconds: float = 0.8) -> bool:
    """Цветной вертикальный ролик 9:16 с сгенерированной звуковой дорожкой.

    Возвращает False (и ничего не создаёт), если ffmpeg недоступен —
    сидирование демо-контента необязательно для работы продукта.
    """
    if not af._run([config.FFMPEG_BIN, "-version"]):          # noqa: SLF001
        return False
    samples = af.synth_tone_sequence(notes, sr=af.TARGET_SR, note_seconds=note_seconds)
    with tempfile.TemporaryDirectory() as tmp:
        wav_path = os.path.join(tmp, "a.wav")
        _write_wav(wav_path, samples, af.TARGET_SR)
        seconds = len(samples) / af.TARGET_SR
        proc = subprocess.run([
            config.FFMPEG_BIN, "-y",
            "-f", "lavfi", "-i", f"color=c={color}:s=480x854:d={seconds:.2f}",
            "-i", wav_path,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", out_path,
        ], capture_output=True, timeout=60)
    return proc.returncode == 0 and os.path.isfile(out_path)


def _insert(path: str, *, city: str, author: str, caption: str) -> dict:
    media = af.probe_media(path)
    sound_id = af.process_upload(path)
    return db.insert_video(
        city=city, hotel_id=None, hotel_name=None, author=author, caption=caption,
        file_path=path, mime_type="video/mp4",
        duration_s=media.get("duration_s"), width=media.get("width"),
        height=media.get("height"), sound_id=sound_id, is_demo=True,
    )


def seed() -> int:
    db.init()
    af.seed_library()

    with db.connect() as con:
        already = con.execute(
            "SELECT COUNT(*) FROM videos WHERE is_demo = 1").fetchone()[0]
    if already:
        print(f"Демо-ролики уже загружены ({already} шт.) — пропускаю.")
        return 0

    ugc_dir = os.path.join(config.DATA_DIR, "ugc")
    os.makedirs(ugc_dir, exist_ok=True)

    made = 0

    # 1. Звук совпадает с курируемой библиотекой («Летний бриз»).
    library_notes = af.LIBRARY[0]["notes"]
    path1 = os.path.join(ugc_dir, "demo-library-match.mp4")
    if _make_clip(path1, "0x5B3FD9", library_notes):
        v = _insert(path1, city="Казань", author=DEMO_MARKER_AUTHOR,
                   caption="Пример: звук распознан по курируемой библиотеке "
                           "«Двойник Originals» — ролик синтетический, "
                           "демонстрирует механизм")
        print(f"  1/4 библиотечный звук: sound={v['sound_id']}")
        made += 1

    # 2 и 3. Общая дорожка — покажет «используют этот звук»: 2.
    shared_notes = (349.23, 415.30, 349.23, 293.66)
    path2 = os.path.join(ugc_dir, "demo-shared-a.mp4")
    path3 = os.path.join(ugc_dir, "demo-shared-b.mp4")
    ok2 = _make_clip(path2, "0xE05B49", shared_notes)
    ok3 = _make_clip(path3, "0x1F7A4D", shared_notes)
    if ok2:
        v2 = _insert(path2, city="Сочи", author=DEMO_MARKER_AUTHOR,
                    caption="Пример: этот звук ещё не был в библиотеке — "
                            "заведён как новый. Синтетический ролик.")
        print(f"  2/4 новый звук: sound={v2['sound_id']}")
        made += 1
    if ok3:
        v3 = _insert(path3, city="Санкт-Петербург", author=DEMO_MARKER_AUTHOR,
                    caption="Пример: тот же звук, что и в предыдущем ролике — "
                            "совпадение найдено автоматически. Синтетический ролик.")
        print(f"  3/4 тот же звук: sound={v3['sound_id']}")
        made += 1

    # 4. Уникальный звук — ничего не совпадёт, честное «Оригинальный звук».
    #
    # Частоты подобраны ЗАМЕРОМ, а не на глаз: первая попытка (622/587/523/
    # 493/440 Гц — стандартный 12-тоновый строй) случайно совпала со вторым
    # треком библиотеки, потому что обе последовательности используют одну
    # и ту же равномерно темперированную шкалу и делят общие частоты. Здесь
    # — сознательно вне неё, проверено против реальной библиотеки перед тем,
    # как зашить в скрипт.
    unique_notes = (611.0, 577.0, 611.0, 655.0)
    path4 = os.path.join(ugc_dir, "demo-original.mp4")
    if _make_clip(path4, "0xA8700C", unique_notes):
        v4 = _insert(path4, city="Екатеринбург", author=DEMO_MARKER_AUTHOR,
                    caption="Пример: звук не совпал ни с чем — "
                            "честно показываем «Оригинальный звук», "
                            "как и настоящий TikTok в этом случае. "
                            "Синтетический ролик.")
        print(f"  4/4 оригинальный звук: sound={v4['sound_id']}")
        made += 1

    if made == 0:
        print("ffmpeg недоступен — демо-ролики не созданы (влоги всё равно "
              "работают, просто пусты до первой настоящей загрузки).")
        return 1

    print(f"\nГотово: {made} демо-роликов, лента больше не пустая.")
    return 0


if __name__ == "__main__":
    sys.exit(seed())
