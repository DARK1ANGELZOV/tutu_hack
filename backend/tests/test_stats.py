# -*- coding: utf-8 -*-
"""Тесты статистических инструментов.

Проверяем не «код не падает», а что методы ведут себя правильно на
данных с известным ответом. Иначе мы доверяем числам, которые сами
не проверили — ровно та ошибка, за которую нас разберут.
"""
import pytest
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app import stats


def test_spearman_detects_perfect_monotonic():
    xs = [1, 2, 3, 4, 5]
    assert stats.spearman(xs, [2, 4, 6, 8, 10]) > 0.99
    assert stats.spearman(xs, [10, 8, 6, 4, 2]) < -0.99


def test_spearman_is_zero_on_noise():
    rng = random.Random(1)
    xs = [rng.random() for _ in range(200)]
    ys = [rng.random() for _ in range(200)]
    assert abs(stats.spearman(xs, ys)) < 0.2


def test_permutation_test_rejects_noise():
    """На случайных данных значимости быть не должно."""
    rng = random.Random(7)
    xs = [rng.random() for _ in range(40)]
    ys = [rng.random() for _ in range(40)]
    _, p = stats.permutation_test_spearman(xs, ys, iterations=2000)
    assert p > 0.05


def test_permutation_test_finds_real_signal():
    xs = list(range(40))
    ys = [x + random.Random(x).random() * 5 for x in xs]
    rho, p = stats.permutation_test_spearman(xs, ys, iterations=2000)
    assert rho > 0.8 and p < 0.01


def test_cluster_bootstrap_is_wider_than_naive():
    """Ключевое свойство: учёт кластеров РАСШИРЯЕТ интервал.

    Если аспекты одного отеля зависимы, наивный метод занижает
    неопределённость. Кластерный обязан быть консервативнее.
    """
    rng = random.Random(3)
    xs, ys, clusters = [], [], []
    for hotel in range(8):
        base = rng.random()
        for _ in range(5):                     # 5 зависимых наблюдений
            xs.append(base + rng.random() * 0.1)
            ys.append(-base + rng.random() * 0.1)
            clusters.append(f"hotel{hotel}")

    _, lo_c, hi_c, _ = stats.cluster_bootstrap_spearman(xs, ys, clusters)
    # Тот же расчёт, но каждое наблюдение — свой «кластер» (наивный случай)
    _, lo_n, hi_n, _ = stats.cluster_bootstrap_spearman(
        xs, ys, [str(i) for i in range(len(xs))])
    assert (hi_c - lo_c) > (hi_n - lo_n), "кластерный ДИ должен быть шире"


def test_benjamini_hochberg_controls_false_discoveries():
    """При 10 тестах одиночное p=0.04 не должно проходить."""
    pvals = {f"a{i}": 0.6 for i in range(9)}
    pvals["borderline"] = 0.04
    survives = stats.benjamini_hochberg(pvals)
    assert not survives["borderline"]


def test_benjamini_hochberg_keeps_strong_results():
    pvals = {"strong": 0.0001, "also": 0.001, **{f"n{i}": 0.7 for i in range(8)}}
    survives = stats.benjamini_hochberg(pvals)
    assert survives["strong"] and survives["also"]


def test_our_published_claims_survive_correction():
    """Заявления в продукте обязаны выдерживать поправку.

    Это тест на честность интерфейса: если аспект помечен «доказано»,
    он должен проходить FDR на полном наборе p-value из docs/15.
    """
    from app.pipeline import taxonomy as tx

    all_p = {
        "location": 0.0001, "cleanliness": 0.0001, "comfort": 0.0031,
        "service": 0.0044, "quiet": 0.0868, "food": 0.1228,
        "transport": 0.1493, "price_quality": 0.3940, "parking": 0.8182,
    }
    survives = stats.benjamini_hochberg(all_p)
    for aspect in tx.VALIDATED:
        assert survives.get(aspect), f"{aspect} помечен доказанным, но не проходит FDR"
    # И обратное: то, что не прошло, не должно быть в VALIDATED
    assert "quiet" not in tx.VALIDATED, "Тишина отозвана строгой проверкой (docs/15)"


