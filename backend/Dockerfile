FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
RUN useradd --create-home --uid 1000 app
WORKDIR /app
RUN chown app:app /app
USER app
COPY --chown=app:app pyproject.toml ./
RUN uv sync --no-dev
COPY --chown=app:app app ./app
CMD ["uv", "run", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
