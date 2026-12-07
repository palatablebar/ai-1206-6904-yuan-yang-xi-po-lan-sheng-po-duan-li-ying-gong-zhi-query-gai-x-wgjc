FROM python:3.11-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    ROPE_DB_PATH=/app/data/marine_rope_query.sqlite3 \
    ROPE_POLICY_PATH=/app/configs/mooring_policy.json \
    ROPE_CATALOG_PATH=/app/configs/rope_catalog_seed.json

RUN mkdir -p /app/data

COPY pyproject.toml requirements.txt ./
COPY configs ./configs
COPY sample_data ./sample_data
COPY src ./src
COPY tests ./tests

EXPOSE 8000

CMD ["python3", "-m", "marine_rope_query.cli", "serve", "--host", "0.0.0.0", "--port", "8000"]
