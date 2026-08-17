"""Runtime configuration.

Every knob has a safe default so the app boots with zero environment setup —
a hackathon demo must never die because an env var was missing.
"""
from __future__ import annotations

import os

# --- Tutu MCP ---------------------------------------------------------------
MCP_URL = os.getenv("TUTU_MCP_URL", "https://mcp.tutu.ru/mcp")
MCP_TIMEOUT = float(os.getenv("TUTU_MCP_TIMEOUT", "45"))

# `search_multitransport` was measured at 25s; it gets its own budget.
MCP_SLOW_TIMEOUT = float(os.getenv("TUTU_MCP_SLOW_TIMEOUT", "90"))

# Tutu caps review pages at 25 regardless of what we ask for.
REVIEW_PAGE_SIZE = 25
# 8 pages ~= 4.7s measured. Cap keeps the worst case bounded on stage.
REVIEW_MAX_PAGES = int(os.getenv("REVIEW_MAX_PAGES", "8"))

# How many hotels we deep-analyse per search (each costs ~5s of review paging,
# but they run concurrently).
ANALYSE_TOP_N = int(os.getenv("ANALYSE_TOP_N", "8"))
MCP_CONCURRENCY = int(os.getenv("MCP_CONCURRENCY", "6"))

# --- LLM (optional enrichment only) -----------------------------------------
# The scoring pipeline is fully deterministic. The LLM is used ONLY to
# classify reviewer segments when Tutu metadata is absent, and never to
# generate facts. If unavailable, the pipeline degrades to lexicon rules.
# Auto-enables when a key is present; set LLM_ENABLED=0 to force rules-only.
LLM_ENABLED = os.getenv("LLM_ENABLED", "1") == "1"
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "claude-opus-5")

# --- Локальная модель (квантованные эмбеддинги) ------------------------------
# ВЫКЛЮЧЕНА ПО УМОЛЧАНИЮ — ПО РЕЗУЛЬТАТАМ ЗАМЕРА, А НЕ ИЗ ОСТОРОЖНОСТИ.
#
# Гипотеза была разумной: правила определяют состав поездки лишь в 2.3%
# случаев, а эмбеддинги видят смысл там, где нет подстроки. Проверили на
# золотом наборе (scripts/eval_segmenter.py --local, перебор порогов):
#
#   состав поездки  лучшая точность 21.5%  ← случайный выбор из 4 классов даёт 25%
#   цель поездки    78.4% при покрытии 6.3%  ← правила: 89.6% при 11.7%
#
# То есть по составу модель хуже монетки, а по цели проигрывает правилам
# и в точности, и в покрытии. Причина: отзыв на 90% состоит из текста про
# номер и завтрак, и его косинусная близость к прототипу «приехали с
# ребёнком» — шум. Задача требует ИЗВЛЕЧЕНИЯ ФАКТА, а не измерения
# сходства; для этого нужна генеративная модель, а не эмбеддинги.
#
# Код и скрипт замера оставлены намеренно: отрицательный результат с
# цифрами полезнее умолчания, и он показывает, что ИИ-слой у нас выбран
# по измерению, а не по моде. Включить: LOCAL_MODEL_ENABLED=1.
LOCAL_MODEL_ENABLED = os.getenv("LOCAL_MODEL_ENABLED", "0") == "1"
LOCAL_MODEL_NAME = os.getenv(
    "LOCAL_MODEL_NAME", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2")
# Пороги откалиброваны на золотом наборе: молчание безопаснее ошибки.
LOCAL_MIN_SIMILARITY = os.getenv("LOCAL_MIN_SIMILARITY", "0.55")
LOCAL_MIN_MARGIN = os.getenv("LOCAL_MIN_MARGIN", "0.04")

# --- Cache ------------------------------------------------------------------
CACHE_TTL = float(os.getenv("CACHE_TTL", "900"))  # 15 min

# Дисковый кеш ответов MCP. Переживает перезапуск процесса, поэтому:
#  * повторный прогон демо не ждёт сеть заново;
#  * упавший Wi-Fi на сцене не обнуляет показ — данные уже на диске;
#  * мы не долбим Туту одинаковыми запросами при разработке.
DISK_CACHE = os.getenv("DISK_CACHE", "1") == "1"
DISK_CACHE_DIR = os.getenv("DISK_CACHE_DIR", ".mcp_cache")
DISK_CACHE_TTL = float(os.getenv("DISK_CACHE_TTL", "86400"))  # сутки

# Строгий офлайн: ходить только в кеш, в сеть не выходить вообще.
# Страховка на случай, если на площадке нет интернета.
OFFLINE = os.getenv("OFFLINE", "0") == "1"

# Повторы при временном сбое апстрима. Наблюдение с живого сервера: во
# время сквозной проверки mcp.tutu.ru дважды ответил 503 на исправные
# запросы, соседние прошли. Без повтора это падение видит пользователь.
MCP_RETRIES = int(os.getenv("MCP_RETRIES", "2"))       # всего до 3 попыток
MCP_RETRY_BASE = float(os.getenv("MCP_RETRY_BASE", "0.4"))

# --- Влоги: собственная база, не связанная с Туту ----------------------------
#
# Единственные данные во всём продукте, которые НЕ приходят из Tutu MCP:
# ролики загружают сами пользователи. Поэтому у них своя постоянная база —
# SQLite-файл, а не сессия в памяти и не дисковый кеш ответов MCP (тот
# можно стереть без потерь, этот — нельзя, в нём чужой загруженный контент).
DATA_DIR = os.getenv("DATA_DIR", "./data")
UGC_DB_PATH = os.getenv("UGC_DB_PATH", "")   # пусто → DATA_DIR/dvoynik.db

# Лимиты загрузки. Значения подобраны для вертикального ролика с телефона:
# 40 МБ — с запасом на 30-45 секунд 1080p, дольше в разделе смысла нет.
UGC_MAX_MB = int(os.getenv("UGC_MAX_MB", "40"))
UGC_MAX_SECONDS = int(os.getenv("UGC_MAX_SECONDS", "60"))

# ffmpeg/ffprobe нужны только для одного: вытащить звуковую дорожку и
# метаданные (длительность, разрешение) из загруженного ролика. Без них
# загрузка всё равно работает — просто без распознавания звука и без
# заполненной длительности, см. app/pipeline/audio_fingerprint.py.
FFMPEG_BIN = os.getenv("FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = os.getenv("FFPROBE_BIN", "ffprobe")