def test_power_analysis_flags_small_samples():
    assert stats.power_for_rho(-0.3, 34) < 0.5      # наш реальный случай
    assert stats.power_for_rho(-0.62, 37) > 0.9
    assert stats.min_n_for_rho(-0.3) > 60


def test_confidence_interval_excludes_zero_for_proven():
    """У доказанных аспектов интервал не должен включать ноль."""
    from app.pipeline import taxonomy as tx
    for aspect, data in tx.VALIDATED.items():
        assert data["ci_hi"] < 0, f"{aspect}: ДИ включает ноль"


def test_cache_key_is_type_stable():
    """Баг, который сломал бы демо: int и float дают разные ключи.

    Прогрев кеша писал min_rating=7, API запрашивал 7.0 из pydantic —
    офлайн-режим падал с «в кеше этого запроса нет».
    """
    from app.mcp_client import TutuMCP

    a = TutuMCP._cache_key("search_hotels", {"city_name": "Казань", "min_rating": 7})
    b = TutuMCP._cache_key("search_hotels",
                           {"city_name": "Казань", "min_rating": 7.0,
                            "children_ages": None})
    assert a == b

    # Дробные значения при этом обязаны различаться
    c = TutuMCP._cache_key("search_hotels", {"min_rating": 7.5})
    d = TutuMCP._cache_key("search_hotels", {"min_rating": 7})
    assert c != d


def test_explain_reproduces_the_number():
    """Объяснение обязано сходиться с показанным числом.

    Смысл теста: если объяснение расходится с оценкой хотя бы на сотую,
    это не «мелкая неточность», а подрыв всего продукта — мы просим людей
    доверять числу именно потому, что можем показать его вывод.
    """
    # Отзывы собираем здесь, а не импортируем из test_pipeline: в
    # site-packages есть посторонний пакет с именем `tests` (от ultralytics),
    # он перекрывает локальный и тянет за собой torch.
    from app.pipeline.scoring import explain, score_hotel

    HOTEL = {"hotel_geo_id": "1", "name": "Тест", "rating": 8.5}
    HEADER = {"rating": 8.5, "review_summary": {"aspects": [
        {"text": "Чистота", "rating": 9.0},
        {"text": "Расположение", "rating": 9.5},
        {"text": "Комфорт", "rating": 8.0},
    ]}}

    def _r(pros="", cons="", kind=None, lineup=None, rating=9.0):
        texts = []
        if pros:
            texts.append({"text": pros, "sentiment": "pros"})
        if cons:
            texts.append({"text": cons, "sentiment": "cons"})
        trip = {}
        if kind:
            trip["kind"] = {"text": kind}
        if lineup:
            trip["lineup"] = [{"text": lineup}]
        return {"rating": rating, "created_at": "2026-06-01T00:00:00Z",
                "author": "Гость", "texts": texts, "trip": trip,
                "source": {"name": "Туту"}}

    reviews = [
        _r(cons="ночью очень шумно, слышно соседей", kind="Отдых",
           lineup="Вдвоём", rating=6.0),
        _r(pros="отличное расположение, до центра пешком", kind="Отдых",
           lineup="Вдвоём", rating=9.0),
        _r(cons="грязный номер, не убирали", kind="Командировка",
           lineup="Один", rating=5.0),
        _r(pros="вкусный завтрак и вежливый персонал", kind="Отдых",
           lineup="С детьми", rating=10.0),
        _r(cons="wi-fi не работает", kind="Командировка", lineup="Один",
           rating=7.0),
    ]
    for kind, lineup in (("vacation", "couple"), ("business", "solo"),
                         ("vacation", "family_kids")):
        rating = score_hotel(HOTEL, reviews, HEADER, kind=kind, lineup=lineup)
        report = explain(rating)
        assert report["total"]["matches_shown_value"], (
            f"{kind}/{lineup}: объяснение даёт "
            f"{report['total']['result']}, показано {rating.personal_rating}"
        )


