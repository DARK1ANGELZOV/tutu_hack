# -*- coding: utf-8 -*-
"""Слой БД влогов: создание, чтение, лайки, пагинация, каскад звуков."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import db                                                    # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_db(tmp_path, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "UGC_DB_PATH", str(tmp_path / "test.db"))
    db.init()
    yield


def test_init_is_idempotent():
    db.init()
    db.init()   # второй вызов не должен падать на "table already exists"


def test_insert_and_get_video():
    v = db.insert_video(
        city="Казань", hotel_id="42", hotel_name="Гранд Отель",
        author="Мира", caption="Вид с балкона", file_path="/data/ugc/a.mp4",
        mime_type="video/mp4", duration_s=12.5, width=1080, height=1920,
        sound_id=None,
    )
    assert v["city"] == "Казань"
    assert v["likes"] == 0 and v["views"] == 0

    fetched = db.get_video(v["id"])
    assert fetched is not None
    assert fetched["author"] == "Мира"
    assert fetched["sound_title"] is None   # LEFT JOIN без звука — не падает


def test_get_missing_video_returns_none():
    assert db.get_video("не-существует") is None


def test_list_videos_orders_newest_first_and_paginates():
    import time
    ids = []
    for i in range(5):
        v = db.insert_video(
            city="Сочи", hotel_id=None, hotel_name=None, author=f"Автор{i}",
            caption="", file_path=f"/data/ugc/{i}.mp4", mime_type="video/mp4",
            duration_s=5.0, width=None, height=None, sound_id=None,
        )
        ids.append(v["id"])
        time.sleep(0.001)   # created_at различается — сортировка проверяема

    page = db.list_videos(limit=3)
    assert len(page) == 3
    assert [v["id"] for v in page] == list(reversed(ids))[:3]

    cursor = page[-1]["created_at"]
    next_page = db.list_videos(limit=3, before=cursor)
    assert len(next_page) == 2
    assert next_page[0]["id"] == ids[1]


def test_list_videos_filters_by_city():
    db.insert_video(city="Казань", hotel_id=None, hotel_name=None, author="A",
                    caption="", file_path="x.mp4", mime_type="video/mp4",
                    duration_s=1, width=None, height=None, sound_id=None)
    db.insert_video(city="Сочи", hotel_id=None, hotel_name=None, author="B",
                    caption="", file_path="y.mp4", mime_type="video/mp4",
                    duration_s=1, width=None, height=None, sound_id=None)
    assert len(db.list_videos(city="Казань", limit=10)) == 1
    assert len(db.list_videos(limit=10)) == 2


def test_like_video_increments_and_returns_new_count():
    v = db.insert_video(city=None, hotel_id=None, hotel_name=None, author="A",
                        caption="", file_path="x.mp4", mime_type="video/mp4",
                        duration_s=1, width=None, height=None, sound_id=None)
    assert db.like_video(v["id"]) == 1
    assert db.like_video(v["id"]) == 2
    assert db.get_video(v["id"])["likes"] == 2


def test_like_missing_video_returns_none_not_error():
    assert db.like_video("нет-такого") is None


def test_sound_creation_and_video_join():
    sid = db.create_sound(title="Летний бриз", artist="Двойник Originals",
                          source="library", hashes=[(123, 0.5), (456, 1.0)])
    v = db.insert_video(city="Казань", hotel_id=None, hotel_name=None, author="A",
                        caption="", file_path="x.mp4", mime_type="video/mp4",
                        duration_s=3, width=None, height=None, sound_id=sid)
    fetched = db.get_video(v["id"])
    assert fetched["sound_title"] == "Летний бриз"
    assert fetched["sound_artist"] == "Двойник Originals"


def test_create_sound_with_fixed_id_is_idempotent():
    """Библиотечное сидирование не должно плодить дубликаты хешей при рестарте."""
    sid = "fixed-id-0001"
    db.create_sound(title="X", artist="Y", source="library",
                    hashes=[(1, 0.0), (2, 0.5)], sound_id=sid)
    assert db.sound_exists(sid)

    # Повторный вызов с тем же id: sounds не дублируется (INSERT OR IGNORE),
    # но код сидирования обязан сам не вызывать create_sound второй раз —
    # проверяем именно это здесь: строка sounds осталась одна.
    db.create_sound(title="X", artist="Y", source="library",
                    hashes=[(1, 0.0), (2, 0.5)], sound_id=sid)
    with db.connect() as con:
        count = con.execute(
            "SELECT COUNT(*) FROM sounds WHERE id = ?", (sid,)).fetchone()[0]
    assert count == 1


def test_videos_for_sound_lists_all_users_of_a_sound():
    sid = db.create_sound(title=None, artist=None, source="user", hashes=[(1, 0.0)])
    db.insert_video(city="Казань", hotel_id=None, hotel_name=None, author="A",
                    caption="1", file_path="a.mp4", mime_type="video/mp4",
                    duration_s=1, width=None, height=None, sound_id=sid)
    db.insert_video(city="Сочи", hotel_id=None, hotel_name=None, author="B",
                    caption="2", file_path="b.mp4", mime_type="video/mp4",
                    duration_s=1, width=None, height=None, sound_id=sid)
    users = db.videos_for_sound(sid)
    assert len(users) == 2
    assert {v["author"] for v in users} == {"A", "B"}


def test_count_videos():
    assert db.count_videos() == 0
    db.insert_video(city=None, hotel_id=None, hotel_name=None, author="A",
                    caption="", file_path="x.mp4", mime_type="video/mp4",
                    duration_s=1, width=None, height=None, sound_id=None)
    assert db.count_videos() == 1
