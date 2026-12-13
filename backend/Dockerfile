FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN useradd --create-home --uid 1000 app
WORKDIR /app
RUN chown app:app /app
USER app
# Owned by app so the named volume mounted here (docker-compose.yml) copies that ownership on first use.
RUN mkdir -p /home/app/.cache/fastembed
COPY --chown=app:app pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY --chown=app:app app ./app
# X-Forwarded-For is honoured only from the proxies in FORWARDED_ALLOW_IPS (compose sets it from TRUSTED_PROXIES).
CMD ["uv", "run", "--no-sync", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
