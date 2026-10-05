FROM astral/uv:python3.14-trixie-slim

WORKDIR /project

ENV PDM_CHECK_UPDATE=false
ENV PDM_USE_UV=true

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml pdm.lock ./

RUN uvx pdm install --prod

COPY backend ./backend
COPY migrations ./migrations
COPY scripts ./scripts

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl --fail --silent http://127.0.0.1:8000/health || exit 1

CMD ["uvx", "pdm", "api"]
