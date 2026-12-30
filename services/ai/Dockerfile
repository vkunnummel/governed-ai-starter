# Hardened non-root image for the stateless AI runtime (built from monorepo root).
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS build

WORKDIR /src
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY services/ai/requirements.txt /src/requirements.txt
COPY packages/metamodel /src/packages/metamodel
RUN pip install --no-cache-dir -r /src/requirements.txt && \
    pip install --no-cache-dir /src/packages/metamodel

FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app"

RUN useradd --system --uid 10014 --no-create-home --shell /usr/sbin/nologin ai

WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY services/ai/server /app/server
RUN chmod -R a+rX /app /opt/venv

USER ai
EXPOSE 8003
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/health', timeout=2)"

CMD ["python", "-m", "server.run"]
