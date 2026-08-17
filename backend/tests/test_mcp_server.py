# -*- coding: utf-8 -*-
"""Тесты нашего MCP-сервера — протокольная часть, без обращения к сети.

Проверяем то, что должно работать всегда: рукопожатие, список инструментов,
корректная реакция на неизвестный метод и на сбой обращения к Туту. Сами
вызовы инструментов ходят в MCP Туту и живут в ручной проверке.
"""
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.main import app


@pytest.fixture(scope="module")
def client():
    # TestClient сам поднимает lifespan, значит MCP-клиент будет создан;
    # сетевых вызовов ниже нет — проверяется только протокол.
    with TestClient(app) as c:
        yield c


def _rpc(client, method, params=None, rid=1):
    return client.post("/mcp", json={
        "jsonrpc": "2.0", "id": rid, "method": method, "params": params or {},
    }).json()


def test_initialize_returns_protocol_and_instructions(client):
    body = _rpc(client, "initialize", {"protocolVersion": "2024-11-05"})
    result = body["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert result["serverInfo"]["name"] == "dvoynik-mcp"
    # Инструкция должна честно говорить, чего сервер НЕ делает —
    # иначе агент попробует через нас забронировать.
    assert "не бронирует" in result["instructions"]


def test_tools_list_exposes_all_tools(client):
    tools = _rpc(client, "tools/list")["result"]["tools"]
    names = {t["name"] for t in tools}
    assert names == {
        "personal_hotel_rating", "explain_hotel_fit", "explain_score",
        "get_rating_methodology", "compare_carriers", "understand_request",
    }
    for tool in tools:
        assert tool["inputSchema"]["type"] == "object"
        assert len(tool["description"]) > 80, "описание должно объяснять, когда звать"


def test_rating_tools_require_trip_context(client):
    """Без контекста поездки персонального рейтинга не существует.

    Схема обязана это фиксировать, иначе агент подставит значения по
    умолчанию и получит правдоподобное, но чужое число.
    """
    tools = {t["name"]: t for t in _rpc(client, "tools/list")["result"]["tools"]}
    for name in ("personal_hotel_rating", "explain_hotel_fit"):
        schema = tools[name]["inputSchema"]
        assert "kind" in schema["required"] and "lineup" in schema["required"]


def test_methodology_is_readable_before_use(client):
    """Playbook по образцу самой Туту: агент читает его перед работой."""
    body = _rpc(client, "tools/call",
                {"name": "get_rating_methodology", "arguments": {}})
    text = body["result"]["content"][0]["text"]
    # Ключевые предупреждения должны быть на месте.
    assert "confidence" in text
    assert "Kendall" in text or "не доказано" in text.lower()


def test_resources_are_listed_and_readable(client):
    listed = _rpc(client, "resources/list")["result"]["resources"]
    uris = {r["uri"] for r in listed}
    assert "dvoynik://methodology" in uris and "dvoynik://limits" in uris

    body = _rpc(client, "resources/read", {"uri": "dvoynik://limits"})
    text = body["result"]["contents"][0]["text"]
    # Ограничения обязаны называть главное: транспорт слабее отелей.
    assert "перевозчик" in text.lower()

    missing = _rpc(client, "resources/read", {"uri": "dvoynik://nope"})
    assert missing["error"]["code"] == -32602


def test_unknown_tool_is_reported_as_tool_error(client):
    body = _rpc(client, "tools/call", {"name": "нет_такого", "arguments": {}})
    assert "error" in body
    assert body["error"]["code"] == -32602


def test_unknown_method_returns_protocol_error(client):
    body = _rpc(client, "prompts/list")
    assert body["error"]["code"] == -32601


def test_malformed_json_does_not_crash(client):
    resp = client.post("/mcp", content=b"{not json",
                       headers={"Content-Type": "application/json"})
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32700


def test_get_returns_landing_not_error(client):
    """Люди кликают по ссылке на MCP-эндпоинт — это описано у самой Туту."""
    resp = client.get("/mcp")
    assert resp.status_code == 200
    assert "MCP" in resp.text
    assert "personal_hotel_rating" in resp.text


def test_understand_request_returns_product_and_route(client):
    """understand_request отдаёт не только контекст поездки, но и продукт.

    Раньше инструмент разбирал только kind/lineup/priorities — тот же
    объём, что и веб-ручка /api/parse-intent для отелей. Теперь это общая
    функция с /api/navigator (route_intent.resolve): агент получает
    product/origin/destination так же, как человек в интерфейсе.
    """
    body = _rpc(client, "tools/call", {
        "name": "understand_request",
        "arguments": {"text": "хочу самолётом из Москвы в Сочи, вдвоём"},
    })
    payload = json.loads(body["result"]["content"][0]["text"])
    assert payload["product"] == "avia"
    assert payload["origin"] == "Москва"
    assert payload["destination"] == "Сочи"
    assert payload["context"]["lineup"] == "couple"
    assert "how_to_use" in payload