def test_offline_falls_back_to_larger_cached_page():
    """В офлайне запрос на 5 отелей обслуживается кешем на 8, усечением.

    Иначе агент, попросивший нетиповой limit, получает отказ, хотя ответ
    фактически лежит в кеше. Подбор разрешён ТОЛЬКО по page_size — по
    городу или датам он означал бы подмену данных.
    """
    from app import config
    from app.mcp_client import TutuMCP

    client = TutuMCP()
    stored: dict[str, object] = {}

    class _FakeDisk:
        def get(self, key, ignore_ttl=False):
            return stored.get(key)

    client._disk = _FakeDisk()                       # noqa: SLF001
    key = client._cache_key("search_hotels",         # noqa: SLF001
                            {"city_name": "Казань", "page_size": 8})
    stored[key] = {"hotels": [{"n": i} for i in range(8)]}

    got = client._offline_from_larger_page(          # noqa: SLF001
        "search_hotels", {"city_name": "Казань", "page_size": 5})
    assert got is not None and len(got["hotels"]) == 5
    assert got["hotels"][0] == {"n": 0}

    # Другой город — не подбираем: это были бы чужие данные.
    assert client._offline_from_larger_page(         # noqa: SLF001
        "search_hotels", {"city_name": "Сочи", "page_size": 5}) is None
    assert config is not None


def test_rpc_retries_on_server_error_but_not_on_bad_request():
    """5xx повторяем, 4xx — нет.

    Повод настоящий: во время сквозной проверки mcp.tutu.ru дважды ответил
    503 на исправные запросы. Без повтора это видит пользователь.

    Повторять 4xx бессмысленно и вредно: запрос неправильный, и три
    одинаковых неправильных запроса правильным его не сделают — только
    втрое задержат сообщение об ошибке.
    """
    import asyncio

    import httpx

    from app import config
    from app.mcp_client import MCPError, TutuMCP

    class _Client:
        def __init__(self, codes):
            self.codes = list(codes)
            self.calls = 0

        async def post(self, url, **kw):
            self.calls += 1
            code = self.codes.pop(0)
            request = httpx.Request("POST", url)
            body = b'{"jsonrpc":"2.0","id":1,"result":{"content":[{"text":"{}"}]}}'
            return httpx.Response(code, content=body, request=request)

    async def call_with(codes):
        client = TutuMCP()
        client._client = _Client(codes)                  # noqa: SLF001
        try:
            await client._rpc("tools/call", {}, 5.0)     # noqa: SLF001
        except MCPError as exc:
            return client._client.calls, exc             # noqa: SLF001
        return client._client.calls, None                # noqa: SLF001

    original = config.MCP_RETRY_BASE
    config.MCP_RETRY_BASE = 0.001                        # тест не должен ждать
    try:
        calls, err = asyncio.run(call_with([503, 503, 200]))
        assert err is None and calls == 3, "503 обязан повторяться"

        calls, err = asyncio.run(call_with([400, 200]))
        assert err is not None and calls == 1, "400 повторять нельзя"

        calls, err = asyncio.run(call_with([503, 503, 503]))
        assert err is not None and calls == 3, "после исчерпания попыток — ошибка"
    finally:
        config.MCP_RETRY_BASE = original


def test_stay_validation_speaks_human():
    """Ошибку ввода объясняем словами, а не 502 от апстрима.

    Найдено попыткой сломать сервис: выезд раньше заезда, дата в прошлом и
    строка «не дата» уходили в MCP и возвращались как «Поиск Туту
    недоступен: режим OFFLINE, а в кеше этого запроса нет». Человек из
    такого сообщения не может понять, что не так с его вводом, и решает,
    что сломан сервис.
    """
    from fastapi import HTTPException

    from app.main import _validate_stay

    cases = [
        ("2026-09-14", "2026-09-12", "выезд"),
        ("2026-09-12", "2026-09-12", "выезд"),
        ("не дата", "тоже не дата", "ГГГГ"),
        ("2020-01-01", "2020-01-03", "прошл"),
        ("2026-09-01", "2026-12-01", "30"),
    ]
    for check_in, check_out, expected in cases:
        with pytest.raises(HTTPException) as caught:
            _validate_stay(check_in, check_out)
        assert caught.value.status_code == 422, f"{check_in}..{check_out}"
        assert expected.lower() in caught.value.detail.lower(), (
            f"{check_in}..{check_out}: сообщение «{caught.value.detail}» "
            f"не объясняет, что не так"
        )

    _validate_stay("2026-09-12", "2026-09-14")     # корректный случай проходит


