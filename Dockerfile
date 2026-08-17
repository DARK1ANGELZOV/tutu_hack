# ДВОЙНИК — один образ, один порт, одна команда.
#
# Жюри не должно ставить Node, Python и разбираться с двумя терминалами:
# фронтенд собирается на этапе сборки, бэкенд отдаёт его как статику.
# Ключи не нужны — Туту MCP работает без авторизации, а конвейер оценки
# детерминированный и по умолчанию идёт без языковой модели.

# --- этап 1: сборка фронтенда ------------------------------------------------
FROM node:22-alpine AS frontend

WORKDIR /build

# Сначала манифесты — слой с зависимостями переиспользуется, пока они не менялись.
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# --- этап 2: рантайм ---------------------------------------------------------
FROM python:3.12-slim AS runtime

# PYTHONUNBUFFERED — чтобы логи шли в docker logs сразу, а не порциями.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# ffmpeg/ffprobe — единственная системная зависимость сверх Python.
# Нужны для влогов: вытащить звуковую дорожку загруженного ролика и её
# метаданные (длительность, разрешение). Без них ролики всё равно
# грузятся и проигрываются — просто без распознанного звука, см.
# app/pipeline/audio_fingerprint.py.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Веса локальной модели кладём В ОБРАЗ на этапе сборки.
#
# Иначе первый же запрос в офлайн-демо попытается скачать 120 МБ и упадёт —
# то есть раздел «своими словами» сломался бы ровно там, где сеть
# недоступна. Один RUN на этапе сборки снимает этот риск целиком.
ENV FASTEMBED_CACHE_PATH=/app/.models
RUN python -c "from fastembed import TextEmbedding;     TextEmbedding('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')"     && echo "веса локальной модели в образе"

COPY backend/app ./app
COPY backend/scripts ./scripts
COPY backend/tests ./tests

# Собранный фронтенд кладём туда, откуда его ждёт main.py
COPY --from=frontend /build/dist ./static

# Дека защиты едет вместе с образом: на сцене не должно быть ситуации
# «презентация на другом ноутбуке». Открывается на /pitch.
COPY pitch ./static/pitch

# Каталог для влогов — база SQLite и файлы роликов. Единственное место,
# куда процесс пишет на диске (не считая кеша MCP); создаём заранее, чтобы
# непривилегированному пользователю было куда писать даже без volume.
RUN mkdir -p /app/data

# Непривилегированный пользователь: контейнер почти ничего не пишет на
# диск, и работать от root нет причин.
RUN useradd --create-home --uid 10001 app && chown -R app:app /app
USER app

EXPOSE 8000

# Health-check ходит в тот же эндпоинт, что и индикатор в интерфейсе,
# поэтому «контейнер здоров» и «MCP доступен» — это одно и то же.
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; \
        sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=8).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
