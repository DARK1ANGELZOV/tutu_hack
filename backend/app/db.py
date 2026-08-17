# -*- coding: utf-8 -*-
"""Постоянная база для влогов: SQLite, без ORM.

Почему это единственное место в продукте с настоящей базой данных
------------------------------------------------------------------
Всё остальное в ДВОЙНИКЕ — либо кеш чужих данных (ответы Туту, которые
можно стереть и перекачать без потерь), либо сессия в памяти/на диске
(производный расчёт, который можно пересчитать заново). Ролики, которые
загружает пользователь, — единственные данные, которые мы сами породили
и которые нельзя восстановить, если потерять. Поэтому им — настоящая
таблица с первичными ключами, а не файл в кеше.

Почему SQLite, а не Postgres
----------------------------
Один процесс, один диск, показ на хакатоне. SQLite — часть стандартной
библиотеки: ни лишней зависимости, ни отдельного контейнера с базой,
которую пришлось бы поднимать, наполнять и объяснять на защите. Если
продукт когда-то станет сервисом с несколькими инстансами, схема ниже
переносится в Postgres почти без изменений — она уже написана без
диалектных трюков SQLite (никаких `AUTOINCREMENT`-хаков, foreign keys
включены явно).

Три таблицы
-----------
* `videos`      — сам ролик: кто, куда, что подписал, где файл на диске.
* `sounds`      — распознанный звук: если найден в курируемой библиотеке —
                  с названием; если нет — анонимный, но с известным числом
                  роликов, где он встречается (см. audio_fingerprint.py).
* `sound_hashes` — отпечаток звука для сопоставления: список (хеш, время),
                  один звук — тысячи строк. Индекс по `hash` делает поиск
                  совпадения быстрым даже при сотнях звуков в базе.
"""
from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS videos (
    id          TEXT PRIMARY KEY,
    city        TEXT,
    hotel_id    TEXT,
    hotel_name  TEXT,
    author      TEXT NOT NULL,
    caption     TEXT NOT NULL DEFAULT '',
    file_path   TEXT NOT NULL,
    mime_type   TEXT NOT NULL,
    duration_s  REAL,
    width       INTEGER,
    height      INTEGER,
    sound_id    TEXT REFERENCES sounds(id),
    is_demo     INTEGER NOT NULL DEFAULT 0,
    likes       INTEGER NOT NULL DEFAULT 0,
    views       INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_videos_created ON videos(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_videos_city ON videos(city);
CREATE INDEX IF NOT EXISTS idx_videos_sound ON videos(sound_id);

CREATE TABLE IF NOT EXISTS sounds (
    id           TEXT PRIMARY KEY,
    title        TEXT,             -- NULL = не распознано, интерфейс покажет
                                    -- «Оригинальный звук», как делает и сам TikTok
                                    -- для немаркированных дорожек — это не наш
                                    -- недочёт, а честный предел распознавания.
    artist       TEXT,
    source       TEXT NOT NULL,     -- 'library' | 'user'
    usage_count  INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sound_hashes (
    hash        INTEGER NOT NULL,
    time_s      REAL NOT NULL,
    sound_id    TEXT NOT NULL REFERENCES sounds(id)
);
CREATE INDEX IF NOT EXISTS idx_sound_hashes_hash ON sound_hashes(hash);
CREATE INDEX IF NOT EXISTS idx_sound_hashes_sound ON sound_hashes(sound_id);
"""


def _db_path() -> Path:
    if config.UGC_DB_PATH:
        return Path(config.UGC_DB_PATH)
    return Path(config.DATA_DIR) / "dvoynik.db"


def init() -> None:
    """Создать файл базы и таблицы, если их ещё нет. Идемпотентно."""
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Соединение с включёнными внешними ключами и построчными словарями.

    Открывается и закрывается на каждый вызов, а не держится глобально:
    SQLite это дёшево, а короткое время жизни соединения избавляет от
    гонок между обработчиками FastAPI, которые может исполнять разные
    потоки пула.
    """
    con = sqlite3.connect(_db_path(), timeout=10)
    con.execute("PRAGMA foreign_keys = ON")
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


# --- videos ------------------------------------------------------------------

def insert_video(
    *, city: str | None, hotel_id: str | None, hotel_name: str | None,
    author: str, caption: str, file_path: str, mime_type: str,
    duration_s: float | None, width: int | None, height: int | None,
    sound_id: str | None, is_demo: bool = False,
) -> dict[str, Any]:
    vid = uuid.uuid4().hex[:16]
    now = time.time()
    with connect() as con:
        con.execute(
            "INSERT INTO videos (id, city, hotel_id, hotel_name, author, caption, "
            "file_path, mime_type, duration_s, width, height, sound_id, is_demo, "
            "likes, views, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,0,?)",
            (vid, city, hotel_id, hotel_name, author, caption, file_path, mime_type,
             duration_s, width, height, sound_id, int(is_demo), now),
        )
    return get_video(vid)  # type: ignore[return-value]


def get_video(video_id: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT v.*, s.title AS sound_title, s.artist AS sound_artist, "
            "s.source AS sound_source, s.usage_count AS sound_usage_count "
            "FROM videos v LEFT JOIN sounds s ON s.id = v.sound_id "
            "WHERE v.id = ?", (video_id,),
        ).fetchone()
    return dict(row) if row else None


def list_videos(
    *, city: str | None = None, limit: int = 12, before: float | None = None,
) -> list[dict[str, Any]]:
    """Лента, новые сверху. `before` — курсор пагинации по времени.

    Без «умной» сортировки: продукт не наблюдает досмотры и клики
    достаточно, чтобы честно ранжировать по вовлечённости, а придумывать
    сигнал значило бы имитировать персонализацию, которой нет.
    """
    clauses = []
    params: list[Any] = []
    if city:
        clauses.append("v.city = ?")
        params.append(city)
    if before is not None:
        clauses.append("v.created_at < ?")
        params.append(before)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    with connect() as con:
        rows = con.execute(
            f"SELECT v.*, s.title AS sound_title, s.artist AS sound_artist, "
            f"s.source AS sound_source, s.usage_count AS sound_usage_count "
            f"FROM videos v LEFT JOIN sounds s ON s.id = v.sound_id "
            f"{where} ORDER BY v.created_at DESC LIMIT ?",
            (*params, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def count_videos() -> int:
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM videos").fetchone()[0]


def like_video(video_id: str) -> int | None:
    """Увеличить счётчик лайков. Возвращает новое число или None, если нет ролика.

    Честное ограничение прототипа: без аккаунтов нечем помешать одному
    человеку нажать дважды. Клиент защищается через localStorage — не
    железная гарантия, но она и не нужна для демо-метрики популярности.
    """
    with connect() as con:
        cur = con.execute(
            "UPDATE videos SET likes = likes + 1 WHERE id = ?", (video_id,))
        if cur.rowcount == 0:
            return None
        return con.execute(
            "SELECT likes FROM videos WHERE id = ?", (video_id,)).fetchone()[0]


def bump_views(video_id: str) -> None:
    with connect() as con:
        con.execute("UPDATE videos SET views = views + 1 WHERE id = ?", (video_id,))


# --- sounds --------------------------------------------------------------------

def create_sound(
    *, title: str | None, artist: str | None, source: str,
    hashes: list[tuple[int, float]], sound_id: str | None = None,
) -> str:
    """Завести звук и сразу записать его отпечаток.

    `sound_id` можно задать явно — используется при заполнении курируемой
    библиотеки, чтобы повторный запуск сидирования не плодил дубликаты
    (см. audio_fingerprint.seed_library, идёт по фиксированным id).
    """
    sid = sound_id or uuid.uuid4().hex[:16]
    with connect() as con:
        con.execute(
            "INSERT OR IGNORE INTO sounds (id, title, artist, source, usage_count, "
            "created_at) VALUES (?,?,?,?,0,?)",
            (sid, title, artist, source, time.time()),
        )
        if hashes:
            con.executemany(
                "INSERT INTO sound_hashes (hash, time_s, sound_id) VALUES (?,?,?)",
                [(h, t, sid) for h, t in hashes],
            )
    return sid


def sound_exists(sound_id: str) -> bool:
    with connect() as con:
        return con.execute(
            "SELECT 1 FROM sounds WHERE id = ?", (sound_id,)).fetchone() is not None


def candidate_sounds_for_hashes(hashes: list[int]) -> dict[str, list[tuple[float, float]]]:
    """Для набора хешей запроса — все совпадения, сгруппированные по звуку.

    Возвращает {sound_id: [(время_в_запросе, время_в_эталоне), ...]} —
    сырой материал для гистограммы сдвигов, которую считает
    audio_fingerprint.match(). Здесь только чтение из индекса, никакой
    логики принятия решения: SQL не место для порога уверенности.
    """
    if not hashes:
        return {}
    out: dict[str, list[tuple[float, float]]] = {}
    with connect() as con:
        placeholders = ",".join("?" * len(hashes))
        rows = con.execute(
            f"SELECT hash, time_s, sound_id FROM sound_hashes "
            f"WHERE hash IN ({placeholders})", hashes,
        ).fetchall()
    for row in rows:
        out.setdefault(row["sound_id"], []).append((row["hash"], row["time_s"]))
    return out


def touch_sound_usage(sound_id: str) -> None:
    with connect() as con:
        con.execute(
            "UPDATE sounds SET usage_count = usage_count + 1 WHERE id = ?",
            (sound_id,))


def get_sound(sound_id: str) -> dict[str, Any] | None:
    with connect() as con:
        row = con.execute(
            "SELECT * FROM sounds WHERE id = ?", (sound_id,)).fetchone()
    return dict(row) if row else None


def videos_for_sound(sound_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with connect() as con:
        rows = con.execute(
            "SELECT id, city, author, caption, created_at FROM videos "
            "WHERE sound_id = ? ORDER BY created_at DESC LIMIT ?",
            (sound_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def reset_for_tests() -> None:
    """Снести и создать таблицы заново. Только для тестов — не вызывается в app."""
    path = _db_path()
    if path.is_file():
        os.remove(path)
    init()
