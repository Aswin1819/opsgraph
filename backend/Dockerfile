# OpsGraph API. Build context is the repo root (it needs evals/ for the eval results shown in the UI).
FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY backend/pyproject.toml backend/pyproject.toml
COPY backend/opsgraph backend/opsgraph
RUN pip install --no-cache-dir ./backend
COPY evals evals
COPY fixtures fixtures
WORKDIR /app/backend
RUN useradd --system --uid 10001 opsgraph
USER opsgraph
EXPOSE 8102
CMD ["uvicorn", "opsgraph.api:app", "--host", "0.0.0.0", "--port", "8102"]
