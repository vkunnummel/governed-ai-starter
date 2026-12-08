# Hardened two-stage non-root image for governed-ai-starter (built from monorepo root).
FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b AS build

WORKDIR /src
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt /src/requirements.txt
COPY packages/metamodel /src/packages/metamodel
COPY packages/core /src/packages/core
RUN grep -v '^-e ' /src/requirements.txt > /tmp/deps.txt && \
    pip install --no-cache-dir -r /tmp/deps.txt && \
    pip install --no-cache-dir /src/packages/metamodel /src/packages/core

FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/editions" \
    EDITION="starter" \
    APP_CLIENT_DIR="/app/editions/starter/client"

RUN useradd --system --uid 10010 --no-create-home --shell /usr/sbin/nologin app

WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY alembic.ini /app/alembic.ini
COPY editions /app/editions
RUN chmod -R a+rX /app /opt/venv

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

CMD ["uvicorn", "starter.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-proxy-headers", "--limit-concurrency", "64", "--timeout-keep-alive", "15"]