def test_photo_proxy_rejects_foreign_hosts():
    """Прокси картинок не должен быть открытым.

    Без белого списка через ручку можно ходить куда угодно с адреса
    сервиса, включая внутреннюю сеть.
    """
    from app.main import _photo_host_allowed

    # Настоящие хосты Туту — собраны замером по пяти городам.
    for good in ("cdn.worldota.net", "cdn2.tu-tu.ru", "cdn4.tu-tu.ru"):
        assert _photo_host_allowed(good), good

    # Через открытый прокси можно дойти до внутренней сети и метаданных
    # облака, поэтому проверяем именно такие адреса, а не абстрактные.
    for bad in ("evil.example.com", "169.254.169.254", "localhost",
                "127.0.0.1", "tu-tu.ru.evil.com", "notcdn.worldota.net.attacker.io"):
        assert not _photo_host_allowed(bad), bad


def test_sessions_are_bounded_so_memory_cannot_grow_forever():
    """Число сессий ограничено, вытесняются самые старые.

    Каждая сессия держит корпуса по 200 отзывов на отель. Без потолка
    длинный показ или чужой скрипт набивают память, пока процесс не
    упадёт, — а падение случится ровно тогда, когда сервис кому-то нужен.
    """
    from app.main import SESSION_MAX, SESSIONS, Session, _sweep

    SESSIONS.clear()
    try:
        for i in range(SESSION_MAX + 12):
            SESSIONS[f"s{i:03d}"] = Session(city="Казань", check_in="2026-09-12",
                                            check_out="2026-09-14", adults=2)
        _sweep()
        assert len(SESSIONS) == SESSION_MAX, len(SESSIONS)
        # Выжить должны самые свежие.
        assert "s000" not in SESSIONS
        assert f"s{SESSION_MAX + 11:03d}" in SESSIONS
    finally:
        SESSIONS.clear()


def test_session_survives_a_restart():
    """Перезапуск процесса не должен терять открытую выдачу.

    Раньше рестарт означал «Сессия истекла» на следующем же клике и полный
    поиск заново. На показе это выглядело бы как поломка.

    Проверяем именно то, что важно: дескриптор пишется на диск и читается
    обратно. Корпуса отзывов в файл не кладутся сознательно — они уже
    лежат в дисковом кеше MCP, и второй копии чужих данных на диске
    появляться не должно.
    """
    import json as _json

    from app.main import SESSIONS, Session, _persist, _session_file

    sid = "restart-test-0001"
    sess = Session(city="Казань", check_in="2026-09-12",
                   check_out="2026-09-14", adults=2)
    sess.hotels = [{"hotel_geo_id": "42", "name": "Тест"}]
    sess.corpora["42"] = ([{"rating": 9.0}], {})

    _persist(sid, sess)
    path = _session_file(sid)
    try:
        assert path.is_file(), "дескриптор сессии не записан"
        raw = _json.loads(path.read_text(encoding="utf-8"))
        assert raw["city"] == "Казань"
        assert raw["hotels"][0]["hotel_geo_id"] == "42"
        # Отзывы в файле не хранятся — иначе он весил бы мегабайты.
        assert "corpora" not in raw and "reviews" not in _json.dumps(raw)
        assert path.stat().st_size < 20_000, "файл сессии подозрительно большой"
    finally:
        path.unlink(missing_ok=True)
        SESSIONS.pop(sid, None)
