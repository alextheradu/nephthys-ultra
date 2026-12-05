FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ADD . /app

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl libatomic1 \
    && rm -rf /var/lib/apt/lists/*

RUN uv python install
RUN uv sync --frozen --no-dev

EXPOSE 3000

# Shown on the Status page so you can tell which version an instance runs
ARG SOURCE_COMMIT=""
ENV SOURCE_COMMIT=$SOURCE_COMMIT
ENV PATH="/app/.venv/bin:$PATH"

CMD ["./entrypoint.sh"]

HEALTHCHECK --start-period=20s CMD curl --fail http://localhost:3000/health | grep -E '"healthy":\s*true' || exit 1
