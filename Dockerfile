FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system uavc2 \
    && useradd --system --gid uavc2 --home /app uavc2

COPY pyproject.toml README.md ./
COPY src ./src
COPY ui ./ui
COPY scripts ./scripts

RUN pip install --upgrade pip && pip install ".[mavlink,edge]" \
    && mkdir -p /app/data \
    && chown -R uavc2:uavc2 /app

USER uavc2

EXPOSE 8000 5762 50051

HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD curl -fsS http://localhost:8000/api/v1/health || exit 1

CMD ["uvicorn", "uav_c2.core.app:app", "--host", "0.0.0.0", "--port", "8000"]
