# -*- coding: utf-8 -*-
"""Влоги и Штурман через настоящий HTTP — не через прямые вызовы функций.

Зачем отдельно от test_db.py / test_audio_fingerprint.py
----------------------------------------------------------
Те тесты проверяют алгоритм и хранилище по отдельности. Здесь — весь путь
одним запросом: multipart-загрузка → ffmpeg вытаскивает звук → отпечаток →
запись в базу → раздача с поддержкой Range. Ни один из предыдущих тестов
не проверяет, что эти части реально стыкуются друг с другом.

Требует ffmpeg в PATH. Если его нет — тесты, которым он нужен, пропускаются
явно (`pytest.skip`), а не падают: отсутствие ffmpeg в окружении для
разработки не должно выглядеть как сломанный продукт.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import config                                                # noqa: E402
import app.main as main_module                                        # noqa: E402
from app.main import app                                              # noqa: E402

FFMPEG_AVAILABLE = shutil.which(config.FFMPEG_BIN) is not None
requires_ffmpeg = pytest.mark.skipif(
    not FFMPEG_AVAILABLE, reason="ffmpeg не найден в PATH — извлечение звука недоступно")


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    """Свой каталог данных и своя база на модуль — не трогаем backend/data."""
    tmp = tmp_path_factory.mktemp("ugc_api")
    prev_db_path, prev_ugc_dir = config.UGC_DB_PATH, main_module.UGC_DIR
    config.UGC_DB_PATH = str(tmp / "test.db")
    main_module.UGC_DIR = tmp / "files"
    try:
        with TestClient(app) as c:
            yield c
    finally:
        config.UGC_DB_PATH = prev_db_path
        main_module.UGC_DIR = prev_ugc_dir


def _make_video(path: str, seconds: float = 2.0, tone_hz: int = 440) -> None:
    """Настоящий mp4 с видеодорожкой (тестовый паттерн) и звуковой (синус)."""
    subprocess.run([
        config.FFMPEG_BIN, "-y", "-f", "lavfi",
        "-i", f"color=c=blue:s=320x240:d={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency={tone_hz}:duration={seconds}",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest", path,
    ], capture_output=True, timeout=30, check=True)


@requires_ffmpeg
def test_upload_video_end_to_end(client, tmp_path):
    src = str(tmp_path / "clip.mp4")
    _make_video(src, seconds=2.5, tone_hz=523)

    with open(src, "rb") as fh:
        resp = client.post(
            "/api/ugc/videos",
            data={"author": "Тест", "caption": "Вид на закат",
                 "city": "Казань"},
            files={"file": ("clip.mp4", fh, "video/mp4")},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["author"] == "Тест"
    assert body["city"] == "Казань"
    assert body["duration_s"] is not None and 2.0 <= body["duration_s"] <= 3.0
    assert body["width"] == 320 and body["height"] == 240
    assert body["stream_url"].startswith("/api/ugc/stream/")
    # Настоящий звук в дорожке есть — распознавание должно было отработать
    # и завести хотя бы анонимный звук (даже если он не совпал с библиотекой).
    assert body["sound"] is not None


def test_upload_rejects_wrong_content_type(client, tmp_path):
    path = tmp_path / "not_a_video.txt"
    path.write_text("привет")
    with open(path, "rb") as fh:
        resp = client.post(
            "/api/ugc/videos",
            data={"author": "Тест"},
            files={"file": ("not_a_video.txt", fh, "text/plain")},
        )
    assert resp.status_code == 422


def test_upload_requires_author(client, tmp_path):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00" * 10)   # содержимое не важно — падать должны раньше
    with open(path, "rb") as fh:
        resp = client.post(
            "/api/ugc/videos", data={"author": ""},
            files={"file": ("clip.mp4", fh, "video/mp4")},
        )
    assert resp.status_code == 422


@requires_ffmpeg
def test_stream_supports_range_requests(client, tmp_path):
    src = str(tmp_path / "clip2.mp4")
    _make_video(src, seconds=1.5, tone_hz=300)
    with open(src, "rb") as fh:
        video_id = client.post(
            "/api/ugc/videos", data={"author": "Тест"},
            files={"file": ("clip2.mp4", fh, "video/mp4")},
        ).json()["id"]

    full = client.get(f"/api/ugc/stream/{video_id}")
    assert full.status_code == 200
    assert full.headers.get("accept-ranges") == "bytes"

    ranged = client.get(f"/api/ugc/stream/{video_id}",
                        headers={"Range": "bytes=0-99"})
    assert ranged.status_code == 206
    assert ranged.headers.get("content-range", "").startswith("bytes 0-99/")
    assert len(ranged.content) == 100


def test_stream_missing_video_is_404(client):
    assert client.get("/api/ugc/stream/does-not-exist").status_code == 404


@requires_ffmpeg
def test_like_increments_and_persists(client, tmp_path):
    src = str(tmp_path / "clip3.mp4")
    _make_video(src, seconds=1.0, tone_hz=250)
    with open(src, "rb") as fh:
        video_id = client.post(
            "/api/ugc/videos", data={"author": "Тест"},
            files={"file": ("clip3.mp4", fh, "video/mp4")},
        ).json()["id"]

    r1 = client.post(f"/api/ugc/videos/{video_id}/like")
    r2 = client.post(f"/api/ugc/videos/{video_id}/like")
    assert r1.json()["likes"] == 1
    assert r2.json()["likes"] == 2


def test_like_missing_video_is_404(client):
    assert client.post("/api/ugc/videos/nope/like").status_code == 404


@requires_ffmpeg
def test_feed_lists_uploaded_video(client, tmp_path):
    src = str(tmp_path / "clip4.mp4")
    _make_video(src, seconds=1.0, tone_hz=700)
    with open(src, "rb") as fh:
        video_id = client.post(
            "/api/ugc/videos", data={"author": "Лента-тест", "city": "Сочи"},
            files={"file": ("clip4.mp4", fh, "video/mp4")},
        ).json()["id"]

    feed = client.get("/api/ugc/videos", params={"city": "Сочи", "limit": 10}).json()
    assert any(v["id"] == video_id for v in feed["results"])


@requires_ffmpeg
def test_two_videos_sharing_a_soundtrack_group_into_one_sound(client, tmp_path):
    """Сквозная проверка главного обещания фичи: одна фоновая дорожка в
    двух РАЗНЫХ роликах — это ОДИН звук с usage_count = 2, найденный через
    настоящую загрузку по HTTP, а не прямым вызовом функции.
    """
    a = str(tmp_path / "a.mp4")
    b = str(tmp_path / "b.mp4")
    # Разное видео (цвет), одна и та же звуковая дорожка (частота и длительность).
    subprocess.run([
        config.FFMPEG_BIN, "-y", "-f", "lavfi", "-i", "color=c=red:s=320x240:d=3",
        "-f", "lavfi", "-i", "sine=frequency=600:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", a,
    ], capture_output=True, timeout=30, check=True)
    subprocess.run([
        config.FFMPEG_BIN, "-y", "-f", "lavfi", "-i", "color=c=green:s=320x240:d=3",
        "-f", "lavfi", "-i", "sine=frequency=600:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", b,
    ], capture_output=True, timeout=30, check=True)

    with open(a, "rb") as fh:
        video_a = client.post("/api/ugc/videos", data={"author": "A"},
                              files={"file": ("a.mp4", fh, "video/mp4")}).json()
    with open(b, "rb") as fh:
        video_b = client.post("/api/ugc/videos", data={"author": "B"},
                              files={"file": ("b.mp4", fh, "video/mp4")}).json()

    assert video_a["sound"] is not None and video_b["sound"] is not None
    assert video_a["sound"]["id"] == video_b["sound"]["id"], (
        "два ролика с одинаковым звуком должны схлопнуться в один sound_id"
    )

    sound = client.get(f"/api/ugc/sounds/{video_a['sound']['id']}").json()
    assert sound["usage_count"] >= 2
    assert {v["id"] for v in sound["videos"]} >= {video_a["id"], video_b["id"]}


# --- Штурман ------------------------------------------------------------------

def test_navigator_understands_flight_route(client):
    resp = client.post("/api/navigator", json={"text": "хочу самолётом из Москвы в Сочи"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["product"] == "avia"
    assert body["origin"] == "Москва"
    assert body["destination"] == "Сочи"
    assert "Сочи" in body["summary"]


def test_navigator_defaults_to_hotels_for_plain_city(client):
    resp = client.post("/api/navigator", json={"text": "хочу в Казань на выходные"})
    body = resp.json()
    assert body["destination"] == "Казань"
    assert body["product"] in ("hotels", "trip")   # без явного продукта — честный дефолт


def test_navigator_rejects_empty_text(client):
    assert client.post("/api/navigator", json={"text": ""}).status_code == 422


def test_navigator_does_not_leak_transport_priority_into_transport_products(client):
    """«Поездом» не должно значить «важен транспорт рядом с отелем».

    Живой баг: семантическая модель считает «поезд»/«автобус» близкими к
    своему же якорю приоритета «транспорт» (докстринг в main.py объясняет
    подробнее), и Штурман на запрос про билет добавлял бессмысленный для
    этого контекста приоритет. Для отеля «рядом с транспортом» имеет
    смысл, для самого билета на поезд — нет.
    """
    for text in ("хочу поездом из Казани в Москву",
                 "автобус до Тулы", "нужен рейс до Сочи"):
        body = client.post("/api/navigator", json={"text": text}).json()
        if body["product"] in ("avia", "rail", "bus"):
            assert "transport" not in body["context"]["priorities"], (
                f"{text!r}: {body['context']['priorities']}"
            )
